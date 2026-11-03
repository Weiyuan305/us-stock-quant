from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from us_stock_quant.application.factor_lifecycle import FactorLifecycleService
from us_stock_quant.domain.factor_lifecycle import FactorLifecycleState
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.factor_research_schema_v0011 import BASELINE_ID
from us_stock_quant.infrastructure.orm import (
    ActiveStrategyORM,
    BacktestORM,
    DataSnapshotORM,
    FactorLifecycleEventORM,
    QuantResearchRunORM,
    ResearchContextSnapshotORM,
    StrategyBacktestTrialORM,
)

NOW = datetime(2026, 9, 2, 6, tzinfo=UTC)


@dataclass(frozen=True)
class Gate:
    state: str


@dataclass(frozen=True)
class BacktestResult:
    id: str
    status: str
    gates: tuple[Gate, ...]


class RecordingBacktests:
    def __init__(self, database: Database, result: BacktestResult | Exception) -> None:
        self.database = database
        self.result = result
        self.calls: list[tuple[str, str, str]] = []
        self.reconciled: tuple[str, str, tuple[str, ...]] | None = None

    def run(self, strategy_version_id: str, context_snapshot_id: str, *, protocol: str):
        self.calls.append((strategy_version_id, context_snapshot_id, protocol))
        if isinstance(self.result, Exception):
            raise self.result
        if self.result.status == "completed":
            with self.database.session_factory.begin() as session:
                if session.get(BacktestORM, self.result.id) is None:
                    session.add(
                        DataSnapshotORM(
                            id="snapshot-1",
                            mode="live",
                            state="fresh",
                            latest_session=date(2026, 9, 1),
                            manifest_json={},
                            checksum="c" * 64,
                            active=False,
                            created_at=NOW,
                        )
                    )
                    session.flush()
                    session.add(
                        BacktestORM(
                            id=self.result.id,
                            snapshot_id="snapshot-1",
                            mode="live",
                            strategy=BASELINE_ID,
                            strategy_version_id=BASELINE_ID,
                            parameters_json={},
                            metrics_json={},
                            checksum="d" * 64,
                            created_at=NOW,
                        )
                    )
                    active = session.get(ActiveStrategyORM, "live")
                    assert active is not None
                    session.add(
                        StrategyBacktestTrialORM(
                            id="trial-1",
                            run_id="quant-run-1",
                            strategy_version_id=BASELINE_ID,
                            formal_strategy_version_id=BASELINE_ID,
                            active_strategy_event_id=active.activation_event_id,
                            active_strategy_lock_version=active.lock_version,
                            context_snapshot_id="context-1",
                            protocol="promotion",
                            semantic_checksum="e" * 64,
                            strategy_content_checksum="f" * 64,
                            formal_strategy_content_checksum="1" * 64,
                            context_checksum="a" * 64,
                            input_checksum="2" * 64,
                            evidence_checksum="3" * 64,
                            formal_evidence_checksum="4" * 64,
                            reservation_checksum="5" * 64,
                            created_at=NOW,
                        )
                    )
        return self.result

    def trial_id_for_run(self, backtest_id: str) -> str:
        assert backtest_id == "backtest-1"
        return "trial-1"

    def completed_lifecycle_outcome(
        self, strategy_version_id: str, context_snapshot_id: str
    ) -> tuple[str, str, tuple[str, ...]] | None:
        assert strategy_version_id == BASELINE_ID
        assert context_snapshot_id == "context-1"
        return self.reconciled


