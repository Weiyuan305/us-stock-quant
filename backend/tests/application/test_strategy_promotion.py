from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from sqlalchemy import func, select, update

from tests.application.test_strategy_backtests import (
    DeterministicRunner,
    FixedInputAuthority,
    _session_close,
    _sessions,
)
from tests.infrastructure.test_backtest_evidence import _persist_task4_context, _repository
from us_stock_quant.application.strategy_backtests import (
    StrategyBacktestService,
    _strategy_backtest_inputs,
)
from us_stock_quant.application.strategy_promotion import PromotionError, PromotionService
from us_stock_quant.domain.capital_readiness import (
    CapitalReferenceInputs,
    assess_capital_readiness,
)
from us_stock_quant.domain.factor_judge import purged_walk_forward
from us_stock_quant.domain.research_protocol import (
    StrategyFactor,
    StrategyRecipe,
    canonical_strategy_content_checksum,
    canonical_strategy_id,
)
from us_stock_quant.domain.signals import DataMode, canonical_checksum
from us_stock_quant.domain.strategy_backtest import (
    BenchmarkPoint,
    DailyPortfolioPoint,
    StrategyBacktestResult,
)
from us_stock_quant.infrastructure.factor_research_schema_v0011 import BASELINE_ID
from us_stock_quant.infrastructure.orm import (
    CapitalReadinessAssessmentORM,
    DataSnapshotORM,
    PortfolioORM,
    PositionORM,
    SignalBatchORM,
    StrategyActivationORM,
    StrategyVersionEventORM,
)
from us_stock_quant.infrastructure.research_repositories import (
    FactorRepository,
    ResearchUnitOfWork,
    StrategyVersionEventRecord,
    StrategyVersionFactorRecord,
    StrategyVersionRecord,
)


class _TickClock:
    def __init__(self) -> None:
        self.value = datetime(2026, 8, 19, 13, tzinfo=UTC)

    def __call__(self) -> datetime:
        current = self.value
        self.value += timedelta(seconds=1)
        return current


class _QualifiedRunner(DeterministicRunner):
    def run(self, **kwargs):  # type: ignore[no-untyped-def]
        result = super().run(**kwargs)
        strategy = kwargs["strategy"]
        if strategy.target_size != 20:
            return result
        sessions = tuple(point.session for point in result.daily)
        progress = np.linspace(0.0, 0.01, len(sessions))
        oscillation = np.sin(np.arange(len(sessions))) * 0.0005
        navs = tuple(kwargs["initial_cash"] * (1 + progress + oscillation))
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
        benchmarks = tuple(
            (
                name,
                tuple(
                    BenchmarkPoint(session, nav, "valued", None)
                    for session, nav in zip(sessions, navs, strict=True)
                ),
            )
            for name in ("QQQ", "SPY", "formal_strategy")
        )
        return StrategyBacktestResult.create(
            strategy=strategy,
            scenario=kwargs["scenario"],
            daily=daily,
            trades=(),
            rejections=(),
            benchmarks=benchmarks,
            input_checksum=result.input_checksum,
        )


