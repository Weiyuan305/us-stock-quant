from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from inspect import signature
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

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
from us_stock_quant.domain.research_protocol import FACTOR_PROMOTION_V1
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.domain.strategy_backtest import (
    BenchmarkPoint,
    DailyPortfolioPoint,
    StrategyBacktestResult,
    StrategyRejection,
)
from us_stock_quant.domain.strategy_trials import StrategyDsrEvidence
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.factor_research_schema_v0011 import BASELINE_ID
from us_stock_quant.infrastructure.orm import (
    BacktestORM,
    BacktestRejectionORM,
    BacktestScenarioORM,
    BacktestScenarioPartitionORM,
    ResearchContextSnapshotORM,
    StrategyBacktestTrialCompletionORM,
    StrategyBacktestTrialORM,
)
from us_stock_quant.infrastructure.research_repositories import (
    BacktestRepository,
    ResearchUnitOfWork,
)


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

    def reserve_inputs(
        self, strategy_version_id: str, context_snapshot_id: str
    ) -> StrategyBacktestInputs:
        assert strategy_version_id == self.value.strategy_version_id
        assert context_snapshot_id == self.value.context_snapshot_id
        return self.value

    def load_exploration(
        self, strategy_version_id: str, context_snapshot_id: str
    ) -> StrategyBacktestInputs:
        return self.load(strategy_version_id, context_snapshot_id)

    def verify(self, value: StrategyBacktestInputs) -> None:
        self.verify_calls += 1
        if value != self.value:
            raise ValueError("stale strategy backtest authority")

    def verify_exploration(self, value: StrategyBacktestInputs) -> None:
        self.verify(value)


class DeterministicRunner:
    def run(self, *, strategy, factor_scores, evidence, scenario, initial_cash, simulation_bounds):  # type: ignore[no-untyped-def]
        del factor_scores, evidence
        start = simulation_bounds.start_session
        end = simulation_bounds.end_session
        from us_stock_quant.domain.calendar import TradingCalendar

        calendar = TradingCalendar()
        session_values = [start]
        while session_values[-1] < end:
            session_values.append(calendar.next_session(session_values[-1]))
        sessions = tuple(session_values)
        scenario_return = {
            ("next_open", 15.0): 0.12,
            ("next_open", 30.0): 0.09,
            ("next_open", 50.0): 0.05,
            ("next_vwap", 15.0): 0.10,
            ("delayed_open", 15.0): 0.08,
        }[(scenario.execution, scenario.commission_bps)]
        progress = np.linspace(0.0, scenario_return, len(sessions))
        oscillation = np.sin(np.arange(len(sessions))) * 0.002
        navs = tuple(initial_cash * (1 + value) for value in progress + oscillation)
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
        baseline_progress = np.linspace(0.0, 0.01, len(sessions))
        baseline_oscillation = np.sin(np.arange(len(sessions))) * 0.0005
        baseline = tuple(
            initial_cash * (1 + value) for value in baseline_progress + baseline_oscillation
        )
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


def test_strategy_inputs_accept_exact_outer_holdout_embargo(tmp_path: Path) -> None:
    from us_stock_quant.domain.calendar import TradingCalendar

    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    inputs = _inputs(database, "context-outer-holdout", "snapshot-outer-holdout")
    calendar = TradingCalendar()
    future = calendar.future_sessions(
        inputs.development_sessions[-1],
        FACTOR_PROMOTION_V1.purge_sessions + FACTOR_PROMOTION_V1.holdout_sessions,
    )
    holdout = future[FACTOR_PROMOTION_V1.purge_sessions :]
    remap = dict(zip(inputs.holdout_sessions, holdout, strict=True))
    scores = inputs.factor_scores.copy()
    scores["session"] = scores["session"].map(lambda item: remap.get(item, item))
    scores["available_at"] = scores["session"].map(_session_close)

    result = _strategy_backtest_inputs(
        strategy_version_id=inputs.strategy_version_id,
        parent_version_id=inputs.parent_version_id,
        context_snapshot_id=inputs.context_snapshot_id,
        context_checksum=inputs.context_checksum,
        source_snapshot_id=inputs.source_snapshot_id,
        strategy=inputs.strategy,
        factor_scores=scores,
        development_sessions=inputs.development_sessions,
        holdout_sessions=holdout,
        folds=inputs.folds,
        evaluation_ids=inputs.evaluation_ids,
        deflated_sharpe_probability=inputs.deflated_sharpe_probability,
        generation=inputs.generation,
        authority_checksum=inputs.authority_checksum,
    )

    assert result.holdout_sessions == holdout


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
    with database.session_factory() as session:
        trial = session.scalar(select(StrategyBacktestTrialORM))
        assert trial is not None
    assert service.trial_id_for_run(first.id) == trial.id
    assert service.completed_lifecycle_outcome(BASELINE_ID, context_id) == (
        first.id,
        trial.id,
        tuple(gate.state for gate in first.gates),
    )
    assert authority.verify_calls == 4
    with database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(BacktestORM)) == 1
        assert session.scalar(select(func.count()).select_from(BacktestScenarioORM)) == 5


