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
from us_stock_quant.infrastructure.alpaca_sip_provider import EvidenceProviderError
from us_stock_quant.infrastructure.provider_errors import ProviderError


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
    def __init__(self, operations: object, backups: object | None = None) -> None:
        self.operations = operations
        self.backups = backups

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


def test_refresh_live_reports_sip_entitlement_without_exposing_provider_payload(
    monkeypatch, tmp_path, capsys
) -> None:  # type: ignore[no-untyped-def]
    publication = SimpleNamespace(
        run=lambda **_kwargs: (_ for _ in ()).throw(
            EvidenceProviderError(
                "evidence_entitlement_unavailable",
                False,
                provider="alpaca_sip",
                dataset="us_equity_daily_bars",
            )
        )
    )
    container = SimpleNamespace(live_publication=publication, close=lambda: None)
    monkeypatch.setattr("us_stock_quant.cli.Container.for_demo", lambda _runtime: container)

    assert main(["--runtime", str(tmp_path), "refresh-live", "--years", "10"]) == 2
    output = capsys.readouterr().out
    assert "credential" not in output.lower()
    assert json.loads(output)["error"] == {
        "code": "evidence_entitlement_unavailable",
        "message": "The command could not be completed.",
        "details": {
            "dataset": "us_equity_daily_bars",
            "provider": "alpaca_sip",
        },
        "retryable": False,
    }


def test_refresh_live_reports_the_exact_non_sip_evidence_source(
    monkeypatch, tmp_path, capsys
) -> None:  # type: ignore[no-untyped-def]
    publication = SimpleNamespace(
        run=lambda **_kwargs: (_ for _ in ()).throw(
            EvidenceProviderError(
                "evidence_invalid_response",
                False,
                provider="cboe_indices",
                dataset="us_index_daily_bars",
            )
        )
    )
    container = SimpleNamespace(live_publication=publication, close=lambda: None)
    monkeypatch.setattr("us_stock_quant.cli.Container.for_demo", lambda _runtime: container)

    assert main(["--runtime", str(tmp_path), "refresh-live", "--years", "10"]) == 2
    assert json.loads(capsys.readouterr().out)["error"] == {
        "code": "evidence_invalid_response",
        "message": "The command could not be completed.",
        "details": {
            "dataset": "us_index_daily_bars",
            "provider": "cboe_indices",
        },
        "retryable": False,
    }


def test_refresh_live_reports_the_exact_structured_provider_source(
    monkeypatch, tmp_path, capsys
) -> None:  # type: ignore[no-untyped-def]
    publication = SimpleNamespace(
        run=lambda **_kwargs: (_ for _ in ()).throw(
            ProviderError(
                "safe",
                category="network",
                retryable=True,
                provider="federal_reserve_fred",
                dataset="daily_rates",
            )
        )
    )
    container = SimpleNamespace(live_publication=publication, close=lambda: None)
    monkeypatch.setattr("us_stock_quant.cli.Container.for_demo", lambda _runtime: container)

    assert main(["--runtime", str(tmp_path), "refresh-live", "--years", "10"]) == 2
    assert json.loads(capsys.readouterr().out)["error"] == {
        "code": "formal_provider_network_unavailable",
        "message": "The command could not be completed.",
        "details": {
            "category": "network",
            "dataset": "daily_rates",
            "provider": "federal_reserve_fred",
        },
        "retryable": True,
    }


class _Backups:
    def create(self, kind: str):  # type: ignore[no-untyped-def]
        assert kind == "daily"
        return SimpleNamespace(backup_id="backup-safe", checksum="b" * 64)

    def verify(self, backup_id: str):  # type: ignore[no-untyped-def]
        assert backup_id == "backup-safe"
        return SimpleNamespace(backup_id=backup_id, checksum="b" * 64)

    def restore(self, backup_id: str, target):  # type: ignore[no-untyped-def]
        assert backup_id == "backup-safe"
        return SimpleNamespace(
            path=target,
            database_integrity="ok",
            foreign_keys="ok",
            schema_revision="20260824_0017",
        )

    def list(self, kind=None):  # type: ignore[no-untyped-def]
        assert kind is None
        return (SimpleNamespace(backup_id="backup-safe", kind="daily"),)


def test_backup_cli_create_verify_restore_and_list_are_safe_json(
    monkeypatch, tmp_path, capsys
) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(
        "us_stock_quant.cli.Container.for_demo",
        lambda _runtime: _Container(_Operations(), _Backups()),
    )

    assert main(["--runtime", str(tmp_path), "backup", "create", "--kind", "daily"]) == 0
    assert json.loads(capsys.readouterr().out)["backup_id"] == "backup-safe"
    assert main(["--runtime", str(tmp_path), "backup", "verify", "backup-safe"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "verified"
    target = tmp_path / "restored"
    assert (
        main(
            [
                "--runtime",
                str(tmp_path),
                "backup",
                "restore",
                "backup-safe",
                "--target",
                str(target),
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["database_integrity"] == "ok"
    assert main(["--runtime", str(tmp_path), "backup", "list"]) == 0
    assert json.loads(capsys.readouterr().out)["backups"] == [
        {"backup_id": "backup-safe", "kind": "daily"}
    ]


def test_local_services_cli_renders_and_reports_fixed_labels(monkeypatch, tmp_path, capsys) -> None:  # type: ignore[no-untyped-def]
    calls: list[list[str]] = []

    def run(arguments, **_options):  # type: ignore[no-untyped-def]
        calls.append([str(value) for value in arguments])
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr("us_stock_quant.cli.subprocess.run", run)
    project = tmp_path / "project"
    target = tmp_path / "agents"
    python = tmp_path / "python"
    for path in (project, target):
        path.mkdir()
    python.write_bytes(b"python")

    assert (
        main(
            [
                "--runtime",
                str(tmp_path / "runtime"),
                "local-services",
                "render",
                "--project",
                str(project),
                "--python",
                str(python),
                "--target",
                str(target),
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out) == {"status": "rendered"}
    assert calls[0][-1] == "--render-only"

    assert main(["local-services", "status"]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status == {
        "services": [
            {"label": "com.northstar.api", "loaded": True},
            {"label": "com.northstar.operations", "loaded": True},
        ]
    }
