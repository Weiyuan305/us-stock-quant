"""Exchange-calendar scheduling and bounded incremental news supervision."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from types import MappingProxyType
from typing import Any
from zoneinfo import ZoneInfo

import exchange_calendars

from us_stock_quant.application.news_ingestion import (
    NewsRunCoordinator,
    NewsRunRequest,
)
from us_stock_quant.application.news_ports import NewsStreamProvider
from us_stock_quant.application.news_universe import (
    NewsUniverseService,
    NewsUniverseUnavailableError,
)
from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.news import NewsRunPhase, NewsScope
from us_stock_quant.infrastructure.news_repositories import (
    NewsRepository,
    ProviderCursorRecord,
)
from us_stock_quant.infrastructure.provider_errors import ProviderError

_NEW_YORK = ZoneInfo("America/New_York")
_TRADING_SLOTS = (
    "06:00",
    "07:30",
    "08:45",
    "09:45",
    "11:30",
    "14:00",
    "16:15",
    "20:00",
)
_NON_TRADING_SLOT = "non-trading-12:00"
_SLOT_ERROR = "slot is invalid for this session date"
_INCREMENTAL_CADENCES = MappingProxyType(
    {
        "sec": timedelta(minutes=15),
        "gdelt": timedelta(minutes=45),
        "yahoo": timedelta(minutes=45),
        "finnhub": timedelta(minutes=60),
        "marketaux": timedelta(minutes=120),
        "federal_reserve": timedelta(minutes=30),
        "openfda": timedelta(hours=24),
    }
)


def _aware_utc(value: datetime, field_name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")
    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class NewsScheduleSlot:
    name: str
    scheduled_for: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name:
            raise ValueError("slot name must be nonblank")
        scheduled_for = self.scheduled_for
        if (
            not isinstance(scheduled_for, datetime)
            or scheduled_for.tzinfo is None
            or scheduled_for.utcoffset() is None
            or getattr(scheduled_for.tzinfo, "key", None) != _NEW_YORK.key
        ):
            raise ValueError("scheduled_for must use America/New_York")

    @property
    def scheduled_for_utc(self) -> datetime:
        return self.scheduled_for.astimezone(UTC)


class NewsSchedulePolicy:
    def __init__(self, calendar_name: str) -> None:
        self.calendar_name = calendar_name
        self.calendar = exchange_calendars.get_calendar(calendar_name)
        self.timezone = _NEW_YORK

    @staticmethod
    def _date(value: date) -> date:
        if type(value) is not date:
            raise ValueError("session_date must be a date")
        return value

    @staticmethod
    def _slot_time(name: str) -> time:
        value = name.removeprefix("non-trading-")
        hour, minute = value.split(":", 1)
        return time(int(hour), int(minute))

    def slots_for(self, session_date: date) -> tuple[NewsScheduleSlot, ...]:
        normalized_date = self._date(session_date)
        names = (
            _TRADING_SLOTS if self.calendar.is_session(normalized_date) else (_NON_TRADING_SLOT,)
        )
        return tuple(
            NewsScheduleSlot(
                name,
                datetime.combine(normalized_date, self._slot_time(name), tzinfo=self.timezone),
            )
            for name in names
        )

    def fixed_slot(self, session_date: date, name: str) -> NewsScheduleSlot:
        for slot in self.slots_for(session_date):
            if slot.name == name:
                return slot
        raise ValueError(_SLOT_ERROR)

    def slot(self, session_date: date, name: str) -> NewsScheduleSlot:
        return self.fixed_slot(session_date, name)

    def next_slot(self, now: datetime) -> NewsScheduleSlot:
        _aware_utc(now, "now")
        local_now = now.astimezone(self.timezone)
        session_date = local_now.date()
        while True:
            for slot in self.slots_for(session_date):
                if slot.scheduled_for > local_now:
                    return slot
            session_date += timedelta(days=1)

    def cadence(self, provider: str) -> timedelta:
        return _INCREMENTAL_CADENCES[provider]

    def due_incremental_providers(
        self,
        now: datetime,
        last_success: Mapping[str, datetime | None],
    ) -> tuple[str, ...]:
        current = _aware_utc(now, "now")
        due: list[str] = []
        for provider, cadence in _INCREMENTAL_CADENCES.items():
            previous = last_success.get(provider)
            if previous is None:
                due.append(provider)
                continue
            normalized_previous = _aware_utc(previous, "last success")
            if normalized_previous <= current and current - normalized_previous >= cadence:
                due.append(provider)
        return tuple(due)


class NewsIncrementalScheduler:
    def __init__(
        self,
        policy: NewsSchedulePolicy,
        coordinator: NewsRunCoordinator,
        repository: NewsRepository,
        universes: NewsUniverseService,
        *,
        background_enabled: bool,
        stream_provider: NewsStreamProvider | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        poll_interval: float = 60,
        to_thread: Callable[..., Awaitable[Any]] = asyncio.to_thread,
    ) -> None:
        if isinstance(poll_interval, bool) or poll_interval <= 0:
            raise ValueError("poll_interval must be positive")
        self.policy = policy
        self.coordinator = coordinator
        self.repository = repository
        self.universes = universes
        self.background_enabled = bool(background_enabled)
        self.stream_provider = stream_provider
        self.clock = clock
        self.sleep = sleep
        self.poll_interval = float(poll_interval)
        self.to_thread = to_thread
        self._lock = asyncio.Lock()
        self._polling_task: asyncio.Task[None] | None = None
        self._stream_task: asyncio.Task[None] | None = None
        self._background_failures: list[str] = []

    @property
    def background_failures(self) -> tuple[str, ...]:
        return tuple(self._background_failures)

    async def start(self) -> None:
        if not self.background_enabled:
            return
        if self._polling_task is None:
            self._polling_task = asyncio.create_task(self._poll_loop())
        if self.stream_provider is not None and self._stream_task is None:
            self._stream_task = asyncio.create_task(self._stream_loop())

    async def stop(self) -> None:
        tasks = tuple(task for task in (self._polling_task, self._stream_task) if task is not None)
        for task in tasks:
            task.cancel()
        try:
            results = await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            self._polling_task = None
            self._stream_task = None
        for result in results:
            if isinstance(result, BaseException) and not isinstance(
                result, asyncio.CancelledError
            ):
                self._record_background_failure(result)

    def _now(self) -> datetime:
        return _aware_utc(self.clock(), "clock")

    async def _poll_loop(self) -> None:
        while True:
            try:
                await self._poll_once()
            except asyncio.CancelledError:
                raise
            except Exception as error:
                self._record_background_failure(error)
            await self.sleep(self.poll_interval)

    async def _poll_once(self) -> None:
        try:
            self.universes.resolve(DataMode.LIVE)
        except NewsUniverseUnavailableError:
            return
        now = self._now()
        scope_request = NewsRunRequest(
            mode=DataMode.LIVE,
            phase=NewsRunPhase.INCREMENTAL,
            since=now,
            until=now,
            providers=tuple(_INCREMENTAL_CADENCES),
            scope=NewsScope.ALL,
            slot="incremental-scope",
            scheduled_for=now,
        )
        last_success: dict[str, datetime | None] = {}
        circuit_blocked: set[str] = set()
        for provider in _INCREMENTAL_CADENCES:
            cursor = self.repository.get_cursor(provider, scope_request.scope_for(provider))
            last_success[provider] = cursor.last_success_at if cursor is not None else None
            circuit_open_until = (
                None if cursor is None else getattr(cursor, "circuit_open_until", None)
            )
            if (
                circuit_open_until is not None
                and _aware_utc(circuit_open_until, "circuit open until") > now
            ):
                circuit_blocked.add(provider)
        due = tuple(
            provider
            for provider in self.policy.due_incremental_providers(now, last_success)
            if provider not in circuit_blocked
        )
        if not due:
            return
        since = min(
            last_success[provider] or now - self.policy.cadence(provider) for provider in due
        )
        request = NewsRunRequest(
            mode=DataMode.LIVE,
            phase=NewsRunPhase.INCREMENTAL,
            since=since,
            until=now,
            providers=due,
            scope=NewsScope.ALL,
            slot=f"incremental-{now.strftime('%Y%m%dT%H%M%SZ')}",
            scheduled_for=now,
            generic_run_id=None,
        )
        try:
            async with self._lock:
                await self.to_thread(self.coordinator.run, request)
        except NewsUniverseUnavailableError:
            return

    async def _stream_loop(self) -> None:
        while True:
            try:
                await self._consume_stream()
            except asyncio.CancelledError:
                raise
            except Exception as error:
                self._record_background_failure(error)
            await self.sleep(self.poll_interval)

    def _record_background_failure(self, error: BaseException) -> None:
        if isinstance(error, ProviderError):
            reason = (
                "alpaca_backfill_limit"
                if str(error) == "Alpaca News backfill page limit exceeded."
                else "provider_background_failure"
            )
            self._background_failures.append(reason)
            self._open_stream_circuit()
            return
        self._background_failures.append("unexpected_background_failure")

    def _open_stream_circuit(self) -> None:
        upsert = getattr(self.repository, "upsert_cursor", None)
        if not callable(upsert):
            return
        now = self._now()
        try:
            current = self.repository.get_cursor("alpaca", "stream")
            upsert(
                ProviderCursorRecord(
                    provider="alpaca",
                    scope="stream",
                    cursor=None if current is None else current.cursor,
                    last_success_at=None if current is None else current.last_success_at,
                    budget_date=None if current is None else getattr(current, "budget_date", None),
                    requests_used=(
                        0 if current is None else int(getattr(current, "requests_used", 0))
                    ),
                    consecutive_failures=(
                        1
                        if current is None
                        else int(getattr(current, "consecutive_failures", 0)) + 1
                    ),
                    circuit_open_until=now + timedelta(minutes=15),
                    updated_at=now,
                )
            )
        except Exception:
            self._background_failures.append("provider_failure_recording_failed")

    async def _consume_stream(self) -> bool:
        if self.stream_provider is None:
            return False
        try:
            self.universes.resolve(DataMode.LIVE)
        except NewsUniverseUnavailableError:
            return False
        cursor_record = self.repository.get_cursor("alpaca", "stream")
        cursor = cursor_record.cursor if cursor_record is not None else None
        async for item in self.stream_provider.stream(cursor=cursor):
            async with self._lock:
                await self.to_thread(self.coordinator.ingest_stream_item, item)
        return True
