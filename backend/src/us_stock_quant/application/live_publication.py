from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from us_stock_quant.domain.errors import ModeMismatchError, StaleDataError
from us_stock_quant.domain.factor_lifecycle import FactorLifecycleState
from us_stock_quant.domain.models import DataMode, DataState, SnapshotRef
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.data_authority_repositories import DataAuthorityRepository
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    ActiveStrategyORM,
    DataSnapshotORM,
    ScreeningORM,
    StrategyActivationORM,
    StrategyVersionEventORM,
    TodayDecisionORM,
)
from us_stock_quant.infrastructure.repositories import ScreeningRecord, ScreeningRepository
from us_stock_quant.infrastructure.research_repositories import (
    StrategyVersionEventRecord,
    TodayDecisionRecord,
)
from us_stock_quant.infrastructure.snapshot_store import SnapshotStore

from .active_strategy import ActiveStrategyResolver, ResolvedStrategy
from .data_coordinator import DailySnapshotCoordinator, SnapshotCandidate
from .factor_lifecycle import FactorLifecycleService
from .services import (
    MarketService,
    PortfolioService,
    ScreeningService,
    TodayDecisionService,
    jsonable,
)
from .signal_observation import SignalObservationService


@dataclass(frozen=True, slots=True)
class _PublicationAuthority:
    active_strategy_version_id: str
    active_event_id: str
    active_lock_version: int
    pending_activation_id: str | None
    pending_strategy_version_id: str | None
    pending_request_event_id: str | None
    pending_replaced_strategy_version_id: str | None
    pending_rollback_of_activation_id: str | None


@dataclass(frozen=True, slots=True)
class _Products:
    screening: dict[str, Any]
    screening_record: ScreeningRecord
    today_record: TodayDecisionRecord


class _FixedStrategyResolver:
    def __init__(self, resolved: ResolvedStrategy) -> None:
        self.resolved = resolved

    def resolve(self, mode: DataMode = DataMode.LIVE) -> ResolvedStrategy:
        if mode is not DataMode.LIVE:
            raise ModeMismatchError("Formal strategies exist only in LIVE mode.")
        return self.resolved


class _SnapshotDataView:
    def __init__(
        self,
        store: SnapshotStore,
        snapshot: SnapshotRef,
        manifest: dict[str, Any],
    ) -> None:
        self.store = store
        self.snapshot = snapshot
        self._manifest = manifest

    def active_snapshot(self, mode: DataMode | None = None) -> SnapshotRef:
        if mode not in {None, DataMode.LIVE}:
            raise ModeMismatchError("staged publication data is LIVE only")
        return self.snapshot

    def manifest(self, mode: DataMode) -> dict[str, Any]:
        if mode is not DataMode.LIVE:
            raise ModeMismatchError("staged publication data is LIVE only")
        return self._manifest

    def manifest_for_snapshot(self, snapshot_id: str, mode: DataMode) -> dict[str, Any]:
        if snapshot_id != self.snapshot.id or mode is not DataMode.LIVE:
            raise ModeMismatchError("staged publication snapshot identity is invalid")
        return self._manifest

    def read_frame(self, name: str, mode: DataMode):  # type: ignore[no-untyped-def]
        if mode is not DataMode.LIVE:
            raise ModeMismatchError("staged publication data is LIVE only")
        return self.store.read_frame(self._manifest, name)

    def read_frame_for_snapshot(self, name: str, snapshot_id: str, mode: DataMode):  # type: ignore[no-untyped-def]
        if snapshot_id != self.snapshot.id:
            raise KeyError(snapshot_id)
        return self.read_frame(name, mode)

    def status(self, mode: DataMode | None = None) -> dict[str, Any]:
        snapshot = self.active_snapshot(mode)
        metadata = self._manifest["metadata"]
        exclusions = metadata.get("exclusions", [])
        return {
            "snapshot_id": snapshot.id,
            "mode": snapshot.mode.value,
            "state": snapshot.state.value,
            "latest_session": snapshot.latest_session,
            "created_at": self._manifest["created_at"],
            "provider": metadata.get("provider"),
            "providers": metadata.get("providers", {}),
            "crosscheck_status": metadata.get("crosscheck_status"),
            "fundamental_coverage": metadata.get("fundamental_coverage"),
            "macro_latest_date": metadata.get("macro_latest_date"),
            "symbol_count": metadata.get("symbol_count"),
            "partial_count": len(exclusions),
            "exclusions": exclusions,
            "can_generate": snapshot.state in {DataState.FRESH, DataState.PARTIAL},
        }


