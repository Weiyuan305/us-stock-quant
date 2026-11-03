from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx

from us_stock_quant.application.provider_configuration import (
    ProviderConnectionResult,
    SafeProviderError,
    SafeQuotaRead,
)
from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.news import NewsProviderState
from us_stock_quant.domain.provider_configuration import (
    PersistedValue,
    ProviderId,
    provider_registry,
)
from us_stock_quant.infrastructure.alpaca_corporate_actions_provider import (
    AlpacaCorporateActionsProvider,
)
from us_stock_quant.infrastructure.alpaca_sip_provider import (
    AlpacaSipEvidenceProvider,
    EvidenceProviderError,
)
from us_stock_quant.infrastructure.ffiec_pws_provider import FfiecPwsProvider
from us_stock_quant.infrastructure.ffiec_token_store import FfiecTokenStore
from us_stock_quant.infrastructure.finnhub_quote_provider import FinnhubQuoteProvider
from us_stock_quant.infrastructure.massive_corporate_actions_provider import (
    MassiveCorporateActionsProvider,
)
from us_stock_quant.infrastructure.massive_history_provider import MassiveHistoryProvider
from us_stock_quant.infrastructure.nasdaq_provider import NasdaqUniverseProvider
from us_stock_quant.infrastructure.news_provider_base import NewsProviderRegistry
from us_stock_quant.infrastructure.provider_errors import ProviderError
from us_stock_quant.infrastructure.repositories import LatestQuoteRepository
from us_stock_quant.infrastructure.sec_provider import SecFundamentalProvider
from us_stock_quant.infrastructure.settings import ProviderSettings
from us_stock_quant.infrastructure.treasury_provider import TreasuryRateProvider
from us_stock_quant.infrastructure.twelve_data_history_provider import TwelveDataHistoryProvider
from us_stock_quant.infrastructure.twelve_data_provider import TwelveDataProvider
from us_stock_quant.infrastructure.wikimedia_sp500_provider import HttpWikimediaRevisionClient

_LEGACY_PROVIDER_ALIASES = {
    "nasdaq-trader": "nasdaq_trader",
    "twelve-data": "twelve_data_bars",
    "sec-edgar": "sec_edgar",
    "us-treasury": "us_treasury",
    "wikimedia-sp500": "wikimedia_sp500",
}


def _provider_tokens(value: object) -> set[str]:
    if isinstance(value, (list, tuple)):
        result: set[str] = set()
        for item in value:
            result.update(_provider_tokens(item))
        return result
    if type(value) is not str:
        return set()
    return {
        _LEGACY_PROVIDER_ALIASES.get(token, token.replace("-", "_"))
        for token in value.split("+")
        if token
    }


