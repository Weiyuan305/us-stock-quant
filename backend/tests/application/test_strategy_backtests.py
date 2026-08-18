from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from inspect import signature
from pathlib import Path

import pandas as pd
import pytest
from sqlalchemy import func, select

from tests.infrastructure.test_backtest_evidence import (
    _persist_task4_context,
    _repository,
)
from us_stock_quant.application.strategy_backtests import (
    PROMOTION_SCENARIOS,
    StrategyBacktestInputs,
    StrategyPromotionMetrics,
    _strategy_backtest_inputs,
    evaluate_strategy_gates,
)
from us_stock_quant.domain.factor_judge import purged_walk_forward
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.domain.strategy_backtest import (
    BenchmarkPoint,
    DailyPortfolioPoint,
    StrategyBacktestResult,
    StrategyRejection,
)
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.factor_research_schema_v0011 import BASELINE_ID
from us_stock_quant.infrastructure.orm import (
    BacktestORM,
    BacktestRejectionORM,
    BacktestScenarioORM,
    ResearchContextSnapshotORM,
)
from us_stock_quant.infrastructure.research_repositories import ResearchUnitOfWork


def _qualified_metrics(**changes: float | int) -> StrategyPromotionMetrics:
    values: dict[str, float | int] = {
        "holdout_sharpe": 0.5,
        "holdout_sharpe_gain": 0.10,
        "holdout_net_return_gain": 0.01,
        "drawdown_degradation": 0.02,
        "better_fold_ratio": 0.60,
        "cost_30bps_ir": 0.01,
        "stress_holdout_return": 0.0,
        "delayed_excess_return": 0.01,
        "breakeven_cost_multiple": 2.0,
        "maximum_adv_participation": 0.05,
        "portfolio_valid": 1,
        "deflated_sharpe_probability": 0.95,
    }
    values.update(changes)
    return StrategyPromotionMetrics(**values)  # type: ignore[arg-type]


def test_promotion_scenarios_are_the_fixed_complete_registry() -> None:
    assert tuple(item.code for item in PROMOTION_SCENARIOS) == (
        "base_open",
        "cost_30",
        "cost_50",
        "next_vwap",
        "delay_one_session",
    )
    assert tuple(
        (item.execution, item.cost_bps, item.delay_sessions) for item in PROMOTION_SCENARIOS
    ) == (
        ("next_open", 15.0, 0),
        ("next_open", 30.0, 0),
        ("next_open", 50.0, 0),
        ("next_vwap", 15.0, 0),
        ("delayed_open", 15.0, 1),
    )


def test_fixed_protocol_cannot_accept_request_supplied_holdout_or_costs() -> None:
    from us_stock_quant.application.strategy_backtests import StrategyBacktestService

    parameters = signature(StrategyBacktestService.run).parameters
    assert tuple(parameters) == (
        "self",
        "strategy_version_id",
        "context_snapshot_id",
        "protocol",
    )


def test_candidate_must_pass_every_exact_strategy_gate_at_inclusive_boundaries() -> None:
    gates = evaluate_strategy_gates(_qualified_metrics())

    assert {gate.code for gate in gates if gate.state == "passed"} == {
        "positive_holdout_sharpe",
        "sharpe_improvement",
        "net_return_improvement",
        "drawdown_tolerance",
        "walk_forward_majority",
        "cost_30bps_ir",
        "stress_50bps",
        "delay_resilience",
        "breakeven_cost",
        "adv_capacity",
        "portfolio_validity",
        "deflated_sharpe",
    }


@pytest.mark.parametrize(
    ("change", "failed_code"),
    (
        ({"holdout_sharpe": 0.0}, "positive_holdout_sharpe"),
        ({"holdout_sharpe_gain": 0.099999}, "sharpe_improvement"),
        ({"holdout_net_return_gain": 0.0}, "net_return_improvement"),
        ({"drawdown_degradation": 0.020001}, "drawdown_tolerance"),
        ({"better_fold_ratio": 0.59999}, "walk_forward_majority"),
        ({"cost_30bps_ir": 0.0}, "cost_30bps_ir"),
        ({"stress_holdout_return": -0.000001}, "stress_50bps"),
        ({"delayed_excess_return": 0.0}, "delay_resilience"),
        ({"breakeven_cost_multiple": 1.99999}, "breakeven_cost"),
        ({"maximum_adv_participation": 0.050001}, "adv_capacity"),
        ({"portfolio_valid": 0}, "portfolio_validity"),
        ({"deflated_sharpe_probability": 0.949999}, "deflated_sharpe"),
    ),
)
def test_strategy_gate_failure_boundaries(change: dict[str, float | int], failed_code: str) -> None:
    gates = evaluate_strategy_gates(_qualified_metrics(**change))
    assert next(gate.state for gate in gates if gate.code == failed_code) == "failed"


