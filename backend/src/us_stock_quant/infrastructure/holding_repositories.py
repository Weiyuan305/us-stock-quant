from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from types import MappingProxyType
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from us_stock_quant.domain.holding_overlay import HoldingSyncStage, HoldingSyncState
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    HoldingBarORM,
    HoldingDataSnapshotORM,
    HoldingFactorSnapshotORM,
    HoldingFundamentalORM,
    HoldingInstrumentORM,
    PortfolioHoldingSyncORM,
    PortfolioORM,
    PositionORM,
)

_LISTING_STATES = frozenset({"active", "inactive", "unknown"})
_SAFE_ERROR_PAIRS = frozenset(
    {
        ("invalid_ticker", False),
        ("inactive_listing", False),
        ("identity_unavailable", True),
        ("history_unavailable", True),
        ("history_insufficient", False),
        ("fundamentals_unavailable", True),
        ("news_unavailable", True),
        ("decision_unavailable", True),
        ("sync_interrupted", True),
        ("sync_failed", False),
    }
)


def _ticker(value: str) -> str:
    if type(value) is not str:
        raise ValueError("ticker must be a string")
    result = value.strip().upper().replace(".", "-")
    if not result or len(result) > 16 or not all(part.isalnum() for part in result.split("-")):
        raise ValueError("ticker is invalid")
    return result


def _nonblank(value: str, field: str, maximum: int) -> str:
    if type(value) is not str:
        raise ValueError(f"{field} must be a string")
    result = value.strip()
    if not result or len(result) > maximum:
        raise ValueError(f"{field} is invalid")
    return result


def _aware(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware")
    return value.astimezone(UTC)


def _from_db_time(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _finite(value: float | int, field: str, *, positive: bool = False) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{field} is invalid")
    result = float(value)
    if not math.isfinite(result) or (positive and result <= 0):
        raise ValueError(f"{field} is invalid")
    return result


def _finite_optional(value: float | int | None, field: str) -> float | None:
    return None if value is None else _finite(value, field)


@dataclass(frozen=True, slots=True)
class SafeHoldingError:
    code: str
    retryable: bool

    def __post_init__(self) -> None:
        if type(self.code) is not str or type(self.retryable) is not bool:
            raise ValueError("invalid safe holding error")
        if (self.code, self.retryable) not in _SAFE_ERROR_PAIRS:
            raise ValueError("invalid safe holding error")


@dataclass(frozen=True, slots=True)
class HoldingIdentityRecord:
    ticker: str
    name: str
    exchange: str
    sector: str
    cik: str | None
    listing_state: str
    identity_source: str
    validated_at: datetime

    def __post_init__(self) -> None:
        ticker = _ticker(self.ticker)
        name = _nonblank(self.name, "name", 200)
        exchange = _nonblank(self.exchange, "exchange", 120)
        sector = _nonblank(self.sector, "sector", 120)
        state = _nonblank(self.listing_state, "listing_state", 16)
        source = _nonblank(self.identity_source, "identity_source", 40)
        cik = None if self.cik is None else self.cik.strip()
        if cik is not None and (len(cik) != 10 or not cik.isdigit()):
            raise ValueError("cik is invalid")
        if state not in _LISTING_STATES:
            raise ValueError("listing_state is invalid")
        object.__setattr__(self, "ticker", ticker)
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "exchange", exchange)
        object.__setattr__(self, "sector", sector)
        object.__setattr__(self, "cik", cik)
        object.__setattr__(self, "listing_state", state)
        object.__setattr__(self, "identity_source", source)
        object.__setattr__(self, "validated_at", _aware(self.validated_at, "validated_at"))


@dataclass(frozen=True, slots=True)
class HoldingBarRecord:
    ticker: str
    session: date
    open: float
    high: float
    low: float
    close: float
    adjustment_factor: float
    adjusted_open: float
    adjusted_high: float
    adjusted_low: float
    adjusted_close: float
    volume: float
    source: str
    fetched_at: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.session, date) or isinstance(self.session, datetime):
            raise ValueError("session is invalid")
        numeric = {
            field: _finite(getattr(self, field), field, positive=True)
            for field in (
                "open",
                "high",
                "low",
                "close",
                "adjustment_factor",
                "adjusted_open",
                "adjusted_high",
                "adjusted_low",
                "adjusted_close",
            )
        }
        volume = _finite(self.volume, "volume")
        if volume < 0:
            raise ValueError("volume is invalid")
        if numeric["high"] < max(numeric["open"], numeric["low"], numeric["close"]):
            raise ValueError("raw OHLC range is invalid")
        if numeric["low"] > min(numeric["open"], numeric["high"], numeric["close"]):
            raise ValueError("raw OHLC range is invalid")
        if numeric["adjusted_high"] < max(
            numeric["adjusted_open"], numeric["adjusted_low"], numeric["adjusted_close"]
        ):
            raise ValueError("adjusted OHLC range is invalid")
        if numeric["adjusted_low"] > min(
            numeric["adjusted_open"], numeric["adjusted_high"], numeric["adjusted_close"]
        ):
            raise ValueError("adjusted OHLC range is invalid")
        object.__setattr__(self, "ticker", _ticker(self.ticker))
        for field, value in numeric.items():
            object.__setattr__(self, field, value)
        object.__setattr__(self, "volume", volume)
        object.__setattr__(self, "source", _nonblank(self.source, "source", 40))
        object.__setattr__(self, "fetched_at", _aware(self.fetched_at, "fetched_at"))