def test_post_holdout_exception_terminalizes_original_trial_and_retry_uses_new_sequence(
    promotion_service,
) -> None:  # type: ignore[no-untyped-def]
    service, database, authority = promotion_service
    original_verify = authority.verify
    calls = 0

    def fail_once(value: StrategyBacktestInputs) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("post-holdout verification failed")
        original_verify(value)

    authority.verify = fail_once  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="post-holdout"):
        service.run(BASELINE_ID, authority.value.context_snapshot_id, protocol="promotion")

    with database.session_factory() as session:
        first_trial = session.scalar(select(StrategyBacktestTrialORM))
        first_completion = session.scalar(select(StrategyBacktestTrialCompletionORM))
        assert first_trial is not None
        assert first_trial.sequence == 1
        assert first_completion is not None
        assert first_completion.trial_id == first_trial.id
        assert (first_completion.status, first_completion.reason_code) == (
            "abandoned",
            "abandoned",
        )

    result = service.run(
        BASELINE_ID,
        authority.value.context_snapshot_id,
        protocol="promotion",
    )

    assert result.status == "completed"
    with database.session_factory() as session:
        trials = tuple(
            session.scalars(
                select(StrategyBacktestTrialORM).order_by(StrategyBacktestTrialORM.sequence)
            ).all()
        )
        completions = tuple(session.scalars(select(StrategyBacktestTrialCompletionORM)).all())
    assert [trial.sequence for trial in trials] == [1, 2]
    assert {row.trial_id: row.status for row in completions} == {
        trials[0].id: "abandoned",
        trials[1].id: "completed",
    }


def test_orphan_partition_artifacts_do_not_block_next_terminal_attempt(
    promotion_service,
) -> None:  # type: ignore[no-untyped-def]
    service, database, authority = promotion_service
    hook_calls = 0

    def fail_once_after_artifacts() -> None:
        nonlocal hook_calls
        hook_calls += 1
        if hook_calls == 1:
            raise RuntimeError("failed after partition artifacts")

    service.final_write_hook = fail_once_after_artifacts
    with pytest.raises(RuntimeError, match="after partition artifacts"):
        service.run(BASELINE_ID, authority.value.context_snapshot_id, protocol="promotion")

    result = service.run(BASELINE_ID, authority.value.context_snapshot_id, protocol="promotion")

    assert result.status == "completed"
    with database.session_factory() as session:
        trials = tuple(
            session.scalars(
                select(StrategyBacktestTrialORM).order_by(StrategyBacktestTrialORM.sequence)
            ).all()
        )
        completions = tuple(session.scalars(select(StrategyBacktestTrialCompletionORM)).all())
        assert session.scalar(select(func.count()).select_from(BacktestORM)) == 1
    assert [trial.sequence for trial in trials] == [1, 2]
    assert {row.trial_id: row.status for row in completions} == {
        trials[0].id: "abandoned",
        trials[1].id: "completed",
    }
    artifact_paths = tuple(service.artifact_root.rglob("*.json"))
    assert len(artifact_paths) == 70
    assert {path.relative_to(service.artifact_root).parts[1] for path in artifact_paths} == {
        trial.id for trial in trials
    }


