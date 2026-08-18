from __future__ import annotations

from dataclasses import FrozenInstanceError
from datetime import UTC, date, datetime, timedelta, tzinfo

import numpy as np
import pandas as pd
import pytest

from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.research_protocol import StrategyFactor, StrategyRecipe
from us_stock_quant.domain.strategy_backtest import (
    BarEvidence,
    BenchmarkInput,
    CorporateActionEvidence,
    ExecutionScenario,
    MembershipEvidence,
    PortfolioBacktester,
    SimulationBounds,
    execution_session_for,
    rebalance_sessions,
)


def _session_close(session: date) -> datetime:
    value = TradingCalendar()._calendar.session_close(pd.Timestamp(session))  # noqa: SLF001
    return value.to_pydatetime().astimezone(UTC)


def _trust(_manifest: object) -> bool:
    return True


def _bar_evidence(frame: pd.DataFrame) -> BarEvidence:
    normalized = frame.copy(deep=True)
    if "high" not in normalized:
        try:
            normalized["high"] = normalized[["open", "close"]].max(axis=1)
        except TypeError:
            normalized["high"] = normalized["close"]
    if "low" not in normalized:
        try:
            normalized["low"] = normalized[["open", "close"]].min(axis=1)
        except TypeError:
            normalized["low"] = normalized["close"]
    if "adjusted_close" not in normalized:
        normalized["adjusted_close"] = normalized["close"]
    if "vwap" in normalized:
        normalized["vwap_provider"] = "polygon-sip-vwap"
        normalized["vwap_available_at"] = normalized["session"].map(_session_close)
    symbols = tuple(sorted(normalized["ticker"].unique()))
    actions = CorporateActionEvidence.complete(
        source="test-corporate-action-repository",
        source_checksum="c" * 64,
        symbols=symbols,
        start_session=min(normalized["session"]),
        end_session=max(normalized["session"]),
        actions=(),
        verify=_trust,
    )
    return BarEvidence.from_snapshot(
        normalized,
        provider="northstar-live-cascade",
        snapshot_id="test-snapshot",
        snapshot_checksum="b" * 64,
        corporate_actions=actions,
        verify=_trust,
    )


def _membership_evidence(membership: dict[date, set[str]]) -> MembershipEvidence:
    return MembershipEvidence.from_snapshot(
        membership,
        available_at={session: _session_close(session) for session in membership},
        source="test-membership-repository",
        source_checksum="d" * 64,
        verify=_trust,
    )


def _benchmark_evidence(
    benchmarks: dict[str, pd.Series],
) -> dict[str, BenchmarkInput]:
    return {
        name: BenchmarkInput.levels(
            series,
            available_at={session: _session_close(session) for session in series.index},
            source=f"test-{name.lower()}-repository",
            source_checksum=("e" if name == "SPY" else "f" if name == "QQQ" else "a") * 64,
            price_basis=("strategy_nav" if name == "formal_strategy" else "adjusted_close"),
            verify=_trust,
        )
        for name, series in benchmarks.items()
    }


def _backtest(*, max_rows: int = 2_000_000, **kwargs):  # type: ignore[no-untyped-def]
    bars = kwargs.pop("bars")
    membership = kwargs.pop("membership")
    benchmarks = kwargs.pop("benchmarks")
    return PortfolioBacktester(max_rows=max_rows).run(
        bars=bars if isinstance(bars, BarEvidence) else _bar_evidence(bars),
        membership=(
            membership
            if isinstance(membership, MembershipEvidence)
            else _membership_evidence(membership)
        ),
        benchmarks=(
            benchmarks
            if all(isinstance(item, BenchmarkInput) for item in benchmarks.values())
            else _benchmark_evidence(benchmarks)
        ),
        **kwargs,
    )


def _strategy(*, rule: str = "weekly", target_size: int = 5) -> StrategyRecipe:
    return StrategyRecipe.create(
        factors=(StrategyFactor("quality", 0.6, 1), StrategyFactor("risk", 0.4, -1)),
        target_size=target_size,
        rebalance_rule=rule,
        hard_risk_policy_id="northstar-hard-risk-v1",
    )


