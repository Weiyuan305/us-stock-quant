from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import PurePosixPath
from types import MappingProxyType
from typing import Literal

_CHECKSUM = re.compile(r"^[0-9a-f]{64}$")
OPERATION_FAILURES = MappingProxyType(
    {
        "schema_audit_failed": False,
        "backup_failed": True,
        "license_missing": False,
        "reauthorization_required": False,
        "rate_limited": True,
        "bootstrap_in_progress": True,
        "provider_unavailable": True,
        "schema_changed": False,
        "evidence_mismatch": False,
        "point_in_time_incomplete": False,
        "live_refresh_failed": True,
        "strategy_validation_failed": True,
        "holding_sync_partial": True,
        "news_refresh_partial": True,
        "evidence_authentication_failed": False,
        "evidence_entitlement_unavailable": False,
        "evidence_rate_limited": True,
        "evidence_provider_unavailable": True,
        "evidence_invalid_response": False,
        "evidence_conflict": False,
        "restore_verification_failed": False,
        "notification_failed": True,
        "capital_readiness_failed": False,
        "health_check_failed": True,
    }
)
_PHASES = frozenset(
    {
        "schema_audit",
        "pre_backup",
        "data_bootstrap",
        "live_publication",
        "strategy_validation",
        "holding_overlay",
        "news",
        "evidence",
        "capital_readiness",
        "health",
        "post_backup",
    }
)
_STATUSES = frozenset({"queued", "running", "succeeded", "partial", "failed", "skipped"})


def _checksum(value: object) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _aware(value: object) -> datetime:
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("operation timestamp is invalid")
    return value.astimezone(UTC)


def _sha(value: object, field: str) -> str:
    if type(value) is not str or not _CHECKSUM.fullmatch(value):
        raise ValueError(f"{field} is invalid")
    return value


@dataclass(frozen=True, slots=True)
class OperationFailure:
    code: str
    retryable: bool

    def __post_init__(self) -> None:
        if type(self.code) is not str or type(self.retryable) is not bool:
            raise ValueError("safe operation error is invalid") from None
        if OPERATION_FAILURES.get(self.code) is not self.retryable:
            raise ValueError("safe operation error is invalid") from None


@dataclass(frozen=True, slots=True)
class OperationStepRecord:
    id: str
    run_id: str
    sequence: int
    phase: str
    status: str
    attempt: int
    owner: str
    fence: int
    started_at: datetime
    completed_at: datetime | None
    input_checksum: str
    output_checksum: str | None
    failure: OperationFailure | None
    checksum: str

    @classmethod
    def create(cls, **value: object) -> OperationStepRecord:
        run_id, phase, status, owner = (
            value["run_id"],
            value["phase"],
            value["status"],
            value["owner"],
        )
        sequence, attempt, fence = value["sequence"], value["attempt"], value["fence"]
        if (
            type(run_id) is not str
            or not run_id
            or phase not in _PHASES
            or status not in _STATUSES
            or type(owner) is not str
            or not owner
            or type(sequence) is not int
            or sequence < 1
            or type(attempt) is not int
            or attempt < 1
            or type(fence) is not int
            or fence < 1
        ):
            raise ValueError("operation step is invalid")
        started = _aware(value["started_at"])
        completed = None if value["completed_at"] is None else _aware(value["completed_at"])
        if completed is not None and completed < started:
            raise ValueError("operation step is invalid")
        input_checksum = _sha(value["input_checksum"], "operation input checksum")
        output_checksum = (
            None
            if value["output_checksum"] is None
            else _sha(value["output_checksum"], "operation output checksum")
        )
        failure = value["failure"]
        if failure is not None and not isinstance(failure, OperationFailure):
            raise ValueError("operation step is invalid")
        content = {
            "run_id": run_id,
            "sequence": sequence,
            "phase": phase,
            "status": status,
            "attempt": attempt,
            "owner": owner,
            "fence": fence,
            "started_at": started.isoformat(),
            "completed_at": None if completed is None else completed.isoformat(),
            "input_checksum": input_checksum,
            "output_checksum": output_checksum,
            "failure": None
            if failure is None
            else {"code": failure.code, "retryable": failure.retryable},
        }
        checksum = _checksum(content)
        return cls(
            id=_checksum({"run_id": run_id, "sequence": sequence, "attempt": attempt}),
            run_id=run_id,
            sequence=sequence,
            phase=phase,
            status=status,
            attempt=attempt,
            owner=owner,
            fence=fence,
            started_at=started,
            completed_at=completed,
            input_checksum=input_checksum,
            output_checksum=output_checksum,
            failure=failure,
            checksum=checksum,
        )