@pytest.mark.parametrize(
    ("column", "value"),
    (
        ("formal_strategy_content_checksum", "1" * 64),
        ("active_strategy_event_id", "changed-active-event"),
        ("active_strategy_lock_version", 999),
        ("input_checksum", "2" * 64),
        ("evidence_checksum", "3" * 64),
        ("formal_evidence_checksum", "4" * 64),
    ),
)
def test_terminalization_requires_exact_unchanged_durable_reservation(
    promotion_service,
    column: str,
    value: str | int,
) -> None:  # type: ignore[no-untyped-def]
    service, database, authority = promotion_service

    def mutate_reservation_then_fail(_value: StrategyBacktestInputs) -> None:
        if column == "active_strategy_event_id":
            connection = database.engine.raw_connection()
            cursor = connection.cursor()
            try:
                cursor.execute("PRAGMA foreign_keys=OFF")
                cursor.execute("DROP TRIGGER trg_strategy_backtest_trials_update_immutable")
                cursor.execute(
                    f"UPDATE strategy_backtest_trials SET {column}=?",  # noqa: S608
                    (value,),
                )
                connection.commit()
                cursor.execute("PRAGMA foreign_keys=ON")
            finally:
                cursor.close()
                connection.close()
        else:
            with database.engine.begin() as connection:
                connection.exec_driver_sql(
                    "DROP TRIGGER trg_strategy_backtest_trials_update_immutable"
                )
                connection.execute(
                    text(f"UPDATE strategy_backtest_trials SET {column}=:value"),
                    {"value": value},
                )
        raise RuntimeError("post-holdout verification failed")

    authority.verify = mutate_reservation_then_fail  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="post-holdout verification failed"):
        service.run(BASELINE_ID, authority.value.context_snapshot_id, protocol="promotion")

    with database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(StrategyBacktestTrialORM)) == 1
        assert (
            session.scalar(select(func.count()).select_from(StrategyBacktestTrialCompletionORM))
            == 0
        )


def test_terminalization_repository_failure_is_not_hidden(
    promotion_service,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # type: ignore[no-untyped-def]
    service, database, authority = promotion_service

    def fail_verify(_value: StrategyBacktestInputs) -> None:
        raise RuntimeError("post-holdout verification failed")

    def fail_completion(
        _repository: BacktestRepository,
        _record: object,
    ) -> None:
        raise RuntimeError("terminalization database write failed")

    authority.verify = fail_verify  # type: ignore[method-assign]
    monkeypatch.setattr(BacktestRepository, "complete_strategy_trial", fail_completion)

    with pytest.raises(RuntimeError, match="terminalization database write failed"):
        service.run(BASELINE_ID, authority.value.context_snapshot_id, protocol="promotion")

    with database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(StrategyBacktestTrialORM)) == 1
        assert (
            session.scalar(select(func.count()).select_from(StrategyBacktestTrialCompletionORM))
            == 0
        )


@pytest.mark.parametrize("forgery", ("scenario_results", "gates", "dsr"))
def test_success_retry_rejects_self_consistent_but_semantically_forged_completion(
    promotion_service,
    forgery: str,
) -> None:  # type: ignore[no-untyped-def]
    service, database, authority = promotion_service
    service.run(BASELINE_ID, authority.value.context_snapshot_id, protocol="promotion")
    with database.session_factory.begin() as session:
        session.connection().exec_driver_sql(
            "DROP TRIGGER trg_strategy_backtest_trial_completions_update_immutable"
        )
        trial = session.scalar(select(StrategyBacktestTrialORM))
        completion = session.scalar(select(StrategyBacktestTrialCompletionORM))
        assert trial is not None and completion is not None
        if forgery == "scenario_results":
            completion.scenario_results_checksum = "8" * 64
        elif forgery == "gates":
            completion.gates_checksum = "7" * 64
        else:
            completion.dsr_evidence_json = StrategyDsrEvidence.completed(
                (-0.7, -0.6, -0.5, -0.4, -0.3),
                trial_count=trial.sequence,
            ).to_json()
        completion.completion_checksum = canonical_checksum(
            {
                "authority": "northstar-strategy-backtest-trial-completion-v1",
                "trial_id": trial.id,
                "reservation_checksum": trial.reservation_checksum,
                "status": completion.status,
                "reason_code": completion.reason_code,
                "scenario_results_checksum": completion.scenario_results_checksum,
                "gates_checksum": completion.gates_checksum,
                "strategy_content_checksum": completion.strategy_content_checksum,
                "context_checksum": completion.context_checksum,
                "input_checksum": completion.input_checksum,
                "evidence_checksum": completion.evidence_checksum,
                "formal_evidence_checksum": completion.formal_evidence_checksum,
                "dsr_evidence": completion.dsr_evidence_json,
            }
        )

    with pytest.raises(ValueError, match="immutable"):
        service.run(BASELINE_ID, authority.value.context_snapshot_id, protocol="promotion")


