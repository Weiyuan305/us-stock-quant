"""Deterministic offline holding/news providers for browser acceptance only."""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, timedelta
from threading import Lock

import pandas as pd

from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.news import (
    NewsFetchPage,
    NewsFetchRequest,
    NewsProviderProbe,
    NewsProviderState,
    ProviderNewsItem,
)
from us_stock_quant.infrastructure.holding_data_provider import (
    HoldingDataBundle,
    HoldingIdentity,
)
from us_stock_quant.infrastructure.news_provider_base import NEWS_PROVIDER_CAPABILITIES
from us_stock_quant.infrastructure.provider_errors import ProviderError


class E2EHoldingDataProvider:
    """Build INTC evidence from the seeded live calendar without any network calls."""

    def __init__(self, data: object, *, fail_first: bool = False) -> None:
        self._data = data
        self._failures_remaining = 1 if fail_first else 0
        self._lock = Lock()

    def fail_next(self) -> None:
        with self._lock:
            self._failures_remaining += 1

    def fetch(
        self,
        ticker: str,
        start: date,
        end: date,
        decision_time: datetime,
    ) -> HoldingDataBundle:
        normalized = ticker.strip().upper().replace(".", "-")
        if normalized != "INTC":
            raise ProviderError(
                "Holding ticker is not available in the E2E fixture",
                category="invalid_ticker",
                retryable=False,
            )
        with self._lock:
            if self._failures_remaining:
                self._failures_remaining -= 1
                raise ProviderError(
                    "Holding history is temporarily unavailable",
                    category="history_unavailable",
                    retryable=True,
                )
        if decision_time.tzinfo is None or decision_time.utcoffset() is None:
            raise ValueError("decision_time must be timezone-aware")
        market = self._data.read_frame("market", DataMode.LIVE)  # type: ignore[attr-defined]
        sessions = (
            market.loc[market["series"] == "SPY", "session"]
            .pipe(pd.to_datetime, errors="coerce")
            .dropna()
            .dt.date
        )
        sessions = sorted({session for session in sessions if start <= session <= end})[-253:]
        if len(sessions) != 253:
            raise ProviderError(
                "Holding history is shorter than the E2E acceptance window",
                category="history_insufficient",
                retryable=False,
            )
        rows: list[dict[str, object]] = []
        for index, session in enumerate(sessions):
            close = 31.0 * (1.00055**index) * (1 + 0.018 * math.sin(index / 8.0))
            rows.append(
                {
                    "session": session,
                    "ticker": normalized,
                    "open": close * 0.997,
                    "high": close * 1.008,
                    "low": close * 0.992,
                    "close": close,
                    "adjustment_factor": 1.0,
                    "adjusted_open": close * 0.997,
                    "adjusted_high": close * 1.008,
                    "adjusted_low": close * 0.992,
                    "adjusted_close": close,
                    "volume": 34_000_000 + (index % 17) * 125_000,
                }
            )
        observed_at = decision_time.astimezone(UTC)
        return HoldingDataBundle(
            identity=HoldingIdentity(
                ticker=normalized,
                name="Intel Corporation",
                exchange="Nasdaq Global Select Market",
                sector="Information Technology",
                cik="0000050863",
                listing_state="active",
                source="nasdaq_trader",
                validated_at=observed_at,
            ),
            bars=pd.DataFrame(rows),
            fundamentals={
                "ticker": normalized,
                "observed_at": observed_at,
                "available_at": observed_at,
                "return_on_equity": 0.08,
                "net_margin": 0.10,
                "free_cash_flow_margin": 0.09,
                "debt_to_equity": 0.42,
                "earnings_yield": 0.055,
                "free_cash_flow_yield": 0.047,
                "factor_coverage": 1.0,
                "provider": "sec-edgar",
            },
            sources={"history": "yahoo", "fundamentals": "sec-edgar"},
        )


class E2EHoldingNewsProvider:
    """Yield a current INTC publisher item for the real news ingestion stack."""

    name = "yahoo"
    capabilities = NEWS_PROVIDER_CAPABILITIES[name]

    def fetch(self, request: NewsFetchRequest) -> NewsFetchPage:
        covered = tuple(identity.ticker for identity in request.universe)
        if "INTC" not in covered:
            return NewsFetchPage((), None, 0, True, covered_symbols=covered)
        fetched_at = request.until.replace(minute=0, second=0, microsecond=0)
        published_at = fetched_at - timedelta(minutes=5)
        item = ProviderNewsItem(
            provider=self.name,
            provider_item_id=f"e2e-intc-{fetched_at:%Y%m%d%H}",
            source_name="Yahoo Finance",
            url=f"https://finance.yahoo.com/news/intc-roadmap-{fetched_at:%Y%m%d%H}",
            title="Intel announces product roadmap update",
            excerpt="Intel published an update to its product roadmap and manufacturing plan.",
            published_at=published_at,
            fetched_at=fetched_at,
            symbols=("INTC",),
            metadata={"source_kind": "publisher", "category": "company"},
        )
        return NewsFetchPage((item,), None, 0, True, covered_symbols=covered)

    def probe(self) -> NewsProviderProbe:
        return NewsProviderProbe(
            provider=self.name,
            configured=True,
            state=NewsProviderState.HEALTHY,
            capabilities=self.capabilities,
        )
