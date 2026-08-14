from __future__ import annotations

from pathlib import Path

import pytest

from us_stock_quant.application.run_manager import RunManager
from us_stock_quant.infrastructure.database import Database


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
