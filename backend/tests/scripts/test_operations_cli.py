from __future__ import annotations

import json
from datetime import UTC, date, datetime
from types import SimpleNamespace

from us_stock_quant.application.operations import (
    OperationPhaseOutcome,
    OperationsExecutionResult,
    OperationsRuntimeStatus,
)
from us_stock_quant.cli import main
from us_stock_quant.domain.signals import canonical_checksum


class _Operations:
    def run_due(self) -> OperationsExecutionResult:
        return OperationsExecutionResult(
            id="run-safe",
            target_session=date(2026, 8, 21),
            status="succeeded",
            phases=("schema_audit", "live_publication"),
            safe_failure=None,
            output_checksum="a" * 64,
        )

    def status(self) -> OperationsRuntimeStatus:
        return OperationsRuntimeStatus(
            runner="idle",
            last_completed_session=date(2026, 8, 21),
            current_run=self.run_due(),
            next_due_at=datetime(2026, 8, 24, 21, 30, tzinfo=UTC),
            generated_at=datetime(2026, 8, 24, 13, tzinfo=UTC),
        )

    def evidence_refresh(
        self, symbols: tuple[str, ...], start: date, end: date
    ) -> OperationPhaseOutcome:
        assert symbols == ("AAPL", "SPY")
        assert start == end == date(2026, 8, 21)
        return OperationPhaseOutcome.succeeded(canonical_checksum({"scope": list(symbols)}))


class _Container:
    def __init__(self, operations: object) -> None:
        self.operations = operations

    def close(self) -> None:
        return None


def test_operations_cli_run_status_and_evidence_are_strict_json(
    monkeypatch, tmp_path, capsys
) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(
        "us_stock_quant.cli.Container.for_demo", lambda _runtime: _Container(_Operations())
    )

    assert main(["--runtime", str(tmp_path), "operations", "run-due"]) == 0
    run = json.loads(capsys.readouterr().out)
    assert run == {
        "output_checksum": "a" * 64,
        "run_id": "run-safe",
        "status": "succeeded",
        "target_session": "2026-08-21",
    }
    assert main(["--runtime", str(tmp_path), "operations", "status"]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["runner"] == "idle"
    assert status["last_completed_session"] == "2026-08-21"
    assert (
        main(
            [
                "--runtime",
                str(tmp_path),
                "operations",
                "evidence-refresh",
                "--symbols",
                "SPY,AAPL",
                "--start",
                "2026-08-21",
                "--end",
                "2026-08-21",
            ]
        )
        == 0
    )
    evidence = json.loads(capsys.readouterr().out)
    assert evidence["status"] == "succeeded"


def test_operations_cli_failure_never_exposes_raw_exception(monkeypatch, tmp_path, capsys) -> None:  # type: ignore[no-untyped-def]
    operations = SimpleNamespace(
        run_due=lambda: (_ for _ in ()).throw(RuntimeError("api_key=super-secret"))
    )
    monkeypatch.setattr(
        "us_stock_quant.cli.Container.for_demo", lambda _runtime: _Container(operations)
    )

    assert main(["--runtime", str(tmp_path), "operations", "run-due"]) == 2
    output = capsys.readouterr().out
    assert "super-secret" not in output
    assert json.loads(output)["error"]["code"] == "cli_validation_failed"
