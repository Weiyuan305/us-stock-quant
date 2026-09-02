from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace

import pytest

from us_stock_quant.application.quant_research import (
    HarnessResult,
    QuantResearchService,
    ResearchContextArtifact,
)
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import QuantResearchRunORM, ResearchContextSnapshotORM


class ContextExporter:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.calls: list[dict[str, object]] = []

    def freeze(
        self,
        run_id: str,
        *,
        question: str,
        include_trading_reports: bool,
    ) -> ResearchContextArtifact:
        self.calls.append(
            {
                "run_id": run_id,
                "question": question,
                "include_trading_reports": include_trading_reports,
            }
        )
        directory = self.root / "runs" / run_id / "context"
        directory.mkdir(parents=True)
        return ResearchContextArtifact(
            id=f"context-{run_id}",
            checksum="a" * 64,
            relative_path=f"runs/{run_id}/context/manifest.json",
            manifest={
                "mode": "live",
                "created_at": datetime.now(UTC).isoformat(),
                "snapshot_id": "live-snapshot-1",
                "strategy_id": "price-baseline-v2",
                "question": question,
            },
            agent_relative_path=f"runs/{run_id}/agent/context/agent-context.json",
            agent_manifest={
                "schema_version": 1,
                "mode": "live",
                "strategy": {"id": "strategy-price-baseline-v2"},
                "development": {
                    "sources": ["price_volume"],
                    "coverage": {"median": 1.0, "minimum_fold": 1.0},
                },
                "trading_reports": [],
            },
        )


class Harness:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def run(
        self,
        context: ResearchContextArtifact,
        *,
        question: str,
        max_rounds: int,
        run_id: str,
    ) -> HarnessResult:
        self.calls.append(
            {
                "context": context,
                "question": question,
                "max_rounds": max_rounds,
                "run_id": run_id,
            }
        )
        return HarnessResult(
            campaign_id="campaign-1",
            status="stopped",
            reason="No further validated improvement",
            rounds_completed=2,
            verdicts={"KEEP": 1, "REVERT": 1, "CRASH": 0},
            report={
                "conclusion": "One bounded factor improvement survived the fixed Judge.",
                "shadow_strategy_id": None,
            },
            trials=(
                {
                    "round": 1,
                    "hypothesis": "Test volatility-normalized momentum.",
                    "verdict": "KEEP",
                    "experiment_id": "experiment-1",
                },
                {
                    "round": 2,
                    "hypothesis": "Shorten the lookback window.",
                    "verdict": "REVERT",
                    "experiment_id": "experiment-2",
                },
            ),
        )


@pytest.fixture
def service(tmp_path: Path) -> tuple[QuantResearchService, ContextExporter, Harness]:
    database = Database.from_path(tmp_path / "northstar.sqlite3")
    database.initialize()
    exporter = ContextExporter(tmp_path / "quant-research")
    harness = Harness()
    service = QuantResearchService(
        database,
        tmp_path / "quant-research",
        exporter=exporter,
        harness=harness,
        inline=True,
    )
    try:
        yield service, exporter, harness
    finally:
        service.close()
        database.engine.dispose()


def test_create_freezes_live_context_and_reaches_durable_approval(service) -> None:  # type: ignore[no-untyped-def]
    research, exporter, harness = service

    run_id = research.create(
        question="Find a robust complement to the current price strategy.",
        max_rounds=8,
        include_trading_reports=True,
    )

    run = research.get(run_id)
    assert run is not None
    assert run["state"] == "awaiting_approval"
    assert run["current_node"] == "approval"
    assert run["completed_rounds"] == 0
    assert run["max_rounds"] == 8
    assert run["context"]["mode"] == "live"
    assert run["context"]["snapshot_id"] == "live-snapshot-1"
    assert run["error"] is None
    assert exporter.calls == [
        {
            "run_id": run_id,
            "question": "Find a robust complement to the current price strategy.",
            "include_trading_reports": True,
        }
    ]
    assert harness.calls == []
    assert [item["node"] for item in research.timeline(run_id)] == [
        "freeze_context",
        "diagnose",
        "approval",
    ]


