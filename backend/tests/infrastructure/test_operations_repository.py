from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from us_stock_quant.domain.operations import OperationFailure
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.operations_repository import OperationsRepository

NOW = datetime(2026, 8, 24, 13, tzinfo=UTC)


def _repository(path: Path) -> tuple[Database, OperationsRepository]:
    database = Database.from_path(path)
    database.initialize()
    return database, OperationsRepository(database)


def test_one_owner_wins_and_expired_lease_gets_a_new_fence(tmp_path: Path) -> None:
    database, repository = _repository(tmp_path / "operations.sqlite3")
    try:
        first = repository.reserve(
            target_session=date(2026, 8, 21),
            trigger_kind="scheduled",
            input_checksum="a" * 64,
            owner="owner-a",
            now=NOW,
            lease=timedelta(minutes=5),
        )
        blocked = repository.reserve(
            target_session=date(2026, 8, 21),
            trigger_kind="scheduled",
            input_checksum="a" * 64,
            owner="owner-b",
            now=NOW + timedelta(minutes=1),
            lease=timedelta(minutes=5),
        )
        takeover = repository.reserve(
            target_session=date(2026, 8, 21),
            trigger_kind="scheduled",
            input_checksum="a" * 64,
            owner="owner-b",
            now=NOW + timedelta(minutes=6),
            lease=timedelta(minutes=5),
        )

        assert first.acquired is True and first.fence == 1
        assert blocked.acquired is False and blocked.run_id == first.run_id
        assert takeover.acquired is True and takeover.fence == 2
    finally:
        database.engine.dispose()


def test_stale_step_callback_cannot_write_after_takeover(tmp_path: Path) -> None:
    database, repository = _repository(tmp_path / "operations.sqlite3")
    try:
        first = repository.reserve(
            target_session=date(2026, 8, 21),
            trigger_kind="scheduled",
            input_checksum="a" * 64,
            owner="owner-a",
            now=NOW,
            lease=timedelta(minutes=1),
        )
        step = repository.start_step(
            first.run_id,
            sequence=1,
            phase="schema_audit",
            input_checksum="b" * 64,
            owner="owner-a",
            fence=first.fence,
            now=NOW,
        )
        repository.reserve(
            target_session=date(2026, 8, 21),
            trigger_kind="scheduled",
            input_checksum="a" * 64,
            owner="owner-b",
            now=NOW + timedelta(minutes=2),
            lease=timedelta(minutes=5),
        )

        with pytest.raises(RuntimeError, match="execution authority"):
            repository.finish_step(
                step.id,
                status="succeeded",
                output_checksum="c" * 64,
                failure=None,
                owner="owner-a",
                fence=first.fence,
                now=NOW + timedelta(minutes=2),
            )
    finally:
        database.engine.dispose()


def test_terminal_identity_is_idempotent_and_safe_failure_roundtrips(tmp_path: Path) -> None:
    database, repository = _repository(tmp_path / "operations.sqlite3")
    try:
        reservation = repository.reserve(
            target_session=date(2026, 8, 21),
            trigger_kind="scheduled",
            input_checksum="a" * 64,
            owner="owner-a",
            now=NOW,
            lease=timedelta(minutes=5),
        )
        step = repository.start_step(
            reservation.run_id,
            sequence=1,
            phase="evidence",
            input_checksum="b" * 64,
            owner="owner-a",
            fence=reservation.fence,
            now=NOW,
        )
        repository.finish_step(
            step.id,
            status="partial",
            output_checksum=None,
            failure=OperationFailure("evidence_entitlement_unavailable", False),
            owner="owner-a",
            fence=reservation.fence,
            now=NOW,
        )
        repository.finish_run(
            reservation.run_id,
            status="partial",
            output_checksum="d" * 64,
            failure=None,
            owner="owner-a",
            fence=reservation.fence,
            now=NOW,
        )

        retry = repository.reserve(
            target_session=date(2026, 8, 21),
            trigger_kind="scheduled",
            input_checksum="a" * 64,
            owner="owner-b",
            now=NOW + timedelta(hours=1),
            lease=timedelta(minutes=5),
        )
        stored = repository.get(reservation.run_id)
        assert retry.acquired is False and retry.terminal is True
        assert stored is not None and stored.status == "partial"
        assert stored.steps[0].failure == OperationFailure(
            "evidence_entitlement_unavailable", False
        )
    finally:
        database.engine.dispose()
