from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from us_stock_quant.domain.operations import (
    BackupManifest,
    BackupMember,
    OperationFailure,
    OperationRunRecord,
    OperationStepRecord,
)

NOW = datetime(2026, 8, 24, 9, tzinfo=UTC)


@pytest.mark.parametrize(
    ("code", "retryable"),
    [
        ("schema_audit_failed", False),
        ("backup_failed", True),
        ("live_refresh_failed", True),
        ("holding_sync_partial", True),
        ("news_refresh_partial", True),
        ("evidence_authentication_failed", False),
        ("evidence_entitlement_unavailable", False),
        ("evidence_rate_limited", True),
        ("evidence_provider_unavailable", True),
        ("evidence_invalid_response", False),
        ("evidence_conflict", False),
        ("restore_verification_failed", False),
        ("notification_failed", True),
        ("capital_readiness_failed", False),
        ("health_check_failed", True),
    ],
)
def test_operation_failure_accepts_only_fixed_safe_pairs(code: str, retryable: bool) -> None:
    assert OperationFailure(code=code, retryable=retryable).code == code


@pytest.mark.parametrize(
    ("code", "retryable"),
    [
        ("api_key=secret", True),
        ("raw provider exception", False),
        ("backup_failed", False),
        ("notification_failed", 1),
    ],
)
def test_operation_failure_rejects_raw_or_wrong_safe_values(code: str, retryable: object) -> None:
    with pytest.raises(ValueError, match="safe operation error is invalid"):
        OperationFailure(code=code, retryable=retryable)  # type: ignore[arg-type]


def test_operation_records_are_content_addressed_and_immutable() -> None:
    step = OperationStepRecord.create(
        run_id="run-1",
        sequence=1,
        phase="schema_audit",
        status="succeeded",
        attempt=1,
        owner="owner-1",
        fence=1,
        started_at=NOW,
        completed_at=NOW,
        input_checksum="a" * 64,
        output_checksum="b" * 64,
        failure=None,
    )
    run = OperationRunRecord.create(
        target_session=date(2026, 8, 21),
        trigger_kind="scheduled",
        status="succeeded",
        steps=(step,),
        created_at=NOW,
    )

    assert run.steps == (step,)
    assert len(run.id) == 64
    assert len(run.checksum) == 64
    with pytest.raises((AttributeError, TypeError)):
        run.steps += (step,)  # type: ignore[misc]


def test_backup_manifest_sorts_members_and_binds_every_byte() -> None:
    manifest = BackupManifest.create(
        backup_id="backup-1",
        kind="daily",
        created_at=NOW,
        members=(
            BackupMember(path="snapshots/a/manifest.json", size=2, sha256="b" * 64),
            BackupMember(path="quant.sqlite3", size=1, sha256="a" * 64),
        ),
        schema_revision="20260824_0017",
    )

    assert tuple(item.path for item in manifest.members) == (
        "quant.sqlite3",
        "snapshots/a/manifest.json",
    )
    assert len(manifest.checksum) == 64


@pytest.mark.parametrize("path", ["/tmp/x", "../x", "a/../../x", "", ".hidden"])
def test_backup_manifest_rejects_unsafe_member_paths(path: str) -> None:
    with pytest.raises(ValueError, match="backup member is invalid"):
        BackupMember(path=path, size=1, sha256="a" * 64)