def _candidate(database, context_id: str, snapshot_id: str, context_checksum: str):  # type: ignore[no-untyped-def]
    with ResearchUnitOfWork(database) as unit:
        baseline = unit.strategies.get_detail(BASELINE_ID)
    assert baseline is not None
    factors = baseline.domain.factors
    assert len(factors) == 2
    recipe = StrategyRecipe.create(
        factors=(
            StrategyFactor(factors[0].factor_version_id, 0.45, factors[0].direction),
            StrategyFactor(factors[1].factor_version_id, 0.55, factors[1].direction),
        ),
        target_size=15,
        rebalance_rule="weekly",
        hard_risk_policy_id="northstar-hard-risk-v1",
    )
    candidate_id = canonical_strategy_id(BASELINE_ID, recipe)
    created_at = datetime(2026, 8, 19, 11, tzinfo=UTC)
    with ResearchUnitOfWork(database) as unit:
        unit.strategies.add_version(
            StrategyVersionRecord(
                id=candidate_id,
                parent_version_id=BASELINE_ID,
                target_size=recipe.target_size,
                rebalance_rule=recipe.rebalance_rule,
                hard_risk_policy_id=recipe.hard_risk_policy_id,
                created_by_run_id=None,
                content_checksum=canonical_strategy_content_checksum(recipe),
                created_at=created_at,
            ),
            tuple(
                StrategyVersionFactorRecord(
                    id=None,
                    strategy_version_id=candidate_id,
                    factor_version_id=factor.factor_version_id,
                    weight=factor.weight,
                    direction=factor.direction,
                    transform_json={"operator": "identity"},
                    missing_policy_json={"missing": None},
                )
                for factor in recipe.factors
            ),
        )
        unit.commit()
    sessions = _sessions()
    scores = pd.DataFrame(
        [
            {
                "session": session,
                "ticker": ticker,
                "available_at": _session_close(session),
                **{factor.factor_version_id: float(index) for factor in recipe.factors},
            }
            for session in sessions
            for index, ticker in enumerate(tuple("ABCDE"), start=1)
        ]
    )
    development = sessions[:-252]
    inputs = _strategy_backtest_inputs(
        strategy_version_id=candidate_id,
        parent_version_id=BASELINE_ID,
        context_snapshot_id=context_id,
        context_checksum=context_checksum,
        source_snapshot_id=snapshot_id,
        strategy=recipe,
        factor_scores=scores,
        development_sessions=development,
        holdout_sessions=sessions[-252:],
        folds=purged_walk_forward(development, horizon=60, folds=5, purge=60, embargo=20),
        evaluation_ids=("evaluation-momentum", "evaluation-risk"),
        deflated_sharpe_probability=0.99,
        generation=1,
        authority_checksum="b" * 64,
        formal_strategy_version_id=BASELINE_ID,
        formal_strategy_content_checksum=baseline.version.content_checksum,
        formal_strategy=baseline.domain,
        formal_factor_scores=scores,
        formal_evidence_checksum="c" * 64,
    )
    return candidate_id, inputs


def _build_promotion_fixture(
    tmp_path: Path,
    runner,  # type: ignore[no-untyped-def]
    *,
    capital_ready: bool = True,
):  # type: ignore[no-untyped-def]
    sessions = _sessions()
    persisted = _persist_task4_context(
        tmp_path,
        evidence_start=sessions[0],
        evidence_end=sessions[-1],
        complete_backtest_evidence=True,
    )
    database = persisted.database
    context_id = persisted.context_id
    from us_stock_quant.infrastructure.orm import ResearchContextSnapshotORM

    with database.session_factory() as session:
        context = session.get(ResearchContextSnapshotORM, context_id)
    assert context is not None
    candidate_id, inputs = _candidate(
        database,
        context_id,
        "snapshot-live-task4",
        context.checksum,
    )
    authority = FixedInputAuthority(inputs)
    backtests = StrategyBacktestService(
        database,
        authority,
        _repository(persisted),
        backtester=runner,
        clock=lambda: datetime(2026, 8, 19, 12, tzinfo=UTC),
    )
    result = backtests.run(candidate_id, context_id, protocol="promotion")
    assert result.persisted is True
    _add_capital_assessment(database, candidate_id, context_id, ready=capital_ready)
    clock = _TickClock()
    service = PromotionService(database, clock=clock, actor_id="local-user")
    return service, database, candidate_id, clock, result


