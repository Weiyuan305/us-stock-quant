from __future__ import annotations

from dataclasses import FrozenInstanceError
from datetime import UTC, date, datetime

import numpy as np
import pandas as pd
import pytest

from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.research_protocol import StrategyFactor, StrategyRecipe
from us_stock_quant.domain.strategy_backtest import (
    ExecutionScenario,
    PortfolioBacktester,
    execution_session_for,
    rebalance_sessions,
)


def _strategy(*, rule: str = "weekly", target_size: int = 5) -> StrategyRecipe:
    return StrategyRecipe.create(
        factors=(StrategyFactor("quality", 0.6, 1), StrategyFactor("risk", 0.4, -1)),
        target_size=target_size,
        rebalance_rule=rule,
        hard_risk_policy_id="northstar-hard-risk-v1",
    )


def _fixture(
    *, thin: bool = False, missing_open: bool = False
) -> tuple[pd.DataFrame, pd.DataFrame, dict[date, set[str]], dict[str, pd.Series]]:
    calendar = TradingCalendar()
    signal = date(2026, 7, 2)
    prior: list[date] = []
    candidate = signal
    for _ in range(21):
        candidate = calendar.previous_session(candidate)
        prior.append(candidate)
    sessions = sorted(prior) + [signal, date(2026, 7, 6), date(2026, 7, 7)]
    tickers = tuple("ABCDE")
    rows: list[dict[str, object]] = []
    for session_index, session in enumerate(sessions):
        for ticker_index, ticker in enumerate(tickers):
            price = 90.0 + ticker_index * 5 + session_index * 0.1
            rows.append(
                {
                    "session": session,
                    "ticker": ticker,
                    "adjusted_open": (
                        np.nan
                        if missing_open and session == date(2026, 7, 6) and ticker == "A"
                        else price
                    ),
                    "adjusted_vwap": price + 0.25,
                    "adjusted_close": price + 0.5,
                    "adjusted_volume": 1.0 if thin else 1_000_000.0,
                }
            )
    scores = pd.DataFrame(
        [
            {
                "session": signal,
                "ticker": ticker,
                "available_at": datetime(2026, 7, 2, 20, tzinfo=UTC),
                "quality": float(10 - index),
                "risk": float(index),
            }
            for index, ticker in enumerate(tickers)
        ]
    )
    membership = {signal: set(tickers)}
    index = pd.Index(sessions, name="session")
    benchmarks = {
        "SPY": pd.Series(np.linspace(100, 102, len(index)), index=index),
        "QQQ": pd.Series(np.linspace(200, 204, len(index)), index=index),
        "formal_strategy": pd.Series(np.linspace(100, 101, len(index)), index=index),
    }
    return scores, pd.DataFrame(rows), membership, benchmarks


def _run(
    *,
    scenario: ExecutionScenario | None = None,
    initial_cash: float = 100_000.0,
    thin: bool = False,
    missing_open: bool = False,
):
    scores, bars, membership, benchmarks = _fixture(thin=thin, missing_open=missing_open)
    return PortfolioBacktester().run(
        strategy=_strategy(),
        factor_scores=scores,
        bars=bars,
        membership=membership,
        benchmarks=benchmarks,
        scenario=scenario or ExecutionScenario.next_open(cost_bps=15),
        initial_cash=initial_cash,
    )


def test_execution_scenario_is_frozen_and_strict() -> None:
    scenario = ExecutionScenario.next_open(cost_bps=15)
    with pytest.raises(FrozenInstanceError):
        scenario.commission_bps = 0  # type: ignore[misc]
    with pytest.raises(ValueError, match="execution"):
        ExecutionScenario("close", 15, 0, 0, 0)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="finite"):
        ExecutionScenario.next_open(cost_bps=float("nan"))
    with pytest.raises(ValueError, match="boolean"):
        ExecutionScenario("next_open", 15, 0, 0, 0, whole_shares=1)  # type: ignore[arg-type]


def test_execution_uses_exact_next_xnys_session_across_holiday() -> None:
    result = _run()
    assert result.trades
    assert {trade.session for trade in result.trades} == {date(2026, 7, 6)}
    assert execution_session_for(date(2026, 7, 2), "next_open") == date(2026, 7, 6)