@pytest.mark.parametrize(
    "runner_type",
    (None, FlatRunner, PartialRunner),
    ids=("completed", "failed", "unavailable"),
)
def test_retry_rejects_self_consistent_forged_trial_reservation(
    promotion_service,
    runner_type: type[DeterministicRunner] | None,
) -> None:  # type: ignore[no-untyped-def]
    service, database, authority = promotion_service
    if runner_type is not None:
        service.backtester = runner_type()
    service.run(BASELINE_ID, authority.value.context_snapshot_id, protocol="promotion")

    forged_reservation_checksum = "9" * 64
    with database.session_factory.begin() as session:
        session.connection().exec_driver_sql(
            "DROP TRIGGER trg_strategy_backtest_trials_update_immutable"
        )
        session.connection().exec_driver_sql(
            "DROP TRIGGER trg_strategy_backtest_trial_completions_update_immutable"
        )
        trial = session.scalar(select(StrategyBacktestTrialORM))
        completion = session.scalar(select(StrategyBacktestTrialCompletionORM))
        assert trial is not None and completion is not None
        trial.reservation_checksum = forged_reservation_checksum
        completion.completion_checksum = canonical_checksum(
            {
                "authority": "northstar-strategy-backtest-trial-completion-v1",
                "trial_id": trial.id,
                "reservation_checksum": forged_reservation_checksum,
                "status": completion.status,
                "reason_code": completion.reason_code,
                "scenario_results_checksum": completion.scenario_results_checksum,
                "gates_checksum": completion.gates_checksum,
                "strategy_content_checksum": completion.strategy_content_checksum,
                "context_checksum": completion.context_checksum,
                "input_checksum": completion.input_checksum,
                "evidence_checksum": completion.evidence_checksum,
                "formal_evidence_checksum": completion.formal_evidence_checksum,
                "dsr_evidence": completion.dsr_evidence_json,
            }
        )

    with pytest.raises(ValueError, match="immutable|reservation"):
        service.run(BASELINE_ID, authority.value.context_snapshot_id, protocol="promotion")


@pytest.mark.parametrize("reason_code", ("abandoned", "final_authority_changed"))
def test_retryable_terminal_trial_is_validated_before_new_attempt(
    promotion_service,
    reason_code: str,
) -> None:  # type: ignore[no-untyped-def]
    service, database, authority = promotion_service
    original_verify = authority.verify
    verify_calls = 0

    def fail_once(value: StrategyBacktestInputs) -> None:
        nonlocal verify_calls
        verify_calls += 1
        if verify_calls == 1:
            if reason_code == "final_authority_changed":
                raise ValueError("stale strategy backtest authority")
            raise RuntimeError("post-holdout verification failed")
        original_verify(value)

    authority.verify = fail_once  # type: ignore[method-assign]
    with pytest.raises((RuntimeError, ValueError)):
        service.run(BASELINE_ID, authority.value.context_snapshot_id, protocol="promotion")

    forged_reservation_checksum = "9" * 64
    with database.session_factory.begin() as session:
        session.connection().exec_driver_sql(
            "DROP TRIGGER trg_strategy_backtest_trials_update_immutable"
        )
        session.connection().exec_driver_sql(
            "DROP TRIGGER trg_strategy_backtest_trial_completions_update_immutable"
        )
        trial = session.scalar(select(StrategyBacktestTrialORM))
        completion = session.scalar(select(StrategyBacktestTrialCompletionORM))
        assert trial is not None and completion is not None
        assert completion.reason_code == reason_code
        trial.reservation_checksum = forged_reservation_checksum
        completion.completion_checksum = canonical_checksum(
            {
                "authority": "northstar-strategy-backtest-trial-completion-v1",
                "trial_id": trial.id,
                "reservation_checksum": forged_reservation_checksum,
                "status": completion.status,
                "reason_code": completion.reason_code,
                "scenario_results_checksum": completion.scenario_results_checksum,
                "gates_checksum": completion.gates_checksum,
                "strategy_content_checksum": completion.strategy_content_checksum,
                "context_checksum": completion.context_checksum,
                "input_checksum": completion.input_checksum,
                "evidence_checksum": completion.evidence_checksum,
                "formal_evidence_checksum": completion.formal_evidence_checksum,
                "dsr_evidence": completion.dsr_evidence_json,
            }
        )

    with pytest.raises(ValueError, match="reservation"):
        service.run(BASELINE_ID, authority.value.context_snapshot_id, protocol="promotion")
    with database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(StrategyBacktestTrialORM)) == 1


