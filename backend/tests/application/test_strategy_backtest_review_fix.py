from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import pytest

from us_stock_quant.application.strategy_backtests import (
    _deflated_strategy_sharpe,
    _maximum_adv,
    _portfolio_valid,
    _returns_from_initial,
    _validate_result_axis,
)
from us_stock_quant.domain.research_protocol import StrategyFactor, StrategyRecipe
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.domain.strategy_backtest import (
    BenchmarkPoint,
    DailyPortfolioPoint,
    ExecutionScenario,
    StrategyBacktestResult,
    StrategyRejection,
)
from us_stock_quant.infrastructure.factor_research_schema_v0011 import (
    MOMENTUM_FACTOR_ID,
    RISK_FACTOR_ID,
)

BASELINE_RECIPE = StrategyRecipe.create(
    factors=(
        StrategyFactor(MOMENTUM_FACTOR_ID, 0.65, 1),
        StrategyFactor(RISK_FACTOR_ID, 0.35, 1),
    ),
    target_size=20,
    rebalance_rule="monthly",
    hard_risk_policy_id="northstar-hard-risk-v1",
)


def _result(
    *,
    sessions: tuple[date, ...],
    rejections: tuple[StrategyRejection, ...] = (),
) -> StrategyBacktestResult:
    daily = tuple(
        DailyPortfolioPoint(
            session=session,
            cash=1_000_000.0,
            holdings=(),
            market_value=0.0,
            nav=1_000_000.0,
            weights=(),
            cash_weight=1.0,
        )
        for session in sessions
    )
    benchmarks = tuple(
        (
            name,
            tuple(BenchmarkPoint(session, 1_000_000.0, "valued", None) for session in sessions),
        )
        for name in ("SPY", "QQQ", "formal_strategy")
    )
    return StrategyBacktestResult.create(
        strategy=BASELINE_RECIPE,
        scenario=ExecutionScenario.next_open(cost_bps=15.0),
        daily=daily,
        trades=(),
        rejections=rejections,
        benchmarks=benchmarks,
        input_checksum=canonical_checksum({"sessions": sessions}),
    )


def test_any_structured_order_rejection_fails_portfolio_validity_and_capacity_uses_request() -> (
    None
):
    sessions = (date(2026, 8, 17), date(2026, 8, 18))
    rejection = StrategyRejection(
        sessions[0],
        sessions[1],
        "AAPL",
        "adv_participation_exceeded",
        50.0001,
        (
            ("maximum_adv_participation", 0.05),
            ("requested_adv_participation", 0.0500001),
        ),
        requested_notional=5_000.01,
        adv_shares=1_000.0,
        adv_notional=100_000.0,
        participation=0.0500001,
    )
    result = _result(sessions=sessions, rejections=(rejection,))

    assert _portfolio_valid((result,)) == 0
    assert _maximum_adv((result,)) == pytest.approx(0.0500001)


def test_exact_five_percent_requested_participation_is_inclusive() -> None:
    sessions = (date(2026, 8, 17), date(2026, 8, 18))
    rejection = StrategyRejection(
        sessions[0],
        sessions[1],
        "AAPL",
        "insufficient_cash",
        50.0,
        (("available_cash", 4_999.0), ("required_cash", 5_001.0)),
        requested_notional=5_000.0,
        adv_shares=1_000.0,
        adv_notional=100_000.0,
        participation=0.05,
    )

    assert _maximum_adv((_result(sessions=sessions, rejections=(rejection,)),)) == 0.05


def test_first_eligible_rebalance_requires_exact_targets_limits_and_residual_cash() -> None:
    sessions = (date(2026, 8, 17), date(2026, 8, 18))

    def invested(holdings, weights, cash_weight):  # type: ignore[no-untyped-def]
        daily = (
            DailyPortfolioPoint(
                session=sessions[0],
                cash=20_000.0,
                holdings=holdings,
                market_value=980_000.0,
                nav=1_000_000.0,
                weights=weights,
                cash_weight=cash_weight,
            ),
            DailyPortfolioPoint(
                session=sessions[1],
                cash=20_000.0,
                holdings=holdings,
                market_value=980_000.0,
                nav=1_000_000.0,
                weights=weights,
                cash_weight=cash_weight,
            ),
        )
        return StrategyBacktestResult.create(
            strategy=BASELINE_RECIPE,
            scenario=ExecutionScenario.next_open(cost_bps=15.0),
            daily=daily,
            trades=(),
            rejections=(),
            benchmarks=tuple(
                (
                    name,
                    tuple(
                        BenchmarkPoint(session, 1_000_000.0, "valued", None) for session in sessions
                    ),
                )
                for name in ("SPY", "QQQ", "formal_strategy")
            ),
            input_checksum="a" * 64,
        )

    exact = invested((("AAPL", 100.0), ("MSFT", 100.0)), (("AAPL", 0.49), ("MSFT", 0.49)), 0.02)
    partial = invested((("AAPL", 100.0),), (("AAPL", 0.49),), 0.51)
    concentrated = invested(
        (("AAPL", 100.0), ("MSFT", 100.0)),
        (("AAPL", 0.51), ("MSFT", 0.47)),
        0.02,
    )

    assert _portfolio_valid((exact,), target_size=2, eligible_count=2) == 1
    assert _portfolio_valid((partial,), target_size=2, eligible_count=2) == 0
    assert _portfolio_valid((concentrated,), target_size=2, eligible_count=2) == 0


def test_return_axis_includes_first_execution_cost_against_initial_cash() -> None:
    nav = pd.Series(
        (990.0, 1_000.0),
        index=(date(2026, 8, 17), date(2026, 8, 18)),
        dtype=float,
    )

    returns = _returns_from_initial(nav, initial_cash=1_000.0)

    assert list(returns) == pytest.approx((-0.01, 1_000.0 / 990.0 - 1.0))
    assert len(returns) == len(nav)


def test_result_axis_must_equal_every_expected_xnys_session() -> None:
    expected = tuple(date(2026, 8, 3) + timedelta(days=index) for index in range(12))
    result = _result(sessions=expected[:11])

    with pytest.raises(ValueError, match="exact expected session axis"):
        _validate_result_axis(result, expected)


def test_strategy_dsr_uses_fold_distribution_and_durable_trial_count_monotonically() -> None:
    first = _deflated_strategy_sharpe((1.2, 1.0, 0.9, 1.1, 1.3), trial_count=1)
    later = _deflated_strategy_sharpe((1.2, 1.0, 0.9, 1.1, 1.3), trial_count=25)

    assert first.formula == "strategy-dsr-v1"
    assert first.fold_sharpes == (1.2, 1.0, 0.9, 1.1, 1.3)
    assert first.trial_count == 1
    assert later.trial_count == 25
    assert later.dispersion == first.dispersion
    assert later.penalty > first.penalty
    assert later.probability < first.probability

    low_dispersion = _deflated_strategy_sharpe((1.1, 0.9, 1.0, 1.05, 0.95), trial_count=25)
    high_dispersion = _deflated_strategy_sharpe((2.0, 0.0, 2.0, 0.0, 1.0), trial_count=25)
    assert high_dispersion.dispersion > low_dispersion.dispersion
    assert high_dispersion.penalty > low_dispersion.penalty
    assert high_dispersion.probability < low_dispersion.probability
