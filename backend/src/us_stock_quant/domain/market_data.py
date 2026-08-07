from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum


class QuoteLatency(StrEnum):
    REALTIME = "realtime"
    DELAYED = "delayed"
    STALE = "stale"
    UNAVAILABLE = "unavailable"


class MarketSession(StrEnum):
    PRE = "pre"
    REGULAR = "regular"
    POST = "post"
    CLOSED = "closed"


@dataclass(frozen=True, slots=True)
class NormalizedQuote:
    ticker: str
    price: float
    bid: float | None
    ask: float | None
    last_size: float | None
    market_timestamp: datetime
    received_at: datetime
    provider: str
    feed: str
    latency_state: QuoteLatency
    market_session: MarketSession


@dataclass(frozen=True, slots=True)
class MonitoringPlan:
    streaming: tuple[str, ...]
    polling: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PriceCheck:
    primary: float
    secondary: float
    difference: float
    threshold: float
    accepted: bool


@dataclass(frozen=True, slots=True)
class ProviderHealth:
    provider: str
    role: str
    configured: bool
    state: str
    last_success_at: datetime | None = None
    message: str | None = None


def _symbol(value: str) -> str:
    return value.strip().upper().replace(".", "-")


def select_monitoring_symbols(
    position_weights: Mapping[str, float], ranked: Sequence[str], *, stream_limit: int = 30
) -> MonitoringPlan:
    if stream_limit < 0:
        raise ValueError("stream_limit must be non-negative")
    positions = sorted(
        ((_symbol(ticker), weight) for ticker, weight in position_weights.items()),
        key=lambda item: (-item[1], item[0]),
    )
    ordered: list[str] = []
    for ticker in [*(item[0] for item in positions), *(_symbol(item) for item in ranked)]:
        if ticker and ticker not in ordered:
            ordered.append(ticker)
    return MonitoringPlan(tuple(ordered[:stream_limit]), tuple(ordered[stream_limit:]))


def classify_quote_latency(quote: NormalizedQuote, now: datetime) -> QuoteLatency:
    age = max(now - quote.market_timestamp, timedelta(0))
    if quote.market_session is MarketSession.REGULAR and age <= timedelta(seconds=15):
        return QuoteLatency.REALTIME
    if age <= timedelta(minutes=15):
        return QuoteLatency.DELAYED
    return QuoteLatency.STALE


def reconcile_close(primary: float, secondary: float) -> PriceCheck:
    threshold = max(abs(primary) * 0.005, 0.05)
    difference = abs(primary - secondary)
    return PriceCheck(primary, secondary, difference, threshold, difference <= threshold)