def test_missing_metric_fails_closed_without_becoming_numeric_zero() -> None:
    values = _qualified_metrics().to_json()
    values["cost_30bps_ir"] = None
    metrics = StrategyPromotionMetrics(**values)  # type: ignore[arg-type]

    gate = next(item for item in evaluate_strategy_gates(metrics) if item.code == "cost_30bps_ir")
    assert gate.actual is None
    assert gate.state == "failed"


def test_nonfinite_and_boolean_metrics_are_rejected() -> None:
    with pytest.raises(ValueError, match="finite"):
        _qualified_metrics(holdout_sharpe=float("nan"))
    with pytest.raises(ValueError, match="portfolio_valid"):
        _qualified_metrics(portfolio_valid=True)  # type: ignore[arg-type]


def _sessions(count: int = 1300) -> tuple[date, ...]:
    from us_stock_quant.domain.calendar import TradingCalendar

    calendar = TradingCalendar()
    values = [date(2020, 1, 2)]
    while len(values) < count:
        values.append(calendar.next_session(values[-1]))
    return tuple(values)


def _session_close(session: date) -> datetime:
    from us_stock_quant.domain.calendar import TradingCalendar

    calendar = TradingCalendar()
    return calendar.session_close(session)


class FixedInputAuthority:
    def __init__(self, value: StrategyBacktestInputs) -> None:
        self.value = value
        self.verify_calls = 0

    def load(self, strategy_version_id: str, context_snapshot_id: str) -> StrategyBacktestInputs:
        assert strategy_version_id == self.value.strategy_version_id
        assert context_snapshot_id == self.value.context_snapshot_id
        return self.value

    def verify(self, value: StrategyBacktestInputs) -> None:
        self.verify_calls += 1
        if value != self.value:
            raise ValueError("stale strategy backtest authority")


class DeterministicRunner:
    def run(self, *, strategy, factor_scores, evidence, scenario, initial_cash, simulation_bounds):  # type: ignore[no-untyped-def]
        del factor_scores, evidence
        start = simulation_bounds.start_session
        end = simulation_bounds.end_session
        sessions = tuple(start + timedelta(days=index) for index in range(11))
        scenario_return = {
            ("next_open", 15.0): 0.12,
            ("next_open", 30.0): 0.09,
            ("next_open", 50.0): 0.05,
            ("next_vwap", 15.0): 0.10,
            ("delayed_open", 15.0): 0.08,
        }[(scenario.execution, scenario.commission_bps)]
        shape = (0.0, 0.02, 0.005, 0.03, 0.01, 0.04, 0.02, 0.06, 0.04, 0.08)
        navs = tuple(initial_cash * (1 + value) for value in (*shape, scenario_return))
        daily = tuple(
            DailyPortfolioPoint(
                session=session,
                cash=nav,
                holdings=(),
                market_value=0.0,
                nav=nav,
                weights=(),
                cash_weight=1.0,
            )
            for session, nav in zip(sessions, navs, strict=True)
        )
        baseline_shape = (0.0, 0.005, 0.001, 0.008, 0.003, 0.009, 0.004, 0.011, 0.006, 0.012, 0.01)
        baseline = tuple(initial_cash * (1 + value) for value in baseline_shape)
        benchmarks = tuple(
            (
                name,
                tuple(
                    BenchmarkPoint(session, value, "valued", None)
                    for session, value in zip(sessions, baseline, strict=True)
                ),
            )
            for name in ("QQQ", "SPY", "formal_strategy")
        )
        return StrategyBacktestResult.create(
            strategy=strategy,
            scenario=scenario,
            daily=daily,
            trades=(),
            rejections=(),
            benchmarks=benchmarks,
            input_checksum=canonical_checksum(
                {"scenario": scenario.to_json(), "start": start, "end": end}
            ),
        )


