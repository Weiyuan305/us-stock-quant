"""Deterministic, causal, long-only portfolio simulation.

The simulator consumes Task 4's raw tradeable daily OHLCV contract.  Signals
are observed at the exact XNYS close, target quantities are fixed at that
decision point, and a later open or provider VWAP is used only to fill the
already-fixed batch.  Nothing in this module connects to a broker.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal

import numpy as np
import pandas as pd

from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.research_protocol import StrategyRecipe
from us_stock_quant.domain.signals import canonical_checksum

ExecutionKind = Literal["next_open", "next_vwap", "delayed_open"]
ResultStatus = Literal["completed", "unavailable"]
PointStatus = Literal["valued", "unavailable"]
_EXECUTIONS = frozenset(("next_open", "next_vwap", "delayed_open"))
_REBALANCE_RULES = frozenset(("weekly", "biweekly", "monthly"))
_REJECTION_CODES = frozenset(
    (
        "adv_participation_exceeded",
        "factor_not_available",
        "insufficient_adv_history",
        "insufficient_cash",
        "missing_execution_price",
        "missing_factor_score",
        "missing_membership",
        "missing_signal_price",
        "provider_vwap_unavailable",
        "unknown_symbol",
    )
)
_REQUIRED_BENCHMARKS = frozenset(("SPY", "QQQ", "formal_strategy"))
_BIWEEKLY_POLICY_EPOCH = date(1970, 1, 5)
_CALENDAR_POLICY = {
    "calendar": "XNYS",
    "decision_timestamp": "official_session_close_utc",
    "biweekly_epoch": _BIWEEKLY_POLICY_EPOCH,
}


def _finite_number(value: object, *, field: str, minimum: float = 0.0) -> float:
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, (int, float, np.number)):
        raise ValueError(f"{field} must be a finite number")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{field} must be finite")
    if result < minimum:
        raise ValueError(f"{field} must be at least {minimum}")
    return result


def _strict_date(value: object, *, field: str) -> date:
    if isinstance(value, datetime) or not isinstance(value, date):
        raise ValueError(f"{field} must contain date-only values")
    return value


def _missing(value: object) -> bool:
    if value is None or value is pd.NA or value is pd.NaT:
        return True
    return isinstance(value, (float, np.floating)) and math.isnan(float(value))


def _optional_number(
    value: object,
    *,
    field: str,
    positive: bool = False,
    nonnegative: bool = False,
) -> float | None:
    if _missing(value):
        return None
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, (int, float, np.number)):
        raise ValueError(f"{field} must contain numeric values or null")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{field} must contain finite values or null")
    if positive and result <= 0:
        raise ValueError(f"{field} must contain positive values when present")
    if nonnegative and result < 0:
        raise ValueError(f"{field} must contain nonnegative values when present")
    return result


def _ticker(value: object, *, field: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{field} is invalid")
    return value


def _session_close_utc(calendar: TradingCalendar, session: date) -> datetime:
    exchange = calendar._calendar  # noqa: SLF001 - TradingCalendar is the calendar authority.
    value = exchange.session_close(pd.Timestamp(session))
    result = value.to_pydatetime()
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("XNYS session close must be timezone-aware")
    return result.astimezone(UTC)


def _sessions_in_bounds(bounds: SimulationBounds, calendar: TradingCalendar) -> tuple[date, ...]:
    if not calendar.is_session(bounds.start_session) or not calendar.is_session(bounds.end_session):
        raise ValueError("simulation bounds must be exact XNYS sessions")
    result = [bounds.start_session]
    while result[-1] < bounds.end_session:
        result.append(calendar.next_session(result[-1]))
    if result[-1] != bounds.end_session:
        raise ValueError("simulation bounds must be exact XNYS sessions")
    return tuple(result)


def _canonical_scalar(value: object) -> object:
    if _missing(value):
        return None
    if isinstance(value, pd.Timestamp):
        return value.isoformat()
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, np.generic):
        return value.item()
    return value


def _frame_manifest(frame: pd.DataFrame) -> dict[str, object]:
    columns = sorted(str(column) for column in frame.columns)
    ordered = frame.copy(deep=True)
    sort_columns = [column for column in ("session", "ticker") if column in ordered]
    if sort_columns:
        ordered = ordered.sort_values(sort_columns, kind="stable")
    records = [
        {column: _canonical_scalar(record[column]) for column in columns}
        for record in ordered.to_dict(orient="records")
    ]
    return {
        "columns": columns,
        "dtypes": {column: str(frame[column].dtype) for column in columns},
        "rows": records,
        "attrs": {
            str(key): _canonical_scalar(value)
            for key, value in sorted(frame.attrs.items(), key=lambda item: str(item[0]))
        },
    }


def _series_manifest(series: pd.Series) -> dict[str, object]:
    records = sorted(
        (
            _strict_date(index, field="benchmark index"),
            _canonical_scalar(value),
        )
        for index, value in series.items()
    )
    return {
        "name": None if series.name is None else str(series.name),
        "dtype": str(series.dtype),
        "rows": records,
    }


@dataclass(frozen=True, slots=True)
class SimulationBounds:
    start_session: date
    end_session: date

    def __post_init__(self) -> None:
        start = _strict_date(self.start_session, field="simulation start")
        end = _strict_date(self.end_session, field="simulation end")
        if start > end:
            raise ValueError("simulation start must not follow simulation end")

    def to_json(self) -> dict[str, date]:
        return {"start_session": self.start_session, "end_session": self.end_session}


@dataclass(frozen=True, slots=True)
class ExecutionScenario:
    execution: ExecutionKind
    commission_bps: float
    half_spread_bps: float
    slippage_bps: float
    impact_coefficient: float
    maximum_adv_participation: float = 0.05
    whole_shares: bool = True

    def __post_init__(self) -> None:
        if self.execution not in _EXECUTIONS:
            raise ValueError("execution scenario execution is invalid")
        for field in (
            "commission_bps",
            "half_spread_bps",
            "slippage_bps",
            "impact_coefficient",
        ):
            object.__setattr__(self, field, _finite_number(getattr(self, field), field=field))
        participation = _finite_number(
            self.maximum_adv_participation,
            field="maximum_adv_participation",
            minimum=0.0,
        )
        if not 0 < participation <= 0.05:
            raise ValueError("maximum_adv_participation must be in (0, 0.05]")
        object.__setattr__(self, "maximum_adv_participation", participation)
        if type(self.whole_shares) is not bool:
            raise ValueError("whole_shares must be a boolean")

    @classmethod
    def next_open(
        cls,
        *,
        cost_bps: float,
        half_spread_bps: float = 0.0,
        slippage_bps: float = 0.0,
        impact_coefficient: float = 0.0,
        maximum_adv_participation: float = 0.05,
        whole_shares: bool = True,
    ) -> ExecutionScenario:
        return cls(
            "next_open",
            cost_bps,
            half_spread_bps,
            slippage_bps,
            impact_coefficient,
            maximum_adv_participation,
            whole_shares,
        )

    @classmethod
    def next_vwap(
        cls,
        *,
        cost_bps: float,
        half_spread_bps: float = 0.0,
        slippage_bps: float = 0.0,
        impact_coefficient: float = 0.0,
        maximum_adv_participation: float = 0.05,
        whole_shares: bool = True,
    ) -> ExecutionScenario:
        return cls(
            "next_vwap",
            cost_bps,
            half_spread_bps,
            slippage_bps,
            impact_coefficient,
            maximum_adv_participation,
            whole_shares,
        )

    @classmethod
    def delayed_open(
        cls,
        *,
        cost_bps: float,
        half_spread_bps: float = 0.0,
        slippage_bps: float = 0.0,
        impact_coefficient: float = 0.0,
        maximum_adv_participation: float = 0.05,
        whole_shares: bool = True,
    ) -> ExecutionScenario:
        return cls(
            "delayed_open",
            cost_bps,
            half_spread_bps,
            slippage_bps,
            impact_coefficient,
            maximum_adv_participation,
            whole_shares,
        )

    def to_json(self) -> dict[str, object]:
        return {
            "execution": self.execution,
            "commission_bps": self.commission_bps,
            "half_spread_bps": self.half_spread_bps,
            "slippage_bps": self.slippage_bps,
            "impact_coefficient": self.impact_coefficient,
            "maximum_adv_participation": self.maximum_adv_participation,
            "whole_shares": self.whole_shares,
        }


@dataclass(frozen=True, slots=True)
class PortfolioAccount:
    cash: float
    holdings: tuple[tuple[str, float], ...] = ()

    def __post_init__(self) -> None:
        cash = _finite_number(self.cash, field="cash")
        normalized: list[tuple[str, float]] = []
        seen: set[str] = set()
        for ticker, shares in self.holdings:
            normalized_ticker = _ticker(ticker, field="holding ticker")
            if normalized_ticker in seen:
                raise ValueError("holding tickers must be unique")
            quantity = _finite_number(shares, field="holding shares")
            if quantity > 0:
                normalized.append((normalized_ticker, quantity))
            seen.add(normalized_ticker)
        object.__setattr__(self, "cash", cash)
        object.__setattr__(self, "holdings", tuple(sorted(normalized)))

    @classmethod
    def create(cls, initial_cash: float) -> PortfolioAccount:
        return cls(initial_cash)

    def quantities(self) -> dict[str, float]:
        return dict(self.holdings)


@dataclass(frozen=True, slots=True)
class DailyPortfolioPoint:
    session: date
    cash: float
    holdings: tuple[tuple[str, float], ...]
    market_value: float | None
    nav: float | None
    weights: tuple[tuple[str, float], ...]
    cash_weight: float | None
    traded_notional: float = 0.0
    turnover: float = 0.0
    commission_cost: float = 0.0
    spread_cost: float = 0.0
    slippage_cost: float = 0.0
    impact_cost: float = 0.0
    total_cost: float = 0.0
    status: PointStatus = "valued"
    reason_codes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class StrategyTrade:
    signal_session: date
    session: date
    ticker: str
    shares: float
    shares_after: float
    reference_price: float
    execution_price: float
    gross_notional: float
    commission_cost: float
    spread_cost: float
    slippage_cost: float
    impact_cost: float
    total_cost: float
    adv_shares: float

    @property
    def price(self) -> float:
        return self.execution_price


@dataclass(frozen=True, slots=True)
class StrategyRejection:
    signal_session: date
    session: date
    ticker: str
    code: str
    requested_shares: float

    def __post_init__(self) -> None:
        if self.code not in _REJECTION_CODES:
            raise ValueError("strategy rejection code is invalid")


@dataclass(frozen=True, slots=True)
class BenchmarkPoint:
    session: date
    value: float | None


@dataclass(frozen=True, slots=True)
class OrderIntent:
    signal_session: date
    session: date
    ticker: str
    shares: float
    target_shares: float


@dataclass(frozen=True, slots=True)
class ValidatedOrder:
    intent: OrderIntent
    reference_price: float
    adv_shares: float
    commission_cost: float
    spread_cost: float
    slippage_cost: float
    impact_cost: float

    @property
    def gross_notional(self) -> float:
        return abs(self.intent.shares * self.reference_price)

    @property
    def total_cost(self) -> float:
        return self.commission_cost + self.spread_cost + self.slippage_cost + self.impact_cost


@dataclass(frozen=True, slots=True)
class _PendingBatch:
    orders: tuple[OrderIntent, ...]
    sizing_nav: float


@dataclass(frozen=True, slots=True)
class StrategyBacktestResult:
    strategy_checksum: str
    scenario: ExecutionScenario
    daily: tuple[DailyPortfolioPoint, ...]
    trades: tuple[StrategyTrade, ...]
    rejections: tuple[StrategyRejection, ...]
    benchmarks: tuple[tuple[str, tuple[BenchmarkPoint, ...]], ...]
    total_costs: float
    turnover: float
    input_checksum: str
    status: ResultStatus
    reason_code: str | None
    checksum: str

    @classmethod
    def create(
        cls,
        *,
        strategy: StrategyRecipe,
        scenario: ExecutionScenario,
        daily: tuple[DailyPortfolioPoint, ...],
        trades: tuple[StrategyTrade, ...],
        rejections: tuple[StrategyRejection, ...],
        benchmarks: tuple[tuple[str, tuple[BenchmarkPoint, ...]], ...],
        input_checksum: str,
        status: ResultStatus = "completed",
        reason_code: str | None = None,
    ) -> StrategyBacktestResult:
        strategy_checksum = canonical_checksum(strategy.to_json())
        total_costs = sum(trade.total_cost for trade in trades)
        turnover = sum(point.turnover for point in daily)
        payload = {
            "input_checksum": input_checksum,
            "strategy_checksum": strategy_checksum,
            "scenario": scenario.to_json(),
            "status": status,
            "reason_code": reason_code,
            "daily": [
                {
                    field: getattr(point, field)
                    for field in point.__dataclass_fields__  # type: ignore[attr-defined]
                }
                for point in daily
            ],
            "trades": [
                {
                    field: getattr(trade, field)
                    for field in trade.__dataclass_fields__  # type: ignore[attr-defined]
                }
                for trade in trades
            ],
            "rejections": [
                {
                    field: getattr(rejection, field)
                    for field in rejection.__dataclass_fields__  # type: ignore[attr-defined]
                }
                for rejection in rejections
            ],
            "benchmarks": [
                (name, [(point.session, point.value) for point in points])
                for name, points in benchmarks
            ],
            "total_costs": total_costs,
            "turnover": turnover,
        }
        return cls(
            strategy_checksum,
            scenario,
            daily,
            trades,
            rejections,
            benchmarks,
            total_costs,
            turnover,
            input_checksum,
            status,
            reason_code,
            canonical_checksum(payload),
        )


def rebalance_sessions(
    values: pd.DataFrame | Sequence[date],
    rule: str,
    *,
    calendar: TradingCalendar | None = None,
) -> tuple[date, ...]:
    if rule not in _REBALANCE_RULES:
        raise ValueError("rebalance rule is invalid")
    raw = values["session"].tolist() if isinstance(values, pd.DataFrame) else list(values)
    sessions = sorted({_strict_date(value, field="rebalance sessions") for value in raw})
    exchange = calendar or TradingCalendar()
    if any(not exchange.is_session(session) for session in sessions):
        raise ValueError("rebalance sessions must be XNYS sessions")
    weekly = [
        session
        for session in sessions
        if exchange.next_session(session).isocalendar()[:2] != session.isocalendar()[:2]
    ]
    if rule == "weekly":
        return tuple(weekly)
    if rule == "biweekly":
        return tuple(
            session
            for session in weekly
            if ((session - timedelta(days=session.weekday()) - _BIWEEKLY_POLICY_EPOCH).days // 7)
            % 2
            == 0
        )
    return tuple(
        session for session in sessions if exchange.next_session(session).month != session.month
    )


def execution_session_for(
    signal_session: date,
    execution: ExecutionKind,
    *,
    calendar: TradingCalendar | None = None,
) -> date:
    signal_session = _strict_date(signal_session, field="signal session")
    if execution not in _EXECUTIONS:
        raise ValueError("execution is invalid")
    exchange = calendar or TradingCalendar()
    if not exchange.is_session(signal_session):
        raise ValueError("signal session must be an XNYS session")
    first = exchange.next_session(signal_session)
    return exchange.next_session(first) if execution == "delayed_open" else first


def _score_plan(
    factor_scores: pd.DataFrame,
    membership: Mapping[date, set[str]],
    signal_session: date,
    strategy: StrategyRecipe,
    *,
    execution_session: date,
    calendar: TradingCalendar,
) -> tuple[tuple[tuple[str, float], ...], tuple[StrategyRejection, ...]]:
    members = membership.get(signal_session)
    if members is None:
        return (), (
            StrategyRejection(
                signal_session,
                execution_session,
                "*",
                "missing_membership",
                0.0,
            ),
        )
    frame = factor_scores.loc[factor_scores["session"].eq(signal_session)].set_index(
        "ticker", verify_integrity=True
    )
    decision_at = _session_close_utc(calendar, signal_session)
    scored: list[tuple[str, float]] = []
    rejected: list[StrategyRejection] = []
    for ticker in sorted(members):
        if ticker not in frame.index:
            rejected.append(
                StrategyRejection(
                    signal_session,
                    execution_session,
                    ticker,
                    "missing_factor_score",
                    0.0,
                )
            )
            continue
        row = frame.loc[ticker]
        available_at = row["available_at"]
        if available_at > decision_at:
            rejected.append(
                StrategyRejection(
                    signal_session,
                    execution_session,
                    ticker,
                    "factor_not_available",
                    0.0,
                )
            )
            continue
        composite = 0.0
        missing_score = False
        for factor in strategy.factors:
            raw = row[factor.factor_version_id]
            if _missing(raw):
                missing_score = True
                break
            composite += factor.weight * factor.direction * float(raw)
        if missing_score:
            rejected.append(
                StrategyRejection(
                    signal_session,
                    execution_session,
                    ticker,
                    "missing_factor_score",
                    0.0,
                )
            )
            continue
        scored.append((ticker, composite))
    selected = sorted(scored, key=lambda item: (-item[1], item[0]))[: strategy.target_size]
    if not selected:
        return (), tuple(rejected)
    weight = 1.0 / len(selected)
    return tuple((ticker, weight) for ticker, _ in selected), tuple(rejected)


def target_weights_on(
    factor_scores: pd.DataFrame,
    membership: Mapping[date, set[str]],
    signal_session: date,
    strategy: StrategyRecipe,
    *,
    calendar: TradingCalendar | None = None,
) -> tuple[tuple[str, float], ...]:
    if signal_session not in membership:
        raise ValueError("historical membership is required for every signal session")
    exchange = calendar or TradingCalendar()
    execution_session = execution_session_for(signal_session, "next_open", calendar=exchange)
    targets, _ = _score_plan(
        factor_scores,
        membership,
        signal_session,
        strategy,
        execution_session=execution_session,
        calendar=exchange,
    )
    return targets


def _bar_lookup(bars: pd.DataFrame) -> dict[tuple[date, str], pd.Series]:
    return {
        (row.session, str(row.ticker)): pd.Series(row._asdict())
        for row in bars.itertuples(index=False)
    }


def _execution_price_column(execution: ExecutionKind) -> str:
    return "vwap" if execution == "next_vwap" else "open"


def _valid_price(row: pd.Series | None, column: str) -> float | None:
    if row is None:
        return None
    return _optional_number(row.get(column), field=column, positive=True)


def _signal_pricing_failures(
    account: PortfolioAccount,
    targets: Sequence[tuple[str, float]],
    bars: pd.DataFrame,
    signal_session: date,
    execution_session: date,
) -> tuple[StrategyRejection, ...]:
    lookup = _bar_lookup(bars)
    required = set(account.quantities()) | {ticker for ticker, _ in targets}
    missing = [
        ticker
        for ticker in sorted(required)
        if _valid_price(lookup.get((signal_session, ticker)), "close") is None
    ]
    return tuple(
        StrategyRejection(
            signal_session,
            execution_session,
            ticker,
            "missing_signal_price",
            0.0,
        )
        for ticker in missing
    )


def whole_share_orders(
    account: PortfolioAccount,
    targets: Sequence[tuple[str, float]],
    bars: pd.DataFrame,
    execution_session: date,
    *,
    signal_session: date,
    execution: ExecutionKind,
    whole_shares: bool,
    scenario: ExecutionScenario | None = None,
) -> tuple[OrderIntent, ...]:
    del scenario
    if execution not in _EXECUTIONS:
        raise ValueError("execution is invalid")
    lookup = _bar_lookup(bars)
    current = account.quantities()
    signal_prices: dict[str, float] = {}
    for ticker in sorted(set(current) | {ticker for ticker, _ in targets}):
        price = _valid_price(lookup.get((signal_session, ticker)), "close")
        if price is None:
            raise ValueError("missing raw close at signal decision")
        signal_prices[ticker] = price
    nav = account.cash + sum(shares * signal_prices[ticker] for ticker, shares in current.items())
    target_map = dict(targets)
    result: list[OrderIntent] = []
    for ticker in sorted(set(current) | set(target_map)):
        desired = nav * target_map.get(ticker, 0.0) / signal_prices[ticker]
        if whole_shares:
            desired = float(math.floor(desired + 1e-12))
        delta = desired - current.get(ticker, 0.0)
        if abs(delta) > 1e-12:
            result.append(OrderIntent(signal_session, execution_session, ticker, delta, desired))
    return tuple(result)


def _twenty_day_adv(
    bars: pd.DataFrame,
    ticker: str,
    execution_session: date,
    *,
    calendar: TradingCalendar,
) -> float | None:
    frame = bars.loc[bars["ticker"].eq(ticker) & bars["session"].lt(execution_session)].sort_values(
        "session"
    )
    frame = frame.tail(20)
    if len(frame) != 20:
        return None
    expected_descending: list[date] = []
    candidate = execution_session
    for _ in range(20):
        candidate = calendar.previous_session(candidate)
        expected_descending.append(candidate)
    if tuple(frame["session"]) != tuple(reversed(expected_descending)):
        return None
    values = [
        _optional_number(value, field="volume", nonnegative=True) for value in frame["volume"]
    ]
    if any(value is None or value <= 0 for value in values):
        return None
    return float(np.mean(values))


def validate_orders(
    orders: Sequence[OrderIntent],
    bars: pd.DataFrame,
    account: PortfolioAccount,
    scenario: ExecutionScenario,
    *,
    calendar: TradingCalendar | None = None,
) -> tuple[tuple[ValidatedOrder, ...], tuple[StrategyRejection, ...]]:
    exchange = calendar or TradingCalendar()
    lookup = _bar_lookup(bars)
    price_column = _execution_price_column(scenario.execution)
    accepted: list[ValidatedOrder] = []
    rejected: list[StrategyRejection] = []
    holdings = account.quantities()
    for order in orders:
        raw_price = _valid_price(lookup.get((order.session, order.ticker)), price_column)
        if raw_price is None:
            rejected.append(
                StrategyRejection(
                    order.signal_session,
                    order.session,
                    order.ticker,
                    "missing_execution_price",
                    order.shares,
                )
            )
            continue
        if order.shares < 0 and abs(order.shares) > holdings.get(order.ticker, 0.0) + 1e-12:
            rejected.append(
                StrategyRejection(
                    order.signal_session,
                    order.session,
                    order.ticker,
                    "unknown_symbol",
                    order.shares,
                )
            )
            continue
        adv = _twenty_day_adv(bars, order.ticker, order.session, calendar=exchange)
        if adv is None:
            rejected.append(
                StrategyRejection(
                    order.signal_session,
                    order.session,
                    order.ticker,
                    "insufficient_adv_history",
                    order.shares,
                )
            )
            continue
        participation = abs(order.shares) / adv
        if participation > scenario.maximum_adv_participation + 1e-15:
            rejected.append(
                StrategyRejection(
                    order.signal_session,
                    order.session,
                    order.ticker,
                    "adv_participation_exceeded",
                    order.shares,
                )
            )
            continue
        gross = abs(order.shares * raw_price)
        impact_bps = scenario.impact_coefficient * math.sqrt(participation)
        accepted.append(
            ValidatedOrder(
                order,
                raw_price,
                adv,
                gross * scenario.commission_bps / 10_000,
                gross * scenario.half_spread_bps / 10_000,
                gross * scenario.slippage_bps / 10_000,
                gross * impact_bps / 10_000,
            )
        )
    if rejected:
        return (), tuple(sorted(rejected, key=lambda item: (item.ticker, item.code)))
    sells = sorted(
        (order for order in accepted if order.intent.shares < 0),
        key=lambda item: item.intent.ticker,
    )
    buys = sorted(
        (order for order in accepted if order.intent.shares > 0),
        key=lambda item: item.intent.ticker,
    )
    projected_cash = account.cash
    for order in sells:
        projected_cash += order.gross_notional - order.total_cost
    for order in buys:
        projected_cash -= order.gross_notional + order.total_cost
    if projected_cash < -1e-8 and orders:
        first = orders[0]
        return (), (
            StrategyRejection(
                first.signal_session,
                first.session,
                "*",
                "insufficient_cash",
                sum(max(0.0, order.shares) for order in orders),
            ),
        )
    return tuple((*sells, *buys)), ()


def execute_orders(
    account: PortfolioAccount,
    orders: Sequence[ValidatedOrder],
) -> tuple[PortfolioAccount, tuple[StrategyTrade, ...]]:
    cash = account.cash
    holdings = account.quantities()
    trades: list[StrategyTrade] = []
    for order in orders:
        intent = order.intent
        side = 1.0 if intent.shares > 0 else -1.0
        execution_adjustment = (order.spread_cost + order.slippage_cost + order.impact_cost) / max(
            order.gross_notional, 1e-12
        )
        execution_price = order.reference_price * (1.0 + side * execution_adjustment)
        cash -= intent.shares * order.reference_price + order.total_cost
        shares_after = holdings.get(intent.ticker, 0.0) + intent.shares
        if shares_after < -1e-9:
            raise ValueError("simulation attempted a short position")
        if shares_after <= 1e-12:
            holdings.pop(intent.ticker, None)
            shares_after = 0.0
        else:
            holdings[intent.ticker] = shares_after
        trades.append(
            StrategyTrade(
                intent.signal_session,
                intent.session,
                intent.ticker,
                intent.shares,
                shares_after,
                order.reference_price,
                execution_price,
                order.gross_notional,
                order.commission_cost,
                order.spread_cost,
                order.slippage_cost,
                order.impact_cost,
                order.total_cost,
                order.adv_shares,
            )
        )
    if cash < -1e-8:
        raise ValueError("simulation cash became negative")
    return PortfolioAccount(max(cash, 0.0), tuple(holdings.items())), tuple(trades)


def mark_to_market_until_next_rebalance(
    account: PortfolioAccount,
    bars: pd.DataFrame,
    sessions: Sequence[date],
    *,
    trades_by_session: Mapping[date, Sequence[StrategyTrade]] | None = None,
    turnover_denominators: Mapping[date, float] | None = None,
) -> tuple[DailyPortfolioPoint, ...]:
    lookup = _bar_lookup(bars)
    audit = trades_by_session or {}
    denominators = turnover_denominators or {}
    result: list[DailyPortfolioPoint] = []
    for session in sessions:
        session_trades = tuple(audit.get(session, ()))
        traded_notional = sum(item.gross_notional for item in session_trades)
        commission = sum(item.commission_cost for item in session_trades)
        spread = sum(item.spread_cost for item in session_trades)
        slippage = sum(item.slippage_cost for item in session_trades)
        impact = sum(item.impact_cost for item in session_trades)
        total_cost = commission + spread + slippage + impact
        denominator = denominators.get(session)
        turnover = traded_notional / denominator if denominator and denominator > 0 else 0.0
        values: dict[str, float] = {}
        reasons: list[str] = []
        for ticker, shares in account.holdings:
            price = _valid_price(lookup.get((session, ticker)), "close")
            if price is None:
                reasons.append(f"missing_mark_price:{ticker}")
            else:
                values[ticker] = shares * price
        if reasons:
            result.append(
                DailyPortfolioPoint(
                    session,
                    account.cash,
                    account.holdings,
                    None,
                    None,
                    (),
                    None,
                    traded_notional,
                    turnover,
                    commission,
                    spread,
                    slippage,
                    impact,
                    total_cost,
                    "unavailable",
                    tuple(reasons),
                )
            )
            continue
        market_value = sum(values.values())
        nav = account.cash + market_value
        weights = tuple(
            (ticker, value / nav) for ticker, value in sorted(values.items()) if nav > 0
        )
        result.append(
            DailyPortfolioPoint(
                session,
                account.cash,
                account.holdings,
                market_value,
                nav,
                weights,
                account.cash / nav if nav > 0 else 1.0,
                traded_notional,
                turnover,
                commission,
                spread,
                slippage,
                impact,
                total_cost,
            )
        )
    return tuple(result)


def _equal_weight_path(
    sessions: Sequence[date], bars: pd.DataFrame, membership: Mapping[date, set[str]]
) -> tuple[BenchmarkPoint, ...]:
    lookup = _bar_lookup(bars)
    level: float | None = None
    result: list[BenchmarkPoint] = []
    exchange = TradingCalendar()
    for index, session in enumerate(sessions):
        members = membership.get(session)
        if not members:
            result.append(BenchmarkPoint(session, None))
            continue
        current = {
            ticker: _valid_price(lookup.get((session, ticker)), "close")
            for ticker in sorted(members)
        }
        if any(value is None for value in current.values()):
            result.append(BenchmarkPoint(session, None))
            continue
        if index == 0 or level is None:
            level = 1.0
            result.append(BenchmarkPoint(session, level))
            continue
        previous = exchange.previous_session(session)
        older = {
            ticker: _valid_price(lookup.get((previous, ticker)), "close")
            for ticker in sorted(members)
        }
        if any(value is None for value in older.values()):
            result.append(BenchmarkPoint(session, None))
            continue
        daily_returns = [
            current[ticker] / older[ticker] - 1.0  # type: ignore[operator]
            for ticker in sorted(members)
        ]
        level *= 1.0 + float(np.mean(daily_returns))
        result.append(BenchmarkPoint(session, level))
    return tuple(result)


def align_benchmarks(
    daily: Sequence[DailyPortfolioPoint],
    benchmarks: Mapping[str, pd.Series],
    *,
    bars: pd.DataFrame,
    membership: Mapping[date, set[str]],
) -> tuple[tuple[str, tuple[BenchmarkPoint, ...]], ...]:
    sessions = tuple(point.session for point in daily)
    aligned: dict[str, tuple[BenchmarkPoint, ...]] = {
        "equal_weight_universe": _equal_weight_path(sessions, bars, membership)
    }
    for name in sorted(_REQUIRED_BENCHMARKS):
        series = benchmarks[name]
        by_date = {
            _strict_date(index, field=f"{name} benchmark index"): value
            for index, value in series.items()
        }
        base: float | None = None
        points: list[BenchmarkPoint] = []
        for session in sessions:
            raw = by_date.get(session)
            value = _optional_number(raw, field=f"{name} benchmark", positive=True)
            if value is None:
                points.append(BenchmarkPoint(session, None))
                continue
            if base is None:
                base = value
            points.append(BenchmarkPoint(session, value / base))
        aligned[name] = tuple(points)
    return tuple(sorted(aligned.items()))


def validate_backtest_inputs(
    *,
    strategy: StrategyRecipe,
    factor_scores: pd.DataFrame,
    bars: pd.DataFrame,
    membership: Mapping[date, set[str]],
    benchmarks: Mapping[str, pd.Series],
    initial_cash: float,
    calendar: TradingCalendar,
    max_rows: int,
    scenario: ExecutionScenario | None = None,
    simulation_bounds: SimulationBounds | None = None,
) -> None:
    if not isinstance(strategy, StrategyRecipe):
        raise ValueError("strategy must be a StrategyRecipe")
    _finite_number(initial_cash, field="initial_cash", minimum=1e-12)
    if type(max_rows) is not int or max_rows <= 0:
        raise ValueError("resource limit must be a positive integer")
    input_rows = (
        len(factor_scores)
        + len(bars)
        + sum(len(series) for series in benchmarks.values())
        + sum(len(members) for members in membership.values())
    )
    if input_rows > max_rows:
        raise ValueError("backtest resource limit exceeded")
    score_required = {"session", "ticker", "available_at"} | {
        factor.factor_version_id for factor in strategy.factors
    }
    missing_scores = sorted(score_required.difference(factor_scores.columns))
    if missing_scores:
        raise ValueError(f"missing factor score columns: {', '.join(missing_scores)}")
    bar_required = {"session", "ticker", "open", "close", "volume"}
    missing_bars = sorted(bar_required.difference(bars.columns))
    if missing_bars:
        raise ValueError(f"missing raw tradeable bar columns: {', '.join(missing_bars)}")
    if factor_scores.duplicated(["session", "ticker"]).any():
        raise ValueError("duplicate factor score rows are invalid")
    if bars.duplicated(["session", "ticker"]).any():
        raise ValueError("duplicate bar rows are invalid")
    score_sessions = tuple(
        _strict_date(value, field="factor score session") for value in factor_scores["session"]
    )
    bar_sessions = tuple(_strict_date(value, field="bar session") for value in bars["session"])
    if any(not calendar.is_session(session) for session in set((*score_sessions, *bar_sessions))):
        raise ValueError("all observations must use exact XNYS sessions")
    for observed in factor_scores["available_at"]:
        if (
            not isinstance(observed, datetime)
            or observed.tzinfo is None
            or observed.utcoffset() is None
        ):
            raise ValueError("factor score available_at must be a timezone-aware datetime")
    for factor in strategy.factors:
        for value in factor_scores[factor.factor_version_id]:
            _optional_number(value, field="factor scores")
    for column in ("open", "close"):
        for value in bars[column]:
            _optional_number(value, field=column, positive=True)
    for value in bars["volume"]:
        _optional_number(value, field="volume", nonnegative=True)
    if "vwap" in bars:
        for value in bars["vwap"]:
            _optional_number(value, field="vwap", positive=True)
    if bars["ticker"].map(lambda value: _ticker(value, field="bar ticker")).isna().any():
        raise AssertionError("unreachable")
    if (
        factor_scores["ticker"]
        .map(lambda value: _ticker(value, field="factor score ticker"))
        .isna()
        .any()
    ):
        raise AssertionError("unreachable")
    score_tickers = set(factor_scores["ticker"])
    bar_tickers = set(bars["ticker"])
    if not score_tickers.issubset(bar_tickers):
        raise ValueError("factor scores contain unknown symbols")
    if not membership:
        raise ValueError("historical membership is invalid")
    for session, members in membership.items():
        _strict_date(session, field="historical membership session")
        if not calendar.is_session(session) or not isinstance(members, set):
            raise ValueError("historical membership is invalid")
        for member in members:
            _ticker(member, field="historical membership ticker")
        if not members.issubset(bar_tickers):
            raise ValueError("historical membership contains unknown symbols")
    required_membership = rebalance_sessions(
        score_sessions, strategy.rebalance_rule, calendar=calendar
    )
    if any(session not in membership for session in required_membership):
        raise ValueError("historical membership is required for every signal session")
    if set(benchmarks) != _REQUIRED_BENCHMARKS:
        raise ValueError("SPY, QQQ, and formal_strategy benchmarks are required exactly")
    for name, series in benchmarks.items():
        if not isinstance(series, pd.Series):
            raise ValueError(f"{name} benchmark must be a Series")
        if series.index.has_duplicates:
            raise ValueError(f"{name} benchmark index contains duplicates")
        for index, value in series.items():
            session = _strict_date(index, field=f"{name} benchmark index")
            if not calendar.is_session(session):
                raise ValueError(f"{name} benchmark index must use exact XNYS sessions")
            _optional_number(value, field=f"{name} benchmark", positive=True)
    price_basis = bars.attrs.get("price_basis", "raw_tradeable")
    volume_basis = bars.attrs.get("volume_basis", "raw_shares")
    if price_basis != "raw_tradeable" or volume_basis != "raw_shares":
        raise ValueError("bar price and volume basis must be raw_tradeable/raw_shares")
    provider = bars.attrs.get("vwap_provider")
    if provider is not None and (
        not isinstance(provider, str) or not provider.strip() or provider != provider.strip()
    ):
        raise ValueError("VWAP provider identity is invalid")
    if scenario is not None and not isinstance(scenario, ExecutionScenario):
        raise ValueError("scenario must be an ExecutionScenario")
    if simulation_bounds is not None:
        _sessions_in_bounds(simulation_bounds, calendar)


def _resolve_bounds(
    factor_scores: pd.DataFrame,
    benchmarks: Mapping[str, pd.Series],
    strategy: StrategyRecipe,
    scenario: ExecutionScenario,
    calendar: TradingCalendar,
    explicit: SimulationBounds | None,
) -> SimulationBounds:
    if explicit is not None:
        return explicit
    signals = rebalance_sessions(factor_scores, strategy.rebalance_rule, calendar=calendar)
    benchmark_sessions = [
        _strict_date(index, field="benchmark index")
        for series in benchmarks.values()
        for index in series.index
    ]
    if not benchmark_sessions:
        raise ValueError("benchmark paths cannot be empty")
    start = (
        min(
            execution_session_for(signal, scenario.execution, calendar=calendar)
            for signal in signals
        )
        if signals
        else min(benchmark_sessions)
    )
    end = max(benchmark_sessions)
    if end < start:
        raise ValueError("derived simulation bounds are empty")
    return SimulationBounds(start, end)


def _input_checksum(
    *,
    strategy: StrategyRecipe,
    factor_scores: pd.DataFrame,
    bars: pd.DataFrame,
    membership: Mapping[date, set[str]],
    benchmarks: Mapping[str, pd.Series],
    scenario: ExecutionScenario,
    initial_cash: float,
    bounds: SimulationBounds,
) -> str:
    payload = {
        "schema_version": 2,
        "strategy": strategy.to_json(),
        "scenario": scenario.to_json(),
        "initial_cash": initial_cash,
        "simulation_bounds": bounds.to_json(),
        "calendar_policy": _CALENDAR_POLICY,
        "bar_basis": {
            "price": bars.attrs.get("price_basis", "raw_tradeable"),
            "volume": bars.attrs.get("volume_basis", "raw_shares"),
            "vwap_provider": bars.attrs.get("vwap_provider"),
        },
        "factor_scores": _frame_manifest(factor_scores),
        "bars": _frame_manifest(bars),
        "membership": [
            (session, sorted(members)) for session, members in sorted(membership.items())
        ],
        "benchmarks": {
            name: _series_manifest(series) for name, series in sorted(benchmarks.items())
        },
    }
    return canonical_checksum(payload)


class PortfolioBacktester:
    def __init__(
        self,
        *,
        calendar: TradingCalendar | None = None,
        max_rows: int = 2_000_000,
    ) -> None:
        self._calendar = calendar or TradingCalendar()
        if type(max_rows) is not int or max_rows <= 0:
            raise ValueError("resource limit must be a positive integer")
        self._max_rows = max_rows

    def run(
        self,
        *,
        strategy: StrategyRecipe,
        factor_scores: pd.DataFrame,
        bars: pd.DataFrame,
        membership: Mapping[date, set[str]],
        benchmarks: Mapping[str, pd.Series],
        scenario: ExecutionScenario,
        initial_cash: float,
        simulation_bounds: SimulationBounds | None = None,
    ) -> StrategyBacktestResult:
        validate_backtest_inputs(
            strategy=strategy,
            factor_scores=factor_scores,
            bars=bars,
            membership=membership,
            benchmarks=benchmarks,
            initial_cash=initial_cash,
            calendar=self._calendar,
            max_rows=self._max_rows,
            scenario=scenario,
            simulation_bounds=simulation_bounds,
        )
        bounds = _resolve_bounds(
            factor_scores,
            benchmarks,
            strategy,
            scenario,
            self._calendar,
            simulation_bounds,
        )
        axis = _sessions_in_bounds(bounds, self._calendar)
        input_checksum = _input_checksum(
            strategy=strategy,
            factor_scores=factor_scores,
            bars=bars,
            membership=membership,
            benchmarks=benchmarks,
            scenario=scenario,
            initial_cash=float(initial_cash),
            bounds=bounds,
        )
        ordered_scores = factor_scores.sort_values(["session", "ticker"], kind="stable").copy()
        ordered_bars = bars.sort_values(["session", "ticker"], kind="stable").copy()
        ordered_bars.attrs.update(bars.attrs)
        signals = tuple(
            signal
            for signal in rebalance_sessions(
                ordered_scores, strategy.rebalance_rule, calendar=self._calendar
            )
            if bounds.start_session
            <= execution_session_for(signal, scenario.execution, calendar=self._calendar)
            <= bounds.end_session
        )
        if scenario.execution == "next_vwap" and (
            "vwap" not in ordered_bars
            or not isinstance(ordered_bars.attrs.get("vwap_provider"), str)
        ):
            rejections = tuple(
                StrategyRejection(
                    signal,
                    execution_session_for(signal, scenario.execution, calendar=self._calendar),
                    "*",
                    "provider_vwap_unavailable",
                    0.0,
                )
                for signal in signals
            )
            account = PortfolioAccount.create(initial_cash)
            daily = mark_to_market_until_next_rebalance(account, ordered_bars, axis)
            aligned = align_benchmarks(daily, benchmarks, bars=ordered_bars, membership=membership)
            return StrategyBacktestResult.create(
                strategy=strategy,
                scenario=scenario,
                daily=daily,
                trades=(),
                rejections=rejections,
                benchmarks=aligned,
                input_checksum=input_checksum,
                status="unavailable",
                reason_code="provider_vwap_unavailable",
            )

        account = PortfolioAccount.create(initial_cash)
        pending: dict[date, _PendingBatch] = {}
        trades: list[StrategyTrade] = []
        rejections: list[StrategyRejection] = []
        daily: list[DailyPortfolioPoint] = []
        signal_set = set(signals)
        first_event = min((*signals, bounds.start_session))
        event_axis = _sessions_in_bounds(
            SimulationBounds(first_event, bounds.end_session), self._calendar
        )
        for session in event_axis:
            session_trades: tuple[StrategyTrade, ...] = ()
            turnover_denominator: dict[date, float] = {}
            batch = pending.pop(session, None)
            if batch is not None:
                accepted, rejected = validate_orders(
                    batch.orders,
                    ordered_bars,
                    account,
                    scenario,
                    calendar=self._calendar,
                )
                rejections.extend(rejected)
                if accepted:
                    account, session_trades = execute_orders(account, accepted)
                    trades.extend(session_trades)
                    turnover_denominator[session] = batch.sizing_nav
            if session >= bounds.start_session:
                daily.extend(
                    mark_to_market_until_next_rebalance(
                        account,
                        ordered_bars,
                        (session,),
                        trades_by_session={session: session_trades},
                        turnover_denominators=turnover_denominator,
                    )
                )
            if session not in signal_set:
                continue
            execution_session = execution_session_for(
                session, scenario.execution, calendar=self._calendar
            )
            targets, score_rejections = _score_plan(
                ordered_scores,
                membership,
                session,
                strategy,
                execution_session=execution_session,
                calendar=self._calendar,
            )
            rejections.extend(score_rejections)
            if not targets:
                continue
            price_rejections = _signal_pricing_failures(
                account, targets, ordered_bars, session, execution_session
            )
            rejections.extend(price_rejections)
            if price_rejections:
                continue
            orders = whole_share_orders(
                account,
                targets,
                ordered_bars,
                execution_session,
                signal_session=session,
                execution=scenario.execution,
                whole_shares=scenario.whole_shares,
                scenario=scenario,
            )
            lookup = _bar_lookup(ordered_bars)
            sizing_nav = account.cash + sum(
                shares * (_valid_price(lookup.get((session, ticker)), "close") or 0.0)
                for ticker, shares in account.holdings
            )
            pending[execution_session] = _PendingBatch(orders, sizing_nav)
        aligned = align_benchmarks(daily, benchmarks, bars=ordered_bars, membership=membership)
        return StrategyBacktestResult.create(
            strategy=strategy,
            scenario=scenario,
            daily=tuple(daily),
            trades=tuple(trades),
            rejections=tuple(
                sorted(
                    rejections,
                    key=lambda item: (
                        item.signal_session,
                        item.session,
                        item.ticker,
                        item.code,
                    ),
                )
            ),
            benchmarks=aligned,
            input_checksum=input_checksum,
        )
