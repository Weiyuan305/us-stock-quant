from __future__ import annotations

import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from us_stock_quant.application.run_manager import RunManager
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import RunORM


def test_recovery_is_explicit_so_a_peer_cli_cannot_fail_active_api_runs(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "abandoned-runs.sqlite3")
    database.initialize()
    now = datetime.now(UTC)
    with database.session_factory.begin() as session:
        session.add_all(
            [
                RunORM(
                    id="run-abandoned-queued",
                    kind="factor_discovery",
                    state="queued",
                    progress=0.0,
                    result_id=None,
                    error_json=None,
                    completed_at=None,
                    created_at=now,
                    updated_at=now,
                ),
                RunORM(
                    id="run-abandoned-running",
                    kind="factor_discovery",
                    state="running",
                    progress=0.4,
                    result_id=None,
                    error_json=None,
                    completed_at=None,
                    created_at=now,
                    updated_at=now,
                ),
                RunORM(
                    id="run-already-succeeded",
                    kind="factor_discovery",
                    state="succeeded",
                    progress=1.0,
                    result_id="batch-existing",
                    error_json=None,
                    completed_at=now,
                    created_at=now,
                    updated_at=now,
                ),
            ]
        )

    runs = RunManager(database, inline=True)
    try:
        for run_id in ("run-abandoned-queued", "run-abandoned-running"):
            still_active = runs.get(run_id)
            assert still_active is not None
            assert still_active["state"] in {"queued", "running"}

        assert runs.recover_abandoned() == 2
        expected_error = {
            "code": "run_interrupted_by_restart",
            "message": "The background operation was interrupted by a service restart.",
            "details": {"reason": "service_restart"},
            "retryable": True,
        }
        for run_id in ("run-abandoned-queued", "run-abandoned-running"):
            recovered = runs.get(run_id)
            assert recovered is not None
            assert recovered["state"] == "failed"
            assert recovered["progress"] == 1.0
            assert recovered["result_id"] is None
            assert recovered["error"] == expected_error
            with database.session_factory() as session:
                assert session.get(RunORM, run_id).completed_at is not None  # type: ignore[union-attr]

        succeeded = runs.get("run-already-succeeded")
        assert succeeded is not None
        assert succeeded["state"] == "succeeded"
        assert succeeded["result_id"] == "batch-existing"

        fresh_id = runs.submit("factor_discovery", lambda: "batch-fresh")
        fresh = runs.get(fresh_id)
        assert fresh is not None
        assert fresh["state"] == "succeeded"
        assert fresh["result_id"] == "batch-fresh"
    finally:
        runs.shutdown()
        database.engine.dispose()


def test_submit_accepts_a_caller_owned_safe_run_id(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "caller-run.sqlite3")
    database.initialize()
    runs = RunManager(database, inline=True)
    try:
        run_id = runs.submit(
            "holding_sync",
            lambda: "portfolio-intc",
            request={"portfolio_id": "portfolio-intc"},
            run_id="run-holding-owned",
        )
        stored = runs.get(run_id)
        assert run_id == "run-holding-owned"
        assert stored is not None
        assert stored["state"] == "succeeded"
        assert stored["result_id"] == "portfolio-intc"
    finally:
        runs.shutdown()
        database.engine.dispose()


@pytest.mark.parametrize("run_id", ["", "x" * 65, " run-space "])
def test_submit_rejects_invalid_caller_run_id(tmp_path: Path, run_id: str) -> None:
    database = Database.from_path(tmp_path / "invalid-run.sqlite3")
    database.initialize()
    runs = RunManager(database, inline=True)
    try:
        with pytest.raises(ValueError, match="invalid run id"):
            runs.submit("holding_sync", lambda: None, run_id=run_id)
    finally:
        runs.shutdown()
        database.engine.dispose()


def test_progressive_run_persists_only_monotonic_incomplete_progress(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "progressive-run.sqlite3")
    database.initialize()
    runs = RunManager(database, inline=True)
    observed: list[float] = []

    def operation(report):  # type: ignore[no-untyped-def]
        report(0.2)
        observed.append(float(runs.get("run-progressive")["progress"]))  # type: ignore[index]
        report(0.6)
        observed.append(float(runs.get("run-progressive")["progress"]))  # type: ignore[index]
        report(0.6)
        with pytest.raises(ValueError, match="backwards"):
            report(0.4)
        with pytest.raises(ValueError, match="below 1"):
            report(1.0)
        return "live-snapshot"

    try:
        run_id = runs.submit_progressive(
            "data_refresh",
            operation,
            run_id="run-progressive",
        )

        assert run_id == "run-progressive"
        assert observed == [0.2, 0.6]
        stored = runs.get(run_id)
        assert stored is not None
        assert stored["state"] == "succeeded"
        assert stored["progress"] == 1.0
    finally:
        runs.shutdown()
        database.engine.dispose()


def test_progressive_submit_reuses_matching_active_run_without_using_second_worker(
    tmp_path: Path,
) -> None:
    database = Database.from_path(tmp_path / "deduplicated-run.sqlite3")
    database.initialize()
    runs = RunManager(database, inline=False)
    entered = threading.Event()
    release = threading.Event()
    second_called = threading.Event()

    def first_operation(report):  # type: ignore[no-untyped-def]
        report(0.2)
        entered.set()
        assert release.wait(timeout=5)
        return "live-snapshot"

    def second_operation(_report):  # type: ignore[no-untyped-def]
        second_called.set()
        return "must-not-run"

    try:
        first_id = runs.submit_progressive(
            "data_refresh",
            first_operation,
            request={"mode": "live"},
            reuse_active=True,
        )
        assert entered.wait(timeout=5)

        second_id = runs.submit_progressive(
            "data_refresh",
            second_operation,
            request={"mode": "live"},
            reuse_active=True,
        )

        assert second_id == first_id
        assert second_called.is_set() is False
        active = runs.get(first_id)
        assert active is not None
        assert active["state"] == "running"
        assert active["progress"] == 0.2

        release.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            stored = runs.get(first_id)
            if stored is not None and stored["state"] == "succeeded":
                break
            time.sleep(0.01)
        assert stored is not None
        assert stored["state"] == "succeeded"
        assert stored["result_id"] == "live-snapshot"
    finally:
        release.set()
        runs.shutdown()
        database.engine.dispose()
