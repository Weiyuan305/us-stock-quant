from __future__ import annotations

from pathlib import Path
from threading import Event
from time import monotonic, sleep

import pytest

from us_stock_quant.application.quant_research import (
    HarnessResult,
    QuantResearchService,
    ResearchContextArtifact,
)
from us_stock_quant.infrastructure.database import Database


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
                "snapshot_id": "live-snapshot-1",
                "strategy_id": "price-baseline-v2",
                "question": question,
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
        "shadow_strategy_id": None,
    }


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