@dataclass(frozen=True, slots=True)
class OperationRunRecord:
    id: str
    target_session: date
    trigger_kind: Literal["scheduled", "manual", "catch_up"]
    status: str
    steps: tuple[OperationStepRecord, ...]
    created_at: datetime
    checksum: str

    @classmethod
    def create(
        cls,
        *,
        target_session: date,
        trigger_kind: str,
        status: str,
        steps: tuple[OperationStepRecord, ...],
        created_at: datetime,
    ) -> OperationRunRecord:
        if (
            type(target_session) is not date
            or trigger_kind not in {"scheduled", "manual", "catch_up"}
            or status not in _STATUSES
            or not isinstance(steps, tuple)
            or any(not isinstance(step, OperationStepRecord) for step in steps)
        ):
            raise ValueError("operation run is invalid")
        if tuple(step.sequence for step in steps) != tuple(range(1, len(steps) + 1)):
            raise ValueError("operation run is invalid")
        observed = _aware(created_at)
        content = {
            "target_session": target_session.isoformat(),
            "trigger_kind": trigger_kind,
            "status": status,
            "step_checksums": [step.checksum for step in steps],
            "created_at": observed.isoformat(),
        }
        checksum = _checksum(content)
        return cls(
            id=_checksum(
                {"target_session": target_session.isoformat(), "trigger_kind": trigger_kind}
            ),
            target_session=target_session,
            trigger_kind=trigger_kind,
            status=status,
            steps=steps,
            created_at=observed,
            checksum=checksum,
        )


@dataclass(frozen=True, slots=True)
class BackupMember:
    path: str
    size: int
    sha256: str

    def __post_init__(self) -> None:
        if type(self.path) is not str or type(self.size) is not int or self.size < 0:
            raise ValueError("backup member is invalid")
        path = PurePosixPath(self.path)
        if (
            path.is_absolute()
            or not path.parts
            or any(part in {"", ".", ".."} or part.startswith(".") for part in path.parts)
            or not _CHECKSUM.fullmatch(self.sha256)
        ):
            raise ValueError("backup member is invalid")


@dataclass(frozen=True, slots=True)
class BackupManifest:
    backup_id: str
    kind: Literal["daily", "weekly", "monthly"]
    created_at: datetime
    members: tuple[BackupMember, ...]
    schema_revision: str
    checksum: str

    @classmethod
    def create(
        cls,
        *,
        backup_id: str,
        kind: str,
        created_at: datetime,
        members: tuple[BackupMember, ...],
        schema_revision: str,
    ) -> BackupManifest:
        if (
            type(backup_id) is not str
            or not backup_id
            or kind not in {"daily", "weekly", "monthly"}
            or not isinstance(members, tuple)
            or not members
            or any(not isinstance(item, BackupMember) for item in members)
            or type(schema_revision) is not str
            or not schema_revision
        ):
            raise ValueError("backup manifest is invalid")
        ordered = tuple(sorted(members, key=lambda item: item.path))
        if len({item.path for item in ordered}) != len(ordered):
            raise ValueError("backup manifest is invalid")
        observed = _aware(created_at)
        content = {
            "backup_id": backup_id,
            "kind": kind,
            "created_at": observed.isoformat(),
            "members": [
                {"path": item.path, "size": item.size, "sha256": item.sha256} for item in ordered
            ],
            "schema_revision": schema_revision,
        }
        return cls(
            backup_id=backup_id,
            kind=kind,
            created_at=observed,
            members=ordered,
            schema_revision=schema_revision,
            checksum=_checksum(content),
        )