class _ScreeningView:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload

    def latest(self, mode: DataMode | None = None) -> dict[str, Any]:
        if mode not in {None, DataMode.LIVE}:
            raise ModeMismatchError("staged screening is LIVE only")
        return self.payload

    def latest_existing(self, mode: DataMode) -> dict[str, Any] | None:
        return self.latest(mode)


class LivePublicationService:
    """Publish one LIVE snapshot and every derived authority in one DB transaction."""

    _PROGRESS_BY_STAGE = MappingProxyType(
        {
            "wikimedia_completed": 0.2,
            "alpaca_completed": 0.35,
            "massive_completed": 0.55,
            "industry_exposures_completed": 0.65,
            "sec_completed": 0.78,
            "snapshot_staged": 0.86,
            "snapshot_materialized": 0.9,
            "products_built": 0.95,
            "snapshot_published": 0.99,
        }
    )

    _FAILURE_POINTS = frozenset(
        {
            "authority_manifest",
            "screening",
            "signals",
            "today_decision",
            "activation_event",
            "strategy_pointer",
        }
    )

    def __init__(
        self,
        database: Database,
        store: SnapshotStore,
        coordinator: DailySnapshotCoordinator,
        screenings: ScreeningService,
        observations: SignalObservationService,
        portfolios: PortfolioService,
        today: TodayDecisionService,
        active_strategies: ActiveStrategyResolver,
    ) -> None:
        self.database = database
        self.store = store
        self.coordinator = coordinator
        self.screenings = screenings
        self.observations = observations
        self.portfolios = portfolios
        self.today = today
        self.active_strategies = active_strategies
        self.data_authorities = DataAuthorityRepository()
        self.fail_at: str | None = None

    def run(
        self,
        *,
        years: int = 10,
        progress: Callable[[str, float], None] | None = None,
    ) -> SnapshotRef:
        def report(
            stage: str,
            completed: int | None = None,
            total: int | None = None,
        ) -> None:
            if progress is not None:
                progress(stage, self._progress_value(stage, completed=completed, total=total))

        with self.store.live_refresh_writer_lock():
            self._cleanup_old_orphans()
            candidate = (
                self.coordinator.stage(years=years)
                if progress is None
                else self.coordinator.stage(years=years, progress=report)
            )
            with self.store.live_refresh_lock():
                manifest = self.store.materialize(candidate.staged)
                report("snapshot_materialized")
                authority = self._read_authority()
                selected_version = (
                    authority.pending_strategy_version_id or authority.active_strategy_version_id
                )
                resolved = self.active_strategies.resolve_version(
                    selected_version,
                    lock_version=authority.active_lock_version,
                )
                products = self._build_products(candidate, manifest, resolved)
                report("products_built")
                self._publish(candidate, manifest, authority, resolved, products)
                report("snapshot_published")
                return candidate.snapshot

    @classmethod
    def _progress_value(
        cls,
        stage: str,
        *,
        completed: int | None,
        total: int | None,
    ) -> float:
        if stage != "massive_symbol_completed":
            if completed is not None or total is not None:
                raise ValueError("completed stage progress cannot include batch counts")
            return cls._PROGRESS_BY_STAGE[stage]
        if type(completed) is not int or type(total) is not int or not 1 <= completed <= total:
            raise ValueError("Massive progress counts are invalid")
        start = cls._PROGRESS_BY_STAGE["alpaca_completed"]
        end = cls._PROGRESS_BY_STAGE["massive_completed"]
        return start + (end - start) * completed / (total + 1)

    def _cleanup_old_orphans(self) -> None:
        with self.database.session_factory() as session:
            referenced = set(
                session.scalars(
                    select(DataSnapshotORM.id).where(DataSnapshotORM.mode == DataMode.LIVE.value)
                )
            )
        self.store.cleanup_orphans(DataMode.LIVE, referenced)

    def _read_authority(self) -> _PublicationAuthority:
        with self.database.session_factory() as session:
            active = session.get(ActiveStrategyORM, DataMode.LIVE.value)
            if active is None:
                raise StaleDataError("The active LIVE strategy is unavailable.")
            pending = session.scalars(
                select(StrategyActivationORM)
                .where(
                    StrategyActivationORM.mode == DataMode.LIVE.value,
                    StrategyActivationORM.state == "pending",
                )
                .order_by(StrategyActivationORM.created_at, StrategyActivationORM.id)
            ).all()
            if len(pending) > 1:
                raise StaleDataError("Multiple pending LIVE activations are invalid.")
            item = pending[0] if pending else None
            if item is not None and item.replaced_strategy_version_id != active.strategy_version_id:
                raise StaleDataError(
                    "The pending activation no longer replaces the active strategy."
                )
            return _PublicationAuthority(
                active_strategy_version_id=active.strategy_version_id,
                active_event_id=active.activation_event_id,
                active_lock_version=active.lock_version,
                pending_activation_id=None if item is None else item.id,
                pending_strategy_version_id=None if item is None else item.strategy_version_id,
                pending_request_event_id=None if item is None else item.request_event_id,
                pending_replaced_strategy_version_id=(
                    None if item is None else item.replaced_strategy_version_id
                ),
                pending_rollback_of_activation_id=(
                    None if item is None else item.rollback_of_activation_id
                ),
            )

    def _build_products(
        self,
        candidate: SnapshotCandidate,
        manifest: dict[str, Any],
        resolved: ResolvedStrategy,
    ) -> _Products:
        view = _SnapshotDataView(self.store, candidate.snapshot, manifest)
        fixed = _FixedStrategyResolver(resolved)
        screening_builder = ScreeningService(
            self.database,
            view,  # type: ignore[arg-type]
            active_strategies=fixed,  # type: ignore[arg-type]
        )
        created_at = datetime.fromisoformat(manifest["created_at"]).astimezone(UTC)
        screening, screening_record = screening_builder.build_record(
            candidate.snapshot,
            resolved,
            created_at=created_at,
        )
        self._fail("screening")
        screening_view = _ScreeningView(screening)
        portfolio_builder = PortfolioService(
            self.database,
            view,  # type: ignore[arg-type]
            screening_view,  # type: ignore[arg-type]
            holding_repository=self.portfolios.holding_analysis.repository,
            active_strategies=fixed,  # type: ignore[arg-type]
        )
        today_builder = TodayDecisionService(
            view,  # type: ignore[arg-type]
            MarketService(view),  # type: ignore[arg-type]
            screening_view,  # type: ignore[arg-type]
            portfolio_builder,
            news_repository=self.today.holding_decisions.news_repository,
            active_strategies=fixed,  # type: ignore[arg-type]
        )
        today = today_builder._get_consistent(DataMode.LIVE)
        today_record = TodayDecisionService.build_decision_record(
            candidate.snapshot,
            resolved.version_id,
            [*today["actions"], *today["holds"]],
            created_at=created_at,
        )
        return _Products(screening, screening_record, today_record)

    def _publish(
        self,
        candidate: SnapshotCandidate,
        manifest: dict[str, Any],
        authority: _PublicationAuthority,
        resolved: ResolvedStrategy,
        products: _Products,
    ) -> None:
        view = _SnapshotDataView(self.store, candidate.snapshot, manifest)
        screening_view = _ScreeningView(products.screening)
        fixed = _FixedStrategyResolver(resolved)
        observations = SignalObservationService(
            self.database,
            view,
            active_strategies=fixed,  # type: ignore[arg-type]
            screenings=screening_view,
        )
        with self.database.session_factory.begin() as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            self._validate_authority(session, authority)
            self._put_snapshot(session, candidate, manifest)
            self._put_data_authorities(session, candidate, manifest)
            self._fail("authority_manifest")
            self._put_screening(session, products.screening_record)
            self._fail("screening")
            batch_id = observations.generate(
                DataMode.LIVE,
                session=session,
                force=authority.pending_activation_id is not None,
            )
            observations.settle_due(DataMode.LIVE, session=session)
            self._fail("signals")
            if authority.pending_activation_id is not None:
                if batch_id is None:
                    raise StaleDataError("Activation requires one versioned signal batch.")
                event = self._activate_pending(
                    session,
                    authority,
                    snapshot_id=candidate.snapshot.id,
                    signal_batch_id=batch_id,
                )
                self._fail("activation_event")
                result = session.execute(
                    update(ActiveStrategyORM)
                    .where(
                        ActiveStrategyORM.mode == DataMode.LIVE.value,
                        ActiveStrategyORM.lock_version == authority.active_lock_version,
                        ActiveStrategyORM.strategy_version_id
                        == authority.active_strategy_version_id,
                        ActiveStrategyORM.activation_event_id == authority.active_event_id,
                    )
                    .values(
                        strategy_version_id=resolved.version_id,
                        activation_event_id=event.id,
                        lock_version=authority.active_lock_version + 1,
                        updated_at=event.created_at,
                    )
                )
                if result.rowcount != 1:
                    raise StaleDataError("The active strategy changed during publication.")
                self._fail("strategy_pointer")
            self._put_today(session, products.today_record)
            self._fail("today_decision")
            session.execute(
                update(DataSnapshotORM)
                .where(DataSnapshotORM.mode == DataMode.LIVE.value)
                .values(active=False)
            )
            snapshot_row = session.get(DataSnapshotORM, candidate.snapshot.id)
            if snapshot_row is None:
                raise AssertionError("published snapshot disappeared")
            snapshot_row.active = True

    @staticmethod
    def _validate_authority(session: Session, expected: _PublicationAuthority) -> None:
        active = session.get(ActiveStrategyORM, DataMode.LIVE.value)
        pending = session.scalars(
            select(StrategyActivationORM).where(
                StrategyActivationORM.mode == DataMode.LIVE.value,
                StrategyActivationORM.state == "pending",
            )
        ).all()
        current_pending = pending[0] if len(pending) == 1 else None
        actual = (
            None
            if active is None
            else (
                active.strategy_version_id,
                active.activation_event_id,
                active.lock_version,
                None if current_pending is None else current_pending.id,
                None if current_pending is None else current_pending.strategy_version_id,
                None if current_pending is None else current_pending.request_event_id,
                None if current_pending is None else current_pending.replaced_strategy_version_id,
                None if current_pending is None else current_pending.rollback_of_activation_id,
            )
        )
        wanted = (
            expected.active_strategy_version_id,
            expected.active_event_id,
            expected.active_lock_version,
            expected.pending_activation_id,
            expected.pending_strategy_version_id,
            expected.pending_request_event_id,
            expected.pending_replaced_strategy_version_id,
            expected.pending_rollback_of_activation_id,
        )
        if len(pending) > 1 or actual != wanted:
            raise StaleDataError("LIVE publication authority changed while products were built.")

    @staticmethod
    def _put_snapshot(
        session: Session,
        candidate: SnapshotCandidate,
        manifest: dict[str, Any],
    ) -> None:
        existing = session.get(DataSnapshotORM, candidate.snapshot.id)
        created_at = datetime.fromisoformat(manifest["created_at"]).astimezone(UTC)
        if existing is None:
            session.add(
                DataSnapshotORM(
                    id=candidate.snapshot.id,
                    mode=candidate.snapshot.mode.value,
                    state=candidate.snapshot.state.value,
                    latest_session=candidate.snapshot.latest_session,
                    manifest_json=manifest,
                    checksum=candidate.checksum,
                    active=False,
                    created_at=created_at,
                )
            )
            session.flush()
            return
        identity = (
            existing.mode,
            existing.state,
            existing.latest_session,
            existing.manifest_json,
            existing.checksum,
        )
        expected = (
            candidate.snapshot.mode.value,
            candidate.snapshot.state.value,
            candidate.snapshot.latest_session,
            manifest,
            candidate.checksum,
        )
        if identity != expected:
            raise StaleDataError("The materialized snapshot conflicts with persisted authority.")

    def _put_data_authorities(
        self,
        session: Session,
        candidate: SnapshotCandidate,
        manifest: dict[str, Any],
    ) -> None:
        created_at = datetime.fromisoformat(manifest["created_at"]).astimezone(UTC)
        checksums = manifest.get("metadata", {}).get("authority_manifest_checksums")
        expected = {item.purpose: item.checksum for item in candidate.authorities}
        if checksums != expected or set(expected) != {"historical_backtest", "live_decision"}:
            raise StaleDataError("The snapshot data authority binding is invalid.")
        for authority in candidate.authorities:
            self.data_authorities.add(
                session,
                snapshot_id=candidate.snapshot.id,
                manifest=authority,
                created_at=created_at,
            )

    @staticmethod
    def _put_screening(session: Session, record: ScreeningRecord) -> None:
        existing = session.scalar(
            select(ScreeningORM).where(ScreeningORM.idempotency_key == record.idempotency_key)
        )
        if existing is not None:
            actual = (
                existing.id,
                existing.snapshot_id,
                existing.mode,
                existing.session,
                existing.strategy,
                existing.strategy_version_id,
                existing.payload_json,
            )
            expected = (
                record.id,
                record.snapshot_id,
                record.mode.value,
                record.session,
                record.strategy,
                record.strategy_version_id,
                record.payload,
            )
            if actual != expected:
                raise StaleDataError("The screening idempotency authority conflicts.")
            return
        ScreeningRepository(session).add(record)
        session.flush()

    @staticmethod
    def _put_today(session: Session, record: TodayDecisionRecord) -> None:
        existing = session.scalar(
            select(TodayDecisionORM).where(
                TodayDecisionORM.snapshot_id == record.snapshot_id,
                TodayDecisionORM.strategy_version_id == record.strategy_version_id,
            )
        )
        decision_json = jsonable(dict(record.decision_json))
        if existing is not None:
            actual = (
                existing.id,
                existing.mode,
                existing.session,
                existing.decision_json,
                existing.checksum,
            )
            expected = (
                record.id,
                record.mode.value,
                record.session,
                decision_json,
                record.checksum,
            )
            if actual != expected:
                raise StaleDataError("The Today decision identity conflicts.")
            return
        session.add(
            TodayDecisionORM(
                id=record.id,
                snapshot_id=record.snapshot_id,
                strategy_version_id=record.strategy_version_id,
                mode=record.mode.value,
                session=record.session,
                decision_json=decision_json,
                checksum=record.checksum,
                created_at=record.created_at,
            )
        )
        session.flush()

    @staticmethod
    def _activate_pending(
        session: Session,
        authority: _PublicationAuthority,
        *,
        snapshot_id: str,
        signal_batch_id: str,
    ) -> StrategyVersionEventRecord:
        activation_id = authority.pending_activation_id
        strategy_version_id = authority.pending_strategy_version_id
        if activation_id is None or strategy_version_id is None:
            raise AssertionError("pending activation authority is missing")
        now = datetime.now(UTC)
        transitioned = session.execute(
            update(StrategyActivationORM)
            .where(
                StrategyActivationORM.id == activation_id,
                StrategyActivationORM.state == "pending",
                StrategyActivationORM.strategy_version_id == strategy_version_id,
                StrategyActivationORM.replaced_strategy_version_id
                == authority.active_strategy_version_id,
                StrategyActivationORM.request_event_id == authority.pending_request_event_id,
            )
            .values(
                state="activated",
                effective_snapshot_id=snapshot_id,
                effective_signal_batch_id=signal_batch_id,
                activated_at=now,
            )
        )
        if transitioned.rowcount != 1:
            raise StaleDataError("The pending activation changed during publication.")
        event_type = (
            "reactivated"
            if authority.pending_rollback_of_activation_id is not None
            else "activated"
        )
        payload = {
            "activation_id": activation_id,
            "effective_snapshot_id": snapshot_id,
            "effective_signal_batch_id": signal_batch_id,
        }
        event = StrategyVersionEventRecord(
            id=canonical_checksum(
                {
                    "authority": "northstar-live-publication-v1",
                    "activation_id": activation_id,
                    "snapshot_id": snapshot_id,
                    "signal_batch_id": signal_batch_id,
                    "event_type": event_type,
                }
            ),
            strategy_version_id=strategy_version_id,
            mode=DataMode.LIVE,
            event_type=event_type,
            actor_type="system",
            actor_id=None,
            payload_json=MappingProxyType(payload),
            idempotency_key=f"publication-{activation_id}",
            created_at=now,
        )
        existing = session.get(StrategyVersionEventORM, event.id)
        if existing is None:
            session.add(
                StrategyVersionEventORM(
                    id=event.id,
                    strategy_version_id=event.strategy_version_id,
                    mode=event.mode.value,
                    event_type=event.event_type,
                    actor_type=event.actor_type,
                    actor_id=event.actor_id,
                    payload_json=dict(event.payload_json),
                    idempotency_key=event.idempotency_key,
                    created_at=event.created_at,
                )
            )
            session.flush()
        FactorLifecycleService.transition_strategy_in_session(
            session,
            strategy_version_id=strategy_version_id,
            target=FactorLifecycleState.ACTIVE,
            payload={"activation_id": activation_id, "snapshot_id": snapshot_id},
            now=now,
        )
        return event

    def _fail(self, point: str) -> None:
        if self.fail_at is not None and self.fail_at not in self._FAILURE_POINTS:
            raise ValueError("unknown live publication failure point")
        if self.fail_at == point:
            raise RuntimeError(f"injected live publication failure: {point}")


__all__ = ["LivePublicationService"]
