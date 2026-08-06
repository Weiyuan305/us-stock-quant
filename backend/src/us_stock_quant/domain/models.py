from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum

from us_stock_quant.domain.errors import DomainValidationError


class DataMode(StrEnum):
    DEMO = "demo"
    LIVE = "live"


class DataState(StrEnum):
    FRESH = "fresh"
    STALE = "stale"
    BLOCKED = "blocked"
    PARTIAL = "partial"


class ScreeningStatus(StrEnum):
    CANDIDATE = "candidate"
    WATCH = "watch"
    OUTSIDE = "outside"
    EXCLUDED = "excluded"


class PortfolioAction(StrEnum):
    ADD = "add"
    RETAIN = "retain"
    REVIEW = "review"
    CASH = "cash"


@dataclass(frozen=True, slots=True)
class PriceBar:
    ticker: str
    session: date
    open: float
    high: float
    low: float
    close: float
    adj_close: float
    volume: float

    def __post_init__(self) -> None:
        if not self.ticker.strip():
            raise DomainValidationError("ticker must not be empty")
        if min(self.open, self.high, self.low, self.close, self.adj_close) <= 0:
            raise DomainValidationError("price values must be positive")
        if self.high < max(self.open, self.close, self.low):
            raise DomainValidationError("high must be greater than or equal to OHLC values")
        if self.low > min(self.open, self.close, self.high):
            raise DomainValidationError("low must be less than or equal to OHLC values")
        if self.volume < 0:
            raise DomainValidationError("volume must be nonnegative")


@dataclass(frozen=True, slots=True)
class Fundamentals:
    ticker: str
    observed_at: datetime
    return_on_equity: float | None
    net_margin: float | None
    free_cash_flow_margin: float | None
    debt_to_equity: float | None
    earnings_yield: float | None
    free_cash_flow_yield: float | None


@dataclass(frozen=True, slots=True)
class UniverseMember:
    ticker: str
    sector: str
    start_date: date
    end_date: date | None = None

    def active_on(self, session: date) -> bool:
        return self.start_date <= session and (self.end_date is None or session <= self.end_date)


@dataclass(frozen=True, slots=True)
class SnapshotRef:
    id: str
    mode: DataMode
    latest_session: date
    state: DataState


@dataclass(frozen=True, slots=True)
class DataIssue:
    code: str
    message: str
    blocking: bool = True
    details: dict[str, str | int | float] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class QualityAssessment:
    state: DataState
    coverage: float
    valid_sessions: int
    issues: tuple[DataIssue, ...]


@dataclass(frozen=True, slots=True)
class ExclusionReason:
    code: str
    message: str
    observed: float | int | str | None = None
    threshold: float | int | str | None = None


@dataclass(frozen=True, slots=True)
class EligibilityResult:
    eligible: bool
    reasons: tuple[ExclusionReason, ...] = ()
