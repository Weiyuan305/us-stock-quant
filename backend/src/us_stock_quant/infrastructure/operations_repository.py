from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from us_stock_quant.domain.operations import (
    OperationFailure,
    OperationStepRecord,
)
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import OperationsRunORM, OperationsStepORM

_RESUMABLE_AUTHORITY_FAILURES = frozenset(
    {
        "license_missing",
        "reauthorization_required",
        "rate_limited",
        "bootstrap_in_progress",
        "provider_unavailable",
        "schema_changed",
        "evidence_mismatch",
        "point_in_time_incomplete",
    }
)

_TERMINAL = frozenset({"succeeded", "partial", "failed", "skipped"})


def _aware(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware")
    return value.astimezone(UTC)


def _db_time(value: datetime) -> datetime:
    return value.astimezone(UTC).replace(tzinfo=None)


def _from_db(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _sha(value: str, field: str) -> str:
    if (
        type(value) is not str
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ValueError(f"{field} is invalid")
    return value


@dataclass(frozen=True, slots=True)
class OperationsReservation:
    run_id: str
    acquired: bool
    terminal: bool
    fence: int


@dataclass(frozen=True, slots=True)
class StepReservation:
    id: str
    attempt: int
    terminal_status: str | None = None


@dataclass(frozen=True, slots=True)
class StoredOperationsRun:
    id: str
    target_session: date
    trigger_kind: str
    status: str
    input_checksum: str
    output_checksum: str | None
    failure: OperationFailure | None
    steps: tuple[OperationStepRecord, ...]
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None


class OperationsRepository:
    def __init__(self, database: Database) -> None:
        self.database = database

    def reserve(
        self,
        *,
        target_session: date,
        trigger_kind: str,
        input_checksum: str,
        owner: str,
        now: datetime,
        lease: timedelta,
    ) -> OperationsReservation:
        if type(target_session) is not date or trigger_kind not in {
            "scheduled",
            "manual",
            "catch_up",
        }:
            raise ValueError("operation reservation is invalid")
        _sha(input_checksum, "operation input checksum")
        if type(owner) is not str or not owner or len(owner) > 64:
            raise ValueError("operation owner is invalid")
        observed = _aware(now, "operation reservation time")
        if not isinstance(lease, timedelta) or not timedelta(seconds=1) <= lease <= timedelta(
            hours=24
        ):
            raise ValueError("operation lease is invalid")
        run_id = canonical_checksum(
            {
                "target_session": target_session.isoformat(),
                "trigger_kind": trigger_kind,
                "input_checksum": input_checksum,
            }
        )
        with self.database.engine.connect().execution_options(
            isolation_level="AUTOCOMMIT"
        ) as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            session = Session(bind=connection, expire_on_commit=False)
            try:
                row = session.get(OperationsRunORM, run_id)
                if row is None:
                    row = OperationsRunORM(
                        id=run_id,
                        target_session=target_session,
                        trigger_kind=trigger_kind,
                        status="running",
                        owner=owner,
                        fence=1,
                        lease_expires_at=_db_time(observed + lease),
                        input_checksum=input_checksum,
                        output_checksum=None,
                        failure_code=None,
                        failure_retryable=None,
                        created_at=_db_time(observed),
                        updated_at=_db_time(observed),
                        completed_at=None,
                    )
                    session.add(row)
                    session.flush()
                    result = OperationsReservation(run_id, True, False, 1)
                else:
                    retryable_failed_step = (
                        row.status in {"failed", "partial"}
                        and session.scalar(
                            select(OperationsStepORM.id)
                            .where(
                                OperationsStepORM.run_id == run_id,
                                OperationsStepORM.status.in_({"failed", "partial"}),
                                OperationsStepORM.failure_retryable.is_(True),
                            )
                            .limit(1)
                        )
                        is not None
                    )
                    retrying_failure = row.status in {"failed", "partial"} and (
                        row.failure_retryable is True or retryable_failed_step
                    )
                    terminal = (
                        row.status in {"succeeded", "skipped"}
                        or (
                            row.status == "partial"
                            and not retrying_failure
                            and row.failure_code not in _RESUMABLE_AUTHORITY_FAILURES
                        )
                        or (row.status == "failed" and not retrying_failure)
                    )
                    if terminal:
                        result = OperationsReservation(run_id, False, True, row.fence)
                        session.flush()
                        connection.exec_driver_sql("COMMIT")
                        return result
                    expires = _from_db(row.lease_expires_at)
                    if not retrying_failure and expires is not None and expires > observed:
                        result = OperationsReservation(run_id, False, False, row.fence)
                    else:
                        row.status = "running"
                        row.owner = owner
                        row.fence += 1
                        row.lease_expires_at = _db_time(observed + lease)
                        row.output_checksum = None
                        row.failure_code = None
                        row.failure_retryable = None
                        row.completed_at = None
                        row.updated_at = _db_time(observed)
                        result = OperationsReservation(run_id, True, False, row.fence)
                session.flush()
                connection.exec_driver_sql("COMMIT")
                return result
            except BaseException:
                if connection.in_transaction():
                    connection.exec_driver_sql("ROLLBACK")
                raise
            finally:
                session.close()

    @staticmethod
    def _authority(row: OperationsRunORM, *, owner: str, fence: int) -> None:
        if row.status != "running" or row.owner != owner or row.fence != fence:
            raise RuntimeError("operation execution authority is stale")

    def start_step(
        self,
        run_id: str,
        *,
        sequence: int,
        phase: str,
        input_checksum: str,
        owner: str,
        fence: int,
        now: datetime,
    ) -> StepReservation:
        _sha(input_checksum, "operation step input checksum")
        observed = _aware(now, "operation step time")
        with self.database.engine.connect().execution_options(
            isolation_level="AUTOCOMMIT"
        ) as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            session = Session(bind=connection, expire_on_commit=False)
            try:
                run = session.get(OperationsRunORM, run_id)
                if run is None:
                    raise KeyError(run_id)
                self._authority(run, owner=owner, fence=fence)
                prior = tuple(
                    session.scalars(
                        select(OperationsStepORM)
                        .where(
                            OperationsStepORM.run_id == run_id,
                            OperationsStepORM.sequence == sequence,
                        )
                        .order_by(OperationsStepORM.attempt.desc())
                    )
                )
                reusable_terminal = bool(
                    prior
                    and (
                        prior[0].status == "succeeded"
                        or (
                            prior[0].status == "skipped"
                            and prior[0].output_checksum is not None
                            and prior[0].output_checksum
                            != canonical_checksum({"phase": prior[0].phase, "status": "skipped"})
                        )
                        or (
                            prior[0].status == "partial"
                            and prior[0].failure_retryable is False
                            and prior[0].phase != "data_bootstrap"
                        )
                    )
                )
                if prior and prior[0].phase != phase:
                    raise RuntimeError("operation step replay identity changed")
                if reusable_terminal and prior[0].input_checksum == input_checksum:
                    result = StepReservation(prior[0].id, prior[0].attempt, prior[0].status)
                else:
                    attempt = 1 if not prior else prior[0].attempt + 1
                    result = self._new_step(
                        session,
                        run_id=run_id,
                        sequence=sequence,
                        phase=phase,
                        input_checksum=input_checksum,
                        owner=owner,
                        fence=fence,
                        observed=observed,
                        attempt=attempt,
                    )
                connection.exec_driver_sql("COMMIT")
                return result
            except BaseException:
                if connection.in_transaction():
                    connection.exec_driver_sql("ROLLBACK")
                raise
            finally:
                session.close()

    @staticmethod
    def _new_step(
        session: Session,
        *,
        run_id: str,
        sequence: int,
        phase: str,
        input_checksum: str,
        owner: str,
        fence: int,
        observed: datetime,
        attempt: int,
    ) -> StepReservation:
        step = OperationStepRecord.create(
            run_id=run_id,
            sequence=sequence,
            phase=phase,
            status="running",
            attempt=attempt,
            owner=owner,
            fence=fence,
            started_at=observed,
            completed_at=None,
            input_checksum=input_checksum,
            output_checksum=None,
            failure=None,
        )
        session.add(
            OperationsStepORM(
                id=step.id,
                run_id=run_id,
                sequence=sequence,
                phase=phase,
                status="running",
                attempt=attempt,
                owner=owner,
                fence=fence,
                started_at=_db_time(observed),
                completed_at=None,
                input_checksum=input_checksum,
                output_checksum=None,
                failure_code=None,
                failure_retryable=None,
                checksum=None,
            )
        )
        session.flush()
        return StepReservation(step.id, attempt)

    def finish_step(
        self,
        step_id: str,
        *,
        status: str,
        output_checksum: str | None,
        failure: OperationFailure | None,
        owner: str,
        fence: int,
        now: datetime,
    ) -> OperationStepRecord:
        if status not in _TERMINAL:
            raise ValueError("operation step terminal status is invalid")
        if output_checksum is not None:
            _sha(output_checksum, "operation step output checksum")
        if failure is not None and not isinstance(failure, OperationFailure):
            raise ValueError("operation step failure is invalid")
        observed = _aware(now, "operation step completion time")
        with self.database.engine.connect().execution_options(
            isolation_level="AUTOCOMMIT"
        ) as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            session = Session(bind=connection, expire_on_commit=False)
            try:
                row = session.get(OperationsStepORM, step_id)
                if row is None:
                    raise KeyError(step_id)
                run = session.get(OperationsRunORM, row.run_id)
                assert run is not None
                self._authority(run, owner=owner, fence=fence)
                if row.status != "running" or row.owner != owner or row.fence != fence:
                    raise RuntimeError("operation execution authority is stale")
                step = OperationStepRecord.create(
                    run_id=row.run_id,
                    sequence=row.sequence,
                    phase=row.phase,
                    status=status,
                    attempt=row.attempt,
                    owner=row.owner,
                    fence=row.fence,
                    started_at=_from_db(row.started_at),
                    completed_at=observed,
                    input_checksum=row.input_checksum,
                    output_checksum=output_checksum,
                    failure=failure,
                )
                row.status = status
                row.completed_at = _db_time(observed)
                row.output_checksum = output_checksum
                row.failure_code = None if failure is None else failure.code
                row.failure_retryable = None if failure is None else failure.retryable
                row.checksum = step.checksum
                run.updated_at = _db_time(observed)
                session.flush()
                connection.exec_driver_sql("COMMIT")
                return step
            except BaseException:
                if connection.in_transaction():
                    connection.exec_driver_sql("ROLLBACK")
                raise
            finally:
                session.close()

    def finish_run(
        self,
        run_id: str,
        *,
        status: str,
        output_checksum: str,
        failure: OperationFailure | None,
        owner: str,
        fence: int,
        now: datetime,
    ) -> None:
        if status not in _TERMINAL:
            raise ValueError("operation run terminal status is invalid")
        _sha(output_checksum, "operation run output checksum")
        observed = _aware(now, "operation run completion time")
        with self.database.engine.connect().execution_options(
            isolation_level="AUTOCOMMIT"
        ) as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            session = Session(bind=connection, expire_on_commit=False)
            try:
                row = session.get(OperationsRunORM, run_id)
                if row is None:
                    raise KeyError(run_id)
                self._authority(row, owner=owner, fence=fence)
                row.status = status
                row.output_checksum = output_checksum
                row.failure_code = None if failure is None else failure.code
                row.failure_retryable = None if failure is None else failure.retryable
                row.owner = None
                row.lease_expires_at = None
                row.updated_at = _db_time(observed)
                row.completed_at = _db_time(observed)
                session.flush()
                connection.exec_driver_sql("COMMIT")
            except BaseException:
                if connection.in_transaction():
                    connection.exec_driver_sql("ROLLBACK")
                raise
            finally:
                session.close()

    def get(self, run_id: str) -> StoredOperationsRun | None:
        with self.database.session_factory() as session:
            row = session.get(OperationsRunORM, run_id)
            if row is None:
                return None
            steps = tuple(
                self._step_record(item)
                for item in session.scalars(
                    select(OperationsStepORM)
                    .where(OperationsStepORM.run_id == run_id)
                    .order_by(OperationsStepORM.sequence, OperationsStepORM.attempt)
                )
                if item.status in _TERMINAL
            )
            failure = (
                None
                if row.failure_code is None
                else OperationFailure(row.failure_code, bool(row.failure_retryable))
            )
            return StoredOperationsRun(
                id=row.id,
                target_session=row.target_session,
                trigger_kind=row.trigger_kind,
                status=row.status,
                input_checksum=row.input_checksum,
                output_checksum=row.output_checksum,
                failure=failure,
                steps=steps,
                created_at=_from_db(row.created_at),  # type: ignore[arg-type]
                updated_at=_from_db(row.updated_at),  # type: ignore[arg-type]
                completed_at=_from_db(row.completed_at),
            )

    def latest_completed_session(self) -> date | None:
        retryable_step = (
            select(OperationsStepORM.id)
            .where(
                OperationsStepORM.run_id == OperationsRunORM.id,
                OperationsStepORM.status.in_({"failed", "partial"}),
                OperationsStepORM.failure_retryable.is_(True),
            )
            .correlate(OperationsRunORM)
            .exists()
        )
        with self.database.session_factory() as session:
            return session.scalar(
                select(func.max(OperationsRunORM.target_session)).where(
                    or_(
                        OperationsRunORM.status == "succeeded",
                        and_(
                            OperationsRunORM.status == "partial",
                            OperationsRunORM.failure_retryable.is_not(True),
                            OperationsRunORM.failure_code.not_in(_RESUMABLE_AUTHORITY_FAILURES),
                            ~retryable_step,
                        ),
                    )
                )
            )

    def latest(self) -> StoredOperationsRun | None:
        with self.database.session_factory() as session:
            run_id = session.scalar(
                select(OperationsRunORM.id)
                .order_by(OperationsRunORM.updated_at.desc(), OperationsRunORM.id.desc())
                .limit(1)
            )
        return None if run_id is None else self.get(run_id)

    @staticmethod
    def _step_record(row: OperationsStepORM) -> OperationStepRecord:
        failure = (
            None
            if row.failure_code is None
            else OperationFailure(row.failure_code, bool(row.failure_retryable))
        )
        return OperationStepRecord.create(
            run_id=row.run_id,
            sequence=row.sequence,
            phase=row.phase,
            status=row.status,
            attempt=row.attempt,
            owner=row.owner,
            fence=row.fence,
            started_at=_from_db(row.started_at),
            completed_at=_from_db(row.completed_at),
            input_checksum=row.input_checksum,
            output_checksum=row.output_checksum,
            failure=failure,
        )


__all__ = [
    "OperationsRepository",
    "OperationsReservation",
    "StepReservation",
    "StoredOperationsRun",
]
