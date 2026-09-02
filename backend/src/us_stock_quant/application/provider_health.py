from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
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
        latest_quotes = self.quotes.list()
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
        close_providers = set(str(live_providers.get("close_check", "")).split("+"))

        def daily(
            provider: str,
            role: str,
            metadata_key: str,
            expected: str,
            *,
            configured: bool = True,
            usage: dict[str, int] | None = None,
        ) -> dict[str, Any]:
            healthy = live_providers.get(metadata_key) == expected
            return {
                "provider": provider,
                "role": role,
                "configured": configured,
                "state": "healthy" if healthy else "pending" if configured else "unconfigured",
                "last_success_at": live_at if healthy else None,
                "message": (
                    "Verified in the active formal live snapshot"
                    if healthy
                    else "Configured; no verified formal live snapshot is active yet"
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
                "twelve-data",
                "formal_secondary_bars",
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
            {
                "provider": "sec-edgar",
                "role": "fundamentals",
                "configured": sec_configured,
                "state": (
                    "healthy"
                    if live_providers.get("fundamentals") == "sec_edgar"
                    else "unconfigured"
                    if not sec_configured
                    else "pending"
                ),
                "last_success_at": (
                    live_at if live_providers.get("fundamentals") == "sec_edgar" else None
                ),
                "message": (
                    "SEC company facts available in active snapshot"
                    if live_providers.get("fundamentals") == "sec_edgar"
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
            {
                "provider": "alpaca",
                "role": "realtime_quotes",
                "configured": alpaca_configured,
                "state": (
                    "healthy"
                    if "alpaca" in quote_times
                    else "unconfigured"
                    if not alpaca_configured
                    else "pending"
                ),
                "last_success_at": quote_times.get("alpaca"),
                "message": (
                    "Live IEX quote received"
                    if "alpaca" in quote_times
                    else "Set Alpaca credentials to enable realtime quotes"
                    if not alpaca_configured
                    else "Credentials configured; no IEX quote recorded yet"
                ),
                "usage": {
                    "streaming_symbols": len(assignments["alpaca"]),
                    "streaming_limit": 30,
                },
            },
            {
                "provider": "finnhub",
                "role": "realtime_quote_overflow",
                "configured": finnhub_configured,
                "state": (
                    "healthy"
                    if "finnhub" in quote_times
                    else "unconfigured"
                    if not finnhub_configured
                    else "pending"
                ),
                "last_success_at": quote_times.get("finnhub"),
                "message": (
                    "Finnhub realtime quote received"
                    if "finnhub" in quote_times
                    else "Add a Finnhub credential to enable overflow realtime quotes"
                    if not finnhub_configured
                    else "Credential configured; no Finnhub quote recorded yet"
                ),
                "usage": {
                    "streaming_symbols": len(assignments["finnhub"]),
                    "streaming_limit": 50,
                },
            },
        ]
        legacy_references = {
            "massive-bars": live_providers.get("bars_secondary") == "massive_bars",
            "cboe-indices": live_providers.get("index") == "cboe_indices",
            "federal-reserve-fred": live_providers.get("macro") == "federal_reserve_fred",
            "massive": "massive" in close_providers,
        }
        if legacy_references["massive-bars"]:
            providers.append(
                daily(
                    "massive-bars",
                    "legacy_diagnostic",
                    "bars_secondary",
                    "massive_bars",
                    configured=massive_configured,
                )
            )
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
    ) -> None:
        self.settings = settings
        self.news_registry = news_registry
        self.clock = clock
        self.transport = transport

    def _configured(self, provider_id: ProviderId) -> bool:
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
