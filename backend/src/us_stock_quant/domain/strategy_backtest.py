"""Deterministic, split-adjusted, long-only portfolio simulation.

The module intentionally contains no broker or order-submission boundary.  An
``OrderIntent`` exists only inside the simulator.  Signals are observed at an
XNYS close and executions are resolved from the exchange calendar, never from
the next row in a provider frame.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

import numpy as np
import pandas as pd

from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.research_protocol import StrategyRecipe
from us_stock_quant.domain.signals import canonical_checksum

ExecutionKind = Literal["next_open", "next_vwap", "delayed_open"]
_EXECUTIONS = frozenset(("next_open", "next_vwap", "delayed_open"))
_REBALANCE_RULES = frozenset(("weekly", "biweekly", "monthly"))
_REJECTION_CODES = frozenset(
    (
        "adv_participation_exceeded",
        "insufficient_adv_history",
        "insufficient_cash",
        "missing_execution_price",
        "unknown_symbol",
    )
)
_REQUIRED_BENCHMARKS = frozenset(("SPY", "QQQ", "formal_strategy"))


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
            if not isinstance(ticker, str) or not ticker.strip() or ticker != ticker.strip():
                raise ValueError("holding ticker is invalid")
            if ticker in seen:
                raise ValueError("holding tickers must be unique")
            quantity = _finite_number(shares, field="holding shares")
            if quantity > 0:
                normalized.append((ticker, quantity))
            seen.add(ticker)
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
    market_value: float
    nav: float
    weights: tuple[tuple[str, float], ...]
    cash_weight: float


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
class StrategyBacktestResult:
    strategy_checksum: str
    scenario: ExecutionScenario
    daily: tuple[DailyPortfolioPoint, ...]
    trades: tuple[StrategyTrade, ...]
    rejections: tuple[StrategyRejection, ...]
    benchmarks: tuple[tuple[str, tuple[BenchmarkPoint, ...]], ...]
    total_costs: float
    turnover: float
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
    ) -> StrategyBacktestResult:
        strategy_checksum = canonical_checksum(strategy.to_json())
        total_costs = sum(trade.total_cost for trade in trades)
        average_nav = float(np.mean([point.nav for point in daily])) if daily else 0.0
        total_notional = sum(trade.gross_notional for trade in trades)
        turnover = total_notional / average_nav if average_nav > 0 else 0.0
        payload = {
            "strategy_checksum": strategy_checksum,
            "scenario": scenario.to_json(),
            "daily": [
                {
                    "session": point.session,
                    "cash": point.cash,
                    "holdings": point.holdings,
                    "market_value": point.market_value,
                    "nav": point.nav,
                    "weights": point.weights,
                    "cash_weight": point.cash_weight,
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
        return tuple(weekly[::2])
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


def target_weights_on(
    factor_scores: pd.DataFrame,
    membership: Mapping[date, set[str]],
    signal_session: date,
    strategy: StrategyRecipe,
) -> tuple[tuple[str, float], ...]:
    if signal_session not in membership:
        raise ValueError("historical membership is required for every signal session")
    members = membership[signal_session]
    frame = factor_scores[factor_scores["session"] == signal_session]
    frame = frame[frame["ticker"].isin(members)].copy()
    if frame.empty:
        return ()
    composite = np.zeros(len(frame), dtype=float)
    for factor in strategy.factors:
        values = pd.to_numeric(frame[factor.factor_version_id], errors="raise").to_numpy(float)
        composite += factor.weight * factor.direction * values
    frame["_composite"] = composite
    frame = frame.sort_values(["_composite", "ticker"], ascending=[False, True], kind="stable")
    selected = frame.head(strategy.target_size)
    if selected.empty:
        return ()
    weight = 1.0 / len(selected)
    return tuple((str(ticker), weight) for ticker in selected["ticker"])


def _bar_lookup(bars: pd.DataFrame) -> dict[tuple[date, str], pd.Series]:
    return {
        (row.session, str(row.ticker)): pd.Series(row._asdict())
        for row in bars.itertuples(index=False)
    }


def _execution_price_column(execution: ExecutionKind) -> str:
    return "adjusted_vwap" if execution == "next_vwap" else "adjusted_open"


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
    lookup = _bar_lookup(bars)
    price_column = _execution_price_column(execution)
    current = account.quantities()
    valid_prices: dict[str, float] = {}
    for ticker in sorted(set(current) | {ticker for ticker, _ in targets}):
        row = lookup.get((execution_session, ticker))
        if row is None:
            continue
        value = row.get(price_column)
        if isinstance(value, (int, float, np.number)) and math.isfinite(float(value)) and value > 0:
            valid_prices[ticker] = float(value)
    nav = account.cash + sum(
        shares * valid_prices.get(ticker, 0.0) for ticker, shares in current.items()
    )
    target_map = dict(targets)
    # Fully invested weights still need an explicit cash reserve for linear
    # transaction costs.  This is target sizing, not a partial fill: the
    # resulting immutable order batch either executes in full or not at all.
    linear_cost_rate = 0.0
    if scenario is not None:
        linear_cost_rate = (
            scenario.commission_bps + scenario.half_spread_bps + scenario.slippage_bps
        ) / 10_000
    investable_nav = nav / (1.0 + linear_cost_rate)
    result: list[OrderIntent] = []
    for ticker in sorted(set(current) | set(target_map)):
        price = valid_prices.get(ticker)
        desired = 0.0
        if price is not None:
            desired = investable_nav * target_map.get(ticker, 0.0) / price
            if whole_shares:
                desired = float(math.floor(desired + 1e-12))
        delta = desired - current.get(ticker, 0.0)
        if abs(delta) > 1e-12 or price is None:
            result.append(OrderIntent(signal_session, execution_session, ticker, delta, desired))
    return tuple(result)


def _twenty_day_adv(
    bars: pd.DataFrame,
    ticker: str,
    execution_session: date,
    *,
    calendar: TradingCalendar,
) -> float | None:
    frame = bars[(bars["ticker"] == ticker) & (bars["session"] < execution_session)].sort_values(
        "session"
    )
    frame = frame.tail(20)
    if len(frame) != 20:
        return None
    # Every observation must be a distinct XNYS session; provider row counts are
    # never treated as a trading calendar.
    sessions = tuple(frame["session"])
    expected_descending: list[date] = []
    candidate = execution_session
    for _ in range(20):
        candidate = calendar.previous_session(candidate)
        expected_descending.append(candidate)
    expected = tuple(reversed(expected_descending))
    if sessions != expected:
        return None
    volumes = pd.to_numeric(frame["adjusted_volume"], errors="coerce")
    if volumes.isna().any() or (~np.isfinite(volumes)).any() or (volumes <= 0).any():
        return None
    return float(volumes.mean())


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
    for order in orders:
        row = lookup.get((order.session, order.ticker))
        raw_price = None if row is None else row.get(price_column)
        if (
            isinstance(raw_price, (bool, np.bool_))
            or not isinstance(raw_price, (int, float, np.number))
            or not math.isfinite(float(raw_price))
            or float(raw_price) <= 0
        ):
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
        gross = abs(order.shares * float(raw_price))
        impact_bps = scenario.impact_coefficient * math.sqrt(participation)
        accepted.append(
            ValidatedOrder(
                order,
                float(raw_price),
                adv,
                gross * scenario.commission_bps / 10_000,
                gross * scenario.half_spread_bps / 10_000,
                gross * scenario.slippage_bps / 10_000,
                gross * impact_bps / 10_000,
            )
        )
    if rejected:
        return (), tuple(sorted(rejected, key=lambda item: (item.ticker, item.code)))
    projected_cash = account.cash
    for order in accepted:
        projected_cash -= order.intent.shares * order.reference_price + order.total_cost
    if projected_cash < -1e-8:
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
    ordered = tuple(
        sorted(accepted, key=lambda item: (item.intent.shares >= 0, item.intent.ticker))
    )
    return ordered, ()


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
    return PortfolioAccount(max(cash, 0.0), tuple(holdings.items())), tuple(trades)


def mark_to_market_until_next_rebalance(
    account: PortfolioAccount,
    bars: pd.DataFrame,
    sessions: Sequence[date],
) -> tuple[DailyPortfolioPoint, ...]:
    lookup = _bar_lookup(bars)
    result: list[DailyPortfolioPoint] = []
    for session in sessions:
        values: dict[str, float] = {}
        for ticker, shares in account.holdings:
            row = lookup.get((session, ticker))
            raw = None if row is None else row.get("adjusted_close")
            if (
                isinstance(raw, (bool, np.bool_))
                or not isinstance(raw, (int, float, np.number))
                or not math.isfinite(float(raw))
                or float(raw) <= 0
            ):
                raise ValueError("missing split-adjusted close for held position")
            values[ticker] = shares * float(raw)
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
            )
        )
    return tuple(result)


def _effective_membership(membership: Mapping[date, set[str]], session: date) -> set[str]:
    effective = [candidate for candidate in membership if candidate <= session]
    return set(membership[max(effective)]) if effective else set()


def _equal_weight_path(
    sessions: Sequence[date], bars: pd.DataFrame, membership: Mapping[date, set[str]]
) -> tuple[BenchmarkPoint, ...]:
    close = bars.pivot(index="session", columns="ticker", values="adjusted_close")
    level = 1.0
    result: list[BenchmarkPoint] = []
    exchange = TradingCalendar()
    for index, session in enumerate(sessions):
        if index == 0:
            result.append(BenchmarkPoint(session, level))
            continue
        previous = exchange.previous_session(session)
        members = sorted(_effective_membership(membership, previous))
        returns: list[float] = []
        for ticker in members:
            if (
                previous not in close.index
                or session not in close.index
                or ticker not in close.columns
            ):
                continue
            older, newer = close.at[previous, ticker], close.at[session, ticker]
            if pd.notna(older) and pd.notna(newer) and float(older) > 0:
                returns.append(float(newer) / float(older) - 1.0)
        if not returns:
            result.append(BenchmarkPoint(session, None))
            continue
        level *= 1.0 + float(np.mean(returns))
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
        points: list[BenchmarkPoint] = []
        for session in sessions:
            raw = by_date.get(session)
            if raw is None or pd.isna(raw):
                points.append(BenchmarkPoint(session, None))
            else:
                value = float(raw)
                if not math.isfinite(value):
                    raise ValueError(f"{name} benchmark values must be finite or null")
                points.append(BenchmarkPoint(session, value))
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
) -> None:
    if not isinstance(strategy, StrategyRecipe):
        raise ValueError("strategy must be a StrategyRecipe")
    _finite_number(initial_cash, field="initial_cash", minimum=1e-12)
    if type(max_rows) is not int or max_rows <= 0:
        raise ValueError("resource limit must be a positive integer")
    if len(factor_scores) + len(bars) > max_rows:
        raise ValueError("backtest resource limit exceeded")
    score_required = {"session", "ticker", "available_at"} | {
        factor.factor_version_id for factor in strategy.factors
    }
    missing_scores = sorted(score_required.difference(factor_scores.columns))
    if missing_scores:
        raise ValueError(f"missing factor score columns: {', '.join(missing_scores)}")
    bar_required = {
        "session",
        "ticker",
        "adjusted_open",
        "adjusted_vwap",
        "adjusted_close",
        "adjusted_volume",
    }
    missing_bars = sorted(bar_required.difference(bars.columns))
    if missing_bars:
        raise ValueError(f"missing split-adjusted bar columns: {', '.join(missing_bars)}")
    if factor_scores.duplicated(["session", "ticker"]).any():
        raise ValueError("duplicate factor score rows are invalid")
    if bars.duplicated(["session", "ticker"]).any():
        raise ValueError("duplicate bar rows are invalid")
    score_sessions = tuple(
        _strict_date(value, field="factor score session") for value in factor_scores["session"]
    )
    bar_sessions = tuple(_strict_date(value, field="bar session") for value in bars["session"])
    if any(not calendar.is_session(session) for session in set(score_sessions + bar_sessions)):
        raise ValueError("all observations must use exact XNYS sessions")
    available = factor_scores["available_at"]
    for session, observed in zip(score_sessions, available, strict=True):
        if not isinstance(observed, datetime) or observed.tzinfo is None:
            raise ValueError("factor score available_at must be a timezone-aware datetime")
        if observed.date() > session:
            raise ValueError("factor score was not available on its signal session")
    for factor in strategy.factors:
        if (
            factor_scores[factor.factor_version_id]
            .map(lambda value: isinstance(value, (bool, np.bool_)))
            .any()
        ):
            raise ValueError("factor scores must not contain booleans")
        values = pd.to_numeric(factor_scores[factor.factor_version_id], errors="coerce")
        if values.isna().any() or (~np.isfinite(values)).any():
            raise ValueError("factor scores must be finite")
    for column in (
        "adjusted_open",
        "adjusted_vwap",
        "adjusted_close",
        "adjusted_volume",
    ):
        if bars[column].map(lambda value: isinstance(value, (bool, np.bool_))).any():
            raise ValueError("split-adjusted bars must not contain booleans")
        numeric = pd.to_numeric(bars[column], errors="coerce")
        if np.isinf(numeric).any():
            raise ValueError("split-adjusted bars must not contain infinite values")
        if (numeric.dropna() <= 0).any():
            raise ValueError("split-adjusted bars must contain positive values when present")
    if (
        bars["ticker"]
        .map(lambda value: not isinstance(value, str) or not value or value != value.strip())
        .any()
    ):
        raise ValueError("bar tickers are invalid")
    if (
        factor_scores["ticker"]
        .map(lambda value: not isinstance(value, str) or not value or value != value.strip())
        .any()
    ):
        raise ValueError("factor score tickers are invalid")
    score_tickers = set(map(str, factor_scores["ticker"]))
    bar_tickers = set(map(str, bars["ticker"]))
    if not score_tickers.issubset(bar_tickers):
        raise ValueError("factor scores contain unknown symbols")
    if not membership or any(
        isinstance(session, datetime)
        or not isinstance(session, date)
        or not isinstance(members, set)
        or any(not isinstance(ticker, str) or not ticker for ticker in members)
        for session, members in membership.items()
    ):
        raise ValueError("historical membership is invalid")
    if any(not members.issubset(bar_tickers) for members in membership.values()):
        raise ValueError("historical membership contains unknown symbols")
    if any(session not in membership for session in set(score_sessions)):
        raise ValueError("historical membership is required for every signal session")
    if set(benchmarks) != _REQUIRED_BENCHMARKS:
        raise ValueError("SPY, QQQ, and formal_strategy benchmarks are required exactly")
    for name, series in benchmarks.items():
        if not isinstance(series, pd.Series):
            raise ValueError(f"{name} benchmark must be a Series")
        if series.index.has_duplicates:
            raise ValueError(f"{name} benchmark index contains duplicates")
        for index in series.index:
            _strict_date(index, field=f"{name} benchmark index")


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
        )
        ordered_scores = factor_scores.sort_values(["session", "ticker"], kind="stable").copy()
        ordered_bars = bars.sort_values(["session", "ticker"], kind="stable").copy()
        account = PortfolioAccount.create(initial_cash)
        trades: list[StrategyTrade] = []
        rejections: list[StrategyRejection] = []
        daily: list[DailyPortfolioPoint] = []
        already_marked: set[date] = set()
        bar_sessions = sorted(set(ordered_bars["session"]))
        signal_sessions = rebalance_sessions(
            ordered_scores, strategy.rebalance_rule, calendar=self._calendar
        )
        for signal_index, signal_session in enumerate(signal_sessions):
            execution_session = execution_session_for(
                signal_session, scenario.execution, calendar=self._calendar
            )
            targets = target_weights_on(ordered_scores, membership, signal_session, strategy)
            orders = whole_share_orders(
                account,
                targets,
                ordered_bars,
                execution_session,
                signal_session=signal_session,
                execution=scenario.execution,
                whole_shares=scenario.whole_shares,
                scenario=scenario,
            )
            accepted, rejected = validate_orders(
                orders, ordered_bars, account, scenario, calendar=self._calendar
            )
            rejections.extend(rejected)
            if accepted:
                account, fills = execute_orders(account, accepted)
                trades.extend(fills)
            next_execution = (
                execution_session_for(
                    signal_sessions[signal_index + 1],
                    scenario.execution,
                    calendar=self._calendar,
                )
                if signal_index + 1 < len(signal_sessions)
                else None
            )
            mark_sessions = [
                session
                for session in bar_sessions
                if session >= execution_session
                and (next_execution is None or session < next_execution)
                and session not in already_marked
            ]
            daily.extend(mark_to_market_until_next_rebalance(account, ordered_bars, mark_sessions))
            already_marked.update(mark_sessions)
        aligned = align_benchmarks(daily, benchmarks, bars=ordered_bars, membership=membership)
        return StrategyBacktestResult.create(
            strategy=strategy,
            scenario=scenario,
            daily=tuple(daily),
            trades=tuple(trades),
            rejections=tuple(rejections),
            benchmarks=aligned,
        )
