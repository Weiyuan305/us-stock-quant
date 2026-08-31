from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from us_stock_quant.domain.models import DataMode
from us_stock_quant.infrastructure.repositories import LatestQuoteRepository
from us_stock_quant.infrastructure.settings import ProviderSettings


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
