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
        alpaca_configured = (
            self.realtime_configured
            if self.realtime_configured is not None
            else bool(self.settings.alpaca_api_key and self.settings.alpaca_secret_key)
        )

        def daily(
            provider: str, role: str, metadata_key: str, expected: str
        ) -> dict[str, Any]:
            healthy = live_providers.get(metadata_key) == expected
            return {
                "provider": provider,
                "role": role,
                "configured": True,
                "state": "healthy" if healthy else "unavailable",
                "last_success_at": live_at if healthy else None,
                "message": (
                    "Active live snapshot"
                    if healthy
                    else "No successful live snapshot is active yet"
                ),
                "usage": {},
            }

        providers = [
            daily("nasdaq-trader", "universe", "universe", "nasdaq-trader"),
            daily("yahoo-finance", "daily_bars", "bars", "yahoo-finance-free"),
            {
                "provider": "sec-edgar",
                "role": "fundamentals",
                "configured": sec_configured,
                "state": (
                    "healthy"
                    if live_providers.get("fundamentals") == "sec-edgar"
                    else "unconfigured"
                    if not sec_configured
                    else "pending"
                ),
                "last_success_at": (
                    live_at if live_providers.get("fundamentals") == "sec-edgar" else None
                ),
                "message": (
                    "SEC company facts available in active snapshot"
                    if live_providers.get("fundamentals") == "sec-edgar"
                    else "Add a declared SEC user agent to enable company facts"
                    if not sec_configured
                    else "SEC user agent configured; no company facts recorded yet"
                ),
                "usage": {},
            },
            daily("us-treasury", "macro_rates", "macro", "us-treasury"),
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
                    "streaming_symbols": len(self.quote_hub.plan.streaming),
                    "streaming_limit": 30,
                },
            },
            {
                "provider": "twelve-data",
                "role": "quote_fallback",
                "configured": twelve_configured,
                "state": (
                    "healthy"
                    if "twelve-data" in quote_times
                    else "unconfigured"
                    if not twelve_configured
                    else "pending"
                ),
                "last_success_at": quote_times.get("twelve-data"),
                "message": (
                    "Fallback quote received within REST budget"
                    if "twelve-data" in quote_times
                    else "Add a Twelve Data credential to enable quote fallback"
                    if not twelve_configured
                    else "Credential configured; no fallback quote recorded yet"
                ),
                "usage": {"polling_symbols": len(self.quote_hub.plan.polling)},
            },
        ]
        return {
            "usage_tier": self.settings.usage_tier,
            "providers": providers,
            "generated_at": self.clock(),
        }