@dataclass(frozen=True, slots=True)
class HoldingFundamentalRecord:
    ticker: str
    observed_at: datetime
    available_at: datetime | None
    return_on_equity: float | None
    net_margin: float | None
    free_cash_flow_margin: float | None
    debt_to_equity: float | None
    earnings_yield: float | None
    free_cash_flow_yield: float | None
    factor_coverage: float
    provider: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "ticker", _ticker(self.ticker))
        object.__setattr__(self, "observed_at", _aware(self.observed_at, "observed_at"))
        if self.available_at is not None:
            object.__setattr__(self, "available_at", _aware(self.available_at, "available_at"))
        for field in (
            "return_on_equity",
            "net_margin",
            "free_cash_flow_margin",
            "debt_to_equity",
            "earnings_yield",
            "free_cash_flow_yield",
        ):
            object.__setattr__(self, field, _finite_optional(getattr(self, field), field))
        coverage = _finite(self.factor_coverage, "factor_coverage")
        if not 0 <= coverage <= 1:
            raise ValueError("factor_coverage is invalid")
        object.__setattr__(self, "factor_coverage", coverage)
        object.__setattr__(self, "provider", _nonblank(self.provider, "provider", 40))


@dataclass(frozen=True, slots=True)
class HoldingTickerSnapshotRecord:
    id: str
    ticker: str
    checksum: str
    bars: Sequence[HoldingBarRecord]
    fundamentals: HoldingFundamentalRecord | None
    sources: Mapping[str, str]
    created_at: datetime

    def __post_init__(self) -> None:
        ticker = _ticker(self.ticker)
        bars = tuple(self.bars)
        if not bars:
            raise ValueError("holding snapshot bars must not be empty")
        if any(bar.ticker != ticker for bar in bars):
            raise ValueError("holding snapshot bar ticker mismatch")
        sessions = tuple(bar.session for bar in bars)
        if len(sessions) != len(set(sessions)):
            raise ValueError("holding bar sessions must be unique")
        if sessions != tuple(sorted(sessions)):
            raise ValueError("holding bar sessions must be sorted")
        if self.fundamentals is not None and self.fundamentals.ticker != ticker:
            raise ValueError("holding fundamental ticker mismatch")
        sources = dict(self.sources)
        if not sources or any(
            type(key) is not str
            or type(value) is not str
            or not key.strip()
            or not value.strip()
            or len(key) > 40
            or len(value) > 40
            for key, value in sources.items()
        ):
            raise ValueError("holding snapshot sources are invalid")
        object.__setattr__(self, "id", _nonblank(self.id, "id", 64))
        object.__setattr__(self, "ticker", ticker)
        object.__setattr__(self, "checksum", _nonblank(self.checksum, "checksum", 64))
        object.__setattr__(self, "bars", bars)
        object.__setattr__(self, "sources", MappingProxyType(sources))
        object.__setattr__(self, "created_at", _aware(self.created_at, "created_at"))


@dataclass(frozen=True, slots=True)
class HoldingSyncItemRecord:
    portfolio_id: str
    ticker: str
    run_id: str | None
    stage: HoldingSyncStage
    state: HoldingSyncState
    role_status: Mapping[str, str]
    safe_error: SafeHoldingError | None
    last_success_at: datetime | None
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class PortfolioHoldingSyncRecord:
    portfolio_id: str
    run_id: str | None
    state: HoldingSyncState
    items: tuple[HoldingSyncItemRecord, ...]


