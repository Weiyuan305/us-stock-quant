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

        assert repository.latest_completed_session() is None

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


def test_legacy_run_failure_uses_retryable_failed_step_for_recovery(tmp_path: Path) -> None:
    database, repository = _repository(tmp_path / "legacy-retry.sqlite3")
    try:
        reservation = repository.reserve(
            target_session=date(2026, 8, 21),
            trigger_kind="scheduled",
            input_checksum="a" * 64,
            owner="owner-a",
            now=NOW,
            lease=timedelta(minutes=5),
        )
        optional = repository.start_step(
            reservation.run_id,
            sequence=1,
            phase="data_bootstrap",
            input_checksum="b" * 64,
            owner="owner-a",
            fence=reservation.fence,
            now=NOW,
        )
        repository.finish_step(
            optional.id,
            status="partial",
            output_checksum=None,
            failure=OperationFailure("license_missing", False),
            owner="owner-a",
            fence=reservation.fence,
            now=NOW,
        )
        fatal = repository.start_step(
            reservation.run_id,
            sequence=2,
            phase="live_publication",
            input_checksum="c" * 64,
            owner="owner-a",
            fence=reservation.fence,
            now=NOW,
        )
        repository.finish_step(
            fatal.id,
            status="failed",
            output_checksum=None,
            failure=OperationFailure("live_refresh_failed", True),
            owner="owner-a",
            fence=reservation.fence,
            now=NOW,
        )
        repository.finish_run(
            reservation.run_id,
            status="failed",
            output_checksum="d" * 64,
            failure=OperationFailure("license_missing", False),
            owner="owner-a",
            fence=reservation.fence,
            now=NOW,
        )

        retry = repository.reserve(
            target_session=date(2026, 8, 21),
            trigger_kind="scheduled",
            input_checksum="a" * 64,
            owner="owner-b",
            now=NOW + timedelta(minutes=1),
            lease=timedelta(minutes=5),
        )

        assert retry.acquired is True
        assert retry.terminal is False
        assert retry.fence == 2
    finally:
        database.engine.dispose()


def test_retryable_partial_run_can_resume_failed_step(tmp_path: Path) -> None:
    database, repository = _repository(tmp_path / "partial-retry.sqlite3")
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
            phase="holding_overlay",
            input_checksum="b" * 64,
            owner="owner-a",
            fence=reservation.fence,
            now=NOW,
        )
        failure = OperationFailure("holding_sync_partial", True)
        repository.finish_step(
            step.id,
            status="failed",
            output_checksum=None,
            failure=failure,
            owner="owner-a",
            fence=reservation.fence,
            now=NOW,
        )
        repository.finish_run(
            reservation.run_id,
            status="partial",
            output_checksum="d" * 64,
            failure=failure,
            owner="owner-a",
            fence=reservation.fence,
            now=NOW,
        )

        assert repository.latest_completed_session() is None

        retry = repository.reserve(
            target_session=date(2026, 8, 21),
            trigger_kind="scheduled",
            input_checksum="a" * 64,
            owner="owner-b",
            now=NOW + timedelta(minutes=1),
            lease=timedelta(minutes=5),
        )

        assert retry.acquired is True
        assert retry.terminal is False
        assert retry.fence == 2
    finally:
        database.engine.dispose()


@pytest.mark.parametrize(
    ("status", "failure"),
    [
        ("skipped", None),
        ("partial", OperationFailure("rate_limited", True)),
    ],
)
def test_retryable_or_skipped_step_gets_a_new_attempt(
    tmp_path: Path,
    status: str,
    failure: OperationFailure | None,
) -> None:
    database, repository = _repository(tmp_path / f"step-{status}.sqlite3")
    try:
        reservation = repository.reserve(
            target_session=date(2026, 8, 21),
            trigger_kind="scheduled",
            input_checksum="a" * 64,
            owner="owner-a",
            now=NOW,
            lease=timedelta(minutes=5),
        )
        first = repository.start_step(
            reservation.run_id,
            sequence=1,
            phase="news",
            input_checksum="b" * 64,
            owner="owner-a",
            fence=reservation.fence,
            now=NOW,
        )
        repository.finish_step(
            first.id,
            status=status,
            output_checksum=None,
            failure=failure,
            owner="owner-a",
            fence=reservation.fence,
            now=NOW,
        )

        retry = repository.start_step(
            reservation.run_id,
            sequence=1,
            phase="news",
            input_checksum="b" * 64,
            owner="owner-a",
            fence=reservation.fence,
            now=NOW + timedelta(minutes=1),
        )

        assert retry.terminal_status is None
        assert retry.attempt == 2
        assert retry.id != first.id
    finally:
        database.engine.dispose()


def test_intentionally_skipped_step_is_reused_for_same_input(tmp_path: Path) -> None:
    database, repository = _repository(tmp_path / "intentional-skip.sqlite3")
    try:
        reservation = repository.reserve(
            target_session=date(2026, 8, 21),
            trigger_kind="scheduled",
            input_checksum="a" * 64,
            owner="owner-a",
            now=NOW,
            lease=timedelta(minutes=5),
        )
        first = repository.start_step(
            reservation.run_id,
            sequence=1,
            phase="data_bootstrap",
            input_checksum="b" * 64,
            owner="owner-a",
            fence=reservation.fence,
            now=NOW,
        )
        repository.finish_step(
            first.id,
            status="skipped",
            output_checksum="c" * 64,
            failure=None,
            owner="owner-a",
            fence=reservation.fence,
            now=NOW,
        )

        replay = repository.start_step(
            reservation.run_id,
            sequence=1,
            phase="data_bootstrap",
            input_checksum="b" * 64,
            owner="owner-a",
            fence=reservation.fence,
            now=NOW + timedelta(minutes=1),
        )

        assert replay.id == first.id
        assert replay.attempt == 1
        assert replay.terminal_status == "skipped"
    finally:
        database.engine.dispose()
