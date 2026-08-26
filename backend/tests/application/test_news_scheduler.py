from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest

from us_stock_quant.application.news_ingestion import NewsRunRequest
from us_stock_quant.application.news_scheduler import (
    NewsIncrementalScheduler,
    NewsSchedulePolicy,
)
from us_stock_quant.application.news_universe import NewsUniverseUnavailableError
from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.news import NewsRunPhase, NewsScope, ProviderNewsItem
from us_stock_quant.infrastructure.provider_errors import ProviderError

NOW = datetime(2026, 8, 7, 14, 30, tzinfo=UTC)
PROVIDERS = (
    "sec",
    "gdelt",
    "yahoo",
    "finnhub",
    "marketaux",
    "federal_reserve",
    "openfda",
)


def _item(item_id: str = "socket-1") -> ProviderNewsItem:
    return ProviderNewsItem(
        provider="alpaca",
        provider_item_id=item_id,
        source_name="Alpaca",
        url=f"https://news.example/{item_id}",
        title="Apple publishes an update",
        excerpt="Safe excerpt.",
        published_at=NOW - timedelta(minutes=1),
        fetched_at=NOW,
        symbols=("AAPL",),
        metadata={},
    )


class _UniverseService:
    def __init__(self, error: BaseException | None = None) -> None:
        self.error = error
        self.calls: list[DataMode] = []

    def resolve(self, mode: DataMode) -> object:
        self.calls.append(mode)
        if self.error is not None:
            raise self.error
        return object()


class _Repository:
    def __init__(
        self,
        successes: dict[str, datetime | None] | None = None,
        circuits: dict[str, datetime | None] | None = None,
    ) -> None:
        self.successes = successes or {}
        self.circuits = circuits or {}
        self.calls: list[tuple[str, str]] = []
        self.stream_cursor: str | None = None
        self.upserts: list[object] = []

    def get_cursor(self, provider: str, scope: str) -> object | None:
        self.calls.append((provider, scope))
        if provider == "alpaca" and scope == "stream":
            return (
                SimpleNamespace(cursor=self.stream_cursor, last_success_at=None)
                if self.stream_cursor is not None
                else None
            )
        if provider not in self.successes:
            return None
        return SimpleNamespace(
            cursor=None,
            last_success_at=self.successes[provider],
            circuit_open_until=self.circuits.get(provider),
        )

    def upsert_cursor(self, cursor: object) -> None:
        self.upserts.append(cursor)


class _Coordinator:
    def __init__(self, *, stream_error: BaseException | None = None) -> None:
        self.requests: list[NewsRunRequest] = []
        self.stream_items: list[ProviderNewsItem] = []
        self.stream_error = stream_error

    def run(self, request: NewsRunRequest) -> object:
        self.requests.append(request)
        return object()

    def ingest_stream_item(self, item: ProviderNewsItem) -> object:
        self.stream_items.append(item)
        if self.stream_error is not None:
            raise self.stream_error
        return object()


class _StreamProvider:
    name = "alpaca"

    def __init__(self, *items: ProviderNewsItem) -> None:
        self.items = items
        self.cursors: list[str | None] = []
        self.acknowledged: list[str] = []

    async def stream(self, *, cursor: str | None):
        self.cursors.append(cursor)
        for item in self.items:
            yield item
            self.acknowledged.append(item.provider_item_id or "")


def _scheduler(
    *,
    repository: _Repository | None = None,
    universes: _UniverseService | None = None,
    coordinator: _Coordinator | None = None,
    stream_provider: _StreamProvider | None = None,
    background_enabled: bool = True,
    sleep=asyncio.sleep,
    to_thread=asyncio.to_thread,
) -> NewsIncrementalScheduler:
    return NewsIncrementalScheduler(
        NewsSchedulePolicy("XNYS"),
        coordinator or _Coordinator(),
        repository or _Repository(),
        universes or _UniverseService(),
        background_enabled=background_enabled,
        stream_provider=stream_provider,
        clock=lambda: NOW,
        sleep=sleep,
        poll_interval=60,
        to_thread=to_thread,
    )


def test_trading_day_has_eight_new_york_slots() -> None:
    slots = NewsSchedulePolicy("XNYS").slots_for(date(2026, 8, 7))

    assert [slot.name for slot in slots] == [
        "06:00",
        "07:30",
        "08:45",
        "09:45",
        "11:30",
        "14:00",
        "16:15",
        "20:00",
    ]
    assert all(slot.scheduled_for.tzinfo.key == "America/New_York" for slot in slots)
    assert all(slot.scheduled_for_utc.tzinfo is UTC for slot in slots)