@dataclass(frozen=True, slots=True)
class HoldingFactorSnapshotRecord:
    id: str
    base_snapshot_id: str
    ticker: str
    holding_checksum: str
    evidence: Mapping[str, Any]
    created_at: datetime


class HoldingRepository:
    def __init__(self, database: Database) -> None:
        self._database = database

    def upsert_identity(self, record: HoldingIdentityRecord) -> HoldingIdentityRecord:
        with self._database.session_factory.begin() as session:
            row = session.get(HoldingInstrumentORM, record.ticker)
            if row is None:
                session.add(
                    HoldingInstrumentORM(
                        ticker=record.ticker,
                        name=record.name,
                        exchange=record.exchange,
                        sector=record.sector,
                        cik=record.cik,
                        listing_state=record.listing_state,
                        identity_source=record.identity_source,
                        validated_at=record.validated_at,
                    )
                )
            else:
                row.name = record.name
                row.exchange = record.exchange
                row.sector = record.sector
                row.cik = record.cik
                row.listing_state = record.listing_state
                row.identity_source = record.identity_source
                row.validated_at = record.validated_at
        return record

    def portfolio_tickers(self, portfolio_id: str) -> tuple[str, ...]:
        with self._database.session_factory() as session:
            if session.get(PortfolioORM, portfolio_id) is None:
                raise ValueError("portfolio does not exist")
            return tuple(
                sorted(
                    {
                        _ticker(value)
                        for value in session.scalars(
                            select(PositionORM.ticker).where(
                                PositionORM.portfolio_id == portfolio_id
                            )
                        ).all()
                    }
                )
            )

    def identity(self, ticker: str) -> HoldingIdentityRecord | None:
        with self._database.session_factory() as session:
            row = session.get(HoldingInstrumentORM, _ticker(ticker))
            if row is None:
                return None
            return HoldingIdentityRecord(
                ticker=row.ticker,
                name=row.name,
                exchange=row.exchange,
                sector=row.sector,
                cik=row.cik,
                listing_state=row.listing_state,
                identity_source=row.identity_source,
                validated_at=_from_db_time(row.validated_at),  # type: ignore[arg-type]
            )

    def commit_ticker_snapshot(
        self, record: HoldingTickerSnapshotRecord
    ) -> HoldingTickerSnapshotRecord:
        existing = self._snapshot_by_checksum(record.ticker, record.checksum)
        if existing is not None:
            return existing
        try:
            with self._database.session_factory.begin() as session:
                if session.get(HoldingInstrumentORM, record.ticker) is None:
                    raise ValueError("holding identity must be committed first")
                session.execute(
                    update(HoldingDataSnapshotORM)
                    .where(
                        HoldingDataSnapshotORM.ticker == record.ticker,
                        HoldingDataSnapshotORM.active.is_(True),
                    )
                    .values(active=False)
                )
                session.add(
                    HoldingDataSnapshotORM(
                        id=record.id,
                        ticker=record.ticker,
                        checksum=record.checksum,
                        first_session=record.bars[0].session,
                        last_session=record.bars[-1].session,
                        sources_json=dict(record.sources),
                        created_at=record.created_at,
                        active=True,
                    )
                )
                session.flush()
                session.add_all(
                    [
                        HoldingBarORM(
                            snapshot_id=record.id,
                            ticker=bar.ticker,
                            session=bar.session,
                            open=bar.open,
                            high=bar.high,
                            low=bar.low,
                            close=bar.close,
                            adjustment_factor=bar.adjustment_factor,
                            adjusted_open=bar.adjusted_open,
                            adjusted_high=bar.adjusted_high,
                            adjusted_low=bar.adjusted_low,
                            adjusted_close=bar.adjusted_close,
                            volume=bar.volume,
                            source=bar.source,
                            fetched_at=bar.fetched_at,
                        )
                        for bar in record.bars
                    ]
                )
                if record.fundamentals is not None:
                    fundamental = record.fundamentals
                    session.add(
                        HoldingFundamentalORM(
                            snapshot_id=record.id,
                            ticker=fundamental.ticker,
                            observed_at=fundamental.observed_at,
                            available_at=fundamental.available_at,
                            return_on_equity=fundamental.return_on_equity,
                            net_margin=fundamental.net_margin,
                            free_cash_flow_margin=fundamental.free_cash_flow_margin,
                            debt_to_equity=fundamental.debt_to_equity,
                            earnings_yield=fundamental.earnings_yield,
                            free_cash_flow_yield=fundamental.free_cash_flow_yield,
                            factor_coverage=fundamental.factor_coverage,
                            provider=fundamental.provider,
                        )
                    )
        except IntegrityError:
            winner = self._snapshot_by_checksum(record.ticker, record.checksum)
            if winner is None:
                raise
            return winner
        committed = self.ticker_snapshot(record.id)
        if committed is None:
            raise RuntimeError("holding snapshot commit did not persist")
        return committed

    def ticker_snapshot(self, snapshot_id: str) -> HoldingTickerSnapshotRecord | None:
        with self._database.session_factory() as session:
            row = session.get(HoldingDataSnapshotORM, snapshot_id)
            return None if row is None else self._to_snapshot(session, row)

    def latest_ticker_snapshot(self, ticker: str) -> HoldingTickerSnapshotRecord | None:
        with self._database.session_factory() as session:
            row = session.scalar(
                select(HoldingDataSnapshotORM).where(
                    HoldingDataSnapshotORM.ticker == _ticker(ticker),
                    HoldingDataSnapshotORM.active.is_(True),
                )
            )
            return None if row is None else self._to_snapshot(session, row)

    def _snapshot_by_checksum(
        self, ticker: str, checksum: str
    ) -> HoldingTickerSnapshotRecord | None:
        with self._database.session_factory() as session:
            row = session.scalar(
                select(HoldingDataSnapshotORM).where(
                    HoldingDataSnapshotORM.ticker == _ticker(ticker),
                    HoldingDataSnapshotORM.checksum == checksum,
                )
            )
            return None if row is None else self._to_snapshot(session, row)

    def _to_snapshot(
        self, session: Any, row: HoldingDataSnapshotORM
    ) -> HoldingTickerSnapshotRecord:
        bar_rows = session.scalars(
            select(HoldingBarORM)
            .where(HoldingBarORM.snapshot_id == row.id)
            .order_by(HoldingBarORM.session)
        ).all()
        fundamental = session.get(HoldingFundamentalORM, row.id)
        return HoldingTickerSnapshotRecord(
            id=row.id,
            ticker=row.ticker,
            checksum=row.checksum,
            bars=tuple(
                HoldingBarRecord(
                    ticker=bar.ticker,
                    session=bar.session,
                    open=bar.open,
                    high=bar.high,
                    low=bar.low,
                    close=bar.close,
                    adjustment_factor=bar.adjustment_factor,
                    adjusted_open=bar.adjusted_open,
                    adjusted_high=bar.adjusted_high,
                    adjusted_low=bar.adjusted_low,
                    adjusted_close=bar.adjusted_close,
                    volume=bar.volume,
                    source=bar.source,
                    fetched_at=_from_db_time(bar.fetched_at),  # type: ignore[arg-type]
                )
                for bar in bar_rows
            ),
            fundamentals=(
                None
                if fundamental is None
                else HoldingFundamentalRecord(
                    ticker=fundamental.ticker,
                    observed_at=_from_db_time(fundamental.observed_at),  # type: ignore[arg-type]
                    available_at=_from_db_time(fundamental.available_at),
                    return_on_equity=fundamental.return_on_equity,
                    net_margin=fundamental.net_margin,
                    free_cash_flow_margin=fundamental.free_cash_flow_margin,
                    debt_to_equity=fundamental.debt_to_equity,
                    earnings_yield=fundamental.earnings_yield,
                    free_cash_flow_yield=fundamental.free_cash_flow_yield,
                    factor_coverage=fundamental.factor_coverage,
                    provider=fundamental.provider,
                )
            ),
            sources=dict(row.sources_json),
            created_at=_from_db_time(row.created_at),  # type: ignore[arg-type]
        )

    def queue_portfolio(
        self,
        portfolio_id: str,
        tickers: Sequence[str],
        *,
        run_id: str,
        now: datetime,
    ) -> PortfolioHoldingSyncRecord:
        normalized = tuple(dict.fromkeys(_ticker(ticker) for ticker in tickers))
        if not normalized:
            raise ValueError("holding sync tickers must not be empty")
        timestamp = _aware(now, "now")
        with self._database.session_factory.begin() as session:
            if session.get(PortfolioORM, portfolio_id) is None:
                raise ValueError("portfolio does not exist")
            held = set(
                session.scalars(
                    select(PositionORM.ticker).where(PositionORM.portfolio_id == portfolio_id)
                ).all()
            )
            if not set(normalized) <= {_ticker(ticker) for ticker in held}:
                raise ValueError("holding sync ticker is not in the portfolio")
            for ticker in normalized:
                row = session.scalar(
                    select(PortfolioHoldingSyncORM).where(
                        PortfolioHoldingSyncORM.portfolio_id == portfolio_id,
                        PortfolioHoldingSyncORM.ticker == ticker,
                    )
                )
                if row is None:
                    session.add(
                        PortfolioHoldingSyncORM(
                            portfolio_id=portfolio_id,
                            ticker=ticker,
                            run_id=run_id,
                            stage=HoldingSyncStage.VALIDATING.value,
                            state=HoldingSyncState.QUEUED.value,
                            role_status_json={},
                            safe_error_json=None,
                            last_success_at=None,
                            updated_at=timestamp,
                        )
                    )
                else:
                    row.run_id = run_id
                    row.stage = HoldingSyncStage.VALIDATING.value
                    row.state = HoldingSyncState.QUEUED.value
                    row.role_status_json = {}
                    row.safe_error_json = None
                    row.updated_at = timestamp
        status = self.sync_status(portfolio_id)
        if status is None:
            raise RuntimeError("holding sync queue did not persist")
        return status

    def mark_stage(
        self,
        portfolio_id: str,
        ticker: str,
        *,
        stage: HoldingSyncStage,
        state: HoldingSyncState,
        now: datetime,
        role_status: Mapping[str, str] | None = None,
    ) -> HoldingSyncItemRecord:
        with self._database.session_factory.begin() as session:
            row = self._sync_row(session, portfolio_id, ticker)
            row.stage = stage.value
            row.state = state.value
            row.role_status_json = dict(role_status or row.role_status_json)
            row.safe_error_json = None
            row.updated_at = _aware(now, "now")
            if state in {HoldingSyncState.READY, HoldingSyncState.PARTIAL}:
                row.last_success_at = _aware(now, "now")
        item = self.sync_item(portfolio_id, ticker)
        if item is None:
            raise RuntimeError("holding sync stage did not persist")
        return item

    def mark_failure(
        self,
        portfolio_id: str,
        ticker: str,
        *,
        stage: HoldingSyncStage,
        error: SafeHoldingError,
        now: datetime,
    ) -> HoldingSyncItemRecord:
        with self._database.session_factory.begin() as session:
            row = self._sync_row(session, portfolio_id, ticker)
            row.stage = stage.value
            row.state = HoldingSyncState.FAILED.value
            row.safe_error_json = {"code": error.code, "retryable": error.retryable}
            row.updated_at = _aware(now, "now")
        item = self.sync_item(portfolio_id, ticker)
        if item is None:
            raise RuntimeError("holding sync failure did not persist")
        return item

    def sync_item(self, portfolio_id: str, ticker: str) -> HoldingSyncItemRecord | None:
        with self._database.session_factory() as session:
            row = session.scalar(
                select(PortfolioHoldingSyncORM).where(
                    PortfolioHoldingSyncORM.portfolio_id == portfolio_id,
                    PortfolioHoldingSyncORM.ticker == _ticker(ticker),
                )
            )
            return None if row is None else self._to_sync_item(row)

    def sync_status(self, portfolio_id: str) -> PortfolioHoldingSyncRecord | None:
        with self._database.session_factory() as session:
            rows = session.scalars(
                select(PortfolioHoldingSyncORM)
                .where(PortfolioHoldingSyncORM.portfolio_id == portfolio_id)
                .order_by(PortfolioHoldingSyncORM.ticker)
            ).all()
        if not rows:
            return None
        items = tuple(self._to_sync_item(row) for row in rows)
        states = {item.state for item in items}
        if states == {HoldingSyncState.READY}:
            state = HoldingSyncState.READY
        elif HoldingSyncState.RUNNING in states:
            state = HoldingSyncState.RUNNING
        elif states == {HoldingSyncState.QUEUED}:
            state = HoldingSyncState.QUEUED
        elif states == {HoldingSyncState.FAILED}:
            state = HoldingSyncState.FAILED
        else:
            state = HoldingSyncState.PARTIAL
        run_ids = {item.run_id for item in items}
        run_id = next(iter(run_ids)) if len(run_ids) == 1 else None
        return PortfolioHoldingSyncRecord(portfolio_id, run_id, state, items)

    def recover_interrupted(self, now: datetime) -> int:
        timestamp = _aware(now, "now")
        with self._database.session_factory.begin() as session:
            rows = session.scalars(
                select(PortfolioHoldingSyncORM).where(
                    PortfolioHoldingSyncORM.state == HoldingSyncState.RUNNING.value
                )
            ).all()
            for row in rows:
                row.state = HoldingSyncState.FAILED.value
                row.safe_error_json = {"code": "sync_interrupted", "retryable": True}
                row.updated_at = timestamp
            return len(rows)

    def add_factor_snapshot(
        self, record: HoldingFactorSnapshotRecord
    ) -> HoldingFactorSnapshotRecord:
        with self._database.session_factory.begin() as session:
            existing = session.scalar(
                select(HoldingFactorSnapshotORM).where(
                    HoldingFactorSnapshotORM.base_snapshot_id == record.base_snapshot_id,
                    HoldingFactorSnapshotORM.ticker == _ticker(record.ticker),
                    HoldingFactorSnapshotORM.holding_checksum == record.holding_checksum,
                )
            )
            if existing is None:
                session.add(
                    HoldingFactorSnapshotORM(
                        id=_nonblank(record.id, "id", 64),
                        base_snapshot_id=_nonblank(record.base_snapshot_id, "base_snapshot_id", 64),
                        ticker=_ticker(record.ticker),
                        holding_checksum=_nonblank(record.holding_checksum, "holding_checksum", 64),
                        evidence_json=dict(record.evidence),
                        created_at=_aware(record.created_at, "created_at"),
                    )
                )
            else:
                return self._to_factor(existing)
        return record

    def latest_factor_snapshot(
        self,
        ticker: str,
        base_snapshot_id: str | None = None,
        *,
        holding_checksum: str | None = None,
    ) -> HoldingFactorSnapshotRecord | None:
        with self._database.session_factory() as session:
            query = select(HoldingFactorSnapshotORM).where(
                HoldingFactorSnapshotORM.ticker == _ticker(ticker)
            )
            if base_snapshot_id is not None:
                query = query.where(HoldingFactorSnapshotORM.base_snapshot_id == base_snapshot_id)
            if holding_checksum is not None:
                query = query.where(HoldingFactorSnapshotORM.holding_checksum == holding_checksum)
            row = session.scalar(query.order_by(HoldingFactorSnapshotORM.created_at.desc()))
            return None if row is None else self._to_factor(row)

    @staticmethod
    def _sync_row(session: Any, portfolio_id: str, ticker: str) -> PortfolioHoldingSyncORM:
        row = session.scalar(
            select(PortfolioHoldingSyncORM).where(
                PortfolioHoldingSyncORM.portfolio_id == portfolio_id,
                PortfolioHoldingSyncORM.ticker == _ticker(ticker),
            )
        )
        if row is None:
            raise ValueError("holding sync item does not exist")
        return row

    @staticmethod
    def _to_sync_item(row: PortfolioHoldingSyncORM) -> HoldingSyncItemRecord:
        raw_error = row.safe_error_json
        error = (
            None
            if raw_error is None
            else SafeHoldingError(raw_error["code"], raw_error["retryable"])
        )
        return HoldingSyncItemRecord(
            portfolio_id=row.portfolio_id,
            ticker=row.ticker,
            run_id=row.run_id,
            stage=HoldingSyncStage(row.stage),
            state=HoldingSyncState(row.state),
            role_status=MappingProxyType(dict(row.role_status_json)),
            safe_error=error,
            last_success_at=_from_db_time(row.last_success_at),
            updated_at=_from_db_time(row.updated_at),  # type: ignore[arg-type]
        )

    @staticmethod
    def _to_factor(row: HoldingFactorSnapshotORM) -> HoldingFactorSnapshotRecord:
        return HoldingFactorSnapshotRecord(
            id=row.id,
            base_snapshot_id=row.base_snapshot_id,
            ticker=row.ticker,
            holding_checksum=row.holding_checksum,
            evidence=MappingProxyType(dict(row.evidence_json)),
            created_at=_from_db_time(row.created_at),  # type: ignore[arg-type]
        )
