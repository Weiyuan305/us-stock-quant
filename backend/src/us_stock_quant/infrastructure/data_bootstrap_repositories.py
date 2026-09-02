from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import and_, func, or_, select

from us_stock_quant.domain.data_bootstrap import (
    AuthorityReasonCode,
    BootstrapProgress,
    BootstrapTask,
    SourceReceipt,
)
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    DataBootstrapTaskORM,
    DataCreditUsageORM,
    DataSourceReceiptORM,
)

_REASON_CODES = frozenset(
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
_CLAIMABLE_STATES = frozenset({"queued", "rate_limited", "retryable_failed"})
_INFLIGHT_STATES = frozenset({"fetching_primary", "fetching_secondary", "reconciling"})
_CLAIM_LEASE = timedelta(minutes=5)


def _aware(value: datetime, field: str) -> datetime:
    if type(value) is not datetime or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware")
    return value.astimezone(UTC)


def _db_time(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _receipt_json(receipt: SourceReceipt) -> dict[str, object]:
    return {
        "id": receipt.id,
        "provider": receipt.provider,
        "dataset": receipt.dataset,
        "symbol": receipt.symbol,
        "request_checksum": receipt.request_checksum,
        "received_at": receipt.received_at.isoformat(),
        "available_at": receipt.available_at.isoformat(),
        "coverage_start": receipt.coverage_start.isoformat(),
        "coverage_end": receipt.coverage_end.isoformat(),
        "raw_sha256": receipt.raw_sha256,
        "normalized_sha256": receipt.normalized_sha256,
        "parser_version": receipt.parser_version,
        "license_ref": receipt.license_ref,
        "row_count": receipt.row_count,
        "checksum": receipt.checksum,
    }


def _receipt_payload(receipt: SourceReceipt) -> dict[str, object]:
    return {
        "provider": receipt.provider,
        "dataset": receipt.dataset,
        "symbol": receipt.symbol,
        "request_checksum": receipt.request_checksum,
        "received_at": receipt.received_at,
        "available_at": receipt.available_at,
        "coverage_start": receipt.coverage_start,
        "coverage_end": receipt.coverage_end,
        "raw_sha256": receipt.raw_sha256,
        "normalized_sha256": receipt.normalized_sha256,
        "parser_version": receipt.parser_version,
        "license_ref": receipt.license_ref,
        "row_count": receipt.row_count,
    }


def receipt_from_row(row: DataSourceReceiptORM) -> SourceReceipt:
    receipt = SourceReceipt(
        id=row.id,
        provider=row.provider,
        dataset=row.dataset,
        symbol=row.symbol,
        request_checksum=row.request_checksum,
        received_at=_db_time(row.received_at),
        available_at=_db_time(row.available_at),
        coverage_start=row.coverage_start,
        coverage_end=row.coverage_end,
        raw_sha256=row.raw_sha256,
        normalized_sha256=row.normalized_sha256,
        parser_version=row.parser_version,
        license_ref=row.license_ref,
        row_count=row.row_count,
        checksum=row.id,
    )
    if receipt.checksum != canonical_checksum(
        _receipt_payload(receipt)
    ) or row.receipt_json != _receipt_json(receipt):
        raise ValueError("immutable data source receipt conflict")
    return receipt


def _task_from_row(row: DataBootstrapTaskORM) -> BootstrapTask:
    task = BootstrapTask.create(
        provider=row.provider,
        dataset=row.dataset,
        symbol=row.symbol,
        start=row.start_date,
        end=row.end_date,
        parameters=row.parameters_json,
        priority=row.priority,
        credit_cost=row.credit_cost,
        created_at=_db_time(row.created_at),
    )
    if row.id != task.id or row.request_checksum != task.request_checksum:
        raise ValueError("data bootstrap task conflict")
    return task


class DataBootstrapRepository:
    def __init__(
        self,
        database: Database,
        *,
        per_minute: int = 8,
        per_day: int = 800,
    ) -> None:
        if (
            isinstance(per_minute, bool)
            or type(per_minute) is not int
            or per_minute <= 0
            or isinstance(per_day, bool)
            or type(per_day) is not int
            or per_day < per_minute
        ):
            raise ValueError("credit budget is invalid")
        self.database = database
        self.per_minute = per_minute
        self.per_day = per_day

    def enqueue(self, task: BootstrapTask) -> BootstrapTask:
        if type(task) is not BootstrapTask:
            raise ValueError("data bootstrap task is invalid")
        with self.database.session_factory.begin() as session:
            existing = session.scalar(
                select(DataBootstrapTaskORM).where(
                    DataBootstrapTaskORM.request_checksum == task.request_checksum
                )
            )
            if existing is not None:
                restored = _task_from_row(existing)
                if restored.credit_cost != task.credit_cost:
                    raise ValueError("data bootstrap task conflict")
                if task.priority < restored.priority:
                    existing.priority = task.priority
                    existing.updated_at = task.created_at
                    session.flush()
                    restored = _task_from_row(existing)
                return restored
            receipt = session.scalar(
                select(DataSourceReceiptORM)
                .where(DataSourceReceiptORM.request_checksum == task.request_checksum)
                .order_by(DataSourceReceiptORM.received_at.desc(), DataSourceReceiptORM.id.desc())
            )
            receipt_id = receipt.id if receipt is not None else None
            state = "ready" if receipt_id is not None else "queued"
            session.add(
                DataBootstrapTaskORM(
                    id=task.id,
                    provider=task.provider,
                    dataset=task.dataset,
                    symbol=task.symbol,
                    start_date=task.start,
                    end_date=task.end,
                    parameters_json=dict(task.parameters),
                    priority=task.priority,
                    credit_cost=task.credit_cost,
                    request_checksum=task.request_checksum,
                    state=state,
                    attempts=0,
                    next_retry_at=None,
                    last_reason_code=None,
                    receipt_id=receipt_id,
                    created_at=task.created_at,
                    updated_at=task.created_at,
                )
            )
        return task

    def claim_next(self, observed_at: datetime) -> BootstrapTask | None:
        observed = _aware(observed_at, "bootstrap claim time")
        with self.database.session_factory.begin() as session:
            stale = tuple(
                session.scalars(
                    select(DataBootstrapTaskORM).where(
                        DataBootstrapTaskORM.state.in_(_INFLIGHT_STATES),
                        DataBootstrapTaskORM.updated_at <= observed - _CLAIM_LEASE,
                    )
                )
            )
            for item in stale:
                item.state = "retryable_failed"
                item.next_retry_at = observed
                item.last_reason_code = "provider_unavailable"
                item.updated_at = observed
            row = session.scalar(
                select(DataBootstrapTaskORM)
                .where(
                    DataBootstrapTaskORM.state.in_(_CLAIMABLE_STATES),
                    or_(
                        DataBootstrapTaskORM.state == "queued",
                        and_(
                            DataBootstrapTaskORM.next_retry_at.is_not(None),
                            DataBootstrapTaskORM.next_retry_at <= observed,
                        ),
                    ),
                )
                .order_by(
                    DataBootstrapTaskORM.priority.asc(),
                    DataBootstrapTaskORM.created_at.asc(),
                    DataBootstrapTaskORM.id.asc(),
                )
                .limit(1)
            )
            if row is None:
                return None
            task = _task_from_row(row)
            row.state = (
                "fetching_secondary" if row.provider == "twelve_data_bars" else "fetching_primary"
            )
            row.attempts += 1
            row.next_retry_at = None
            row.last_reason_code = None
            row.updated_at = observed
            session.flush()
            return task

    def mark_rate_limited(
        self,
        task_id: str,
        *,
        next_retry_at: datetime,
        observed_at: datetime,
    ) -> None:
        observed = _aware(observed_at, "rate-limit time")
        retry = _aware(next_retry_at, "rate-limit retry time")
        if retry <= observed:
            raise ValueError("rate-limit retry time is invalid")
        with self.database.session_factory.begin() as session:
            row = session.get(DataBootstrapTaskORM, task_id)
            if row is None or row.state == "ready":
                raise LookupError("data bootstrap task was not found")
            affected = tuple(
                session.scalars(
                    select(DataBootstrapTaskORM).where(
                        DataBootstrapTaskORM.provider == row.provider,
                        DataBootstrapTaskORM.state.not_in(("ready", "blocked")),
                    )
                )
            )
            for item in affected:
                item.state = "rate_limited"
                item.next_retry_at = retry
                item.last_reason_code = "rate_limited"
                item.updated_at = observed

    def mark_failed(
        self,
        task_id: str,
        *,
        reason_code: AuthorityReasonCode,
        observed_at: datetime,
        next_retry_at: datetime | None = None,
    ) -> None:
        observed = _aware(observed_at, "failure time")
        if reason_code not in _REASON_CODES or reason_code == "rate_limited":
            raise ValueError("bootstrap failure reason is invalid")
        retry = None if next_retry_at is None else _aware(next_retry_at, "failure retry time")
        if retry is not None and retry <= observed:
            raise ValueError("failure retry time is invalid")
        with self.database.session_factory.begin() as session:
            row = session.get(DataBootstrapTaskORM, task_id)
            if row is None or row.state == "ready":
                raise LookupError("data bootstrap task was not found")
            row.state = "retryable_failed" if retry is not None else "blocked"
            row.next_retry_at = retry
            row.last_reason_code = reason_code
            row.updated_at = observed

    def complete(self, receipt: SourceReceipt, *, observed_at: datetime) -> SourceReceipt:
        if type(receipt) is not SourceReceipt:
            raise ValueError("data source receipt is invalid")
        observed = _aware(observed_at, "receipt persistence time")
        with self.database.session_factory.begin() as session:
            existing = session.get(DataSourceReceiptORM, receipt.id)
            if existing is None:
                session.add(
                    DataSourceReceiptORM(
                        id=receipt.id,
                        provider=receipt.provider,
                        dataset=receipt.dataset,
                        symbol=receipt.symbol,
                        request_checksum=receipt.request_checksum,
                        received_at=receipt.received_at,
                        available_at=receipt.available_at,
                        coverage_start=receipt.coverage_start,
                        coverage_end=receipt.coverage_end,
                        raw_sha256=receipt.raw_sha256,
                        normalized_sha256=receipt.normalized_sha256,
                        parser_version=receipt.parser_version,
                        license_ref=receipt.license_ref,
                        row_count=receipt.row_count,
                        receipt_json=_receipt_json(receipt),
                        created_at=observed,
                    )
                )
                session.flush()
            elif receipt_from_row(existing) != receipt:
                raise ValueError("immutable data source receipt conflict")
            task = session.scalar(
                select(DataBootstrapTaskORM).where(
                    DataBootstrapTaskORM.request_checksum == receipt.request_checksum
                )
            )
            if task is not None:
                if task.receipt_id not in {None, receipt.id}:
                    raise ValueError("data bootstrap task receipt conflict")
                task.state = "ready"
                task.receipt_id = receipt.id
                task.next_retry_at = None
                task.last_reason_code = None
                task.updated_at = observed
        return receipt

    def receipt(self, receipt_id: str) -> SourceReceipt | None:
        with self.database.session_factory() as session:
            row = session.get(DataSourceReceiptORM, receipt_id)
            return None if row is None else receipt_from_row(row)

    def receipt_for(
        self,
        *,
        provider: str,
        dataset: str,
        symbol: str,
        start: date,
        end: date,
        parameters: Mapping[str, str],
    ) -> SourceReceipt | None:
        task = BootstrapTask.create(
            provider=provider,
            dataset=dataset,
            symbol=symbol,
            start=start,
            end=end,
            parameters=parameters,
            priority=0,
            credit_cost=1,
            created_at=datetime(1970, 1, 1, tzinfo=UTC),
        )
        with self.database.session_factory() as session:
            row = session.scalar(
                select(DataSourceReceiptORM)
                .where(DataSourceReceiptORM.request_checksum == task.request_checksum)
                .order_by(
                    DataSourceReceiptORM.received_at.desc(),
                    DataSourceReceiptORM.id.desc(),
                )
            )
        return None if row is None else receipt_from_row(row)

    def progress(self, observed_at: datetime) -> BootstrapProgress:
        observed = _aware(observed_at, "bootstrap progress time")
        with self.database.session_factory() as session:
            rows = tuple(
                session.scalars(select(DataBootstrapTaskORM).order_by(DataBootstrapTaskORM.id))
            )
        completed = sum(row.state == "ready" for row in rows)
        reasons: set[AuthorityReasonCode] = set()
        retries: list[datetime] = []
        for row in rows:
            if row.state == "ready":
                continue
            if row.last_reason_code in _REASON_CODES:
                reasons.add(row.last_reason_code)  # type: ignore[arg-type]
            else:
                reasons.add("bootstrap_in_progress")
            if row.next_retry_at is not None:
                retry = _db_time(row.next_retry_at)
                if retry > observed:
                    retries.append(retry)
        return BootstrapProgress.create(
            completed=completed,
            total=len(rows),
            next_retry_at=min(retries) if retries else None,
            blocking_reasons=tuple(sorted(reasons)),
        )

    def task_summary(self) -> dict[str, object]:
        with self.database.session_factory() as session:
            rows = tuple(
                session.scalars(select(DataBootstrapTaskORM).order_by(DataBootstrapTaskORM.id))
            )
        current = next(
            (
                row.symbol
                for row in rows
                if row.state in {"fetching_primary", "fetching_secondary", "reconciling"}
            ),
            None,
        )
        return {
            "total": len(rows),
            "completed": sum(row.state == "ready" for row in rows),
            "failed": sum(row.state in {"retryable_failed", "blocked"} for row in rows),
            "rate_limited": sum(row.state == "rate_limited" for row in rows),
            "current_symbol": current,
        }

    def credits_used(self, provider: str, observed_at: datetime) -> tuple[int, int]:
        observed = _aware(observed_at, "credit observation time")
        if type(provider) is not str or not provider or provider.strip() != provider:
            raise ValueError("credit provider is invalid")
        minute_start = observed.replace(second=0, microsecond=0)
        minute_end = minute_start + timedelta(minutes=1)
        day_start = datetime.combine(observed.date(), time.min, tzinfo=UTC)
        day_end = day_start + timedelta(days=1)
        with self.database.session_factory() as session:
            minute = session.scalar(
                select(func.coalesce(func.sum(DataCreditUsageORM.credits), 0)).where(
                    DataCreditUsageORM.provider == provider,
                    DataCreditUsageORM.observed_at >= minute_start,
                    DataCreditUsageORM.observed_at < minute_end,
                )
            )
            day = session.scalar(
                select(func.coalesce(func.sum(DataCreditUsageORM.credits), 0)).where(
                    DataCreditUsageORM.provider == provider,
                    DataCreditUsageORM.observed_at >= day_start,
                    DataCreditUsageORM.observed_at < day_end,
                )
            )
        return int(minute or 0), int(day or 0)

    def reserve_credits(
        self,
        provider: str,
        credits: int,
        observed_at: datetime,
        request_checksum: str,
    ) -> bool:
        observed = _aware(observed_at, "credit reservation time")
        if (
            type(provider) is not str
            or not provider
            or provider.strip() != provider
            or isinstance(credits, bool)
            or type(credits) is not int
            or credits <= 0
            or type(request_checksum) is not str
            or len(request_checksum) != 64
        ):
            raise ValueError("credit reservation is invalid")
        entry_id = canonical_checksum(
            {
                "provider": provider,
                "credits": credits,
                "request_checksum": request_checksum,
                "observed_at": observed,
            }
        )
        minute_start = observed.replace(second=0, microsecond=0)
        minute_end = minute_start + timedelta(minutes=1)
        day_start = datetime.combine(observed.date(), time.min, tzinfo=UTC)
        day_end = day_start + timedelta(days=1)
        with self.database.session_factory.begin() as session:
            existing = session.get(DataCreditUsageORM, entry_id)
            if existing is not None:
                return True
            minute = int(
                session.scalar(
                    select(func.coalesce(func.sum(DataCreditUsageORM.credits), 0)).where(
                        DataCreditUsageORM.provider == provider,
                        DataCreditUsageORM.observed_at >= minute_start,
                        DataCreditUsageORM.observed_at < minute_end,
                    )
                )
                or 0
            )
            day = int(
                session.scalar(
                    select(func.coalesce(func.sum(DataCreditUsageORM.credits), 0)).where(
                        DataCreditUsageORM.provider == provider,
                        DataCreditUsageORM.observed_at >= day_start,
                        DataCreditUsageORM.observed_at < day_end,
                    )
                )
                or 0
            )
            if minute + credits > self.per_minute or day + credits > self.per_day:
                return False
            session.add(
                DataCreditUsageORM(
                    id=entry_id,
                    provider=provider,
                    credits=credits,
                    request_checksum=request_checksum,
                    observed_at=observed,
                    created_at=observed,
                )
            )
        return True


__all__ = ["DataBootstrapRepository", "receipt_from_row"]