def test_early_close_still_has_all_eight_slots() -> None:
    slots = NewsSchedulePolicy("XNYS").slots_for(date(2026, 11, 27))

    assert len(slots) == 8
    assert slots[-2].name == "16:15"


def test_market_holiday_has_only_noon_slot() -> None:
    slots = NewsSchedulePolicy("XNYS").slots_for(date(2026, 12, 25))

    assert [(slot.name, slot.scheduled_for.hour) for slot in slots] == [("non-trading-12:00", 12)]


def test_dst_keeps_wall_clock_time_and_changes_utc_offset() -> None:
    policy = NewsSchedulePolicy("XNYS")
    winter = policy.fixed_slot(date(2026, 1, 9), "06:00")
    summer = policy.slot(date(2026, 8, 7), "06:00")

    assert winter.scheduled_for.hour == summer.scheduled_for.hour == 6
    assert winter.scheduled_for.utcoffset() != summer.scheduled_for.utcoffset()


def test_fixed_slot_rejects_name_invalid_for_session_type() -> None:
    policy = NewsSchedulePolicy("XNYS")

    with pytest.raises(ValueError, match="^slot is invalid for this session date$"):
        policy.fixed_slot(date(2026, 12, 25), "06:00")
    with pytest.raises(ValueError, match="^slot is invalid for this session date$"):
        policy.fixed_slot(date(2026, 8, 7), "non-trading-12:00")


def test_next_slot_is_strict_and_crosses_holiday_using_exchange_calendar() -> None:
    policy = NewsSchedulePolicy("XNYS")
    exact = datetime(2026, 12, 24, 20, 0, tzinfo=policy.timezone)

    result = policy.next_slot(exact)

    assert result.name == "non-trading-12:00"
    assert result.scheduled_for == datetime(2026, 12, 25, 12, 0, tzinfo=policy.timezone)


def test_policy_rejects_naive_now_and_non_date_session_date() -> None:
    policy = NewsSchedulePolicy("XNYS")

    with pytest.raises(ValueError, match="^now must be timezone-aware$"):
        policy.next_slot(datetime(2026, 8, 7, 10))
    with pytest.raises(ValueError, match="^session_date must be a date$"):
        policy.slots_for("2026-08-07")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="^session_date must be a date$"):
        policy.slots_for(datetime(2026, 8, 7, tzinfo=UTC))


def test_incremental_cadence_order_boundaries_missing_and_future() -> None:
    policy = NewsSchedulePolicy("XNYS")
    last_success = {
        "sec": NOW - timedelta(minutes=15),
        "gdelt": NOW - timedelta(minutes=44, seconds=59),
        "yahoo": None,
        "finnhub": NOW - timedelta(minutes=60),
        "marketaux": NOW + timedelta(minutes=1),
        "federal_reserve": NOW - timedelta(minutes=30),
        "openfda": NOW - timedelta(hours=23, minutes=59),
        "alpaca": None,
        "alpha_vantage": None,
        "demo": None,
    }

    due = policy.due_incremental_providers(NOW, last_success)

    assert due == ("sec", "yahoo", "finnhub", "federal_reserve")


@pytest.mark.parametrize(
    ("provider", "cadence"),
    [
        ("sec", timedelta(minutes=15)),
        ("gdelt", timedelta(minutes=45)),
        ("yahoo", timedelta(minutes=45)),
        ("finnhub", timedelta(minutes=60)),
        ("marketaux", timedelta(minutes=120)),
        ("federal_reserve", timedelta(minutes=30)),
        ("openfda", timedelta(hours=24)),
    ],
)
def test_each_incremental_cadence_has_exact_due_boundary(
    provider: str,
    cadence: timedelta,
) -> None:
    policy = NewsSchedulePolicy("XNYS")
    all_current = {name: NOW for name in PROVIDERS}

    exact = {**all_current, provider: NOW - cadence}
    just_before = {**all_current, provider: NOW - cadence + timedelta(microseconds=1)}

    assert policy.due_incremental_providers(NOW, exact) == (provider,)
    assert policy.due_incremental_providers(NOW, just_before) == ()


def test_due_policy_rejects_naive_now_and_naive_success() -> None:
    policy = NewsSchedulePolicy("XNYS")

    with pytest.raises(ValueError, match="^now must be timezone-aware$"):
        policy.due_incremental_providers(datetime(2026, 8, 7), {})
    with pytest.raises(ValueError, match="^last success must be timezone-aware$"):
        policy.due_incremental_providers(NOW, {"sec": datetime(2026, 8, 7)})