def prepared_database(path: Path, *, state: str = "succeeded") -> Database:
    database = Database.from_path(path)
    database.initialize()
    with database.session_factory.begin() as session:
        session.add(
            QuantResearchRunORM(
                id="quant-run-1",
                mode="live",
                question="Validate a durable automatic factor lifecycle.",
                max_rounds=3,
                include_trading_reports=False,
                state=state,
                current_node="complete",
                completed_rounds=3,
                runtime_round_offset=3,
                formal_state="completed",
                execution_owner_id=None,
                execution_fence=0,
                context_id="context-1",
                campaign_id="campaign-1",
                stop_reason="completed",
                error_json=None,
                report_json={"conclusion": "qualified"},
                formal_factor_version_ids_json=[],
                formal_evaluation_ids_json=[],
                formal_strategy_version_id=BASELINE_ID,
                created_at=NOW,
                updated_at=NOW,
            )
        )
        session.add(
            ResearchContextSnapshotORM(
                id="context-1",
                run_id="quant-run-1",
                checksum="a" * 64,
                relative_path="authorities/quant-run-1/context/manifest.json",
                manifest_json={"mode": "live", "strategy_id": BASELINE_ID},
                created_at=NOW,
            )
        )
    return database


def service_with_result(path: Path, result: BacktestResult | Exception):
    database = prepared_database(path)
    backtests = RecordingBacktests(database, result)
    service = FactorLifecycleService(database, backtests, clock=lambda: NOW)
    return database, service, backtests


def test_qualified_research_automatically_runs_fixed_challenger_once(tmp_path: Path) -> None:
    database, service, backtests = service_with_result(
        tmp_path / "qualified.sqlite3",
        BacktestResult("backtest-1", "completed", (Gate("passed"),)),
    )
    try:
        scheduled = service.schedule(
            run_id="quant-run-1",
            context_snapshot_id="context-1",
            strategy_version_id=BASELINE_ID,
            input_checksum="b" * 64,
        )
        completed = service.run(scheduled.id)

        assert completed.state is FactorLifecycleState.STRATEGY_CANDIDATE
        assert completed.backtest_id == "backtest-1"
        assert completed.backtest_trial_id == "trial-1"
        assert backtests.calls == [(BASELINE_ID, "context-1", "promotion")]
        assert service.recover_interrupted() == 0
        assert len(backtests.calls) == 1
    finally:
        database.engine.dispose()


def test_capital_assessment_moves_candidate_to_shadow_once(tmp_path: Path) -> None:
    database, service, _backtests = service_with_result(
        tmp_path / "shadow.sqlite3",
        BacktestResult("backtest-1", "completed", (Gate("passed"),)),
    )
    try:
        scheduled = service.schedule(
            run_id="quant-run-1",
            context_snapshot_id="context-1",
            strategy_version_id=BASELINE_ID,
            input_checksum="b" * 64,
        )
        candidate = service.run(scheduled.id)

        first = service.enter_shadow(BASELINE_ID, assessment_checksum="6" * 64)
        second = service.enter_shadow(BASELINE_ID, assessment_checksum="6" * 64)

        assert first is not None
        assert first.state is FactorLifecycleState.SHADOW
        assert second == first
        assert candidate.state is FactorLifecycleState.STRATEGY_CANDIDATE
        with database.session_factory() as session:
            events = tuple(
                session.query(FactorLifecycleEventORM).filter_by(
                    job_id=scheduled.id, event_type="shadow_started"
                )
            )
            assert len(events) == 1
            assert events[0].payload_json == {"assessment_checksum": "6" * 64}
    finally:
        database.engine.dispose()


def test_failed_strategy_gate_keeps_factor_qualified_but_not_active(tmp_path: Path) -> None:
    database, service, _backtests = service_with_result(
        tmp_path / "failed-gate.sqlite3",
        BacktestResult("backtest-1", "completed", (Gate("failed"),)),
    )
    try:
        job = service.schedule(
            run_id="quant-run-1",
            context_snapshot_id="context-1",
            strategy_version_id=BASELINE_ID,
            input_checksum="b" * 64,
        )

        completed = service.run(job.id)

        assert completed.state is FactorLifecycleState.QUALIFIED_NOT_ACTIVE
        assert completed.safe_failure_code is None
    finally:
        database.engine.dispose()


def test_retryable_backtest_failure_stays_pending_with_only_safe_code(tmp_path: Path) -> None:
    database, service, _backtests = service_with_result(
        tmp_path / "retry.sqlite3",
        RuntimeError("raw local path and credentials must not persist"),
    )
    try:
        job = service.schedule(
            run_id="quant-run-1",
            context_snapshot_id="context-1",
            strategy_version_id=BASELINE_ID,
            input_checksum="b" * 64,
        )

        pending = service.run(job.id)

        assert pending.state is FactorLifecycleState.PENDING_BACKTEST
        assert pending.safe_failure_code == "execution_failed"
        assert "raw local path" not in repr(pending)
    finally:
        database.engine.dispose()


