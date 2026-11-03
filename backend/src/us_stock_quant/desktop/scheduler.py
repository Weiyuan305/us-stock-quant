from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol

from us_stock_quant.application.data_bootstrap import DataBootstrapService
from us_stock_quant.application.operations import OperationsOrchestrator
from us_stock_quant.domain.provider_configuration import DesktopSetting
from us_stock_quant.infrastructure.provider_configuration_repositories import (
    DesktopConfigurationRepository,
)


class LifecycleRecovery(Protocol):
    def recover_interrupted(self) -> int: ...


class DesktopScheduler:
    def __init__(
        self,
        *,
        bootstrap: DataBootstrapService | None,
        operations: OperationsOrchestrator | None,
        lifecycle: LifecycleRecovery | None = None,
        settings: DesktopConfigurationRepository,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        heartbeat_seconds: float = 30.0,
        batch_limit: int = 8,
    ) -> None:
        if heartbeat_seconds < 1 or heartbeat_seconds > 300 or not 1 <= batch_limit <= 100:
            raise ValueError("desktop scheduler configuration is invalid")
        self.bootstrap = bootstrap
        self.operations = operations
        self.lifecycle = lifecycle
        self.settings = settings
        self.clock = clock
        self.heartbeat_seconds = heartbeat_seconds
        self.batch_limit = batch_limit
        self._lock = asyncio.Lock()
        self._stop = asyncio.Event()
        self._runner: asyncio.Task[None] | None = None

    def paused(self) -> bool:
        value = self.settings.get_setting("tasks_paused")
        return value is not None and value.value is True

    def set_paused(self, paused: bool) -> None:
        if type(paused) is not bool:
            raise ValueError("desktop task pause value is invalid")
        self.settings.put_setting(DesktopSetting("tasks_paused", paused, self.clock()))

    def summary(self) -> dict[str, object]:
        if self.bootstrap is None:
            counts: dict[str, object] = {
                "total": 0,
                "completed": 0,
                "failed": 0,
                "rate_limited": 0,
                "current_symbol": None,
            }
            next_retry_at = None
            reasons = ("bootstrap_in_progress",)
        else:
            counts = self.bootstrap.repository.task_summary()
            progress = self.bootstrap.progress()
            next_retry_at = progress.next_retry_at
            reasons = progress.blocking_reasons
        blockers = []
        for reason in reasons:
            code = (
                "critical_task_failed"
                if reason in {"schema_changed", "evidence_mismatch"}
                else reason
            )
            if code not in {"rate_limited", "bootstrap_in_progress", "critical_task_failed"}:
                code = "critical_task_failed"
            blockers.append(
                {
                    "code": code,
                    "provider_id": "twelve_data" if reason != "bootstrap_in_progress" else None,
                    "requirement_id": None,
                    "recovery_action": (
                        "wait_until_retry" if code == "rate_limited" else "retry_task"
                    ),
                }
            )
        operation = None
        if self.operations is not None:
            current = self.operations.status().current_run
            operation = None if current is None else {"id": current.id, "state": current.status}
        return {
            **counts,
            "next_retry_at": next_retry_at,
            "active_operation": operation,
            "paused": self.paused(),
            "blockers": blockers,
        }

    async def tick(self) -> dict[str, object]:
        async with self._lock:
            if self.paused():
                return self.summary()
            if self.lifecycle is not None:
                await asyncio.to_thread(self.lifecycle.recover_interrupted)
            if self.bootstrap is None:
                return self.summary()
            progress = self.bootstrap.progress()
            now = self.clock().astimezone(UTC)
            if progress.next_retry_at is not None and progress.next_retry_at > now:
                return self.summary()
            isolated_terminal_schema = (
                progress.completed > 0
                and progress.next_retry_at is None
                and set(progress.blocking_reasons) == {"schema_changed"}
            )
            if progress.completed < progress.total and not isolated_terminal_schema:
                await asyncio.to_thread(self.bootstrap.run_once, limit=self.batch_limit)
            elif progress.total > 0 and self.operations is not None:
                await asyncio.to_thread(self.operations.run_due, now)
            return self.summary()

    async def run(self) -> None:
        while not self._stop.is_set():
            try:
                await self.tick()
            except Exception:
                # The persisted task state remains the user-visible source of truth.
                pass
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.heartbeat_seconds)
            except TimeoutError:
                continue

    def start(self) -> None:
        if self._runner is None or self._runner.done():
            self._stop.clear()
            self._runner = asyncio.create_task(self.run(), name="northstar-desktop-scheduler")

    async def stop(self) -> None:
        self._stop.set()
        if self._runner is not None:
            await self._runner
            self._runner = None


__all__ = ["DesktopScheduler"]