def test_every_scenario_partition_has_distinct_complete_immutable_artifact(
    promotion_service,
) -> None:  # type: ignore[no-untyped-def]
    service, database, authority = promotion_service
    result = service.run(BASELINE_ID, authority.value.context_snapshot_id, protocol="promotion")

    with database.session_factory() as session:
        scenarios = tuple(
            session.scalars(
                select(BacktestScenarioORM).where(BacktestScenarioORM.backtest_id == result.id)
            ).all()
        )
        partitions = tuple(
            session.scalars(
                select(BacktestScenarioPartitionORM)
                .join(BacktestScenarioORM)
                .where(BacktestScenarioORM.backtest_id == result.id)
            ).all()
        )
    assert len(scenarios) == len(PROMOTION_SCENARIOS)
    assert len(partitions) == len(PROMOTION_SCENARIOS) * 7
    assert len({canonical_checksum(row.metrics_json) for row in scenarios}) > 1
    assert len({row.artifact_manifest_json["relative_path"] for row in partitions}) == 35
    assert all(row.candidate_result_json["daily"] for row in partitions)
    assert all(row.formal_result_json["daily"] for row in partitions)
    assert all(
        row.authority_json["formal_strategy_version_id"]
        == authority.value.formal_strategy_version_id
        and row.authority_json["formal_content_checksum"]
        == authority.value.formal_strategy_content_checksum
        and row.authority_json["formal_evidence_checksum"]
        == authority.value.formal_evidence_checksum
        for row in partitions
    )
    assert all(
        (service.artifact_root / row.artifact_manifest_json["relative_path"]).is_file()
        for row in partitions
    )


def test_versioned_parent_equity_and_trades_are_sql_immutable_but_legacy_remains_mutable(
    promotion_service,
) -> None:  # type: ignore[no-untyped-def]
    service, database, authority = promotion_service
    result = service.run(BASELINE_ID, authority.value.context_snapshot_id, protocol="promotion")
    with database.engine.begin() as connection:
        snapshot_id = connection.execute(
            text("SELECT snapshot_id FROM backtests WHERE id=:id"), {"id": result.id}
        ).scalar_one()
        connection.execute(
            text(
                "INSERT INTO backtest_trades "
                "(backtest_id,signal_session,session,ticker,shares,price,cost) "
                "VALUES (:id,'2026-08-17','2026-08-18','AAPL',1,100,1)"
            ),
            {"id": result.id},
        )
        connection.execute(
            text(
                "INSERT INTO backtests "
                "(id,snapshot_id,mode,strategy,strategy_version_id,parameters_json,"
                "metrics_json,checksum,created_at) VALUES "
                "('legacy-test',:snapshot,'live','legacy',NULL,'{}','{}',:checksum,"
                "CURRENT_TIMESTAMP)"
            ),
            {"snapshot": snapshot_id, "checksum": "9" * 64},
        )
        connection.execute(
            text(
                "INSERT INTO backtest_equity "
                "(backtest_id,session,nav,benchmark_nav,drawdown) "
                "VALUES ('legacy-test','2026-08-18',100,100,0)"
            )
        )
    for statement in (
        "UPDATE backtests SET strategy='changed' WHERE id=:id",
        "DELETE FROM backtest_equity WHERE backtest_id=:id",
        "UPDATE backtest_trades SET cost=2 WHERE backtest_id=:id",
    ):
        with (
            database.engine.begin() as connection,
            pytest.raises(IntegrityError, match="immutable"),
        ):
            connection.execute(text(statement), {"id": result.id})
    with database.engine.begin() as connection:
        connection.execute(
            text("UPDATE backtests SET strategy='legacy-changed' WHERE id='legacy-test'")
        )
        connection.execute(text("DELETE FROM backtest_equity WHERE backtest_id='legacy-test'"))
        connection.execute(text("DELETE FROM backtests WHERE id='legacy-test'"))