def test_recovery_runs_only_pending_jobs_and_never_changes_active_strategy(tmp_path: Path) -> None:
    database, service, backtests = service_with_result(
        tmp_path / "recovery.sqlite3",
        BacktestResult("backtest-1", "completed", (Gate("passed"),)),
    )
    try:
        with database.session_factory() as session:
            active_before = session.get(ActiveStrategyORM, "live")
            assert active_before is not None
            active_identity = (active_before.strategy_version_id, active_before.lock_version)
        service.schedule(
            run_id="quant-run-1",
            context_snapshot_id="context-1",
            strategy_version_id=BASELINE_ID,
            input_checksum="b" * 64,
        )

        assert service.recover_interrupted() == 1

        assert len(backtests.calls) == 1
        assert service.snapshot_for_run("quant-run-1").state is (
            FactorLifecycleState.STRATEGY_CANDIDATE
        )
        with database.session_factory() as session:
            active_after = session.get(ActiveStrategyORM, "live")
            assert active_after is not None
            assert (active_after.strategy_version_id, active_after.lock_version) == active_identity
    finally:
        database.engine.dispose()


def test_schedule_requires_successful_formal_research_authority(tmp_path: Path) -> None:
    database = prepared_database(tmp_path / "running.sqlite3", state="running")
    service = FactorLifecycleService(
        database,
        RecordingBacktests(
            database,
            BacktestResult("backtest-1", "completed", (Gate("passed"),)),
        ),
        clock=lambda: NOW,
    )
    try:
        with pytest.raises(ValueError, match="successful formal research"):
            service.schedule(
                run_id="quant-run-1",
                context_snapshot_id="context-1",
                strategy_version_id=BASELINE_ID,
                input_checksum="b" * 64,
            )
    finally:
        database.engine.dispose()


def test_recovery_reconciles_durable_completion_without_rerunning(tmp_path: Path) -> None:
    database, service, backtests = service_with_result(
        tmp_path / "reconcile.sqlite3",
        BacktestResult("backtest-1", "completed", (Gate("passed"),)),
    )
    try:
        backtests.run(BASELINE_ID, "context-1", protocol="promotion")
        backtests.calls.clear()
        scheduled = service.schedule(
            run_id="quant-run-1",
            context_snapshot_id="context-1",
            strategy_version_id=BASELINE_ID,
            input_checksum="b" * 64,
        )
        running, event = scheduled.transition(FactorLifecycleState.BACKTEST_RUNNING, now=NOW)
        service._persist_transition(scheduled, running, event)
        backtests.reconciled = ("backtest-1", "trial-1", ("passed",))

        assert service.recover_interrupted() == 1

        recovered = service.snapshot(scheduled.id)
        assert recovered.state is FactorLifecycleState.STRATEGY_CANDIDATE
        assert recovered.backtest_id == "backtest-1"
        assert recovered.backtest_trial_id == "trial-1"
        assert backtests.calls == []
    finally:
        database.engine.dispose()


def test_retry_budget_terminalizes_instead_of_looping_forever(tmp_path: Path) -> None:
    database, service, backtests = service_with_result(
        tmp_path / "retry-budget.sqlite3",
        RuntimeError("still unavailable"),
    )
    try:
        job = service.schedule(
            run_id="quant-run-1",
            context_snapshot_id="context-1",
            strategy_version_id=BASELINE_ID,
            input_checksum="b" * 64,
        )

        for _ in range(5):
            service.recover_interrupted()

        terminal = service.snapshot(job.id)
        assert terminal.state is FactorLifecycleState.INCONCLUSIVE
        assert terminal.attempt_count == 3
        assert terminal.safe_failure_code == "execution_failed"
        assert len(backtests.calls) == 3
    finally:
        database.engine.dispose()