def _add_capital_assessment(
    database,  # type: ignore[no-untyped-def]
    strategy_version_id: str,
    context_snapshot_id: str,
    *,
    ready: bool,
) -> None:
    inputs = CapitalReferenceInputs(
        mode="live",
        historical_promotion_passed=True,
        authoritative_data_complete=True,
        qlib_baselines_completed=True,
        qlib_incremental_rank_ic=0.02,
        qlib_seed_runs=20,
        dsr_probability=0.99,
        pbo_probability=0.10,
        execution_calibration_complete=True,
        stress_tests_passed=True,
        rebalance_rule="weekly",
        shadow_observations=52 if ready else 51,
        shadow_sessions=252 if ready else 251,
        shadow_tracking_error=0.01,
        unresolved_warnings=(),
    )
    assessment = assess_capital_readiness(inputs)
    inputs_json = {"policy_inputs": inputs.to_json()}
    assessment_json = assessment.to_json()
    checksum = canonical_checksum(
        {
            "authority": "capital-reference-assessment-v1",
            "strategy_version_id": strategy_version_id,
            "context_snapshot_id": context_snapshot_id,
            "qlib_run_id": None,
            "inputs": inputs_json,
            "assessment": assessment_json,
        }
    )
    with database.session_factory.begin() as session:
        session.add(
            CapitalReadinessAssessmentORM(
                id=f"capital-{checksum[:24]}",
                strategy_version_id=strategy_version_id,
                context_snapshot_id=context_snapshot_id,
                qlib_run_id=None,
                policy_version=assessment.policy_version,
                state=assessment.state,
                ready=assessment.ready,
                inputs_json=inputs_json,
                gates_json=[gate.to_json() for gate in assessment.gates],
                checksum=checksum,
                created_at=datetime(2026, 8, 19, 12, 30, tzinfo=UTC),
            )
        )


@pytest.fixture
def promotion_fixture(tmp_path: Path):  # type: ignore[no-untyped-def]
    service, database, candidate_id, clock, result = _build_promotion_fixture(
        tmp_path, _QualifiedRunner()
    )
    assert all(gate.state == "passed" for gate in result.gates)
    return service, database, candidate_id, clock


def test_approval_creates_pending_without_changing_active_pointer(promotion_fixture) -> None:  # type: ignore[no-untyped-def]
    service, database, candidate_id, _clock = promotion_fixture
    before = service.active_strategy()

    activation = service.request_activation(
        candidate_id,
        warnings=(),
        note="Activate after refresh",
        idempotency_key="request-activation-1",
    )

    assert activation.state == "pending"
    assert activation.strategy_version_id == candidate_id
    assert activation.replaced_strategy_version_id == BASELINE_ID
    assert service.active_strategy() == before
    with database.session_factory() as session:
        event = session.get(StrategyVersionEventORM, activation.request_event_id)
        assert event is not None
        assert event.event_type == "activation_requested"
        assert event.payload_json == {}


def test_passing_backtest_cannot_activate_before_hard_shadow_minimum(tmp_path: Path) -> None:
    service, _database, candidate_id, _clock, _result = _build_promotion_fixture(
        tmp_path,
        _QualifiedRunner(),
        capital_ready=False,
    )

    with pytest.raises(PromotionError) as captured:
        service.request_activation(
            candidate_id,
            warnings=(),
            note="Wait for the full shadow record",
            idempotency_key="request-shadow-incomplete",
        )

    assert captured.value.failure.code == "shadow_evidence_incomplete"


def test_failed_fixed_gate_blocks_even_with_warning_acknowledgement(tmp_path: Path) -> None:
    service, database, candidate_id, _clock, result = _build_promotion_fixture(
        tmp_path, DeterministicRunner()
    )
    assert any(gate.state == "failed" for gate in result.gates)

    with pytest.raises(PromotionError) as captured:
        service.request_activation(
            candidate_id,
            warnings=("optional_provider_coverage",),
            note="I understand",
            idempotency_key="request-gate-failure",
        )

    assert captured.value.failure.code == "judge_gate_failed"
    assert str(captured.value) == "Promotion gate validation failed."
    with database.session_factory() as session:
        assert (
            session.scalar(
                select(func.count())
                .select_from(StrategyActivationORM)
                .where(StrategyActivationORM.state == "pending")
            )
            == 0
        )