@pytest.mark.parametrize(
    "corruption",
    (
        "parent",
        "scenario",
        "partition",
        "equity",
        "trade",
        "rejection",
        "artifact",
        "completion",
        "completion_missing",
    ),
)
def test_retry_rejects_every_missing_or_corrupt_evidence_layer(
    promotion_service,
    corruption: str,
) -> None:  # type: ignore[no-untyped-def]
    service, database, authority = promotion_service
    first = service.run(BASELINE_ID, authority.value.context_snapshot_id, protocol="promotion")
    with database.engine.begin() as connection:
        scenario_id = connection.execute(
            text(
                "SELECT id FROM backtest_scenarios WHERE backtest_id=:backtest_id "
                "ORDER BY id LIMIT 1"
            ),
            {"backtest_id": first.id},
        ).scalar_one()
        if corruption == "parent":
            connection.exec_driver_sql("DROP TRIGGER trg_backtests_update_versioned_immutable")
            connection.execute(
                text("UPDATE backtests SET checksum=:checksum WHERE id=:id"),
                {"checksum": "f" * 64, "id": first.id},
            )
        elif corruption == "scenario":
            connection.exec_driver_sql("DROP TRIGGER trg_backtest_scenarios_update_immutable")
            connection.execute(
                text("UPDATE backtest_scenarios SET checksum=:checksum WHERE id=:id"),
                {"checksum": "f" * 64, "id": scenario_id},
            )
        elif corruption == "partition":
            connection.exec_driver_sql(
                "DROP TRIGGER trg_backtest_scenario_partitions_delete_immutable"
            )
            connection.execute(
                text(
                    "DELETE FROM backtest_scenario_partitions WHERE id=(SELECT id FROM "
                    "backtest_scenario_partitions ORDER BY id LIMIT 1)"
                )
            )
        elif corruption == "equity":
            connection.exec_driver_sql(
                "DROP TRIGGER trg_backtest_equity_delete_versioned_immutable"
            )
            connection.execute(
                text(
                    "DELETE FROM backtest_equity WHERE id=(SELECT id FROM backtest_equity "
                    "WHERE backtest_id=:id ORDER BY id LIMIT 1)"
                ),
                {"id": first.id},
            )
        elif corruption == "trade":
            connection.execute(
                text(
                    "INSERT INTO backtest_trades "
                    "(backtest_id,signal_session,session,ticker,shares,price,cost) "
                    "VALUES (:id,'2026-08-17','2026-08-18','AAPL',1,100,1)"
                ),
                {"id": first.id},
            )
        elif corruption == "rejection":
            connection.execute(
                text(
                    "INSERT INTO backtest_rejections "
                    "(id,scenario_id,signal_session,execution_session,ticker,action,"
                    "requested_shares,reason_code,details_json,created_at) VALUES "
                    "('corrupt-rejection',:scenario_id,'2026-08-17','2026-08-18','AAPL',"
                    "'buy',1,'unknown_symbol',:details,CURRENT_TIMESTAMP)"
                ),
                {"scenario_id": scenario_id, "details": '{"requested_shares":1}'},
            )
        elif corruption == "artifact":
            relative = connection.execute(
                text(
                    "SELECT artifact_manifest_json FROM backtest_scenario_partitions "
                    "ORDER BY id LIMIT 1"
                )
            ).scalar_one()
            import json

            manifest = json.loads(relative)
            (service.artifact_root / manifest["relative_path"]).unlink()
        elif corruption == "completion":
            connection.exec_driver_sql(
                "DROP TRIGGER trg_strategy_backtest_trial_completions_update_immutable"
            )
            connection.execute(
                text(
                    "UPDATE strategy_backtest_trial_completions SET completion_checksum=:checksum"
                ),
                {"checksum": "f" * 64},
            )
        elif corruption == "completion_missing":
            connection.exec_driver_sql(
                "DROP TRIGGER trg_strategy_backtest_trial_completions_delete_immutable"
            )
            connection.execute(text("DELETE FROM strategy_backtest_trial_completions"))

    with pytest.raises(ValueError, match="immutable|artifact"):
        service.run(BASELINE_ID, authority.value.context_snapshot_id, protocol="promotion")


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


def test_promotion_reserves_durably_before_full_inputs_or_evidence_are_loaded(
    promotion_service,
) -> None:  # type: ignore[no-untyped-def]
    service, database, authority = promotion_service
    repository = service.evidence_repository

    class OrderedAuthority(FixedInputAuthority):
        def reserve_inputs(self, strategy_version_id: str, context_snapshot_id: str):  # type: ignore[no-untyped-def]
            assert strategy_version_id == self.value.strategy_version_id
            assert context_snapshot_id == self.value.context_snapshot_id
            return self.value

        def load(self, strategy_version_id: str, context_snapshot_id: str):  # type: ignore[no-untyped-def]
            with database.session_factory() as session:
                assert session.query(StrategyBacktestTrialORM).count() == 1
            return super().load(strategy_version_id, context_snapshot_id)

    class OrderedEvidence:
        def load(self, context_snapshot_id: str):  # type: ignore[no-untyped-def]
            with database.session_factory() as session:
                assert session.query(StrategyBacktestTrialORM).count() == 1
            return repository.load(context_snapshot_id)

    service.input_authority = OrderedAuthority(authority.value)
    service.evidence_repository = OrderedEvidence()
    service.run(BASELINE_ID, authority.value.context_snapshot_id, protocol="promotion")