def test_cancel_during_freeze_cannot_link_or_leave_published_context(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "cancel-during-freeze.sqlite3")
    database.initialize()

    class CancellingExporter(ContextExporter):
        service: QuantResearchService
        discarded = False
        returned = False

        def freeze(self, run_id: str, **kwargs: object) -> ResearchContextArtifact:
            artifact = super().freeze(run_id, **kwargs)  # type: ignore[arg-type]
            try:
                self.service.cancel(run_id)
            except RuntimeError:
                # A real concurrent cancellation cannot inject its caller-side
                # timeline race into this worker; only the durable state matters.
                pass
            self.returned = True
            return artifact

        def discard(self, artifact: ResearchContextArtifact) -> None:
            self.discarded = True
            directory = self.root / Path(artifact.relative_path).parent
            directory.rmdir()

    exporter = CancellingExporter(tmp_path / "quant-research")
    research = QuantResearchService(
        database,
        tmp_path / "quant-research",
        exporter=exporter,
        harness=Harness(),
        inline=True,
    )
    exporter.service = research
    try:
        run_id = research.create(
            question="Cancel while the immutable context is freezing.",
            max_rounds=3,
            include_trading_reports=False,
        )

        with database.session_factory() as session:
            run = session.get(QuantResearchRunORM, run_id)
            assert run is not None
            assert run.state == "cancelled"
            assert run.context_id is None
            assert session.query(ResearchContextSnapshotORM).count() == 0
        assert exporter.returned is True
        assert exporter.discarded is True
        assert not (tmp_path / "quant-research" / "runs" / run_id / "context").exists()
    finally:
        research.close()
        database.engine.dispose()


def test_restart_cancel_after_context_db_commit_never_discards_bound_publication(
    tmp_path: Path,
) -> None:
    database = Database.from_path(tmp_path / "bound-context-restart.sqlite3")
    database.initialize()
    runtime_root = tmp_path / "quant-research"
    run_id = "quant-run-bound-before-checkpoint"
    question = "Preserve a context committed before the graph checkpoint."
    base_exporter = ContextExporter(runtime_root)
    artifact = base_exporter.freeze(
        run_id,
        question=question,
        include_trading_reports=False,
    )
    now = datetime.now(UTC)
    with database.session_factory.begin() as session:
        session.add(
            QuantResearchRunORM(
                id=run_id,
                mode="live",
                question=question,
                max_rounds=3,
                include_trading_reports=False,
                state="running",
                current_node="freeze_context",
                completed_rounds=0,
                runtime_round_offset=0,
                formal_state="pending",
                execution_owner_id=None,
                execution_fence=1,
                context_id=artifact.id,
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
                id=artifact.id,
                run_id=run_id,
                checksum=artifact.checksum,
                relative_path=artifact.relative_path,
                manifest_json=artifact.manifest,
                created_at=now,
            )
        )

    class RecoveredCancellingExporter:
        service: QuantResearchService
        discarded = False

        def freeze(self, *_args: object, **_kwargs: object) -> ResearchContextArtifact:
            self.service.cancel(run_id)
            return artifact

        def discard(self, _artifact: ResearchContextArtifact) -> None:
            self.discarded = True

    exporter = RecoveredCancellingExporter()
    research = QuantResearchService(
        database,
        runtime_root,
        exporter=exporter,  # type: ignore[arg-type]
        harness=Harness(),
        inline=True,
    )
    exporter.service = research
    state = {
        "run_id": run_id,
        "question": question,
        "max_rounds": 3,
        "include_trading_reports": False,
    }
    try:
        assert research.recover_interrupted() == 1
        with database.session_factory.begin() as session:
            run = session.get(QuantResearchRunORM, run_id)
            assert run is not None
            run.state = "queued"
        with pytest.raises(RuntimeError, match="not active|stale"):
            research._execute_with_lease(run_id, research._freeze_context, state)

        assert exporter.discarded is False
        assert (runtime_root / "runs" / run_id / "context").is_dir()
        run = research.get(run_id)
        assert run is not None
        assert run["state"] == "cancelled"
        assert run["context"]["id"] == artifact.id
        assert run["context"]["checksum"] == artifact.checksum
        with database.session_factory() as session:
            stored = session.get(ResearchContextSnapshotORM, artifact.id)
            assert stored is not None
            assert stored.manifest_json == artifact.manifest
    finally:
        research.close()
        database.engine.dispose()


def test_approval_resumes_same_checkpoint_and_persists_real_harness_evidence(service) -> None:  # type: ignore[no-untyped-def]
    research, _exporter, harness = service
    run_id = research.create(
        question="Test a lower-correlation factor.",
        max_rounds=12,
        include_trading_reports=False,
    )

    research.approve(run_id)

    run = research.get(run_id)
    assert run is not None
    assert run["state"] == "stopped_early"
    assert run["current_node"] == "complete"
    assert run["completed_rounds"] == 2
    assert run["campaign_id"] == "campaign-1"
    assert run["stop_reason"] == "No further validated improvement"
    assert len(harness.calls) == 1
    assert harness.calls[0]["run_id"] == run_id
    assert harness.calls[0]["max_rounds"] == 12
    assert [item["node"] for item in research.timeline(run_id)][-4:] == [
        "autoquant_session",
        "judge_round_1",
        "judge_round_2",
        "complete",
    ]
    assert research.report(run_id) == {
        "conclusion": "One bounded factor improvement survived the fixed Judge.",
        "factor_version_ids": [],
        "evaluation_ids": [],
        "strategy_version_id": None,
    }