def _fixture(
    *, thin: bool = False, missing_open: bool = False, with_vwap: bool = False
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
            if missing_open and session == date(2026, 7, 6) and ticker == "A":
                continue
            rows.append(
                {
                    "session": session,
                    "ticker": ticker,
                    "open": price,
                    "close": price + 0.5,
                    "volume": 1.0 if thin else 1_000_000.0,
                }
            )
            if with_vwap:
                rows[-1]["vwap"] = price + 0.25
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
    membership = {session: set(tickers) for session in sessions}
    index = pd.Index(sessions, name="session")
    benchmarks = {
        "SPY": pd.Series(np.linspace(100, 102, len(index)), index=index),
        "QQQ": pd.Series(np.linspace(200, 204, len(index)), index=index),
        "formal_strategy": pd.Series(np.linspace(100, 101, len(index)), index=index),
    }
    bars = pd.DataFrame(rows)
    if with_vwap:
        bars.attrs["vwap_provider"] = "fixture-consolidated-tape"
    return scores, bars, membership, benchmarks


def _run(
    *,
    scenario: ExecutionScenario | None = None,
    initial_cash: float = 100_000.0,
    thin: bool = False,
    missing_open: bool = False,
):
    scores, bars, membership, benchmarks = _fixture(thin=thin, missing_open=missing_open)
    return _backtest(
        strategy=_strategy(),
        factor_scores=scores,
        bars=bars,
        membership=membership,
        benchmarks=benchmarks,
        scenario=scenario or ExecutionScenario.next_open(cost_bps=15),
        initial_cash=initial_cash,
        simulation_bounds=SimulationBounds(date(2026, 7, 6), date(2026, 7, 7)),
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
    scores, bars, membership, benchmarks = _fixture(with_vwap=True)
    vwap = _backtest(
        strategy=_strategy(),
        factor_scores=scores,
        bars=bars,
        membership=membership,
        benchmarks=benchmarks,
        scenario=ExecutionScenario.next_vwap(cost_bps=15),
        initial_cash=100_000,
        simulation_bounds=SimulationBounds(date(2026, 7, 6), date(2026, 7, 7)),
    )
    delayed = _run(scenario=ExecutionScenario.delayed_open(cost_bps=15))
    assert vwap.trades[0].session == date(2026, 7, 6)
    expected = bars.loc[
        (bars["session"] == date(2026, 7, 6)) & (bars["ticker"] == vwap.trades[0].ticker),
        "vwap",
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
    missing_session = TradingCalendar().previous_session(date(2026, 7, 2))
    bars = bars[~((bars["session"] == missing_session) & (bars["ticker"] == "A"))].reset_index(
        drop=True
    )

    result = _backtest(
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
    base = _backtest(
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
    changed = _backtest(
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


def test_unallowlisted_adjusted_fields_cannot_enter_tradeable_bar_evidence() -> None:
    scores, bars, membership, benchmarks = _fixture()
    baseline = _backtest(
        strategy=_strategy(),
        factor_scores=scores,
        bars=bars,
        membership=membership,
        benchmarks=benchmarks,
        scenario=ExecutionScenario.next_open(cost_bps=15),
        initial_cash=100_000,
    )
    bars["adjusted_open"] = bars["open"] * 100
    bars["adjusted_close"] = bars["close"] / 100
    bars["adjusted_volume"] = bars["volume"] / 2
    assert baseline.trades
    with pytest.raises(ValueError, match="bar evidence columns"):
        _backtest(
            strategy=_strategy(),
            factor_scores=scores,
            bars=bars,
            membership=membership,
            benchmarks=benchmarks,
            scenario=ExecutionScenario.next_open(cost_bps=15),
            initial_cash=100_000,
        )


def test_repeated_inputs_have_identical_content_checksum() -> None:
    assert _run().checksum == _run().checksum


def test_strict_input_validation_rejects_duplicates_naive_time_and_unknown_symbols() -> None:
    scores, bars, membership, benchmarks = _fixture()
    duplicate = pd.concat([scores, scores.iloc[[0]]], ignore_index=True)
    with pytest.raises(ValueError, match="duplicate"):
        _backtest(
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
        _backtest(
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
        _backtest(
            max_rows=1,
            strategy=_strategy(),
            factor_scores=scores,
            bars=bars,
            membership=membership,
            benchmarks=benchmarks,
            scenario=ExecutionScenario.next_open(cost_bps=15),
            initial_cash=100_000,
        )


def test_order_quantity_is_fixed_from_signal_close_not_future_open_or_vwap() -> None:
    scores, bars, membership, benchmarks = _fixture(with_vwap=True)
    execution = bars["session"].eq(date(2026, 7, 6))
    low_fill = bars.copy()
    low_fill.loc[execution, "vwap"] = 50.0
    high_fill = bars.copy()
    high_fill.loc[execution, "vwap"] = 80.0
    low_fill.attrs.update(bars.attrs)
    high_fill.attrs.update(bars.attrs)

    def run(frame: pd.DataFrame):
        return _backtest(
            strategy=_strategy(),
            factor_scores=scores,
            bars=frame,
            membership=membership,
            benchmarks=benchmarks,
            scenario=ExecutionScenario.next_vwap(cost_bps=0),
            initial_cash=100_000,
            simulation_bounds=SimulationBounds(date(2026, 7, 6), date(2026, 7, 7)),
        )

    low = run(low_fill)
    high = run(high_fill)
    assert [(item.ticker, item.shares) for item in low.trades] == [
        (item.ticker, item.shares) for item in high.trades
    ]
    assert [item.reference_price for item in low.trades] != [
        item.reference_price for item in high.trades
    ]


def test_future_gap_and_cost_cash_shortfall_rejects_fixed_batch() -> None:
    scores, bars, membership, benchmarks = _fixture()
    bars.loc[bars["session"].eq(date(2026, 7, 6)), "open"] *= 2
    result = _backtest(
        strategy=_strategy(),
        factor_scores=scores,
        bars=bars,
        membership=membership,
        benchmarks=benchmarks,
        scenario=ExecutionScenario.next_open(cost_bps=15),
        initial_cash=100_000,
        simulation_bounds=SimulationBounds(date(2026, 7, 6), date(2026, 7, 7)),
    )
    assert result.trades == ()
    assert {item.code for item in result.rejections} == {"insufficient_cash"}
    assert result.rejections[0].requested_shares > 0


def test_explicit_bounds_keep_missing_whole_xnys_session_as_unavailable_point() -> None:
    scores, bars, membership, benchmarks = _fixture()
    recovered = bars.loc[bars["session"].eq(date(2026, 7, 7))].copy()
    recovered["session"] = date(2026, 7, 8)
    bars = pd.concat(
        [bars.loc[~bars["session"].eq(date(2026, 7, 7))], recovered], ignore_index=True
    )
    membership[date(2026, 7, 8)] = set(membership[date(2026, 7, 6)])
    for name, series in tuple(benchmarks.items()):
        extended = series.copy()
        extended.loc[date(2026, 7, 8)] = float(series.iloc[-1]) + 1.0
        benchmarks[name] = extended.sort_index()
    result = _backtest(
        strategy=_strategy(),
        factor_scores=scores,
        bars=bars,
        membership=membership,
        benchmarks=benchmarks,
        scenario=ExecutionScenario.next_open(cost_bps=0),
        initial_cash=100_000,
        simulation_bounds=SimulationBounds(date(2026, 7, 6), date(2026, 7, 8)),
    )
    assert tuple(point.session for point in result.daily) == (
        date(2026, 7, 6),
        date(2026, 7, 7),
        date(2026, 7, 8),
    )
    missing = result.daily[1]
    assert missing.status == "unavailable"
    assert missing.nav is None
    assert missing.reason_codes == (
        "missing_mark_price:A",
        "missing_mark_price:B",
        "missing_mark_price:C",
        "missing_mark_price:D",
        "missing_mark_price:E",
    )
    assert all(points[1].session == date(2026, 7, 7) for _, points in result.benchmarks)


def test_equal_weight_benchmark_never_forward_fills_membership_or_renormalizes_survivors() -> None:
    scores, bars, membership, benchmarks = _fixture()
    bars = bars.loc[~(bars["session"].eq(date(2026, 7, 7)) & bars["ticker"].eq("E"))].reset_index(
        drop=True
    )
    missing_constituent = _backtest(
        strategy=_strategy(),
        factor_scores=scores,
        bars=bars,
        membership=membership,
        benchmarks=benchmarks,
        scenario=ExecutionScenario.next_open(cost_bps=0),
        initial_cash=100_000,
        simulation_bounds=SimulationBounds(date(2026, 7, 6), date(2026, 7, 7)),
    )
    assert dict(missing_constituent.benchmarks)["equal_weight_universe"][1].value is None

    complete_bars = _fixture()[1]
    without_membership = dict(membership)
    without_membership.pop(date(2026, 7, 6))
    missing_membership = _backtest(
        strategy=_strategy(),
        factor_scores=scores,
        bars=complete_bars,
        membership=without_membership,
        benchmarks=benchmarks,
        scenario=ExecutionScenario.next_open(cost_bps=0),
        initial_cash=100_000,
        simulation_bounds=SimulationBounds(date(2026, 7, 6), date(2026, 7, 7)),
    )
    equal = dict(missing_membership.benchmarks)["equal_weight_universe"]
    assert equal[0].reason == "missing_membership"
    assert equal[1].value is None
    assert equal[1].reason == "benchmark_path_unavailable"


def test_unallowlisted_factor_score_columns_are_rejected() -> None:
    scores, bars, membership, benchmarks = _fixture()
    scores["unused_audit_column"] = 1.0

    with pytest.raises(ValueError, match="exact strategy schema"):
        _backtest(
            strategy=_strategy(),
            factor_scores=scores,
            bars=bars,
            membership=membership,
            benchmarks=benchmarks,
            scenario=ExecutionScenario.next_open(cost_bps=0),
            initial_cash=100_000,
            simulation_bounds=SimulationBounds(date(2026, 7, 6), date(2026, 7, 7)),
        )


def test_task4_raw_tradeable_open_close_volume_schema_runs_next_open() -> None:
    scores, bars, membership, benchmarks = _fixture()
    assert set(bars) == {"session", "ticker", "open", "close", "volume"}
    result = _backtest(
        strategy=_strategy(),
        factor_scores=scores,
        bars=bars,
        membership=membership,
        benchmarks=benchmarks,
        scenario=ExecutionScenario.next_open(cost_bps=0),
        initial_cash=100_000,
        simulation_bounds=SimulationBounds(date(2026, 7, 6), date(2026, 7, 7)),
    )
    assert result.status == "completed"
    assert result.trades
    assert all(item.reference_price > 0 for item in result.trades)


def test_next_vwap_without_provider_vwap_is_structured_unavailable() -> None:
    result = _run(scenario=ExecutionScenario.next_vwap(cost_bps=15))
    assert result.status == "unavailable"
    assert result.reason_code == "provider_vwap_unavailable"
    assert result.trades == ()
    assert {item.code for item in result.rejections} == {"provider_vwap_unavailable"}


def test_after_close_availability_and_null_scores_are_localized_exclusions() -> None:
    scores, bars, membership, benchmarks = _fixture()
    after_close = scores.copy()
    after_close.loc[after_close["ticker"].eq("A"), "available_at"] = datetime(
        2026, 7, 2, 20, 0, 1, tzinfo=UTC
    )
    after = _backtest(
        strategy=_strategy(),
        factor_scores=after_close,
        bars=bars,
        membership=membership,
        benchmarks=benchmarks,
        scenario=ExecutionScenario.next_open(cost_bps=0),
        initial_cash=100_000,
        simulation_bounds=SimulationBounds(date(2026, 7, 6), date(2026, 7, 7)),
    )
    assert "A" not in {item.ticker for item in after.trades}
    assert any(
        item.ticker == "A" and item.code == "factor_not_available" for item in after.rejections
    )
    assert {item.ticker for item in after.trades} == {"B", "C", "D", "E"}

    missing = scores.copy()
    missing.loc[missing["ticker"].eq("A"), "quality"] = np.nan
    localized = _backtest(
        strategy=_strategy(),
        factor_scores=missing,
        bars=bars,
        membership=membership,
        benchmarks=benchmarks,
        scenario=ExecutionScenario.next_open(cost_bps=0),
        initial_cash=100_000,
        simulation_bounds=SimulationBounds(date(2026, 7, 6), date(2026, 7, 7)),
    )
    assert "A" not in {item.ticker for item in localized.trades}
    assert any(
        item.ticker == "A" and item.code == "missing_factor_score" for item in localized.rejections
    )
    assert {item.ticker for item in localized.trades} == {"B", "C", "D", "E"}


def test_benchmark_levels_are_positive_strict_normalized_and_missing_stays_null() -> None:
    scores, bars, membership, benchmarks = _fixture()
    benchmarks["QQQ"].loc[date(2026, 7, 7)] = np.nan
    result = _backtest(
        strategy=_strategy(),
        factor_scores=scores,
        bars=bars,
        membership=membership,
        benchmarks=benchmarks,
        scenario=ExecutionScenario.next_open(cost_bps=0),
        initial_cash=100_000,
        simulation_bounds=SimulationBounds(date(2026, 7, 6), date(2026, 7, 7)),
    )
    qqq = dict(result.benchmarks)["QQQ"]
    assert qqq[0].value == pytest.approx(1.0)
    assert qqq[1].value is None
    assert qqq[1].status == "unavailable"
    assert qqq[1].reason == "missing_benchmark_level"
    assert dict(result.benchmarks)["SPY"][0].value == pytest.approx(1.0)

    invalid = {name: series.copy() for name, series in benchmarks.items()}
    invalid["SPY"].loc[date(2026, 7, 6)] = -1.0
    with pytest.raises(ValueError, match="positive"):
        _backtest(
            strategy=_strategy(),
            factor_scores=scores,
            bars=bars,
            membership=membership,
            benchmarks=invalid,
            scenario=ExecutionScenario.next_open(cost_bps=0),
            initial_cash=100_000,
            simulation_bounds=SimulationBounds(date(2026, 7, 6), date(2026, 7, 7)),
        )


def test_biweekly_cadence_uses_fixed_policy_epoch_not_sample_start() -> None:
    calendar = TradingCalendar()
    sessions: list[date] = []
    candidate = date(2026, 6, 1)
    while candidate <= date(2026, 7, 31):
        if calendar.is_session(candidate):
            sessions.append(candidate)
        candidate += timedelta(days=1)
    full = rebalance_sessions(sessions, "biweekly")
    truncated_sessions = [session for session in sessions if session >= date(2026, 6, 8)]
    truncated = rebalance_sessions(truncated_sessions, "biweekly")
    assert truncated == tuple(session for session in full if session >= date(2026, 6, 8))


def test_matching_target_has_zero_turnover_cost_and_daily_audit() -> None:
    calendar = TradingCalendar()
    sessions: list[date] = []
    candidate = date(2026, 5, 1)
    while candidate <= date(2026, 7, 13):
        if calendar.is_session(candidate):
            sessions.append(candidate)
        candidate += timedelta(days=1)
    tickers = tuple("ABCDE")
    bars = pd.DataFrame(
        [
            {
                "session": session,
                "ticker": ticker,
                "open": 96.0,
                "close": 96.0,
                "volume": 1_000_000.0,
            }
            for session in sessions
            for ticker in tickers
        ]
    )
    signals = (date(2026, 7, 2), date(2026, 7, 10))
    scores = pd.DataFrame(
        [
            {
                "session": session,
                "ticker": ticker,
                "available_at": datetime.combine(session, datetime.min.time(), tzinfo=UTC)
                + timedelta(hours=20),
                "quality": float(10 - index),
                "risk": float(index),
            }
            for session in signals
            for index, ticker in enumerate(tickers)
        ]
    )
    membership = {session: set(tickers) for session in sessions}
    benchmarks = {
        name: pd.Series(100.0, index=pd.Index(sessions, name="session"))
        for name in ("SPY", "QQQ", "formal_strategy")
    }
    result = _backtest(
        strategy=_strategy(),
        factor_scores=scores,
        bars=bars,
        membership=membership,
        benchmarks=benchmarks,
        scenario=ExecutionScenario.next_open(cost_bps=15),
        initial_cash=100_000,
        simulation_bounds=SimulationBounds(date(2026, 7, 6), date(2026, 7, 13)),
    )
    assert len(result.trades) == 5
    second_execution = next(point for point in result.daily if point.session == date(2026, 7, 13))
    assert second_execution.traded_notional == 0
    assert second_execution.turnover == 0
    assert second_execution.total_cost == 0
    first_execution = result.daily[0]
    assert first_execution.traded_notional > 0
    assert first_execution.total_cost == pytest.approx(first_execution.commission_cost)


class _NoOffsetTimezone(tzinfo):
    def utcoffset(self, _dt):  # type: ignore[no-untyped-def]
        return None

    def dst(self, _dt):  # type: ignore[no-untyped-def]
        return None


@pytest.mark.parametrize("kind", ["score", "bar", "benchmark", "broken_timezone"])
def test_strict_dtypes_reject_numeric_strings_booleans_and_nonaware_offsets(kind: str) -> None:
    scores, bars, membership, benchmarks = _fixture()
    if kind == "score":
        scores["quality"] = scores["quality"].astype(object)
        scores.loc[0, "quality"] = "10.0"
    elif kind == "bar":
        bars["open"] = bars["open"].astype(object)
        bars.loc[0, "open"] = "90.0"
    elif kind == "benchmark":
        benchmarks["SPY"] = benchmarks["SPY"].astype(object)
        benchmarks["SPY"].iloc[0] = "100.0"
    else:
        scores["available_at"] = scores["available_at"].astype(object)
        scores.loc[0, "available_at"] = datetime(2026, 7, 2, 20, tzinfo=_NoOffsetTimezone())
    with pytest.raises(ValueError):
        _backtest(
            strategy=_strategy(),
            factor_scores=scores,
            bars=bars,
            membership=membership,
            benchmarks=benchmarks,
            scenario=ExecutionScenario.next_open(cost_bps=0),
            initial_cash=100_000,
            simulation_bounds=SimulationBounds(date(2026, 7, 6), date(2026, 7, 7)),
        )
