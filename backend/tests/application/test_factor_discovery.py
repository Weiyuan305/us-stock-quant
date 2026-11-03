from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from us_stock_quant.application.factor_discovery import FactorDiscoveryService
from us_stock_quant.application.factor_research import AgentTrialLedger, FactorResearchService
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    AgentTrialAttemptORM,
    FactorDiscoveryBatchORM,
    FactorDiscoveryCandidateORM,
    FactorDiscoveryEventORM,
    QuantResearchRunORM,
    ResearchContextSnapshotORM,
    StrategyVersionORM,
)


def _database(path: Path) -> Database:
    database = Database.from_path(path)
    database.initialize()
    now = datetime(2026, 9, 3, tzinfo=UTC)
    with database.session_factory.begin() as session:
        session.add(
            QuantResearchRunORM(
                id="discovery-run-1",
                mode="live",
                question="Run the fixed public evidence factor discovery batch.",
                max_rounds=15,
                include_trading_reports=False,
                state="running",
                current_node="factor_discovery",
                completed_rounds=0,
                runtime_round_offset=0,
                formal_state="pending",
                context_id="context-discovery-1",
                campaign_id=None,
                stop_reason=None,
                error_json=None,
                report_json=None,
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            ResearchContextSnapshotORM(
                id="context-discovery-1",
                run_id="discovery-run-1",
                checksum="a" * 64,
                relative_path="authorities/discovery-run-1/context/manifest.json",
                manifest_json={
                    "schema_version": 3,
                    "mode": "live",
                    "strategy_id": "strategy-parent-1",
                    "dependency_versions": {"python": "3.12"},
                },
                created_at=now,
            )
        )
    return database


class _ResearchDouble:
    def __init__(self, delegate: FactorResearchService) -> None:
        self.delegate = delegate
        self.final_calls: list[str] = []

    def register_candidates(self, recipes, run_id):  # type: ignore[no-untyped-def]
        return self.delegate.register_candidates(recipes, run_id)

    def evaluate(self, version_id, context_id, *, attempt_id):  # type: ignore[no-untyped-def]
        return SimpleNamespace(
            id=f"development-{version_id}",
            metrics={
                "walk_forward_fold_rank_ic": [0.04, 0.03, 0.05, 0.02, 0.04],
                "walk_forward_oos_returns": [
                    ["2026-01-02", 0.01 + len(self.final_calls) / 1000],
                    ["2026-01-05", -0.002 + len(self.final_calls) / 1000],
                    ["2026-01-06", 0.006 + len(self.final_calls) / 1000],
                ],
            },
        )

    def evaluate_final_candidate(self, version_id, context_id):  # type: ignore[no-untyped-def]
        self.final_calls.append(version_id)
        sequence = len(self.final_calls)
        if sequence == 2:
            return SimpleNamespace(id=f"evaluation-{version_id}", verdict="limited")
        if sequence == 3:
            return SimpleNamespace(id=f"evaluation-{version_id}", verdict="blocked")
        if sequence == 4:
            raise RuntimeError("provider payload contained a private internal path")
        if sequence == 6:
            return SimpleNamespace(id=f"evaluation-{version_id}", verdict="failed")
        return SimpleNamespace(id=f"evaluation-{version_id}", verdict="qualified")


def _service(database: Database) -> FactorDiscoveryService:
    ledger = AgentTrialLedger(database, clock=lambda: datetime(2026, 9, 3, tzinfo=UTC))
    research = _ResearchDouble(
        FactorResearchService(
            database,
            panel_builder=None,
            artifact_store=None,
            trial_ledger=ledger,
            clock=lambda: datetime(2026, 9, 3, tzinfo=UTC),
        )
    )
    return FactorDiscoveryService(
        database,
        factor_research=research,
        trial_ledger=ledger,
        context_factory=lambda: ("discovery-run-1", "context-discovery-1"),
        clock=lambda: datetime(2026, 9, 3, tzinfo=UTC),
    )


def _record_terminal_candidates_without_development_metrics(
    service: FactorDiscoveryService,
    batch_id: str,
    *,
    qualified_sequences: frozenset[int],
) -> None:
    batch = service.get(batch_id)
    for candidate in batch.candidates:
        state = "qualified" if candidate.sequence in qualified_sequences else "rejected"
        service._append_event(  # noqa: SLF001 - isolate blend classification semantics
            batch.id,
            candidate.id,
            state,
            "registered",
            state,
            {"evaluation_id": f"evaluation-{candidate.sequence}"},
        )


class _StrategyCompilerDouble:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.calls: list[dict[str, object]] = []

    def compile_discovery(self, **kwargs: object):  # type: ignore[no-untyped-def]
        self.calls.append(dict(kwargs))
        with self.database.session_factory.begin() as session:
            session.add(
                StrategyVersionORM(
                    id="strategy-discovery-1",
                    parent_version_id=None,
                    target_size=15,
                    rebalance_rule="biweekly",
                    hard_risk_policy_id="northstar-hard-risk-v1",
                    created_by_run_id="discovery-run-1",
                    content_checksum="b" * 64,
                    created_at=datetime(2026, 9, 3, tzinfo=UTC),
                )
            )
        return SimpleNamespace(id="strategy-discovery-1", content_checksum="b" * 64)


class _LifecycleDouble:
    def __init__(self) -> None:
        self.scheduled: list[dict[str, object]] = []
        self.ran: list[str] = []

    def schedule(self, **kwargs: object):  # type: ignore[no-untyped-def]
        self.scheduled.append(dict(kwargs))
        return SimpleNamespace(id="lifecycle-discovery-1")

    def run(self, job_id: str):  # type: ignore[no-untyped-def]
        self.ran.append(job_id)
        return SimpleNamespace(
            state=SimpleNamespace(value="strategy_candidate"),
            backtest_id="backtest-discovery-1",
            safe_failure_code=None,
        )


class _FailingLifecycleDouble:
    def schedule(self, **kwargs: object):  # type: ignore[no-untyped-def]
        raise RuntimeError("private scheduler detail")

    def run(self, job_id: str):  # pragma: no cover
        raise AssertionError(job_id)


def test_create_preregisters_and_persists_one_immutable_batch(tmp_path: Path) -> None:
    database = _database(tmp_path / "factor-discovery.sqlite3")
    service = _service(database)
    try:
        created = service.create(
            "northstar-public-evidence-ten-v1", idempotency_key="batch-request-1"
        )
        replay = service.create(
            "northstar-public-evidence-ten-v1", idempotency_key="batch-request-1"
        )
        assert replay == created
        assert created.state == "registered"
        assert len(created.candidates) == 10
        assert tuple(item.sequence for item in created.candidates) == tuple(range(1, 11))
        with database.session_factory() as session:
            assert session.query(FactorDiscoveryBatchORM).count() == 1
            assert session.query(FactorDiscoveryCandidateORM).count() == 10
            assert session.query(AgentTrialAttemptORM).count() == 10
            assert session.query(FactorDiscoveryEventORM).count() == 11
    finally:
        database.engine.dispose()


def test_batch_state_covers_blend_and_created_challenger_lifecycle(tmp_path: Path) -> None:
    database = _database(tmp_path / "factor-discovery-batch-state.sqlite3")
    service = _service(database)
    try:
        created = service.create(
            "northstar-public-evidence-ten-v1", idempotency_key="batch-state-request"
        )
        for candidate in created.candidates:
            service._append_event(  # noqa: SLF001 - project durable intermediate states
                created.id,
                candidate.id,
                "qualified",
                "registered",
                "qualified",
                {"evaluation_id": f"evaluation-{candidate.sequence}"},
            )

        assert service.get(created.id).state == "running"

        service.strategy_compiler = _StrategyCompilerDouble(database)
        service._append_event(  # noqa: SLF001 - project durable intermediate states
            created.id,
            None,
            "blend_created",
            None,
            "registered",
            {"state": "created"},
        )
        assert service.get(created.id).state == "running"

        service._append_event(  # noqa: SLF001 - project durable intermediate states
            created.id,
            None,
            "strategy_compiled",
            None,
            "registered",
            {"strategy_version_id": "strategy-discovery-1"},
        )
        service._append_event(  # noqa: SLF001 - project durable intermediate states
            created.id,
            None,
            "strategy_backtest_started",
            None,
            "registered",
            {
                "strategy_version_id": "strategy-discovery-1",
                "lifecycle_job_id": "lifecycle-discovery-1",
            },
        )
        assert service.get(created.id).state == "running"

        service._append_event(  # noqa: SLF001 - project durable terminal state
            created.id,
            None,
            "strategy_backtest_completed",
            None,
            "registered",
            {
                "strategy_version_id": "strategy-discovery-1",
                "lifecycle_job_id": "lifecycle-discovery-1",
                "strategy_lifecycle_state": "strategy_candidate",
                "backtest_id": "backtest-discovery-1",
                "strategy_failure_code": None,
            },
        )
        assert service.get(created.id).state == "completed"
    finally:
        database.engine.dispose()


def test_run_isolates_candidate_outcomes_and_never_leaks_internal_errors(
    tmp_path: Path,
) -> None:
    database = _database(tmp_path / "factor-discovery-run.sqlite3")
    service = _service(database)
    try:
        batch = service.create(
            "northstar-public-evidence-ten-v1", idempotency_key="batch-request-2"
        )
        completed = service.run(batch.id)
        states = tuple(item.state for item in completed.candidates)
        assert states == (
            "qualified",
            "rejected",
            "blocked",
            "failed",
            "qualified",
            "rejected",
            "qualified",
            "qualified",
            "qualified",
            "qualified",
        )
        assert completed.state == "partial"
        failed = completed.candidates[3]
        assert failed.safe_failure_code == "factor_execution_failed"
        assert "private" not in str(failed)
        assert completed.counts == {
            "qualified": 6,
            "rejected": 2,
            "blocked": 1,
            "failed": 1,
        }
        assert completed.blend is None
    finally:
        database.engine.dispose()


@pytest.mark.parametrize(
    "qualified_sequences",
    (frozenset(), frozenset({1, 3})),
    ids=("zero-qualified", "two-qualified-families"),
)
def test_blend_prioritizes_insufficient_qualified_families_before_development_evidence(
    tmp_path: Path,
    qualified_sequences: frozenset[int],
) -> None:
    database = _database(
        tmp_path / f"factor-discovery-insufficient-{len(qualified_sequences)}.sqlite3"
    )
    service = _service(database)
    try:
        created = service.create(
            "northstar-public-evidence-ten-v1",
            idempotency_key=f"batch-insufficient-{len(qualified_sequences)}",
        )
        _record_terminal_candidates_without_development_metrics(
            service,
            created.id,
            qualified_sequences=qualified_sequences,
        )

        service._compile_blend(service.get(created.id))  # noqa: SLF001 - classify the blend gate
        completed = service.get(created.id)

        assert completed.blend is not None
        assert completed.blend["state"] == "blocked_insufficient_families"
        assert completed.blend.get("safe_failure_code") is None
        qualified = tuple(item for item in completed.candidates if item.state == "qualified")
        assert completed.blend["source_evaluation_ids"] == [
            item.evaluation_id for item in qualified
        ]
        assert completed.blend["source_evaluations"] == {
            item.factor_version_id: item.evaluation_id for item in qualified
        }
    finally:
        database.engine.dispose()


def test_blend_preserves_evidence_incomplete_for_three_qualified_families(
    tmp_path: Path,
) -> None:
    database = _database(tmp_path / "factor-discovery-evidence-incomplete.sqlite3")
    service = _service(database)
    try:
        created = service.create(
            "northstar-public-evidence-ten-v1",
            idempotency_key="batch-evidence-incomplete",
        )
        _record_terminal_candidates_without_development_metrics(
            service,
            created.id,
            qualified_sequences=frozenset({1, 3, 4}),
        )

        service._compile_blend(service.get(created.id))  # noqa: SLF001 - classify the blend gate
        completed = service.get(created.id)

        assert completed.blend is not None
        assert completed.blend["state"] == "blocked_evidence_incomplete"
        assert completed.blend["safe_failure_code"] == "development_evidence_incomplete"
    finally:
        database.engine.dispose()


def test_resume_reuses_trials_and_compiles_only_qualified_families(tmp_path: Path) -> None:
    database = _database(tmp_path / "factor-discovery-resume.sqlite3")
    service = _service(database)
    try:
        created = service.create(
            "northstar-public-evidence-ten-v1", idempotency_key="batch-request-3"
        )
        partial = service.run(created.id)
        with database.session_factory() as session:
            attempt_count = session.query(AgentTrialAttemptORM).count()
        completed = service.resume(partial.id)

        assert completed.state == "completed", (
            completed.counts,
            [
                (item.sequence, item.state, item.development_evaluation_id, item.evaluation_id)
                for item in completed.candidates
            ],
        )
        assert completed.counts == {
            "qualified": 7,
            "rejected": 2,
            "blocked": 1,
            "failed": 0,
        }
        assert completed.blend is not None
        assert completed.blend["state"] == "created"
        assert len(completed.blend["included_factor_ids"]) == 4
        with database.session_factory() as session:
            assert session.query(AgentTrialAttemptORM).count() == attempt_count == 10
    finally:
        database.engine.dispose()


def test_recover_interrupted_batch_fails_closed_and_resume_reopens_restart_pause(
    tmp_path: Path,
) -> None:
    database = _database(tmp_path / "factor-discovery-recovery.sqlite3")
    service = _service(database)
    try:
        created = service.create(
            "northstar-public-evidence-ten-v1", idempotency_key="batch-recovery-1"
        )
        first = created.candidates[0]
        service._append_event(  # noqa: SLF001 - simulate a process death after the durable event
            created.id,
            first.id,
            "development_running",
            "registered",
            "development_running",
            {"safe_failure_code": None},
        )

        assert service.recover_interrupted() == 1
        recovered = service.get(created.id)
        assert recovered.state == "partial"
        assert {item.state for item in recovered.candidates} == {"failed"}
        assert {item.safe_failure_code for item in recovered.candidates} == {
            "factor_execution_failed"
        }

        with database.session_factory.begin() as session:
            run = session.get(QuantResearchRunORM, "discovery-run-1")
            assert run is not None
            run.state = "paused"
            run.current_node = "resume"
            run.stop_reason = "Application restarted; resume is required."

        first_resume = service.resume(created.id)
        assert first_resume.state == "partial"
        assert first_resume.counts["failed"] == 1
        completed = service.resume(created.id)
        assert completed.state == "completed", (
            completed.counts,
            [
                (item.sequence, item.state, item.development_evaluation_id, item.evaluation_id)
                for item in completed.candidates
            ],
        )
        with database.session_factory() as session:
            run = session.get(QuantResearchRunORM, "discovery-run-1")
            assert run is not None
            assert run.state == "running"
            assert run.current_node == "factor_discovery"
            assert run.stop_reason is None
    finally:
        database.engine.dispose()


def test_completed_batch_compiles_and_runs_outer_holdout_without_activation(
    tmp_path: Path,
) -> None:
    database = _database(tmp_path / "factor-discovery-lifecycle.sqlite3")
    compiler = _StrategyCompilerDouble(database)
    lifecycle = _LifecycleDouble()
    service = _service(database)
    service.strategy_compiler = compiler
    service.lifecycle = lifecycle
    try:
        created = service.create(
            "northstar-public-evidence-ten-v1", idempotency_key="batch-request-4"
        )
        partial = service.run(created.id)
        completed = service.resume(partial.id)

        assert completed.challenger_strategy_version_id == "strategy-discovery-1"
        assert completed.strategy_lifecycle_state == "strategy_candidate"
        assert completed.backtest_id == "backtest-discovery-1"
        assert completed.strategy_failure_code is None
        assert len(compiler.calls) == 1
        assert compiler.calls[0]["batch_id"] == completed.id
        assert lifecycle.scheduled == [
            {
                "run_id": "discovery-run-1",
                "context_snapshot_id": "context-discovery-1",
                "strategy_version_id": "strategy-discovery-1",
                "input_checksum": "b" * 64,
            }
        ]
        assert lifecycle.ran == ["lifecycle-discovery-1"]
        with database.session_factory() as session:
            run = session.get(QuantResearchRunORM, "discovery-run-1")
            assert run is not None
            assert run.state == "succeeded"
            assert run.formal_state == "completed"
            assert run.formal_strategy_version_id == "strategy-discovery-1"
    finally:
        database.engine.dispose()


def test_outer_holdout_execution_failure_does_not_erase_compiled_challenger(
    tmp_path: Path,
) -> None:
    database = _database(tmp_path / "factor-discovery-backtest-failure.sqlite3")
    service = _service(database)
    service.strategy_compiler = _StrategyCompilerDouble(database)
    service.lifecycle = _FailingLifecycleDouble()
    try:
        created = service.create(
            "northstar-public-evidence-ten-v1", idempotency_key="batch-request-5"
        )
        partial = service.run(created.id)
        completed = service.resume(partial.id)

        assert completed.blend is not None
        assert completed.blend["state"] == "created"
        assert completed.challenger_strategy_version_id == "strategy-discovery-1"
        assert completed.strategy_lifecycle_state == "inconclusive"
        assert completed.backtest_id is None
        assert completed.strategy_failure_code == "execution_failed"
        assert "private" not in str(completed)
        with database.session_factory() as session:
            run = session.get(QuantResearchRunORM, "discovery-run-1")
            assert run is not None
            assert run.state == "succeeded"
            assert run.formal_strategy_version_id == "strategy-discovery-1"
    finally:
        database.engine.dispose()