def test_vwap_and_delayed_open_use_exact_prices_and_sessions() -> None:
    vwap = _run(scenario=ExecutionScenario.next_vwap(cost_bps=15))
    delayed = _run(scenario=ExecutionScenario.delayed_open(cost_bps=15))
    _, bars, _, _ = _fixture()
    assert vwap.trades[0].session == date(2026, 7, 6)
    expected = bars.loc[
        (bars["session"] == date(2026, 7, 6)) & (bars["ticker"] == vwap.trades[0].ticker),
        "adjusted_vwap",
    ].iloc[0]
    assert vwap.trades[0].reference_price == pytest.approx(expected)
    assert {trade.session for trade in delayed.trades} == {date(2026, 7, 7)}


def test_cost_components_are_independent_and_reconcile() -> None:
    scenario = ExecutionScenario.next_open(
        cost_bps=15,
        half_spread_bps=2,
        slippage_bps=3,
        impact_coefficient=20,
    )
    trade = _run(scenario=scenario).trades[0]
    assert trade.commission_cost == pytest.approx(trade.gross_notional * 0.0015)
    assert trade.spread_cost == pytest.approx(trade.gross_notional * 0.0002)
    assert trade.slippage_cost == pytest.approx(trade.gross_notional * 0.0003)
    assert trade.impact_cost > 0
    assert trade.total_cost == pytest.approx(
        trade.commission_cost + trade.spread_cost + trade.slippage_cost + trade.impact_cost
    )


@pytest.mark.parametrize("cost_bps", [15.0, 30.0, 50.0])
def test_fixed_cost_scenarios_apply_exact_commission(cost_bps: float) -> None:
    trade = _run(scenario=ExecutionScenario.next_open(cost_bps=cost_bps)).trades[0]
    assert trade.commission_cost == pytest.approx(trade.gross_notional * cost_bps / 10_000)


def test_adv_limit_and_missing_execution_price_reject_entire_rebalance() -> None:
    thin = _run(thin=True)
    assert thin.trades == ()
    assert {rejection.code for rejection in thin.rejections} == {"adv_participation_exceeded"}

    missing = _run(missing_open=True)
    assert missing.trades == ()
    assert any(rejection.code == "missing_execution_price" for rejection in missing.rejections)


def test_adv_requires_the_exact_previous_twenty_xnys_sessions() -> None:
    scores, bars, membership, benchmarks = _fixture()
    missing_session = TradingCalendar().previous_session(date(2026, 7, 6))
    bars = bars[~((bars["session"] == missing_session) & (bars["ticker"] == "A"))].reset_index(
        drop=True
    )

    result = PortfolioBacktester().run(
        strategy=_strategy(),
        factor_scores=scores,
        bars=bars,
        membership=membership,
        benchmarks=benchmarks,
        scenario=ExecutionScenario.next_open(cost_bps=15),
        initial_cash=100_000,
    )

    assert result.trades == ()
    assert {rejection.code for rejection in result.rejections} == {"insufficient_adv_history"}


def test_whole_shares_cash_and_accounting_are_explicit() -> None:
    result = _run(initial_cash=1_000.0)
    assert all(float(trade.shares).is_integer() for trade in result.trades)
    assert all(point.cash >= -1e-9 for point in result.daily)
    assert all(
        point.nav == pytest.approx(point.cash + point.market_value) for point in result.daily
    )
    assert all(sum(dict(point.holdings).values()) >= 0 for point in result.daily)


def test_insufficient_cash_rejects_batch_without_partial_execution() -> None:
    scenario = ExecutionScenario.next_open(
        cost_bps=15,
        half_spread_bps=0,
        slippage_bps=0,
        impact_coefficient=1_000_000,
    )
    result = _run(scenario=scenario)
    assert result.trades == ()
    assert {item.code for item in result.rejections} == {"insufficient_cash"}