@pytest.mark.asyncio
async def test_disabled_start_creates_no_tasks_and_is_idempotent() -> None:
    scheduler = _scheduler(background_enabled=False)

    await scheduler.start()
    await scheduler.start()

    assert scheduler._polling_task is None
    assert scheduler._stream_task is None
    await scheduler.stop()


@pytest.mark.asyncio
async def test_poll_skips_expected_missing_universe_but_propagates_other_failures() -> None:
    coordinator = _Coordinator()
    repository = _Repository()
    missing = _scheduler(
        repository=repository,
        universes=_UniverseService(NewsUniverseUnavailableError()),
        coordinator=coordinator,
    )

    await missing._poll_once()

    assert coordinator.requests == []
    assert repository.calls == []

    broken = _scheduler(universes=_UniverseService(RuntimeError("repository failed")))
    with pytest.raises(RuntimeError, match="repository failed"):
        await broken._poll_once()


@pytest.mark.asyncio
async def test_no_due_provider_does_not_call_coordinator() -> None:
    repository = _Repository({provider: NOW for provider in PROVIDERS})
    coordinator = _Coordinator()
    scheduler = _scheduler(repository=repository, coordinator=coordinator)

    await scheduler._poll_once()

    assert coordinator.requests == []
    assert repository.calls == [
        ("sec", "market"),
        ("gdelt", "market"),
        ("yahoo", "all"),
        ("finnhub", "all"),
        ("marketaux", "market"),
        ("federal_reserve", "market"),
        ("openfda", "market"),
    ]


@pytest.mark.asyncio
async def test_open_provider_circuit_does_not_create_skipped_incremental_run() -> None:
    successes = {provider: NOW for provider in PROVIDERS}
    successes["gdelt"] = None
    repository = _Repository(
        successes,
        circuits={"gdelt": NOW + timedelta(minutes=5)},
    )
    coordinator = _Coordinator()
    scheduler = _scheduler(repository=repository, coordinator=coordinator)

    await scheduler._poll_once()

    assert coordinator.requests == []


@pytest.mark.asyncio
async def test_due_poll_builds_exact_request_window_and_runs_in_thread() -> None:
    repository = _Repository({provider: NOW for provider in PROVIDERS})
    repository.successes["sec"] = None
    coordinator = _Coordinator()
    calls: list[tuple[object, tuple[object, ...]]] = []

    async def to_thread(function, *args):
        calls.append((function, args))
        return function(*args)

    scheduler = _scheduler(
        repository=repository,
        coordinator=coordinator,
        to_thread=to_thread,
    )

    await scheduler._poll_once()

    assert len(calls) == 1
    request = coordinator.requests[0]
    assert request == NewsRunRequest(
        mode=DataMode.LIVE,
        phase=NewsRunPhase.INCREMENTAL,
        since=NOW - timedelta(minutes=15),
        until=NOW,
        providers=("sec",),
        scope=NewsScope.ALL,
        slot="incremental-20260807T143000Z",
        scheduled_for=NOW,
        generic_run_id=None,
    )


@pytest.mark.asyncio
async def test_start_stop_are_idempotent_and_leave_no_owned_tasks() -> None:
    entered_sleep = asyncio.Event()

    async def sleep_forever(_seconds: float) -> None:
        entered_sleep.set()
        await asyncio.Event().wait()

    scheduler = _scheduler(
        repository=_Repository({provider: NOW for provider in PROVIDERS}),
        sleep=sleep_forever,
    )

    await scheduler.start()
    first = scheduler._polling_task
    await scheduler.start()
    assert scheduler._polling_task is first
    await asyncio.wait_for(entered_sleep.wait(), timeout=1)

    await scheduler.stop()
    await scheduler.stop()

    assert first is not None and first.done()
    assert scheduler._polling_task is None
    assert scheduler._stream_task is None


@pytest.mark.asyncio
async def test_start_stop_cancels_both_owned_tasks() -> None:
    entered_sleep = asyncio.Event()

    async def sleep_forever(_seconds: float) -> None:
        entered_sleep.set()
        await asyncio.Event().wait()

    scheduler = _scheduler(
        repository=_Repository({provider: NOW for provider in PROVIDERS}),
        stream_provider=_StreamProvider(),
        sleep=sleep_forever,
    )

    await scheduler.start()
    polling = scheduler._polling_task
    streaming = scheduler._stream_task
    assert polling is not None and streaming is not None
    await asyncio.wait_for(entered_sleep.wait(), timeout=1)

    await scheduler.stop()

    assert polling.done() and streaming.done()
    assert scheduler._polling_task is None
    assert scheduler._stream_task is None