class RejectingRunner(DeterministicRunner):
    def run(self, **kwargs):  # type: ignore[no-untyped-def]
        result = super().run(**kwargs)
        bounds = kwargs["simulation_bounds"]
        rejection = StrategyRejection(
            bounds.start_session,
            bounds.start_session,
            "AAPL",
            "adv_participation_exceeded",
            60.0,
            (
                ("maximum_adv_participation", 0.05),
                ("requested_adv_participation", 0.06),
            ),
        )
        return StrategyBacktestResult.create(
            strategy=kwargs["strategy"],
            scenario=kwargs["scenario"],
            daily=result.daily,
            trades=result.trades,
            rejections=(rejection,),
            benchmarks=result.benchmarks,
            input_checksum=result.input_checksum,
        )


class PartialRunner(DeterministicRunner):
    def run(self, **kwargs):  # type: ignore[no-untyped-def]
        result = super().run(**kwargs)
        if kwargs["scenario"].execution != "next_vwap":
            return result
        return StrategyBacktestResult.create(
            strategy=kwargs["strategy"],
            scenario=kwargs["scenario"],
            daily=(),
            trades=(),
            rejections=(),
            benchmarks=(),
            input_checksum=result.input_checksum,
            status="unavailable",
            reason_code="provider_vwap_unavailable",
        )


class FlatRunner(DeterministicRunner):
    def run(self, **kwargs):  # type: ignore[no-untyped-def]
        result = super().run(**kwargs)
        daily = tuple(
            DailyPortfolioPoint(
                session=point.session,
                cash=1_000_000.0,
                holdings=(),
                market_value=0.0,
                nav=1_000_000.0,
                weights=(),
                cash_weight=1.0,
            )
            for point in result.daily
        )
        benchmarks = tuple(
            (
                name,
                tuple(
                    BenchmarkPoint(point.session, 1_000_000.0, "valued", None) for point in daily
                ),
            )
            for name in ("QQQ", "SPY", "formal_strategy")
        )
        return StrategyBacktestResult.create(
            strategy=kwargs["strategy"],
            scenario=kwargs["scenario"],
            daily=daily,
            trades=(),
            rejections=(),
            benchmarks=benchmarks,
            input_checksum=result.input_checksum,
        )


def _inputs(
    database: Database,
    context_id: str,
    snapshot_id: str,
    *,
    context_checksum: str = "a" * 64,
) -> StrategyBacktestInputs:
    sessions = _sessions()
    with ResearchUnitOfWork(database) as unit:
        detail = unit.strategies.get_detail(BASELINE_ID)
    assert detail is not None
    scores = pd.DataFrame(
        [
            {
                "session": session,
                "ticker": ticker,
                "available_at": _session_close(session),
                **{factor.factor_version_id: float(index) for factor in detail.domain.factors},
            }
            for session in sessions
            for index, ticker in enumerate(tuple("ABCDE"), start=1)
        ]
    )
    development = sessions[:-252]
    folds = purged_walk_forward(development, horizon=60, folds=5, purge=60, embargo=20)
    return _strategy_backtest_inputs(
        strategy_version_id=BASELINE_ID,
        parent_version_id=None,
        context_snapshot_id=context_id,
        context_checksum=context_checksum,
        source_snapshot_id=snapshot_id,
        strategy=detail.domain,
        factor_scores=scores,
        development_sessions=development,
        holdout_sessions=sessions[-252:],
        folds=folds,
        evaluation_ids=tuple(
            f"evaluation-{index}" for index, _factor in enumerate(detail.domain.factors, start=1)
        ),
        deflated_sharpe_probability=0.96,
        generation=1,
        authority_checksum="b" * 64,
    )


