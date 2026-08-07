from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from us_stock_quant.domain.market_data import MarketSession, NormalizedQuote
from us_stock_quant.infrastructure.repositories import (
    MarketAlertRecord,
    MarketAlertRepository,
)

DAILY_DROP = -0.03
VOLATILITY_MULTIPLE = 2.0
WEIGHT_DRIFT = 0.02


def _quote_payload(quote: NormalizedQuote) -> dict[str, Any]:
    return {
        "ticker": quote.ticker,
        "price": quote.price,
        "bid": quote.bid,
        "ask": quote.ask,
        "last_size": quote.last_size,
        "market_timestamp": quote.market_timestamp.isoformat(),
        "received_at": quote.received_at.isoformat(),
        "latency_state": quote.latency_state.value,
        "market_session": quote.market_session.value,
        "feed": quote.feed,
    }


class RiskAlertService:
    """Create observation-only risk alerts without changing research decisions."""

    def __init__(
        self,
        repository: MarketAlertRepository | None = None,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.repository = repository
        self.clock = clock

    def evaluate(
        self,
        quote: NormalizedQuote,
        *,
        previous_close: float,
        daily_volatility: float,
        target_weight: float,
        live_weight: float,
    ) -> list[MarketAlertRecord]:
        if quote.market_session is not MarketSession.REGULAR or previous_close <= 0:
            return []
        daily_return = quote.price / previous_close - 1
        weight_drift = abs(live_weight - target_weight)
        definitions: list[tuple[str, str, str, dict[str, float]]] = []
        if daily_return <= DAILY_DROP:
            definitions.append(
                (
                    "daily_drop",
                    "warning",
                    f"{quote.ticker} daily return crossed the configured drop threshold.",
                    {"daily_return_lte": DAILY_DROP},
                )
            )
        if daily_volatility > 0 and abs(daily_return) >= daily_volatility * VOLATILITY_MULTIPLE:
            definitions.append(
                (
                    "volatility_deviation",
                    "warning",
                    f"{quote.ticker} moved beyond its configured volatility range.",
                    {"volatility_multiple_gte": VOLATILITY_MULTIPLE},
                )
            )
        if weight_drift >= WEIGHT_DRIFT:
            definitions.append(
                (
                    "weight_drift",
                    "info",
                    f"{quote.ticker} portfolio weight drift crossed the configured threshold.",
                    {"absolute_weight_drift_gte": WEIGHT_DRIFT},
                )
            )

        active = (
            [
                item
                for item in self.repository.list(active_only=True)
                if item.ticker == quote.ticker
            ]
            if self.repository is not None
            else []
        )
        active_keys = {
            (item[0], tuple(sorted(item[3].items()))) for item in definitions
        }
        for existing in active:
            key = (existing.kind, tuple(sorted(existing.threshold.items())))
            if key not in active_keys:
                self.repository.resolve(existing.id, self.clock())

        existing_keys = {
            (item.kind, tuple(sorted(item.threshold.items()))) for item in active
        }
        created: list[MarketAlertRecord] = []
        for kind, severity, message, threshold in definitions:
            if (kind, tuple(sorted(threshold.items()))) in existing_keys:
                continue
            record = MarketAlertRecord(
                id=f"alert-{uuid4().hex}",
                ticker=quote.ticker,
                kind=kind,
                severity=severity,
                message=message,
                threshold=threshold,
                quote={
                    **_quote_payload(quote),
                    "previous_close": previous_close,
                    "daily_return": daily_return,
                    "daily_volatility": daily_volatility,
                    "target_weight": target_weight,
                    "live_weight": live_weight,
                },
                provider=quote.provider,
                market_timestamp=quote.market_timestamp,
                created_at=self.clock(),
            )
            if self.repository is not None:
                self.repository.add(record)
            created.append(record)
        return created
