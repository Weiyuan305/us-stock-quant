from datetime import UTC, datetime, timedelta

import pytest

from us_stock_quant.desktop.scheduler import DesktopScheduler
from us_stock_quant.domain.data_bootstrap import BootstrapProgress
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.provider_configuration_repositories import (
    DesktopConfigurationRepository,
)


class FakeRepository:
    def task_summary(self) -> dict[str, object]:
        return {
            "total": 63,
            "completed": 18,
            "failed": 0,
            "rate_limited": 0,
            "current_symbol": None,
        }


class FakeBootstrap:
    def __init__(self, progress: BootstrapProgress) -> None:
        self.progress_value = progress
        self.repository = FakeRepository()
        self.run_limits: list[int] = []

    def progress(self) -> BootstrapProgress:
        return self.progress_value

    def run_once(self, *, limit: int) -> BootstrapProgress:
        self.run_limits.append(limit)
        return self.progress_value


@pytest.mark.asyncio
async def test_scheduler_resumes_due_bootstrap_after_wake(tmp_path) -> None:  # type: ignore[no-untyped-def]
    now = [datetime(2026, 8, 31, 1, tzinfo=UTC)]
    bootstrap = FakeBootstrap(
        BootstrapProgress.create(
            completed=18,
            total=63,
            next_retry_at=None,
            blocking_reasons=("bootstrap_in_progress",),
        )
    )
    database = Database.from_path(tmp_path / "scheduler.sqlite3")
    database.initialize()
    try:
        scheduler = DesktopScheduler(
            bootstrap=bootstrap,  # type: ignore[arg-type]
            operations=None,
            settings=DesktopConfigurationRepository(database),
            clock=lambda: now[0],
        )
        await scheduler.tick()
        now[0] += timedelta(hours=9)
        await scheduler.tick()

        assert bootstrap.run_limits == [8, 8]
    finally:
        database.engine.dispose()


@pytest.mark.asyncio
async def test_daily_quota_wait_does_not_busy_loop(tmp_path) -> None:  # type: ignore[no-untyped-def]
    now = datetime(2026, 8, 31, 1, tzinfo=UTC)
    bootstrap = FakeBootstrap(
        BootstrapProgress.create(
            completed=18,
            total=63,
            next_retry_at=datetime(2026, 9, 1, tzinfo=UTC),
            blocking_reasons=("rate_limited",),
        )
    )
    database = Database.from_path(tmp_path / "scheduler.sqlite3")
    database.initialize()
    try:
        scheduler = DesktopScheduler(
            bootstrap=bootstrap,  # type: ignore[arg-type]
            operations=None,
            settings=DesktopConfigurationRepository(database),
            clock=lambda: now,
        )
        await scheduler.tick()
        await scheduler.tick()

        assert bootstrap.run_limits == []
        assert scheduler.summary()["next_retry_at"] == datetime(2026, 9, 1, tzinfo=UTC)
    finally:
        database.engine.dispose()


@pytest.mark.asyncio
async def test_pause_is_persistent_and_stops_work(tmp_path) -> None:  # type: ignore[no-untyped-def]
    now = datetime(2026, 8, 31, 1, tzinfo=UTC)
    bootstrap = FakeBootstrap(
        BootstrapProgress.create(
            completed=18,
            total=63,
            next_retry_at=None,
            blocking_reasons=("bootstrap_in_progress",),
        )
    )
    database = Database.from_path(tmp_path / "scheduler.sqlite3")
    database.initialize()
    try:
        settings = DesktopConfigurationRepository(database)
        scheduler = DesktopScheduler(
            bootstrap=bootstrap,  # type: ignore[arg-type]
            operations=None,
            settings=settings,
            clock=lambda: now,
        )
        scheduler.set_paused(True)
        await scheduler.tick()
        replacement = DesktopScheduler(
            bootstrap=bootstrap,  # type: ignore[arg-type]
            operations=None,
            settings=settings,
            clock=lambda: now,
        )

        assert bootstrap.run_limits == []
        assert replacement.paused() is True
    finally:
        database.engine.dispose()