def test_restart_never_moves_persisted_formal_cursor_back_to_agent_running(tmp_path: Path) -> None:
    from us_stock_quant.infrastructure.orm import QuantResearchRunORM

    database = Database.from_path(tmp_path / "formal-cursor.sqlite3")
    database.initialize()

    class CursorHarness(Harness):
        observed: str | None = None

        def run(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            run_id = kwargs["run_id"]
            with database.session_factory() as session:
                run = session.get(QuantResearchRunORM, run_id)
                assert run is not None
                self.observed = run.formal_state
            return super().run(*args, **kwargs)

    harness = CursorHarness()
    research = QuantResearchService(
        database,
        tmp_path / "quant-research",
        exporter=ContextExporter(tmp_path / "quant-research"),
        harness=harness,
        inline=True,
    )
    try:
        run_id = research.create(
            question="Resume after a durable formal strategy boundary.",
            max_rounds=3,
            include_trading_reports=False,
        )
        with database.session_factory.begin() as session:
            run = session.get(QuantResearchRunORM, run_id)
            assert run is not None
            run.formal_state = "strategy_compiled"
        research.approve(run_id)
        assert harness.observed == "strategy_compiled"
    finally:
        research.close()
        database.engine.dispose()


def test_reject_and_cancel_are_explicit_terminal_decisions(service) -> None:  # type: ignore[no-untyped-def]
    research, _exporter, harness = service
    rejected = research.create(
        question="Try a fragile idea.",
        max_rounds=3,
        include_trading_reports=False,
    )
    research.approve(rejected, approved=False, note="Do not spend the model budget.")
    assert research.get(rejected)["state"] == "rejected"  # type: ignore[index]

    cancelled = research.create(
        question="Cancel this run.",
        max_rounds=3,
        include_trading_reports=False,
    )
    research.cancel(cancelled)
    assert research.get(cancelled)["state"] == "cancelled"  # type: ignore[index]
    assert harness.calls == []


def test_harness_failure_is_a_fixed_safe_error_and_keeps_context_visible(tmp_path: Path) -> None:
    class FailingHarness(Harness):
        def run(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            raise RuntimeError("authorization=secret-value")

    database = Database.from_path(tmp_path / "failure.sqlite3")
    database.initialize()
    research = QuantResearchService(
        database,
        tmp_path / "quant-research",
        exporter=ContextExporter(tmp_path / "quant-research"),
        harness=FailingHarness(),
        inline=True,
    )
    try:
        run_id = research.create(
            question="Test failure containment.",
            max_rounds=3,
            include_trading_reports=False,
        )
        research.approve(run_id)
        run = research.get(run_id)
        assert run is not None
        assert run["state"] == "failed"
        assert run["context"]["snapshot_id"] == "live-snapshot-1"
        assert run["error"] == {
            "code": "quant_research_failed",
            "message": "The quantitative research run failed.",
            "details": {},
            "retryable": False,
        }
        assert "secret-value" not in str(run)
    finally:
        research.close()
        database.engine.dispose()


def test_final_sample_evidence_never_reaches_agent_or_harness(tmp_path: Path) -> None:
    class LeakingExporter(ContextExporter):
        def freeze(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            artifact = super().freeze(*args, **kwargs)
            return ResearchContextArtifact(
                id=artifact.id,
                checksum=artifact.checksum,
                relative_path=artifact.relative_path,
                manifest={**artifact.manifest, "final_holdout": {"rank_ic": 0.12}},
                agent_relative_path=artifact.agent_relative_path,
                agent_manifest={
                    **(artifact.agent_manifest or {}),
                    "renamed_final_sample": {"rank_ic": 0.12},
                },
            )

    database = Database.from_path(tmp_path / "leak.sqlite3")
    database.initialize()
    harness = Harness()
    research = QuantResearchService(
        database,
        tmp_path / "quant-research",
        exporter=LeakingExporter(tmp_path / "quant-research"),
        harness=harness,
        inline=True,
    )
    try:
        run_id = research.create(
            question="Do not reveal the final sample to the Agent.",
            max_rounds=3,
            include_trading_reports=False,
        )
        run = research.get(run_id)
        assert run is not None
        assert run["state"] == "failed"
        assert run["error"] == {
            "code": "quant_research_failed",
            "message": "The quantitative research run failed.",
            "details": {},
            "retryable": False,
        }
        assert harness.calls == []
        assert "rank_ic" not in str(run["error"])
    finally:
        research.close()
        database.engine.dispose()


def test_cancelled_run_never_publishes_a_late_harness_result(tmp_path: Path) -> None:
    started = Event()
    release = Event()
    finished = Event()

    class BlockingHarness(Harness):
        def run(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            started.set()
            assert release.wait(timeout=5)
            result = HarnessResult(
                campaign_id="campaign-cancelled",
                status="stopped",
                reason="No experiment was needed",
                rounds_completed=0,
                verdicts={"KEEP": 0, "REVERT": 0, "CRASH": 0},
                report={
                    "conclusion": "No candidate was published.",
                    "shadow_strategy_id": None,
                },
                trials=(),
            )
            finished.set()
            return result

    database = Database.from_path(tmp_path / "cancel-race.sqlite3")
    database.initialize()
    research = QuantResearchService(
        database,
        tmp_path / "quant-research",
        exporter=ContextExporter(tmp_path / "quant-research"),
        harness=BlockingHarness(),
        inline=False,
    )
    try:
        run_id = research.create(
            question="Cancel a running bounded experiment safely.",
            max_rounds=3,
            include_trading_reports=False,
        )
        deadline = monotonic() + 5
        while research.get(run_id)["state"] != "awaiting_approval":  # type: ignore[index]
            assert monotonic() < deadline
            sleep(0.01)
        research.approve(run_id)
        assert started.wait(timeout=5)
        research.cancel(run_id)
        release.set()
        assert finished.wait(timeout=5)
        assert research._executor is not None
        research._executor.shutdown(wait=True)

        run = research.get(run_id)
        assert run is not None
        assert run["state"] == "cancelled"
        assert run["report"] is None
        assert all(item["node"] != "complete" for item in research.timeline(run_id))
    finally:
        release.set()
        research.close()
        database.engine.dispose()


def test_cancelled_run_stops_before_candidate_lock_and_strategy_publication(
    tmp_path: Path,
) -> None:
    from datetime import UTC, datetime

    from tests.application.test_factor_research import judge_recipe, proposal
    from us_stock_quant.application.factor_research import AgentTrialLedger
    from us_stock_quant.infrastructure.orm import FactorCandidateLockORM, StrategyVersionORM

    processing = Event()
    release = Event()
    exact_proposal = proposal(judge_recipe())
    database = Database.from_path(tmp_path / "cancel-formal-race.sqlite3")
    database.initialize()
    ledger = AgentTrialLedger(database, clock=lambda: datetime(2026, 8, 18, tzinfo=UTC))

    class FormalHarness(Harness):
        def run(
            self,
            context: ResearchContextArtifact,
            *,
            question: str,
            max_rounds: int,
            run_id: str,
        ) -> HarnessResult:
            attempt = ledger.reserve(run_id, context.id, 1)
            ledger.record_proposal(attempt.id, exact_proposal)
            ledger.complete(attempt.id, verdict="KEEP")
            return HarnessResult(
                campaign_id="campaign-cancel-formal",
                status="stopped",
                reason="One candidate reached the formal boundary",
                rounds_completed=1,
                verdicts={"KEEP": 1, "REVERT": 0, "CRASH": 0},
                report={"conclusion": exact_proposal["conclusion"]},
                trials=(
                    {
                        "round": 1,
                        "verdict": "KEEP",
                        "experiment_id": "experiment-cancel-formal",
                        "attempt_id": attempt.id,
                        "proposal": exact_proposal,
                    },
                ),
            )

    class BlockingFactorResearch:
        lock_calls = 0

        def cancel_open_judge_attempts_in_session(self, _session: object, _run: object) -> int:
            return 0

        def process_trial(self, _run_id: str, _attempt_id: str) -> tuple[()]:
            processing.set()
            assert release.wait(timeout=5)
            return ()

        def lock_candidate(
            self, _run_id: str, _proposal: object, *, attempt_id: str
        ) -> SimpleNamespace:
            self.lock_calls += 1
            return SimpleNamespace(
                factor_version_ids=("factor-after-cancel",),
                evaluations=(SimpleNamespace(id="evaluation-after-cancel", verdict="qualified"),),
            )

    class RecordingCompiler:
        calls = 0

        def compile(
            self, _parent_version_id: str, _proposal: object, _run_id: str
        ) -> SimpleNamespace:
            self.calls += 1
            return SimpleNamespace(id="strategy-after-cancel")

    factor_research = BlockingFactorResearch()
    compiler = RecordingCompiler()
    research = QuantResearchService(
        database,
        tmp_path / "quant-research",
        exporter=ContextExporter(tmp_path / "quant-research"),
        harness=FormalHarness(),
        factor_research=factor_research,  # type: ignore[arg-type]
        strategy_compiler=compiler,  # type: ignore[arg-type]
        trial_ledger=ledger,
        inline=False,
    )
    try:
        run_id = research.create(
            question="Cancel after Agent trials but before formal publication.",
            max_rounds=3,
            include_trading_reports=False,
        )
        deadline = monotonic() + 5
        while research.get(run_id)["state"] != "awaiting_approval":  # type: ignore[index]
            assert monotonic() < deadline
            sleep(0.01)
        research.approve(run_id)
        assert processing.wait(timeout=5)
        research.cancel(run_id)
        release.set()
        assert research._executor is not None
        research._executor.shutdown(wait=True)

        run = research.get(run_id)
        assert run is not None
        assert run["state"] == "cancelled"
        assert run["report"] is None
        assert factor_research.lock_calls == 0
        assert compiler.calls == 0
        assert all(item["node"] != "complete" for item in research.timeline(run_id))
        with database.session_factory() as session:
            assert session.query(FactorCandidateLockORM).count() == 0
            assert (
                session.query(StrategyVersionORM).filter_by(created_by_run_id=run_id).count() == 0
            )
    finally:
        release.set()
        research.close()
        database.engine.dispose()


def test_restart_preserves_open_formal_attempt_for_same_absolute_round(tmp_path: Path) -> None:
    from datetime import UTC, datetime

    from us_stock_quant.application.factor_research import AgentTrialLedger
    from us_stock_quant.infrastructure.orm import QuantResearchRunORM

    database = Database.from_path(tmp_path / "resume-open.sqlite3")
    database.initialize()
    exporter = ContextExporter(tmp_path / "quant-research")
    research = QuantResearchService(
        database,
        tmp_path / "quant-research",
        exporter=exporter,
        harness=Harness(),
        inline=True,
    )
    ledger = AgentTrialLedger(database, clock=lambda: datetime(2026, 8, 18, tzinfo=UTC))
    research.trial_ledger = ledger
    try:
        run_id = research.create(
            question="Resume the exact open bounded round after restart.",
            max_rounds=3,
            include_trading_reports=False,
        )
        context_id = f"context-{run_id}"
        with database.session_factory.begin() as session:
            row = session.get(QuantResearchRunORM, run_id)
            assert row is not None
            row.state = "running"
            row.current_node = "autoquant_session"
        attempt = ledger.reserve(run_id, context_id, 1)

        assert research.recover_interrupted() == 1
        assert research.get(run_id)["state"] == "paused"  # type: ignore[index]
        with pytest.raises(KeyError):
            ledger.completion(attempt.id)
    finally:
        research.close()
        database.engine.dispose()


def test_concurrent_resume_dispatches_only_the_transactional_paused_to_queued_winner(
    tmp_path: Path,
) -> None:
    from us_stock_quant.infrastructure.orm import QuantResearchRunORM

    database = Database.from_path(tmp_path / "resume-cas.sqlite3")
    database.initialize()
    research = QuantResearchService(
        database,
        tmp_path / "quant-research",
        exporter=ContextExporter(tmp_path / "quant-research"),
        harness=Harness(),
        inline=True,
    )
    try:
        run_id = research.create(
            question="Dispatch one exact resume winner only.",
            max_rounds=3,
            include_trading_reports=False,
        )
        with database.session_factory.begin() as session:
            row = session.get(QuantResearchRunORM, run_id)
            assert row is not None
            row.state = "paused"
            row.current_node = "resume"
        dispatches: list[str] = []
        research._dispatch = lambda _operation, selected: dispatches.append(selected)  # type: ignore[method-assign]

        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = tuple(executor.map(research.resume, (run_id, run_id)))

        assert outcomes == ("queued", "queued")
        assert dispatches == [run_id]
    finally:
        research.close()
        database.engine.dispose()


def test_process_shared_execution_lease_allows_one_model_dispatch_and_monotonic_takeover_fence(
    tmp_path: Path,
) -> None:
    from us_stock_quant.infrastructure.orm import QuantResearchRunORM

    database = Database.from_path(tmp_path / "execution-lease.sqlite3")
    database.initialize()
    runtime = tmp_path / "quant-research"
    first = QuantResearchService(
        database,
        runtime,
        exporter=ContextExporter(runtime),
        harness=Harness(),
        inline=True,
    )
    second = QuantResearchService(
        database,
        runtime,
        exporter=ContextExporter(runtime),
        harness=Harness(),
        inline=True,
    )
    started = Event()
    release = Event()

    class BlockingGraph:
        calls = 0

        def invoke(self, *_args: object, **_kwargs: object) -> None:
            self.calls += 1
            started.set()
            assert release.wait(timeout=5)

    graph = BlockingGraph()
    try:
        run_id = first.create(
            question="Fence duplicate model execution across services.",
            max_rounds=3,
            include_trading_reports=False,
        )
        first._graph = graph  # type: ignore[assignment]
        second._graph = graph  # type: ignore[assignment]
        with database.session_factory.begin() as session:
            row = session.get(QuantResearchRunORM, run_id)
            assert row is not None
            initial_fence = row.execution_fence
            row.state = "queued"
            row.current_node = "resume"
        with ThreadPoolExecutor(max_workers=2) as executor:
            owner = executor.submit(first._resume_from_checkpoint, run_id)
            assert started.wait(timeout=5)
            duplicate = executor.submit(second._resume_from_checkpoint, run_id)
            duplicate.result(timeout=2)
            assert graph.calls == 1
            release.set()
            owner.result(timeout=5)
        with database.session_factory() as session:
            row = session.get(QuantResearchRunORM, run_id)
            assert row is not None
            assert row.execution_fence == initial_fence + 1
            assert row.execution_owner_id is None

        first._graph = SimpleNamespace(invoke=lambda *_args, **_kwargs: None)  # type: ignore[assignment]
        first._resume_from_checkpoint(run_id)
        with database.session_factory() as session:
            row = session.get(QuantResearchRunORM, run_id)
            assert row is not None
            assert row.execution_fence == initial_fence + 2
    finally:
        release.set()
        first.close()
        second.close()
        database.engine.dispose()


def test_cancel_is_transactional_cas_and_never_overwrites_terminal_winner(
    service, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    from us_stock_quant.infrastructure.orm import QuantResearchRunORM

    research, _exporter, _harness = service
    run_id = research.create(
        question="Do not overwrite a concurrently completed run.",
        max_rounds=3,
        include_trading_reports=False,
    )
    stale = research.get(run_id)
    assert stale is not None
    stale["state"] = "running"
    with research.database.session_factory.begin() as session:
        row = session.get(QuantResearchRunORM, run_id)
        assert row is not None
        row.state = "succeeded"
        row.current_node = "complete"
    monkeypatch.setattr(research, "get", lambda _run_id: stale)

    research.cancel(run_id)

    with research.database.session_factory() as session:
        row = session.get(QuantResearchRunORM, run_id)
        assert row is not None
        assert row.state == "succeeded"


def test_cancel_closes_open_attempt_and_rejects_late_trial_callbacks(
    tmp_path: Path,
) -> None:
    from datetime import UTC, datetime

    from tests.application.test_factor_trial_ledger import proposal_payload
    from us_stock_quant.application.factor_research import AgentTrialLedger
    from us_stock_quant.infrastructure.orm import QuantResearchRunORM

    database = Database.from_path(tmp_path / "cancel-open-attempt.sqlite3")
    database.initialize()
    research = QuantResearchService(
        database,
        tmp_path / "quant-research",
        exporter=ContextExporter(tmp_path / "quant-research"),
        harness=Harness(),
        inline=True,
    )
    ledger = AgentTrialLedger(database, clock=lambda: datetime(2026, 8, 18, tzinfo=UTC))
    try:
        run_id = research.create(
            question="Cancel one open formal Agent attempt safely.",
            max_rounds=3,
            include_trading_reports=False,
        )
        context_id = f"context-{run_id}"
        with database.session_factory.begin() as session:
            row = session.get(QuantResearchRunORM, run_id)
            assert row is not None
            row.state = "running"
            row.current_node = "autoquant_session"
        attempt = ledger.reserve(run_id, context_id, 1)
        ledger.record_proposal(attempt.id, proposal_payload())

        research.cancel(run_id)

        run = research.get(run_id)
        assert run is not None
        assert run["state"] == "cancelled"
        assert run["completed_rounds"] == 1
        with database.session_factory() as session:
            stored = session.get(QuantResearchRunORM, run_id)
            assert stored is not None
            assert stored.runtime_round_offset == 1
        completion = ledger.completion(attempt.id)
        assert completion.verdict == "FAILED"
        assert completion.safe_error_code == "agent_cancelled"
        with pytest.raises(RuntimeError, match="not active"):
            ledger.complete(attempt.id, verdict="KEEP")
        with pytest.raises(RuntimeError, match="not active"):
            ledger.reserve(run_id, context_id, 2)
    finally:
        research.close()
        database.engine.dispose()


def test_failed_run_retains_absolute_completed_attempt_count(tmp_path: Path) -> None:
    from datetime import UTC, datetime

    from us_stock_quant.application.factor_research import AgentTrialLedger
    from us_stock_quant.infrastructure.orm import QuantResearchRunORM

    database = Database.from_path(tmp_path / "failed-attempt-count.sqlite3")
    database.initialize()
    research = QuantResearchService(
        database,
        tmp_path / "quant-research",
        exporter=ContextExporter(tmp_path / "quant-research"),
        harness=Harness(),
        inline=True,
    )
    ledger = AgentTrialLedger(database, clock=lambda: datetime(2026, 8, 18, tzinfo=UTC))
    research.trial_ledger = ledger
    try:
        run_id = research.create(
            question="Retain the failed run's exact completed attempt count.",
            max_rounds=3,
            include_trading_reports=False,
        )
        context_id = f"context-{run_id}"
        with database.session_factory.begin() as session:
            row = session.get(QuantResearchRunORM, run_id)
            assert row is not None
            row.state = "running"
            row.current_node = "autoquant_session"
        attempt = ledger.reserve(run_id, context_id, 1)
        ledger.fail(attempt.id, code="agent_response_invalid")

        research._fail(run_id)

        run = research.get(run_id)
        assert run is not None
        assert run["state"] == "failed"
        assert run["completed_rounds"] == 1
    finally:
        research.close()
        database.engine.dispose()


def test_failed_terminal_attempt_has_fixed_safe_timeline_evidence() -> None:
    attempt_id = "a" * 64

    evidence = QuantResearchService._safe_trial(
        {
            "round": 1,
            "verdict": "FAILED",
            "experiment_id": f"persisted-{attempt_id[:32]}",
            "attempt_id": attempt_id,
            "safe_error_code": "agent_response_invalid",
        },
        expected_round=1,
    )

    assert evidence == {
        "round": 1,
        "hypothesis": "Agent trial ended at a safe terminal boundary.",
        "verdict": "FAILED",
        "experiment_id": f"persisted-{attempt_id[:32]}",
        "safe_error_code": "agent_response_invalid",
    }


def test_history_is_newest_first_and_cursor_stable(service) -> None:  # type: ignore[no-untyped-def]
    research, _exporter, _harness = service
    ids = [
        research.create(
            question=f"Question {index}",
            max_rounds=3,
            include_trading_reports=False,
        )
        for index in range(3)
    ]

    first, cursor = research.list(limit=2)
    second, next_cursor = research.list(limit=2, cursor=cursor)

    assert [item["id"] for item in first] == list(reversed(ids[-2:]))
    assert [item["id"] for item in second] == [ids[0]]
    assert cursor is not None
    assert next_cursor is None


@pytest.mark.parametrize(
    ("harness_status", "expected_state"),
    [("stopped", "succeeded"), ("failed", "failed")],
)
def test_formal_completion_persists_factors_final_evaluation_strategy_and_real_ids(
    tmp_path: Path,
    harness_status: str,
    expected_state: str,
) -> None:
    from datetime import UTC, datetime

    from tests.application.test_factor_research import (
        development_panel,
        judge_panel,
        judge_recipe,
        proposal,
    )
    from us_stock_quant.application.factor_research import (
        AgentTrialLedger,
        FactorResearchService,
    )
    from us_stock_quant.application.strategy_compiler import StrategyCompiler
    from us_stock_quant.domain.signals import canonical_checksum
    from us_stock_quant.infrastructure.orm import (
        FactorCandidateLockORM,
        FactorEvaluationORM,
        FactorVersionORM,
        QuantResearchRunORM,
        StrategyVersionORM,
    )
    from us_stock_quant.infrastructure.research_artifacts import ResearchArtifactStore

    class FormalExporter(ContextExporter):
        def freeze(self, run_id: str, **kwargs: object) -> ResearchContextArtifact:
            artifact = super().freeze(run_id, **kwargs)  # type: ignore[arg-type]
            return ResearchContextArtifact(
                id="golden-context",
                checksum="b" * 64,
                relative_path=artifact.relative_path,
                manifest={**artifact.manifest, "strategy_id": "strategy-price-baseline-v2"},
                agent_relative_path=artifact.agent_relative_path,
                agent_manifest=artifact.agent_manifest,
            )

    database = Database.from_path(tmp_path / "formal.sqlite3")
    database.initialize()
    ledger = AgentTrialLedger(database, clock=lambda: datetime(2026, 8, 18, tzinfo=UTC))
    candidate = judge_recipe()
    exact_proposal = proposal(candidate)

    class FormalHarness(Harness):
        def run(
            self,
            context: ResearchContextArtifact,
            *,
            question: str,
            max_rounds: int,
            run_id: str,
        ) -> HarnessResult:
            attempt = ledger.reserve(run_id, context.id, 1)
            ledger.record_proposal(attempt.id, exact_proposal)
            ledger.complete(attempt.id, verdict="KEEP")
            return HarnessResult(
                campaign_id="campaign-formal",
                status=harness_status,
                reason="One candidate is ready for the formal boundary",
                rounds_completed=1,
                verdicts={"KEEP": 1, "REVERT": 0, "CRASH": 0},
                report={"conclusion": exact_proposal["conclusion"]},
                trials=(
                    {
                        "round": 1,
                        "verdict": "KEEP",
                        "experiment_id": "experiment-formal-1",
                        "attempt_id": attempt.id,
                        "proposal": exact_proposal,
                    },
                ),
            )

    class Lifecycle:
        def __init__(self) -> None:
            self.scheduled: list[dict[str, str]] = []
            self.ran: list[str] = []

        def schedule(self, **kwargs: str):  # type: ignore[no-untyped-def]
            self.scheduled.append(kwargs)
            return SimpleNamespace(id="factor-lifecycle-1")

        def run(self, job_id: str) -> None:
            self.ran.append(job_id)

    lifecycle = Lifecycle()

    code_checksum = canonical_checksum(
        {"compiler": "bounded-factor-expression-v1", "recipe": candidate.to_json()}
    )

    class Builder:
        def build(
            self,
            factor_version_id: str,
            context_snapshot_id: str,
            *,
            agent_visible: bool,
        ):  # type: ignore[no-untyped-def]
            assert context_snapshot_id == "golden-context"
            return (
                development_panel(candidate, code_checksum)
                if agent_visible
                else judge_panel(candidate, code_checksum)
            )

    artifact_store = ResearchArtifactStore(tmp_path / "runtime")
    factor_research = FactorResearchService(
        database,
        panel_builder=Builder(),
        artifact_store=artifact_store,
        trial_ledger=ledger,
        clock=lambda: datetime(2026, 8, 18, tzinfo=UTC),
    )
    research = QuantResearchService(
        database,
        tmp_path / "quant-research",
        exporter=FormalExporter(tmp_path / "quant-research"),
        harness=FormalHarness(),
        factor_research=factor_research,
        strategy_compiler=StrategyCompiler(
            database,
            artifact_store=artifact_store,
            clock=lambda: datetime(2026, 8, 18, 1, tzinfo=UTC),
        ),
        trial_ledger=ledger,
        lifecycle=lifecycle,
        inline=True,
    )
    try:
        run_id = research.create(
            question="Promote one exact bounded factor proposal.",
            max_rounds=3,
            include_trading_reports=False,
        )
        research.approve(run_id)

        run = research.get(run_id)
        assert run is not None
        assert run["state"] == expected_state
        if expected_state == "failed":
            assert run["formal_factor_version_ids"] == []
            assert run["formal_evaluation_ids"] == []
            assert run["formal_strategy_version_id"] is None
            assert run["report"] is None
            assert run["error"] == {
                "code": "quant_research_failed",
                "message": "The quantitative research run failed.",
                "details": {},
                "retryable": False,
            }
            with database.session_factory() as session:
                assert (
                    session.query(FactorVersionORM).filter_by(created_by_run_id=run_id).count() == 1
                )
                assert session.query(FactorEvaluationORM).count() == 0
                assert session.query(FactorCandidateLockORM).count() == 0
                assert (
                    session.query(StrategyVersionORM).filter_by(created_by_run_id=run_id).count()
                    == 0
                )
            assert lifecycle.scheduled == []
            assert lifecycle.ran == []
            return
        assert len(run["formal_factor_version_ids"]) == 1
        assert len(run["formal_evaluation_ids"]) == 1
        assert len(run["formal_strategy_version_id"]) == 64
        with database.session_factory() as session:
            stored = session.get(QuantResearchRunORM, run_id)
            assert stored is not None
            assert stored.runtime_round_offset == 1
            assert stored.formal_state == "completed"
        assert run["report"] == {
            "conclusion": exact_proposal["conclusion"],
            "factor_version_ids": run["formal_factor_version_ids"],
            "evaluation_ids": run["formal_evaluation_ids"],
            "strategy_version_id": run["formal_strategy_version_id"],
        }
        with database.session_factory() as session:
            assert session.query(FactorVersionORM).filter_by(created_by_run_id=run_id).count() == 1
            assert session.query(FactorEvaluationORM).count() == 1
            assert session.query(FactorCandidateLockORM).filter_by(run_id=run_id).count() == 1
            assert (
                session.query(StrategyVersionORM).filter_by(created_by_run_id=run_id).count() == 1
            )
        assert lifecycle.scheduled == [
            {
                "run_id": run_id,
                "context_snapshot_id": "golden-context",
                "strategy_version_id": run["formal_strategy_version_id"],
                "input_checksum": canonical_checksum(
                    {
                        "authority": "northstar-factor-lifecycle-input-v1",
                        "run_id": run_id,
                        "context_snapshot_id": "golden-context",
                        "context_checksum": "b" * 64,
                        "strategy_version_id": run["formal_strategy_version_id"],
                        "factor_version_ids": run["formal_factor_version_ids"],
                        "evaluation_ids": run["formal_evaluation_ids"],
                    }
                ),
            }
        ]
        assert lifecycle.ran == ["factor-lifecycle-1"]
        assert [item["node"] for item in research.timeline(run_id)][-3:] == [
            "complete",
            "backtest_queued",
            "backtest_completed",
        ]
    finally:
        research.close()
        database.engine.dispose()