def test_exploration_uses_only_development_redacted_authority_views(
    promotion_service,
) -> None:  # type: ignore[no-untyped-def]
    service, _database, authority = promotion_service
    repository = service.evidence_repository

    class RedactedAuthority(FixedInputAuthority):
        def load(self, *_args, **_kwargs):  # type: ignore[no-untyped-def]
            raise AssertionError("full holdout inputs were materialized")

        def load_exploration(self, strategy_version_id: str, context_snapshot_id: str):  # type: ignore[no-untyped-def]
            return super().load(strategy_version_id, context_snapshot_id)

    class RedactedEvidence:
        def load(self, *_args, **_kwargs):  # type: ignore[no-untyped-def]
            raise AssertionError("full holdout evidence was materialized")

        def load_exploration(self, context_snapshot_id: str):
            return repository.load(context_snapshot_id)

    service.input_authority = RedactedAuthority(authority.value)
    service.evidence_repository = RedactedEvidence()
    service.run(BASELINE_ID, authority.value.context_snapshot_id, protocol="exploration")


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

    class RecordingPartialRunner(PartialRunner):
        def __init__(self) -> None:
            self.calls = 0

        def run(self, **kwargs):  # type: ignore[no-untyped-def]
            self.calls += 1
            return super().run(**kwargs)

    runner = RecordingPartialRunner()
    service.backtester = runner

    result = service.run(BASELINE_ID, authority.value.context_snapshot_id, protocol="promotion")

    assert result.status == "failed"
    assert result.persisted is False
    assert next(item for item in result.scenarios if item.code == "next_vwap").status == (
        "unavailable"
    )
    assert runner.calls == len(PROMOTION_SCENARIOS) * 7 * 2
    with database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(BacktestORM)) == 0
        assert session.scalar(select(func.count()).select_from(BacktestScenarioORM)) == 0
        assert session.scalar(select(func.count()).select_from(BacktestScenarioPartitionORM)) == 35
        assert (
            session.scalar(select(func.count()).select_from(StrategyBacktestTrialCompletionORM))
            == 1
        )


@pytest.mark.parametrize("corruption", ("partition", "completion", "artifact"))
def test_unavailable_retry_rejects_corrupt_trial_owned_evidence(
    promotion_service,
    corruption: str,
) -> None:  # type: ignore[no-untyped-def]
    service, database, authority = promotion_service
    service.backtester = PartialRunner()
    service.run(BASELINE_ID, authority.value.context_snapshot_id, protocol="promotion")
    with database.engine.begin() as connection:
        if corruption == "partition":
            connection.exec_driver_sql(
                "DROP TRIGGER trg_backtest_scenario_partitions_update_immutable"
            )
            connection.execute(
                text(
                    "UPDATE backtest_scenario_partitions SET checksum=:checksum "
                    "WHERE id=(SELECT id FROM backtest_scenario_partitions ORDER BY id LIMIT 1)"
                ),
                {"checksum": "f" * 64},
            )
        elif corruption == "completion":
            connection.exec_driver_sql(
                "DROP TRIGGER trg_strategy_backtest_trial_completions_delete_immutable"
            )
            connection.execute(text("DELETE FROM strategy_backtest_trial_completions"))
        else:
            import json

            manifest = json.loads(
                connection.execute(
                    text(
                        "SELECT artifact_manifest_json FROM backtest_scenario_partitions "
                        "ORDER BY id LIMIT 1"
                    )
                ).scalar_one()
            )
            (service.artifact_root / manifest["relative_path"]).unlink()

    with pytest.raises(ValueError, match="immutable|artifact|completion"):
        service.run(BASELINE_ID, authority.value.context_snapshot_id, protocol="promotion")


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
        completion = session.scalar(select(StrategyBacktestTrialCompletionORM))
        assert completion is not None
        assert (completion.status, completion.reason_code) == (
            "failed",
            "final_authority_changed",
        )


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


def test_candidate_and_formal_are_both_executed_for_every_scenario_partition(
    promotion_service,
) -> None:  # type: ignore[no-untyped-def]
    service, _database, authority = promotion_service

    class RecordingRunner(DeterministicRunner):
        def __init__(self) -> None:
            self.calls: list[tuple[object, object, object]] = []

        def run(self, **kwargs):  # type: ignore[no-untyped-def]
            self.calls.append(
                (
                    kwargs["strategy"],
                    kwargs["scenario"],
                    kwargs["simulation_bounds"],
                )
            )
            return super().run(**kwargs)

    runner = RecordingRunner()
    service.backtester = runner

    service.run(BASELINE_ID, authority.value.context_snapshot_id, protocol="promotion")

    assert len(runner.calls) == len(PROMOTION_SCENARIOS) * 7 * 2
    for candidate, formal in zip(runner.calls[::2], runner.calls[1::2], strict=True):
        assert candidate[1:] == formal[1:]