@pytest.mark.asyncio
async def test_stop_records_one_child_failure_and_clears_tasks() -> None:
    scheduler = _scheduler()

    async def fail() -> None:
        raise RuntimeError("poll failed")

    scheduler._polling_task = asyncio.create_task(fail())
    await asyncio.sleep(0)

    await scheduler.stop()

    assert scheduler._polling_task is None
    assert scheduler._stream_task is None
    assert scheduler.background_failures == ("unexpected_background_failure",)


@pytest.mark.asyncio
async def test_stop_records_single_failure_when_other_child_succeeded() -> None:
    scheduler = _scheduler()

    async def fail() -> None:
        raise RuntimeError("stream failed")

    async def succeed() -> None:
        return None

    scheduler._polling_task = asyncio.create_task(succeed())
    scheduler._stream_task = asyncio.create_task(fail())
    await asyncio.sleep(0)

    await scheduler.stop()

    assert scheduler._polling_task is None
    assert scheduler._stream_task is None
    assert scheduler.background_failures == ("unexpected_background_failure",)


@pytest.mark.asyncio
async def test_stop_records_two_child_failures_without_breaking_shutdown() -> None:
    scheduler = _scheduler()

    async def fail(message: str) -> None:
        raise RuntimeError(message)

    scheduler._polling_task = asyncio.create_task(fail("poll failed"))
    scheduler._stream_task = asyncio.create_task(fail("stream failed"))
    await asyncio.sleep(0)

    await scheduler.stop()

    assert scheduler.background_failures == (
        "unexpected_background_failure",
        "unexpected_background_failure",
    )
    assert scheduler._polling_task is None
    assert scheduler._stream_task is None


@pytest.mark.asyncio
async def test_alpaca_backfill_limit_opens_stream_circuit_and_shutdown_succeeds() -> None:
    repository = _Repository()
    scheduler = _scheduler(repository=repository)

    async def fail() -> None:
        raise ProviderError(
            "Alpaca News backfill page limit exceeded.",
            category="invalid_response",
            retryable=False,
        )

    scheduler._stream_task = asyncio.create_task(fail())
    await asyncio.sleep(0)

    await scheduler.stop()

    assert scheduler.background_failures == ("alpaca_backfill_limit",)
    assert len(repository.upserts) == 1
    cursor = repository.upserts[0]
    assert cursor.provider == "alpaca"
    assert cursor.scope == "stream"
    assert cursor.consecutive_failures == 1
    assert cursor.circuit_open_until == NOW + timedelta(minutes=15)


@pytest.mark.asyncio
async def test_stop_propagates_caller_cancellation_and_clears_tasks() -> None:
    scheduler = _scheduler()
    cleanup_started = asyncio.Event()

    async def slow_cancel() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cleanup_started.set()
            await asyncio.Event().wait()

    scheduler._polling_task = asyncio.create_task(slow_cancel())
    stop_task = asyncio.create_task(scheduler.stop())
    await asyncio.wait_for(cleanup_started.wait(), timeout=1)

    stop_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stop_task

    assert scheduler._polling_task is None
    assert scheduler._stream_task is None


@pytest.mark.asyncio
async def test_stream_uses_repository_cursor_and_acknowledges_only_after_commit() -> None:
    first = _item("socket-1")
    second = _item("socket-2")
    stream = _StreamProvider(first, second)
    repository = _Repository()
    repository.stream_cursor = "2026-08-07T14:00:00+00:00"
    coordinator = _Coordinator(stream_error=RuntimeError("commit failed"))
    scheduler = _scheduler(
        repository=repository,
        coordinator=coordinator,
        stream_provider=stream,
    )

    with pytest.raises(RuntimeError, match="commit failed"):
        await scheduler._consume_stream()

    assert stream.cursors == ["2026-08-07T14:00:00+00:00"]
    assert coordinator.stream_items == [first]
    assert stream.acknowledged == []


@pytest.mark.asyncio
async def test_polling_and_stream_ingestion_share_one_lock() -> None:
    repository = _Repository({provider: NOW for provider in PROVIDERS})
    repository.successes["sec"] = None
    stream = _StreamProvider(_item())
    coordinator = _Coordinator()
    active = 0
    maximum = 0

    async def guarded_to_thread(function, *args):
        nonlocal active, maximum
        active += 1
        maximum = max(maximum, active)
        await asyncio.sleep(0)
        result = function(*args)
        active -= 1
        return result

    scheduler = _scheduler(
        repository=repository,
        coordinator=coordinator,
        stream_provider=stream,
        to_thread=guarded_to_thread,
    )

    await asyncio.gather(scheduler._poll_once(), scheduler._consume_stream())

    assert maximum == 1
    assert len(coordinator.requests) == 1
    assert coordinator.stream_items == [_item()]