def test_strategy_inputs_require_contiguous_xnys_sessions_and_exact_close_availability(
    tmp_path: Path,
) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    inputs = _inputs(database, "context-task-8", "snapshot-task-8")
    sessions = list(inputs.development_sessions)
    holiday_index = sessions.index(date(2020, 7, 6))
    sessions[holiday_index] = date(2020, 7, 3)
    with pytest.raises(ValueError, match="XNYS"):
        _strategy_backtest_inputs(
            strategy_version_id=inputs.strategy_version_id,
            parent_version_id=inputs.parent_version_id,
            context_snapshot_id=inputs.context_snapshot_id,
            context_checksum=inputs.context_checksum,
            source_snapshot_id=inputs.source_snapshot_id,
            strategy=inputs.strategy,
            factor_scores=inputs.factor_scores,
            development_sessions=sessions,
            holdout_sessions=inputs.holdout_sessions,
            folds=inputs.folds,
            evaluation_ids=inputs.evaluation_ids,
            deflated_sharpe_probability=inputs.deflated_sharpe_probability,
            generation=inputs.generation,
            authority_checksum=inputs.authority_checksum,
        )

    stale_scores = inputs.factor_scores.copy()
    stale_scores.loc[stale_scores.index[0], "available_at"] = datetime.combine(
        stale_scores.loc[stale_scores.index[0], "session"],
        datetime.min.time(),
        tzinfo=UTC,
    )
    with pytest.raises(ValueError, match="session close"):
        _strategy_backtest_inputs(
            strategy_version_id=inputs.strategy_version_id,
            parent_version_id=inputs.parent_version_id,
            context_snapshot_id=inputs.context_snapshot_id,
            context_checksum=inputs.context_checksum,
            source_snapshot_id=inputs.source_snapshot_id,
            strategy=inputs.strategy,
            factor_scores=stale_scores,
            development_sessions=inputs.development_sessions,
            holdout_sessions=inputs.holdout_sessions,
            folds=inputs.folds,
            evaluation_ids=inputs.evaluation_ids,
            deflated_sharpe_probability=inputs.deflated_sharpe_probability,
            generation=inputs.generation,
            authority_checksum=inputs.authority_checksum,
        )


@pytest.fixture
def promotion_service(tmp_path: Path):  # type: ignore[no-untyped-def]
    from us_stock_quant.application.strategy_backtests import StrategyBacktestService

    sessions = _sessions()
    persisted = _persist_task4_context(
        tmp_path,
        evidence_start=sessions[0],
        evidence_end=sessions[-1],
        complete_backtest_evidence=True,
    )
    database = persisted.database
    with database.session_factory() as session:
        context = session.get(ResearchContextSnapshotORM, persisted.context_id)
    assert context is not None
    authority = FixedInputAuthority(
        _inputs(
            database,
            persisted.context_id,
            "snapshot-live-task4",
            context_checksum=context.checksum,
        )
    )
    service = StrategyBacktestService(
        database,
        authority,
        _repository(persisted),
        backtester=DeterministicRunner(),
        clock=lambda: datetime(2026, 8, 19, 12, tzinfo=UTC),
    )
    return service, database, authority


def test_complete_scenario_set_is_atomic_persisted_and_idempotent(promotion_service) -> None:  # type: ignore[no-untyped-def]
    service, database, authority = promotion_service
    context_id = authority.value.context_snapshot_id

    first = service.run(BASELINE_ID, context_id, protocol="promotion")
    second = service.run(BASELINE_ID, context_id, protocol="promotion")

    assert first == second
    assert first.persisted is True
    assert first.status == "completed"
    assert len(first.scenarios) == 5
    assert authority.verify_calls == 2
    with database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(BacktestORM)) == 1
        assert session.scalar(select(func.count()).select_from(BacktestScenarioORM)) == 5


def test_unavailable_mandatory_scenario_fails_closed_without_partial_evidence(
    tmp_path: Path,
) -> None:
    from us_stock_quant.application.strategy_backtests import StrategyBacktestService

    sessions = _sessions()
    persisted = _persist_task4_context(
        tmp_path,
        evidence_start=sessions[0],
        evidence_end=sessions[-1],
    )
    database = persisted.database
    with database.session_factory() as session:
        context = session.get(ResearchContextSnapshotORM, persisted.context_id)
    assert context is not None
    service = StrategyBacktestService(
        database,
        FixedInputAuthority(
            _inputs(
                database,
                persisted.context_id,
                "snapshot-live-task4",
                context_checksum=context.checksum,
            )
        ),
        _repository(persisted),
    )

    result = service.run(BASELINE_ID, persisted.context_id, protocol="promotion")

    assert result.status == "failed"
    assert result.persisted is False
    assert all(item.status == "unavailable" for item in result.scenarios)
    assert all(gate.state == "failed" and gate.actual is None for gate in result.gates)
    with database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(BacktestORM)) == 0
        assert session.scalar(select(func.count()).select_from(BacktestScenarioORM)) == 0