def test_diff_contains_factor_weight_target_rebalance_holdings_and_cash(
    promotion_fixture,
) -> None:  # type: ignore[no-untyped-def]
    service, _database, candidate_id, _clock = promotion_fixture

    difference = service.diff(candidate_id)

    assert difference.formal_strategy_version_id == BASELINE_ID
    assert difference.candidate_strategy_version_id == candidate_id
    assert len(difference.factor_changes) == 2
    assert any(
        change.formal_weight != change.candidate_weight for change in difference.factor_changes
    )
    assert difference.target_size == (20, 15)
    assert difference.rebalance_rule == ("monthly", "weekly")
    assert difference.holdings.formal == ()
    assert difference.holdings.candidate == ()
    assert difference.cash.formal > 1_000_000.0
    assert difference.cash.candidate > difference.cash.formal


def test_duplicate_activation_request_is_exactly_idempotent(promotion_fixture) -> None:  # type: ignore[no-untyped-def]
    service, database, candidate_id, _clock = promotion_fixture
    request = {
        "warnings": (),
        "note": "Activate after refresh",
        "idempotency_key": "request-activation-duplicate",
    }

    first = service.request_activation(candidate_id, **request)
    second = service.request_activation(candidate_id, **request)

    assert first == second
    with database.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(StrategyActivationORM)) == 2
        assert (
            session.scalar(
                select(func.count())
                .select_from(StrategyVersionEventORM)
                .where(StrategyVersionEventORM.event_type == "activation_requested")
            )
            == 1
        )


def test_concurrent_pending_request_has_one_winner(promotion_fixture) -> None:  # type: ignore[no-untyped-def]
    service, database, candidate_id, _clock = promotion_fixture

    def submit(key: str):
        try:
            return service.request_activation(
                candidate_id,
                warnings=(),
                note="Activate after refresh",
                idempotency_key=key,
            )
        except PromotionError as error:
            return error.failure.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = tuple(pool.map(submit, ("request-race-one", "request-race-two")))

    assert sum(not isinstance(item, str) for item in results) == 1
    assert results.count("activation_conflict") == 1
    with database.session_factory() as session:
        assert (
            session.scalar(
                select(func.count())
                .select_from(StrategyActivationORM)
                .where(StrategyActivationORM.state == "pending")
            )
            == 1
        )
        assert (
            session.scalar(
                select(func.count())
                .select_from(StrategyVersionEventORM)
                .where(StrategyVersionEventORM.event_type == "activation_requested")
            )
            == 1
        )


def test_request_revalidates_exact_active_pointer_and_trial_authority(promotion_fixture) -> None:  # type: ignore[no-untyped-def]
    service, database, candidate_id, _clock = promotion_fixture
    with database.engine.begin() as connection:
        connection.exec_driver_sql("DROP TRIGGER trg_active_strategy_update_consistency")
        connection.exec_driver_sql(
            "UPDATE active_strategy SET lock_version=lock_version+1 WHERE mode='live'"
        )

    with pytest.raises(PromotionError) as captured:
        service.request_activation(
            candidate_id,
            warnings=(),
            note="Activate after refresh",
            idempotency_key="request-stale-pointer",
        )

    assert captured.value.failure.code == "stale_evidence"
    with database.session_factory() as session:
        assert (
            session.scalar(
                select(func.count())
                .select_from(StrategyActivationORM)
                .where(StrategyActivationORM.state == "pending")
            )
            == 0
        )


def test_request_revalidates_bound_context_checksum(promotion_fixture) -> None:  # type: ignore[no-untyped-def]
    service, database, candidate_id, _clock = promotion_fixture
    with database.engine.begin() as connection:
        connection.exec_driver_sql("DROP TRIGGER trg_research_context_snapshots_update_immutable")
        connection.exec_driver_sql(
            "UPDATE research_context_snapshots SET checksum=:checksum",
            {"checksum": "f" * 64},
        )

    with pytest.raises(PromotionError) as captured:
        service.request_activation(
            candidate_id,
            warnings=(),
            note="Activate after refresh",
            idempotency_key="request-stale-context",
        )

    assert captured.value.failure.code == "stale_evidence"


