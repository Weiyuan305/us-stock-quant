from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, time, timedelta
from typing import Protocol

from us_stock_quant.application.data_usage_authority import DataUsageAuthorityService
from us_stock_quant.domain.data_authority import DataUsageGrant
from us_stock_quant.domain.data_bootstrap import BootstrapProgress, BootstrapTask, SourceReceipt
from us_stock_quant.infrastructure.data_bootstrap_repositories import DataBootstrapRepository
from us_stock_quant.infrastructure.provider_errors import ProviderError
from us_stock_quant.infrastructure.twelve_data_history_provider import (
    TwelveDataDailyCapture,
    TwelveDataHistoryProvider,
)


class BootstrapEvidenceStore(Protocol):
    def publish(
        self,
        receipt: SourceReceipt,
        capture: TwelveDataDailyCapture,
        *,
        allow_raw_storage: bool,
        allow_derived_storage: bool,
    ) -> object: ...


class DataBootstrapService:
    def __init__(
        self,
        repository: DataBootstrapRepository,
        provider: TwelveDataHistoryProvider,
        usage_authority: DataUsageAuthorityService,
        evidence_store: BootstrapEvidenceStore,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.repository = repository
        self.provider = provider
        self.usage_authority = usage_authority
        self.evidence_store = evidence_store
        self.clock = clock

    def enqueue_scope(
        self,
        symbols: Sequence[str],
        start: date,
        end: date,
        *,
        holding_symbols: Sequence[str] = (),
        decision_symbols: Sequence[str] = (),
        split_candidates: Sequence[str] = (),
    ) -> tuple[BootstrapTask, ...]:
        normalized = self._symbols(symbols)
        holdings = set(self._symbols(holding_symbols))
        decisions = set(self._symbols(decision_symbols))
        splits = set(self._symbols(split_candidates))
        if (
            not holdings <= set(normalized)
            or not decisions <= set(normalized)
            or not splits <= set(normalized)
        ):
            raise ValueError("bootstrap priority scope is invalid")
        created_at = self._now()
        tasks: list[BootstrapTask] = []
        for symbol in normalized:
            priority = 0 if symbol in holdings else 10 if symbol in decisions else 20
            adjustments = ("none", "splits") if symbol in splits else ("none",)
            for adjust in adjustments:
                task = BootstrapTask.create(
                    provider="twelve_data_bars",
                    dataset="us_equity_daily_bars",
                    symbol=symbol,
                    start=start,
                    end=end,
                    parameters={"adjust": adjust, "interval": "1day"},
                    priority=priority,
                    credit_cost=1,
                    created_at=created_at,
                )
                tasks.append(self.repository.enqueue(task))
        return tuple(tasks)

    def run_once(self, *, limit: int) -> BootstrapProgress:
        if isinstance(limit, bool) or type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("bootstrap execution limit is invalid")
        for _ in range(limit):
            observed = self._now()
            task = self.repository.claim_next(observed)
            if task is None:
                break
            try:
                grant = self._grant(observed)
                if not self.repository.reserve_credits(
                    task.provider,
                    task.credit_cost,
                    observed,
                    task.request_checksum,
                ):
                    self.repository.mark_rate_limited(
                        task.id,
                        next_retry_at=self._credit_retry_at(observed, task.credit_cost),
                        observed_at=observed,
                    )
                    break
                capture = self.provider.daily_bars(
                    task.symbol,
                    task.start,
                    task.end,
                    adjust=task.parameters["adjust"],  # type: ignore[arg-type]
                )
                self._validate_capture(task, capture)
                receipt = SourceReceipt.create(
                    task=task,
                    received_at=capture.received_at,
                    available_at=capture.available_at,
                    raw_sha256=capture.raw_sha256,
                    normalized_sha256=capture.normalized_sha256,
                    parser_version=capture.parser_version,
                    license_ref=grant.license_attestation_id,
                    row_count=len(capture.frame),
                )
                self.evidence_store.publish(
                    receipt,
                    capture,
                    allow_raw_storage="raw_storage" in grant.permissions,
                    allow_derived_storage="derived_storage" in grant.permissions,
                )
                self.repository.complete(receipt, observed_at=self._now())
            except ProviderError as error:
                if error.category == "rate_limited":
                    seconds = error.retry_after_seconds or 60
                    self.repository.mark_rate_limited(
                        task.id,
                        next_retry_at=observed + timedelta(seconds=seconds),
                        observed_at=observed,
                    )
                    break
                retry_at = (
                    observed + timedelta(seconds=error.retry_after_seconds or 300)
                    if error.retryable
                    else None
                )
                self.repository.mark_failed(
                    task.id,
                    reason_code=self._provider_reason(error),
                    observed_at=observed,
                    next_retry_at=retry_at,
                )
            except LookupError:
                self.repository.mark_failed(
                    task.id,
                    reason_code="license_missing",
                    observed_at=observed,
                )
            except ValueError:
                self.repository.mark_failed(
                    task.id,
                    reason_code="schema_changed",
                    observed_at=observed,
                )
            except OSError:
                self.repository.mark_failed(
                    task.id,
                    reason_code="provider_unavailable",
                    observed_at=observed,
                    next_retry_at=observed + timedelta(minutes=5),
                )
        return self.progress()

    def progress(self) -> BootstrapProgress:
        return self.repository.progress(self._now())

    def _grant(self, observed: datetime) -> DataUsageGrant:
        grant = self.usage_authority.resolve(
            provider="twelve_data_bars",
            dataset="us_equity_daily_bars",
            purpose="historical_backtest",
            now=observed,
        )
        if not isinstance(grant, DataUsageGrant) or not {
            "historical_backtest",
            "raw_storage",
            "derived_storage",
        } <= set(grant.permissions):
            raise LookupError("complete data authority grant was not found")
        return grant

    @staticmethod
    def _validate_capture(task: BootstrapTask, capture: TwelveDataDailyCapture) -> None:
        if (
            not isinstance(capture, TwelveDataDailyCapture)
            or capture.symbol != task.symbol
            or capture.start != task.start
            or capture.end != task.end
            or capture.adjust != task.parameters["adjust"]
            or capture.credit_cost != task.credit_cost
            or capture.frame.empty
        ):
            raise ValueError("Twelve Data capture does not match its bootstrap task")

    def _credit_retry_at(self, observed: datetime, credits: int) -> datetime:
        _minute, day = self.repository.credits_used("twelve_data_bars", observed)
        if day + credits > self.repository.per_day:
            return datetime.combine(observed.date() + timedelta(days=1), time.min, tzinfo=UTC)
        return observed.replace(second=0, microsecond=0) + timedelta(minutes=1)

    @staticmethod
    def _provider_reason(error: ProviderError):  # type: ignore[no-untyped-def]
        if error.category in {"authentication", "license"}:
            return "reauthorization_required"
        if error.category == "schema_changed":
            return "schema_changed"
        return "provider_unavailable"

    def _now(self) -> datetime:
        value = self.clock()
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("bootstrap clock must be timezone-aware")
        return value.astimezone(UTC)

    @staticmethod
    def _symbols(values: Sequence[str]) -> tuple[str, ...]:
        if isinstance(values, (str, bytes)):
            raise ValueError("bootstrap symbols are invalid")
        result: set[str] = set()
        for value in values:
            if type(value) is not str:
                raise ValueError("bootstrap symbols are invalid")
            normalized = value.strip().upper().replace(".", "-")
            if not normalized:
                raise ValueError("bootstrap symbols are invalid")
            result.add(normalized)
        return tuple(sorted(result))


__all__ = ["DataBootstrapService"]