class ProviderHealthService:
    def __init__(
        self,
        settings: ProviderSettings,
        data: Any,
        quotes: LatestQuoteRepository,
        quote_hub: Any,
        *,
        realtime_configured: bool | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.settings = settings
        self.data = data
        self.quotes = quotes
        self.quote_hub = quote_hub
        self.realtime_configured = realtime_configured
        self.clock = clock

    def status(self) -> dict[str, Any]:
        try:
            live = self.data.status(DataMode.LIVE)
        except KeyError:
            live = None
        live_providers = live.get("providers", {}) if live is not None else {}
        live_at = live.get("created_at") if live is not None else None
        try:
            live_manifest = self.data.manifest(DataMode.LIVE) if live is not None else None
        except (AttributeError, KeyError):
            live_manifest = None
        manifest_metadata = (
            live_manifest.get("metadata", {}) if isinstance(live_manifest, Mapping) else {}
        )
        historical_universe_state = (
            live.get("historical_universe_state")
            if live is not None and live.get("historical_universe_state") is not None
            else manifest_metadata.get("historical_universe_state")
        )
        available_files = (
            set(live.get("available_files", ()))
            if live is not None and live.get("available_files") is not None
            else set(live_manifest.get("files", {}))
            if isinstance(live_manifest, Mapping)
            else set()
        )
        latest = getattr(self.quote_hub, "latest", None)
        latest_quotes = latest() if callable(latest) else self.quotes.list()
        quote_times: dict[str, datetime] = {}
        for quote in latest_quotes:
            previous = quote_times.get(quote.provider)
            if previous is None or quote.received_at > previous:
                quote_times[quote.provider] = quote.received_at

        sec_configured = self.settings.sec_user_agent is not None
        twelve_configured = self.settings.twelve_data_api_key is not None
        finnhub_configured = self.settings.finnhub_api_key is not None
        massive_configured = self.settings.massive_api_key is not None
        alpaca_configured = (
            self.realtime_configured
            if self.realtime_configured is not None
            else bool(self.settings.alpaca_api_key and self.settings.alpaca_secret_key)
        )
        assignments = (
            self.quote_hub.provider_assignments()
            if callable(getattr(self.quote_hub, "provider_assignments", None))
            else {
                "alpaca": tuple(self.quote_hub.plan.streaming),
                "finnhub": (),
                "twelve-data": tuple(self.quote_hub.plan.polling),
            }
        )
        close_providers = _provider_tokens(live_providers.get("close_check"))

        def realtime_coverage(
            provider: str,
            symbols: tuple[str, ...],
            *,
            configured: bool,
            role: str,
            stream_count: int,
            rest_count: int = 0,
            stream_limit: int,
        ) -> dict[str, Any]:
            assigned = tuple(dict.fromkeys(symbols))
            assigned_set = set(assigned)
            fresh = {
                quote.ticker
                for quote in latest_quotes
                if quote.provider == provider
                and quote.ticker in assigned_set
                and quote.latency_state.value == "realtime"
            }
            missing = len(assigned) - len(fresh)
            state = (
                "unconfigured"
                if not configured
                else "healthy"
                if assigned and not missing
                else "degraded"
                if fresh
                else "pending"
            )
            if state == "healthy":
                message = (
                    "Live IEX quote received"
                    if provider == "alpaca"
                    else "Finnhub realtime quote received"
                )
            elif state == "degraded":
                message = "Fresh quotes cover only part of assigned symbols"
            elif not configured:
                message = (
                    "Set Alpaca credentials to enable realtime quotes"
                    if provider == "alpaca"
                    else "Add a Finnhub credential to enable overflow realtime quotes"
                )
            else:
                message = (
                    "Credentials configured; no IEX quote recorded yet"
                    if provider == "alpaca"
                    else "Credential configured; no Finnhub quote recorded yet"
                )
            return {
                "provider": provider,
                "role": role,
                "configured": configured,
                "state": state,
                "last_success_at": quote_times.get(provider),
                "message": message,
                "usage": {
                    "streaming_symbols": stream_count,
                    "rest_polling_symbols": rest_count,
                    "fresh_symbols": len(fresh),
                    "missing_or_stale_symbols": missing,
                    "streaming_limit": stream_limit,
                },
            }

        def snapshot_providers(metadata_key: str) -> set[str]:
            aliases = {
                "listings": ("listings", "universe"),
                "bars_secondary": ("bars_secondary", "close_check"),
            }.get(metadata_key, (metadata_key,))
            resolved: set[str] = set()
            for key in aliases:
                resolved.update(_provider_tokens(live_providers.get(key)))
            if (
                metadata_key == "historical_universe"
                and historical_universe_state == "available"
                and "universe_history" in available_files
            ):
                resolved.add("wikimedia_sp500")
            return resolved

        def daily(
            provider: str,
            role: str,
            metadata_key: str,
            expected: str,
            *,
            configured: bool = True,
            usage: dict[str, int] | None = None,
        ) -> dict[str, Any]:
            healthy = expected in snapshot_providers(metadata_key)
            return {
                "provider": provider,
                "role": role,
                "configured": configured,
                "state": "healthy" if healthy else "pending" if configured else "unconfigured",
                "last_success_at": live_at if healthy else None,
                "message": (
                    "Verified in the active LIVE snapshot"
                    if healthy
                    else "Configured; no verified LIVE snapshot is active yet"
                    if configured
                    else "Required credentials are not configured"
                ),
                "usage": usage or {},
            }

        providers = [
            daily("nasdaq-trader", "listings", "listings", "nasdaq_trader"),
            daily(
                "alpaca-sip",
                "formal_primary_bars",
                "bars_primary",
                "alpaca_sip",
                configured=alpaca_configured,
            ),
            daily(
                "massive-bars",
                "formal_secondary_bars",
                "bars_secondary",
                "massive_bars",
                configured=massive_configured,
            ),
            daily(
                "twelve-data",
                "supplemental_split_check",
                "bars_secondary",
                "twelve_data_bars",
                configured=twelve_configured,
                usage={
                    "bootstrap_symbols": len(
                        set(self.quote_hub.plan.streaming) | set(self.quote_hub.plan.polling)
                    )
                },
            ),
            daily(
                "alpaca-corporate-actions",
                "corporate_actions",
                "corporate_actions",
                "alpaca_corporate_actions",
                configured=alpaca_configured,
            ),
            daily(
                "massive-corporate-actions",
                "corporate_actions_verification",
                "corporate_actions",
                "massive_corporate_actions",
                configured=massive_configured,
            ),
            {
                "provider": "sec-edgar",
                "role": "fundamentals",
                "configured": sec_configured,
                "state": (
                    "healthy"
                    if "sec_edgar" in snapshot_providers("fundamentals")
                    else "unconfigured"
                    if not sec_configured
                    else "pending"
                ),
                "last_success_at": (
                    live_at if "sec_edgar" in snapshot_providers("fundamentals") else None
                ),
                "message": (
                    "SEC company facts available in active snapshot"
                    if "sec_edgar" in snapshot_providers("fundamentals")
                    else "Add a declared SEC user agent to enable company facts"
                    if not sec_configured
                    else "SEC user agent configured; no company facts recorded yet"
                ),
                "usage": {},
            },
            daily(
                "wikimedia-sp500",
                "historical_universe",
                "historical_universe",
                "wikimedia_sp500",
            ),
            daily(
                "us-treasury",
                "macro_rates",
                "macro",
                "us_treasury",
            ),
            realtime_coverage(
                "alpaca",
                tuple(assignments.get("alpaca", ())),
                configured=alpaca_configured,
                role="realtime_quotes",
                stream_count=len(assignments.get("alpaca", ())),
                stream_limit=30,
            ),
            realtime_coverage(
                "finnhub",
                tuple((*assignments.get("finnhub", ()), *assignments.get("finnhub-rest", ()))),
                configured=finnhub_configured,
                role="realtime_quote_overflow",
                stream_count=len(assignments.get("finnhub", ())),
                rest_count=len(assignments.get("finnhub-rest", ())),
                stream_limit=50,
            ),
        ]
        legacy_references = {
            "cboe-indices": "cboe_indices" in snapshot_providers("index"),
            "federal-reserve-fred": "federal_reserve_fred" in snapshot_providers("macro"),
            "massive": "massive" in close_providers,
        }
        if legacy_references["cboe-indices"]:
            providers.append(
                daily(
                    "cboe-indices",
                    "legacy_diagnostic",
                    "index",
                    "cboe_indices",
                )
            )
        if legacy_references["federal-reserve-fred"]:
            providers.append(
                daily(
                    "federal-reserve-fred",
                    "legacy_diagnostic",
                    "macro",
                    "federal_reserve_fred",
                )
            )
        if legacy_references["massive"]:
            providers.append(
                {
                    "provider": "massive",
                    "role": "legacy_diagnostic",
                    "configured": massive_configured,
                    "state": "healthy",
                    "last_success_at": live_at,
                    "message": "Massive close validation is active in the live snapshot",
                    "usage": {},
                }
            )
        return {
            "usage_tier": self.settings.usage_tier,
            "providers": providers,
            "generated_at": self.clock(),
        }


def _safe_error(error: Exception, now: datetime) -> SafeProviderError:
    retry_at = None
    if isinstance(error, ProviderError):
        codes = {
            "configuration": "credential_missing",
            "authentication": "authentication_failed",
            "license": "entitlement_missing",
            "rate_limited": "rate_limited",
            "network": "network_unavailable",
            "unavailable": "network_unavailable",
            "provider_unavailable": "network_unavailable",
            "schema_changed": "schema_changed",
        }
        code = codes.get(error.category, "internal_failure")
        if error.retry_after_seconds is not None:
            retry_at = now + timedelta(seconds=max(0, error.retry_after_seconds))
        return SafeProviderError(code, error.retryable, retry_at)  # type: ignore[arg-type]
    if isinstance(error, EvidenceProviderError):
        codes = {
            "evidence_authentication_failed": "authentication_failed",
            "evidence_entitlement_unavailable": "entitlement_missing",
            "evidence_rate_limited": "rate_limited",
            "evidence_provider_unavailable": "network_unavailable",
            "evidence_invalid_response": "schema_changed",
        }
        return SafeProviderError(codes.get(error.code, "internal_failure"), error.retryable)  # type: ignore[arg-type]
    if isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
        code = {
            401: "authentication_failed",
            403: "entitlement_missing",
            429: "rate_limited",
        }.get(status, "network_unavailable" if status >= 500 else "internal_failure")
        return SafeProviderError(code, status == 429 or status >= 500)  # type: ignore[arg-type]
    if isinstance(error, httpx.HTTPError):
        return SafeProviderError("network_unavailable", True)
    return SafeProviderError("internal_failure", False)


class LiveProviderCapabilityTester:
    """Runs bounded official-provider requests only when the user asks for a test."""

    def __init__(
        self,
        settings: ProviderSettings,
        news_registry: NewsProviderRegistry,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        transport: httpx.BaseTransport | None = None,
        ffiec_tokens: FfiecTokenStore | None = None,
    ) -> None:
        self.settings = settings
        self.news_registry = news_registry
        self.clock = clock
        self.transport = transport
        self.ffiec_tokens = ffiec_tokens

    def _configured(self, provider_id: ProviderId) -> bool:
        if provider_id == "ffiec_pws":
            return self.settings.ffiec_pws_token is not None or self.ffiec_tokens is not None
        mapping = {
            "alpaca": bool(self.settings.alpaca_api_key and self.settings.alpaca_secret_key),
            "twelve_data": self.settings.twelve_data_api_key is not None,
            "finnhub": self.settings.finnhub_api_key is not None,
            "massive": self.settings.massive_api_key is not None,
            "sec": self.settings.sec_user_agent is not None,
            "marketaux": self.settings.marketaux_api_token is not None,
            "alpha_vantage": self.settings.alpha_vantage_api_key is not None,
            "openai_compatible": bool(
                self.settings.news_ai_api_key and self.settings.news_ai_base_url
            ),
        }
        return mapping.get(provider_id, True)

    def _news_state(self, provider_id: str) -> tuple[str, SafeProviderError | None]:
        provider = self.news_registry.get(provider_id)
        if provider is None:
            return "unavailable", SafeProviderError("credential_missing", False)
        probe = provider.probe()
        if probe.state is NewsProviderState.HEALTHY:
            return "available", None
        if probe.state in {NewsProviderState.PENDING, NewsProviderState.DEGRADED}:
            return "unknown", SafeProviderError("network_unavailable", True)
        if probe.state is NewsProviderState.UNCONFIGURED:
            return "unavailable", SafeProviderError("credential_missing", False)
        return "unavailable", SafeProviderError("internal_failure", False)

    def _alpaca_iex(self) -> None:
        assert self.settings.alpaca_api_key is not None
        assert self.settings.alpaca_secret_key is not None
        with httpx.Client(timeout=20, follow_redirects=False, transport=self.transport) as client:
            response = client.get(
                "https://data.alpaca.markets/v2/stocks/SPY/quotes/latest",
                params={"feed": "iex"},
                headers={
                    "APCA-API-KEY-ID": self.settings.alpaca_api_key.get_secret_value(),
                    "APCA-API-SECRET-KEY": self.settings.alpaca_secret_key.get_secret_value(),
                },
            )
            response.raise_for_status()
            payload = response.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("quote"), dict):
            raise ValueError("Alpaca IEX schema changed")

    def _openai(self, non_secret: Mapping[str, PersistedValue]) -> None:
        assert self.settings.news_ai_api_key is not None
        raw_base = non_secret.get("base_url") or self.settings.news_ai_base_url
        raw_model = non_secret.get("model") or self.settings.news_ai_model
        if type(raw_base) is not str or type(raw_model) is not str or not raw_model.strip():
            raise ProviderError(
                "Model endpoint is incomplete", category="configuration", retryable=False
            )
        with httpx.Client(timeout=20, follow_redirects=False, transport=self.transport) as client:
            response = client.get(
                f"{raw_base.rstrip('/')}/models",
                headers={
                    "Authorization": (f"Bearer {self.settings.news_ai_api_key.get_secret_value()}")
                },
            )
            response.raise_for_status()
            payload = response.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise ValueError("Model registry schema changed")
        if not any(
            isinstance(item, dict) and item.get("id") == raw_model for item in payload["data"]
        ):
            raise ProviderError(
                "Configured model is unavailable", category="license", retryable=False
            )

    def test(
        self,
        provider_id: ProviderId,
        non_secret: Mapping[str, PersistedValue],
    ) -> ProviderConnectionResult:
        if provider_id not in provider_registry():
            raise LookupError("provider is unknown")
        now = self.clock().astimezone(UTC)
        capabilities = {name: "unknown" for name in provider_registry()[provider_id].capabilities}
        if not self._configured(provider_id):
            return ProviderConnectionResult(
                provider_id,
                "unconfigured",
                {name: "unavailable" for name in capabilities},
                None,
                now,
                SafeProviderError("credential_missing", False),
            )

        errors: list[SafeProviderError] = []
        credits_used = 0

        def attempt(capability: str, action: Callable[[], object]) -> None:
            nonlocal credits_used
            credits_used += 1
            try:
                action()
            except Exception as error:
                capabilities[capability] = "unavailable"
                errors.append(_safe_error(error, now))
            else:
                capabilities[capability] = "available"

        def news(capability: str, name: str) -> None:
            nonlocal credits_used
            credits_used += 1
            state, error = self._news_state(name)
            capabilities[capability] = state
            if error is not None:
                errors.append(error)

        if provider_id == "alpaca":
            assert self.settings.alpaca_api_key is not None
            assert self.settings.alpaca_secret_key is not None
            attempt("quotes", self._alpaca_iex)
            sip = AlpacaSipEvidenceProvider(
                self.settings.alpaca_api_key,
                self.settings.alpaca_secret_key,
                transport=self.transport,
                clock=self.clock,
            ).probe()
            credits_used += 1
            capabilities["bars"] = sip.state
            if sip.state != "available":
                errors.append(
                    _safe_error(
                        EvidenceProviderError(
                            sip.code or "evidence_provider_unavailable", sip.retryable
                        ),
                        now,
                    )
                )
            attempt(
                "corporate_actions",
                lambda: AlpacaCorporateActionsProvider(
                    self.settings.alpaca_api_key,
                    self.settings.alpaca_secret_key,
                    transport=self.transport,
                    clock=self.clock,
                ).fetch(symbols=("SPY",), start=now.date() - timedelta(days=7), end=now.date()),
            )
            news("company_news", "alpaca")
        elif provider_id == "twelve_data":
            assert self.settings.twelve_data_api_key is not None
            attempt(
                "quotes",
                lambda: TwelveDataProvider(
                    self.settings.twelve_data_api_key,
                    transport=self.transport,
                    clock=self.clock,
                ).latest_quotes(["SPY"]),
            )
            attempt(
                "bars",
                lambda: TwelveDataHistoryProvider(
                    self.settings.twelve_data_api_key,
                    transport=self.transport,
                    clock=self.clock,
                ).daily_bars("SPY", now.date() - timedelta(days=10), now.date(), adjust="splits"),
            )
        elif provider_id == "finnhub":
            assert self.settings.finnhub_api_key is not None
            attempt(
                "quotes",
                lambda: FinnhubQuoteProvider(
                    self.settings.finnhub_api_key,
                    transport=self.transport,
                    clock=self.clock,
                ).latest_quotes(["SPY"]),
            )
            news("company_news", "finnhub")
        elif provider_id == "massive":
            assert self.settings.massive_api_key is not None
            attempt(
                "bars",
                lambda: MassiveHistoryProvider(
                    self.settings.massive_api_key, transport=self.transport
                ).prices(["SPY"], now.date() - timedelta(days=10), now.date()),
            )
            attempt(
                "market_reference",
                lambda: MassiveCorporateActionsProvider(
                    self.settings.massive_api_key,
                    transport=self.transport,
                    clock=self.clock,
                ).fetch(
                    symbols=("SPY",),
                    start=now.date() - timedelta(days=7),
                    end=now.date(),
                ),
            )
        elif provider_id == "sec":
            news("filings", "sec")
            assert self.settings.sec_user_agent is not None
            attempt(
                "fundamentals",
                lambda: SecFundamentalProvider(
                    self.settings.sec_user_agent.get_secret_value(),
                    transport=self.transport,
                    clock=self.clock,
                ).fundamentals_with_evidence(["AAPL"], now, {"AAPL": 1.0}),
            )
        elif provider_id in {"marketaux", "alpha_vantage"}:
            news(provider_registry()[provider_id].capabilities[0], provider_id)
            if provider_id == "alpha_vantage":
                capabilities["fundamentals"] = "unknown"
        elif provider_id == "openai_compatible":
            attempt("news_analysis", lambda: self._openai(non_secret))
            capabilities["agent_research"] = capabilities["news_analysis"]
        elif provider_id == "ffiec_pws":
            username = non_secret.get("username")
            token = self.settings.ffiec_pws_token
            if token is None and self.ffiec_tokens is not None:
                from pydantic import SecretStr

                try:
                    stored = self.ffiec_tokens.get()
                except Exception:
                    return ProviderConnectionResult(
                        provider_id,
                        "unavailable",
                        {name: "unavailable" for name in capabilities},
                        None,
                        now,
                        SafeProviderError("internal_failure", False),
                    )
                token = SecretStr(stored) if stored else None
            if type(username) is not str or not username.strip() or token is None:
                return ProviderConnectionResult(
                    provider_id,
                    "unconfigured",
                    {name: "unavailable" for name in capabilities},
                    None,
                    now,
                    SafeProviderError("credential_missing", False),
                )
            ffiec = FfiecPwsProvider(username, token, transport=self.transport)
            periods: tuple[date, ...] = ()

            def fetch_periods() -> None:
                nonlocal periods
                periods = ffiec.reporting_periods()

            attempt("reporting_periods", fetch_periods)
            if periods:
                latest = max(periods)
                attempt("submission_times", lambda: ffiec.submission_times(latest, latest))
            else:
                capabilities["submission_times"] = "unknown"
        elif provider_id == "nasdaq_trader":
            attempt(
                "symbol_master",
                lambda: NasdaqUniverseProvider(transport=self.transport).current(),
            )
        elif provider_id == "us_treasury":
            attempt(
                "risk_free_rate",
                lambda: TreasuryRateProvider(transport=self.transport, clock=self.clock).capture(
                    now.year
                ),
            )
        elif provider_id == "wikimedia_sp500":
            attempt(
                "index_constituents",
                lambda: HttpWikimediaRevisionClient(
                    transport=self.transport
                ).anchor_revision_members(now),
            )
        elif provider_id in {"gdelt", "yahoo", "federal_reserve", "openfda"}:
            news(provider_registry()[provider_id].capabilities[0], provider_id)

        values = set(capabilities.values())
        state = (
            "healthy"
            if values == {"available"}
            else "degraded"
            if "available" in values or "unknown" in values
            else "unavailable"
        )
        quota = SafeQuotaRead(credits_used=credits_used) if credits_used else None
        return ProviderConnectionResult(
            provider_id,
            state,
            capabilities,
            quota,
            now,
            errors[0] if errors else None,
        )
