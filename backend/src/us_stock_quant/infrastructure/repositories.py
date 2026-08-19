from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from types import TracebackType
from typing import Any

from sqlalchemy import and_, case, or_, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from us_stock_quant.domain.errors import ModeMismatchError
from us_stock_quant.domain.market_data import (
    MarketSession,
    NormalizedQuote,
    QuoteLatency,
)
from us_stock_quant.domain.models import DataMode, DataState, SnapshotRef
from us_stock_quant.domain.signals import ExperimentManifest
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    DataSnapshotORM,
    ExperimentORM,
    LatestQuoteORM,
    MarketAlertORM,
    ScreeningORM,
)
from us_stock_quant.infrastructure.research_repositories import (
    ResearchUnitOfWork as ResearchUnitOfWork,
)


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
    strategy_version_id: str | None = None


@dataclass(frozen=True, slots=True)
class MarketAlertRecord:
    id: str
    ticker: str
    kind: str
    severity: str
    message: str
    threshold: dict[str, Any]
    quote: dict[str, Any]
    provider: str
    market_timestamp: datetime
    created_at: datetime
    resolved_at: datetime | None = None


class LatestQuoteRepository:
    def __init__(self, database: Database) -> None:
        self.database = database

    def upsert(self, quote: NormalizedQuote) -> None:
        values = {
            "ticker": quote.ticker.upper().replace(".", "-"),
            "price": quote.price,
            "bid": quote.bid,
            "ask": quote.ask,
            "last_size": quote.last_size,
            "market_timestamp": quote.market_timestamp,
            "received_at": quote.received_at,
            "provider": quote.provider,
            "feed": quote.feed,
            "latency_state": quote.latency_state.value,
            "market_session": quote.market_session.value,
        }
        statement = sqlite_insert(LatestQuoteORM).values(**values)
        incoming_priority = case(
            (statement.excluded.provider == "alpaca", 4),
            (statement.excluded.provider == "finnhub", 3),
            (statement.excluded.provider == "twelve-data", 2),
            (statement.excluded.provider == "massive", 1),
            else_=0,
        )
        stored_priority = case(
            (LatestQuoteORM.provider == "alpaca", 4),
            (LatestQuoteORM.provider == "finnhub", 3),
            (LatestQuoteORM.provider == "twelve-data", 2),
            (LatestQuoteORM.provider == "massive", 1),
            else_=0,
        )
        statement = statement.on_conflict_do_update(
            index_elements=[LatestQuoteORM.ticker],
            set_={key: getattr(statement.excluded, key) for key in values if key != "ticker"},
            where=or_(
                statement.excluded.market_timestamp > LatestQuoteORM.market_timestamp,
                and_(
                    statement.excluded.market_timestamp == LatestQuoteORM.market_timestamp,
                    incoming_priority > stored_priority,
                ),
            ),
        )
        with self.database.session_factory() as session:
            session.execute(statement)
            session.commit()

    def get(self, ticker: str) -> NormalizedQuote | None:
        with self.database.session_factory() as session:
            row = session.get(LatestQuoteORM, ticker.upper().replace(".", "-"))
            return self._to_domain(row) if row is not None else None

    def list(self, tickers: list[str] | None = None) -> list[NormalizedQuote]:
        statement = select(LatestQuoteORM).order_by(LatestQuoteORM.ticker)
        if tickers is not None:
            normalized = [ticker.upper().replace(".", "-") for ticker in tickers]
            if not normalized:
                return []
            statement = statement.where(LatestQuoteORM.ticker.in_(normalized))
        with self.database.session_factory() as session:
            rows = session.scalars(statement).all()
            return [self._to_domain(row) for row in rows]

    @staticmethod
    def _to_domain(row: LatestQuoteORM) -> NormalizedQuote:
        return NormalizedQuote(
            ticker=row.ticker,
            price=row.price,
            bid=row.bid,
            ask=row.ask,
            last_size=row.last_size,
            market_timestamp=_aware(row.market_timestamp),
            received_at=_aware(row.received_at),
            provider=row.provider,
            feed=row.feed,
            latency_state=QuoteLatency(row.latency_state),
            market_session=MarketSession(row.market_session),
        )


class MarketAlertRepository:
    def __init__(self, database: Database) -> None:
        self.database = database

    def add(self, record: MarketAlertRecord) -> None:
        with self.database.session_factory() as session:
            session.add(
                MarketAlertORM(
                    id=record.id,
                    ticker=record.ticker.upper().replace(".", "-"),
                    kind=record.kind,
                    severity=record.severity,
                    message=record.message,
                    threshold_json=record.threshold,
                    quote_json=record.quote,
                    provider=record.provider,
                    market_timestamp=record.market_timestamp,
                    created_at=record.created_at,
                    resolved_at=record.resolved_at,
                )
            )
            session.commit()

    def list(self, *, active_only: bool = False) -> list[MarketAlertRecord]:
        statement = select(MarketAlertORM).order_by(
            MarketAlertORM.created_at.desc(), MarketAlertORM.id.desc()
        )
        if active_only:
            statement = statement.where(MarketAlertORM.resolved_at.is_(None))
        with self.database.session_factory() as session:
            rows = session.scalars(statement).all()
            return [self._to_domain(row) for row in rows]

    def resolve(self, alert_id: str, resolved_at: datetime) -> None:
        with self.database.session_factory() as session:
            session.execute(
                update(MarketAlertORM)
                .where(MarketAlertORM.id == alert_id, MarketAlertORM.resolved_at.is_(None))
                .values(resolved_at=resolved_at)
            )
            session.commit()

    @staticmethod
    def _to_domain(row: MarketAlertORM) -> MarketAlertRecord:
        return MarketAlertRecord(
            id=row.id,
            ticker=row.ticker,
            kind=row.kind,
            severity=row.severity,
            message=row.message,
            threshold=dict(row.threshold_json),
            quote=dict(row.quote_json),
            provider=row.provider,
            market_timestamp=_aware(row.market_timestamp),
            created_at=_aware(row.created_at),
            resolved_at=_aware(row.resolved_at) if row.resolved_at is not None else None,
        )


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

    def activate(self, mode: DataMode, snapshot_id: str | None) -> None:
        self.session.execute(
            update(DataSnapshotORM).where(DataSnapshotORM.mode == mode.value).values(active=False)
        )
        if snapshot_id is None:
            return
        row = self.session.get(DataSnapshotORM, snapshot_id)
        if row is None or row.mode != mode.value:
            raise KeyError(snapshot_id)
        row.active = True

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
                strategy_version_id=record.strategy_version_id,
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
            row.strategy_version_id,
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