def test_required_warning_must_be_acknowledged_exactly(
    promotion_fixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # type: ignore[no-untyped-def]
    service, _database, candidate_id, _clock = promotion_fixture
    monkeypatch.setattr(
        PromotionService,
        "_required_warnings",
        staticmethod(lambda _unit, _candidate: ("optional_provider_coverage",)),
    )

    with pytest.raises(ValueError, match="warning acknowledgements"):
        service.request_activation(
            candidate_id,
            warnings=(),
            note="Reviewed",
            idempotency_key="request-missing-warning",
        )
    accepted = service.request_activation(
        candidate_id,
        warnings=("optional_provider_coverage",),
        note="Reviewed",
        idempotency_key="request-acknowledged-warning",
    )

    assert accepted.warnings_json == ("optional_provider_coverage",)


@pytest.mark.parametrize(
    ("warnings", "note", "key"),
    (
        (("unknown-warning",), "Reviewed", "request-invalid-warning"),
        ((), "", "request-empty-note"),
        ((), "x" * 1001, "request-long-note"),
        ((), "api_key=must-not-survive", "request-secret-note"),
        ((), "Reviewed", "api_key:must-not-survive"),
        ((), "Reviewed", "short"),
    ),
)
def test_activation_request_rejects_unsafe_or_noncanonical_user_input(
    promotion_fixture,
    warnings: tuple[str, ...],
    note: str,
    key: str,
) -> None:  # type: ignore[no-untyped-def]
    service, _database, candidate_id, _clock = promotion_fixture

    with pytest.raises(ValueError):
        service.request_activation(
            candidate_id,
            warnings=warnings,
            note=note,
            idempotency_key=key,
        )


def _activate_pending(service, database, activation, clock: _TickClock) -> None:  # type: ignore[no-untyped-def]
    with database.session_factory.begin() as session:
        snapshot = session.scalar(
            select(DataSnapshotORM)
            .where(DataSnapshotORM.mode == "live")
            .order_by(DataSnapshotORM.created_at.desc())
        )
        assert snapshot is not None
        batch_id = canonical_checksum({"activation": activation.id, "batch": 1})
        session.add(
            SignalBatchORM(
                id=batch_id,
                batch_key=batch_id,
                strategy="factor-promotion-v1",
                strategy_version_id=activation.strategy_version_id,
                session=snapshot.latest_session,
                snapshot_id=snapshot.id,
                mode="live",
                parameters_checksum="d" * 64,
                created_at=clock(),
            )
        )
        session.flush()
        session.execute(
            update(StrategyActivationORM)
            .where(StrategyActivationORM.id == activation.id)
            .values(
                state="activated",
                effective_snapshot_id=snapshot.id,
                effective_signal_batch_id=batch_id,
                activated_at=clock(),
            )
        )
    event_id = canonical_checksum({"activation": activation.id, "outcome": "activated"})
    with ResearchUnitOfWork(database, clock=clock) as unit:
        event = unit.activations.add_event(
            StrategyVersionEventRecord(
                id=event_id,
                strategy_version_id=activation.strategy_version_id,
                mode=DataMode.LIVE,
                event_type="activated",
                actor_type="system",
                actor_id=None,
                payload_json={
                    "activation_id": activation.id,
                    "effective_snapshot_id": snapshot.id,
                    "effective_signal_batch_id": batch_id,
                },
                idempotency_key=f"outcome-{event_id}",
                created_at=clock(),
            )
        )
        active = unit.activations.get_active(DataMode.LIVE)
        assert active is not None
        assert unit.activations.compare_and_set_active(
            DataMode.LIVE,
            expected_version=active.lock_version,
            strategy_version_id=activation.strategy_version_id,
            event_id=event.id,
        )
        unit.commit()


def test_rollback_targets_exact_replaced_formal_version_and_keeps_history(
    promotion_fixture,
) -> None:  # type: ignore[no-untyped-def]
    service, database, candidate_id, clock = promotion_fixture
    activation = service.request_activation(
        candidate_id,
        warnings=(),
        note="Activate after refresh",
        idempotency_key="request-for-rollback",
    )
    historical = activation
    with pytest.raises(PromotionError) as premature:
        service.request_rollback(
            activation.id,
            note="Cannot roll back an unpublished request",
            idempotency_key="request-premature-rollback",
        )
    assert premature.value.failure.code == "activation_conflict"
    _activate_pending(service, database, activation, clock)

    rollback = service.request_rollback(
        activation.id,
        note="Restore the exact prior formal version",
        idempotency_key="request-rollback-1",
    )
    duplicate = service.request_rollback(
        activation.id,
        note="Restore the exact prior formal version",
        idempotency_key="request-rollback-1",
    )

    assert duplicate == rollback
    assert rollback.state == "pending"
    assert rollback.strategy_version_id == BASELINE_ID
    assert rollback.replaced_strategy_version_id == candidate_id
    assert rollback.rollback_of_activation_id == activation.id
    assert service.active_strategy().strategy_version_id == candidate_id
    with ResearchUnitOfWork(database) as unit:
        stored_historical = unit.activations.get_activation(activation.id)
        event = unit.activations.get_event(rollback.request_event_id or "")
    assert stored_historical is not None
    assert stored_historical.id == historical.id
    assert stored_historical.note == historical.note
    assert stored_historical.state == "activated"
    assert event is not None
    assert event.event_type == "rollback_requested"
    assert event.payload_json == {"rollback_of_activation_id": activation.id}


def test_overview_and_details_derive_status_without_mutating_versions(promotion_fixture) -> None:  # type: ignore[no-untyped-def]
    service, database, candidate_id, _clock = promotion_fixture
    before = service.strategy_detail(candidate_id)
    activation = service.request_activation(
        candidate_id,
        warnings=(),
        note="Activate after refresh",
        idempotency_key="request-status-derived",
    )

    overview = service.overview()
    after = service.strategy_detail(candidate_id)

    assert overview.active_strategy.strategy_version_id == BASELINE_ID
    assert overview.active_activation_id == "activation-price-baseline-v2-bootstrap"
    assert overview.rollback_eligible is False
    assert overview.pending_activation == activation
    assert after.status == "pending"
    assert before.detail.version == after.detail.version
    with database.session_factory() as session:
        assert session.get(StrategyActivationORM, activation.id) is not None
        assert session.get(PortfolioORM, "not-created-by-promotion") is None
        assert session.scalar(select(func.count()).select_from(PositionORM)) == 0


def test_seeded_active_baseline_is_reference_until_it_passes_fixed_judge(
    promotion_fixture,
) -> None:  # type: ignore[no-untyped-def]
    service, _database, _candidate_id, _clock = promotion_fixture

    overview = service.overview()
    baseline = next(item for item in overview.strategies if item.detail.version.id == BASELINE_ID)

    assert overview.active_strategy.strategy_version_id == BASELINE_ID
    assert baseline.status == "reference"
    assert baseline.backtest_id is None
    assert baseline.activation_eligible is False


def test_overview_uses_bounded_factor_summaries_without_replaying_judge_panels(
    promotion_fixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # type: ignore[no-untyped-def]
    service, _database, _candidate_id, _clock = promotion_fixture

    def reject_deep_factor_read(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("overview must not replay full Judge panels")

    monkeypatch.setattr(FactorRepository, "get_detail", reject_deep_factor_read)

    overview = service.overview()

    assert overview.factors
    assert all(len(item.evaluations) <= 1 for item in overview.factors)


def test_overview_exposes_durable_rollback_authority_after_activation(
    promotion_fixture,
) -> None:  # type: ignore[no-untyped-def]
    service, database, candidate_id, clock = promotion_fixture
    activation = service.request_activation(
        candidate_id,
        warnings=(),
        note="Activate after refresh",
        idempotency_key="request-overview-rollback-authority",
    )
    _activate_pending(service, database, activation, clock)

    overview = service.overview()
    assert overview.active_strategy.strategy_version_id == candidate_id
    assert overview.active_activation_id == activation.id
    assert overview.rollback_eligible is True
