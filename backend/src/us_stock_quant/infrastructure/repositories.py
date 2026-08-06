from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from types import TracebackType
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from us_stock_quant.domain.errors import ModeMismatchError
from us_stock_quant.domain.models import DataMode, DataState, SnapshotRef
from us_stock_quant.domain.signals import ExperimentManifest
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import DataSnapshotORM, ExperimentORM, ScreeningORM


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class ScreeningRecord:
    id: str
    snapshot_id: str
    mode: DataMode
    session: date
    strategy: str
    payload: dict[str, Any]
    idempotency_key: str
    created_at: datetime


class SnapshotRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def add(
        self,
        snapshot: SnapshotRef,
        manifest: dict[str, Any],
        checksum: str,
        *,
        active: bool,
        created_at: datetime | None = None,
    ) -> None:
        if active:
            self.session.execute(
                update(DataSnapshotORM)
                .where(DataSnapshotORM.mode == snapshot.mode.value)
                .values(active=False)
            )
        self.session.add(
            DataSnapshotORM(
                id=snapshot.id,
                mode=snapshot.mode.value,
                state=snapshot.state.value,
                latest_session=snapshot.latest_session,
                manifest_json=manifest,
                checksum=checksum,
                active=active,
                created_at=created_at or datetime.now(UTC),
            )
        )

    def get(self, snapshot_id: str) -> SnapshotRef | None:
        row = self.session.get(DataSnapshotORM, snapshot_id)
        return self._to_domain(row) if row else None

    def get_active(self, mode: DataMode) -> SnapshotRef | None:
        row = self.session.scalar(
            select(DataSnapshotORM)
            .where(DataSnapshotORM.mode == mode.value, DataSnapshotORM.active.is_(True))
            .order_by(DataSnapshotORM.created_at.desc(), DataSnapshotORM.id.desc())
            .limit(1)
        )
        return self._to_domain(row) if row else None

    @staticmethod
    def _to_domain(row: DataSnapshotORM) -> SnapshotRef:
        return SnapshotRef(row.id, DataMode(row.mode), row.latest_session, DataState(row.state))


class ScreeningRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def add(self, record: ScreeningRecord) -> None:
        snapshot = self.session.get(DataSnapshotORM, record.snapshot_id)
        if snapshot is None:
            raise KeyError(record.snapshot_id)
        if snapshot.mode != record.mode.value:
            raise ModeMismatchError(
                "screening mode does not match snapshot mode",
                details={
                    "refs": [
                        {"id": record.id, "mode": record.mode.value},
                        {"id": snapshot.id, "mode": snapshot.mode},
                    ]
                },
            )
        self.session.add(
            ScreeningORM(
                id=record.id,
                snapshot_id=record.snapshot_id,
                mode=record.mode.value,
                session=record.session,
                strategy=record.strategy,
                payload_json=record.payload,
                idempotency_key=record.idempotency_key,
                created_at=record.created_at,
            )
        )

    def get(self, screening_id: str) -> ScreeningRecord | None:
        row = self.session.get(ScreeningORM, screening_id)
        return self._to_domain(row) if row else None

    def list(self, *, limit: int = 50) -> list[ScreeningRecord]:
        rows = self.session.scalars(
            select(ScreeningORM)
            .order_by(ScreeningORM.created_at.desc(), ScreeningORM.id.desc())
            .limit(limit)
        ).all()
        return [self._to_domain(row) for row in rows]

    @staticmethod
    def _to_domain(row: ScreeningORM) -> ScreeningRecord:
        return ScreeningRecord(
            row.id,
            row.snapshot_id,
            DataMode(row.mode),
            row.session,
            row.strategy,
            dict(row.payload_json),
            row.idempotency_key,
            _aware(row.created_at),
        )


class ResearchRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def add_experiment(self, manifest: ExperimentManifest) -> None:
        snapshot = self.session.get(DataSnapshotORM, manifest.snapshot_id)
        if snapshot is None:
            raise KeyError(manifest.snapshot_id)
        if snapshot.mode != manifest.mode.value:
            raise ModeMismatchError("experiment mode does not match snapshot mode")
        self.session.add(
            ExperimentORM(
                id=manifest.id,
                name=manifest.name,
                git_commit=manifest.git_commit,
                snapshot_id=manifest.snapshot_id,
                mode=manifest.mode.value,
                parameters_json=manifest.parameters,
                metrics_json=manifest.metrics,
                checksum=manifest.checksum,
                created_at=manifest.created_at,
            )
        )


class UnitOfWork:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.session: Session | None = None

    def __enter__(self) -> UnitOfWork:
        self.session = self.database.session_factory()
        self.snapshots = SnapshotRepository(self.session)
        self.screenings = ScreeningRepository(self.session)
        self.research = ResearchRepository(self.session)
        return self

    def commit(self) -> None:
        if self.session is None:
            raise RuntimeError("unit of work is not active")
        self.session.commit()

    def rollback(self) -> None:
        if self.session is not None:
            self.session.rollback()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self.session is None:
            return
        if exc_type is not None:
            self.session.rollback()
        self.session.close()