def test_active_monitoring_degrades_then_suspends_without_replacing_active_strategy(
    tmp_path: Path,
) -> None:
    database, service, _backtests = service_with_result(
        tmp_path / "monitoring.sqlite3",
        BacktestResult("backtest-1", "completed", (Gate("passed"),)),
    )
    try:
        scheduled = service.schedule(
            run_id="quant-run-1",
            context_snapshot_id="context-1",
            strategy_version_id=BASELINE_ID,
            input_checksum="b" * 64,
        )
        service.run(scheduled.id)
        service.enter_shadow(BASELINE_ID, assessment_checksum="6" * 64)
        with database.session_factory.begin() as session:
            activated = service.transition_strategy_in_session(
                session,
                strategy_version_id=BASELINE_ID,
                target=FactorLifecycleState.ACTIVE,
                payload={"activation_id": "activation-1"},
                now=NOW,
            )
            active = session.get(ActiveStrategyORM, "live")
            assert activated is not None
            assert active is not None
            active_identity = (active.strategy_version_id, active.lock_version)

        degraded = service.record_monitoring_assessment(
            BASELINE_ID,
            assessment_checksum="7" * 64,
            assessment_state="historically_qualified",
        )
        repeated = service.record_monitoring_assessment(
            BASELINE_ID,
            assessment_checksum="7" * 64,
            assessment_state="historically_qualified",
        )
        suspended = service.record_monitoring_assessment(
            BASELINE_ID,
            assessment_checksum="8" * 64,
            assessment_state="blocked",
        )

        assert degraded is not None
        assert degraded.state is FactorLifecycleState.DEGRADED
        assert repeated == degraded
        assert suspended is not None
        assert suspended.state is FactorLifecycleState.SUSPENDED
        with database.session_factory() as session:
            active = session.get(ActiveStrategyORM, "live")
            assert active is not None
            assert (active.strategy_version_id, active.lock_version) == active_identity
            monitoring_events = tuple(
                session.query(FactorLifecycleEventORM)
                .filter(
                    FactorLifecycleEventORM.job_id == scheduled.id,
                    FactorLifecycleEventORM.event_type.in_(
                        ("strategy_degraded", "strategy_suspended")
                    ),
                )
                .order_by(FactorLifecycleEventORM.sequence)
            )
            assert [event.event_type for event in monitoring_events] == [
                "strategy_degraded",
                "strategy_suspended",
            ]
            assert monitoring_events[0].payload_json == {
                "assessment_checksum": "7" * 64,
                "assessment_state": "historically_qualified",
            }
    finally:
        database.engine.dispose()


def test_retirement_is_explicit_idempotent_and_does_not_replace_active_strategy(
    tmp_path: Path,
) -> None:
    database, service, _backtests = service_with_result(
        tmp_path / "retirement.sqlite3",
        BacktestResult("backtest-1", "completed", (Gate("passed"),)),
    )
    try:
        scheduled = service.schedule(
            run_id="quant-run-1",
            context_snapshot_id="context-1",
            strategy_version_id=BASELINE_ID,
            input_checksum="b" * 64,
        )
        service.run(scheduled.id)
        service.enter_shadow(BASELINE_ID, assessment_checksum="6" * 64)
        with database.session_factory() as session:
            active = session.get(ActiveStrategyORM, "live")
            assert active is not None
            active_identity = (active.strategy_version_id, active.lock_version)

        first = service.retire(BASELINE_ID, reason_code="evidence_invalidated")
        second = service.retire(BASELINE_ID, reason_code="evidence_invalidated")

        assert first is not None
        assert first.state is FactorLifecycleState.RETIRED
        assert second == first
        with database.session_factory() as session:
            active = session.get(ActiveStrategyORM, "live")
            assert active is not None
            assert (active.strategy_version_id, active.lock_version) == active_identity
            events = tuple(
                session.query(FactorLifecycleEventORM).filter_by(
                    job_id=scheduled.id, event_type="factor_retired"
                )
            )
            assert len(events) == 1
            assert events[0].payload_json == {"reason_code": "evidence_invalidated"}
    finally:
        database.engine.dispose()