def test_final_transaction_rehashes_repository_artifacts_before_any_parent_or_child_insert(
    tmp_path: Path,
) -> None:
    from us_stock_quant.application.strategy_backtests import StrategyBacktestService

    sessions = _sessions()
    persisted = _persist_task4_context(
        tmp_path,
        evidence_start=sessions[0],
        evidence_end=sessions[-1],
        complete_backtest_evidence=True,
    )
    with persisted.database.session_factory() as session:
        context = session.get(ResearchContextSnapshotORM, persisted.context_id)
    assert context is not None
    authority = FixedInputAuthority(
        _inputs(
            persisted.database,
            persisted.context_id,
            "snapshot-live-task4",
            context_checksum=context.checksum,
        )
    )
    service = StrategyBacktestService(
        persisted.database,
        authority,
        _repository(persisted),
        backtester=DeterministicRunner(),
        clock=lambda: datetime(2026, 8, 19, 12, tzinfo=UTC),
    )
    service.final_write_hook = lambda: persisted.first_asset_path.write_text(  # type: ignore[attr-defined]
        "mutated after compute\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="stale|checksum|artifact"):
        service.run(BASELINE_ID, persisted.context_id, protocol="promotion")

    with persisted.database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(BacktestORM)) == 0
        assert session.scalar(select(func.count()).select_from(BacktestScenarioORM)) == 0
        assert session.scalar(select(func.count()).select_from(BacktestRejectionORM)) == 0


@pytest.mark.parametrize(
    "field",
    ("formal_strategy_content_checksum", "formal_evidence_checksum"),
)
def test_final_transaction_rechecks_formal_version_and_evidence_authority(
    promotion_service,
    field: str,
) -> None:  # type: ignore[no-untyped-def]
    service, database, authority = promotion_service
    expected = {"value": getattr(authority.value, field)}

    def verify(value: StrategyBacktestInputs) -> None:
        if getattr(value, field) != expected["value"]:
            raise ValueError("stale formal strategy backtest authority")

    authority.verify = verify  # type: ignore[method-assign]

    def mutate_formal_authority() -> None:
        expected["value"] = "f" * 64

    service.final_write_hook = mutate_formal_authority
    with pytest.raises(ValueError, match="stale"):
        service.run(BASELINE_ID, authority.value.context_snapshot_id, protocol="promotion")
    with database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(BacktestORM)) == 0
        assert session.scalar(select(func.count()).select_from(BacktestScenarioORM)) == 0
        assert session.scalar(select(func.count()).select_from(BacktestScenarioPartitionORM)) == 0


def test_final_transaction_rechecks_durable_trial_reservation_authority(
    promotion_service,
) -> None:  # type: ignore[no-untyped-def]
    service, database, authority = promotion_service

    def mutate_trial() -> None:
        with database.engine.begin() as connection:
            connection.exec_driver_sql("DROP TRIGGER trg_strategy_backtest_trials_update_immutable")
            connection.execute(
                text("UPDATE strategy_backtest_trials SET reservation_checksum=:checksum"),
                {"checksum": "f" * 64},
            )

    service.final_write_hook = mutate_trial
    with pytest.raises(ValueError, match="trial reservation authority"):
        service.run(BASELINE_ID, authority.value.context_snapshot_id, protocol="promotion")
    with database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(StrategyBacktestTrialORM)) == 1
        assert session.scalar(select(func.count()).select_from(BacktestORM)) == 0
        assert session.scalar(select(func.count()).select_from(BacktestScenarioORM)) == 0
        assert session.scalar(select(func.count()).select_from(BacktestScenarioPartitionORM)) == 0


def test_final_transaction_rechecks_current_live_active_pointer(
    promotion_service,
) -> None:  # type: ignore[no-untyped-def]
    service, database, authority = promotion_service

    def mutate_active_pointer() -> None:
        with database.engine.begin() as connection:
            connection.exec_driver_sql("DROP TRIGGER trg_active_strategy_update_consistency")
            connection.execute(
                text("UPDATE active_strategy SET lock_version=lock_version + 1 WHERE mode='live'")
            )

    service.final_write_hook = mutate_active_pointer
    with pytest.raises(ValueError, match="LIVE formal"):
        service.run(BASELINE_ID, authority.value.context_snapshot_id, protocol="promotion")
    with database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(BacktestORM)) == 0
        assert session.scalar(select(func.count()).select_from(BacktestScenarioORM)) == 0
        assert session.scalar(select(func.count()).select_from(BacktestScenarioPartitionORM)) == 0