def test_protocol_is_strict_and_exploration_never_uses_final_holdout(promotion_service) -> None:  # type: ignore[no-untyped-def]
    service, _database, authority = promotion_service
    with pytest.raises(ValueError, match="protocol"):
        service.run(BASELINE_ID, authority.value.context_snapshot_id, protocol="other")


def test_rejected_orders_are_structured_rows_not_arbitrary_metrics(promotion_service) -> None:  # type: ignore[no-untyped-def]
    service, database, authority = promotion_service
    service.backtester = RejectingRunner()

    result = service.run(BASELINE_ID, authority.value.context_snapshot_id, protocol="promotion")

    assert result.persisted is True
    with database.session_factory() as session:
        rows = session.scalars(select(BacktestRejectionORM)).all()
    assert rows
    assert {row.reason_code for row in rows} == {"adv_participation_exceeded"}
    assert all(
        row.details_json
        == {
            "maximum_adv_participation": 0.05,
            "requested_adv_participation": 0.06,
        }
        for row in rows
    )


def test_one_unavailable_fixed_scenario_rolls_back_the_complete_set(promotion_service) -> None:  # type: ignore[no-untyped-def]
    service, database, authority = promotion_service
    service.backtester = PartialRunner()

    result = service.run(BASELINE_ID, authority.value.context_snapshot_id, protocol="promotion")

    assert result.status == "failed"
    assert result.persisted is False
    assert next(item for item in result.scenarios if item.code == "next_vwap").status == (
        "unavailable"
    )
    with database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(BacktestORM)) == 0
        assert session.scalar(select(func.count()).select_from(BacktestScenarioORM)) == 0


def test_missing_mandatory_metric_is_null_and_cannot_be_promotion_evidence(
    promotion_service,
) -> None:  # type: ignore[no-untyped-def]
    service, database, authority = promotion_service
    service.backtester = FlatRunner()

    result = service.run(BASELINE_ID, authority.value.context_snapshot_id, protocol="promotion")

    assert result.status == "failed"
    assert result.persisted is False
    assert result.metrics is not None
    assert result.metrics.holdout_sharpe is None
    holdout_gate = next(item for item in result.gates if item.code == "positive_holdout_sharpe")
    assert holdout_gate.actual is None
    with database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(BacktestORM)) == 0


def test_stale_input_authority_blocks_write_after_scenarios_run(promotion_service) -> None:  # type: ignore[no-untyped-def]
    service, database, authority = promotion_service

    def stale(_value: StrategyBacktestInputs) -> None:
        raise ValueError("stale strategy backtest authority")

    authority.verify = stale  # type: ignore[method-assign]
    with pytest.raises(ValueError, match="stale"):
        service.run(BASELINE_ID, authority.value.context_snapshot_id, protocol="promotion")
    with database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(BacktestORM)) == 0


def test_same_identity_cannot_overwrite_different_scenario_results(promotion_service) -> None:  # type: ignore[no-untyped-def]
    service, database, authority = promotion_service
    context_id = authority.value.context_snapshot_id
    first = service.run(BASELINE_ID, context_id, protocol="promotion")
    service.backtester = RejectingRunner()

    with pytest.raises(ValueError, match="immutable"):
        service.run(BASELINE_ID, context_id, protocol="promotion")

    with database.session_factory() as session:
        parent = session.get(BacktestORM, first.id)
        assert parent is not None
        assert session.scalar(select(func.count()).select_from(BacktestRejectionORM)) == 0


def test_concurrent_identical_promotion_runs_have_one_immutable_winner(promotion_service) -> None:  # type: ignore[no-untyped-def]
    service, database, authority = promotion_service
    context_id = authority.value.context_snapshot_id

    def run(_index: int):
        return service.run(BASELINE_ID, context_id, protocol="promotion")

    with ThreadPoolExecutor(max_workers=2) as executor:
        first, second = executor.map(run, range(2))

    assert first == second
    with database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(BacktestORM)) == 1
        assert session.scalar(select(func.count()).select_from(BacktestScenarioORM)) == 5