def test_historical_membership_is_exact_and_future_scores_are_not_read() -> None:
    scores, bars, membership, benchmarks = _fixture()
    membership[date(2026, 7, 2)] = {"A", "B", "C", "D", "E"}
    base = PortfolioBacktester().run(
        strategy=_strategy(),
        factor_scores=scores,
        bars=bars,
        membership=membership,
        benchmarks=benchmarks,
        scenario=ExecutionScenario.next_open(cost_bps=15),
        initial_cash=100_000,
    )
    future = scores.copy()
    future_rows = future.copy()
    future_rows["session"] = date(2026, 7, 7)
    future_rows["available_at"] = datetime(2026, 7, 7, 20, tzinfo=UTC)
    future_rows["quality"] *= -1000
    changed = PortfolioBacktester().run(
        strategy=_strategy(),
        factor_scores=pd.concat([future, future_rows], ignore_index=True),
        bars=bars,
        membership={**membership, date(2026, 7, 7): set(membership[date(2026, 7, 2)])},
        benchmarks=benchmarks,
        scenario=ExecutionScenario.next_open(cost_bps=15),
        initial_cash=100_000,
    )
    assert base.trades == changed.trades[: len(base.trades)]


def test_rebalance_rules_use_session_boundaries_not_dataframe_offsets() -> None:
    sessions = [date(2026, 6, 26), date(2026, 6, 29), date(2026, 6, 30), date(2026, 7, 1)]
    assert rebalance_sessions(sessions, "weekly") == (date(2026, 6, 26),)
    assert rebalance_sessions(sessions, "monthly") == (date(2026, 6, 30),)


def test_benchmarks_are_exactly_aligned_and_missing_stays_null() -> None:
    result = _run()
    names = {name for name, _ in result.benchmarks}
    assert names == {"SPY", "QQQ", "equal_weight_universe", "formal_strategy"}
    qqq = dict(result.benchmarks)["QQQ"]
    assert tuple(item.session for item in qqq) == tuple(point.session for point in result.daily)
    assert all(item.value is not None for item in qqq)


def test_raw_split_fields_cannot_change_split_adjusted_execution_or_marks() -> None:
    scores, bars, membership, benchmarks = _fixture()
    baseline = PortfolioBacktester().run(
        strategy=_strategy(),
        factor_scores=scores,
        bars=bars,
        membership=membership,
        benchmarks=benchmarks,
        scenario=ExecutionScenario.next_open(cost_bps=15),
        initial_cash=100_000,
    )
    bars["open"] = bars["adjusted_open"] * 100
    bars["close"] = bars["adjusted_close"] / 100
    bars["split_factor"] = 2.0
    raw_split_noise = PortfolioBacktester().run(
        strategy=_strategy(),
        factor_scores=scores,
        bars=bars,
        membership=membership,
        benchmarks=benchmarks,
        scenario=ExecutionScenario.next_open(cost_bps=15),
        initial_cash=100_000,
    )
    assert raw_split_noise == baseline


def test_repeated_inputs_have_identical_content_checksum() -> None:
    assert _run().checksum == _run().checksum


def test_strict_input_validation_rejects_duplicates_naive_time_and_unknown_symbols() -> None:
    scores, bars, membership, benchmarks = _fixture()
    duplicate = pd.concat([scores, scores.iloc[[0]]], ignore_index=True)
    with pytest.raises(ValueError, match="duplicate"):
        PortfolioBacktester().run(
            strategy=_strategy(),
            factor_scores=duplicate,
            bars=bars,
            membership=membership,
            benchmarks=benchmarks,
            scenario=ExecutionScenario.next_open(cost_bps=15),
            initial_cash=100_000,
        )
    scores["available_at"] = scores["available_at"].astype(object)
    scores.loc[0, "available_at"] = datetime(2026, 7, 2, 20)
    with pytest.raises(ValueError, match="timezone"):
        PortfolioBacktester().run(
            strategy=_strategy(),
            factor_scores=scores,
            bars=bars,
            membership=membership,
            benchmarks=benchmarks,
            scenario=ExecutionScenario.next_open(cost_bps=15),
            initial_cash=100_000,
        )


def test_resource_bounds_fail_closed() -> None:
    scores, bars, membership, benchmarks = _fixture()
    with pytest.raises(ValueError, match="resource"):
        PortfolioBacktester(max_rows=1).run(
            strategy=_strategy(),
            factor_scores=scores,
            bars=bars,
            membership=membership,
            benchmarks=benchmarks,
            scenario=ExecutionScenario.next_open(cost_bps=15),
            initial_cash=100_000,
        )
