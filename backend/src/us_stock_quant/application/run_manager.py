from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import select

from us_stock_quant.domain.errors import DomainError
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import RunORM


class RunManager:
    def __init__(self, database: Database, *, inline: bool = False) -> None:
        self.database = database
        self.inline = inline
        self.executor = (
            None if inline else ThreadPoolExecutor(max_workers=2, thread_name_prefix="quant-run")
        )

    def submit(self, kind: str, operation: Callable[[], str]) -> str:
        run_id = f"run-{uuid4().hex}"
        now = datetime.now(UTC)
        with self.database.session_factory.begin() as session:
            session.add(
                RunORM(
                    id=run_id,
                    kind=kind,
                    state="queued",
                    progress=0.0,
                    result_id=None,
                    error_json=None,
                    created_at=now,
                    updated_at=now,
                )
            )
        if self.inline:
            self._execute(run_id, operation)
        else:
            assert self.executor is not None
            self.executor.submit(self._execute, run_id, operation)
        return run_id

    def _execute(self, run_id: str, operation: Callable[[], str]) -> None:
        self._update(run_id, state="running", progress=0.1)
        try:
            result_id = operation()
        except DomainError as error:
            self._update(
                run_id,
                state="failed",
                progress=1.0,
                error_json={
                    "code": error.code,
                    "message": error.message,
                    "details": error.details,
                    "retryable": False,
                },
            )
        except Exception:  # the boundary records a fixed safe failure for polling clients
            self._update(
                run_id,
                state="failed",
                progress=1.0,
                error_json={
                    "code": "run_failed",
                    "message": "The background operation failed.",
                    "details": {},
                    "retryable": False,
                },
            )
        else:
            self._update(run_id, state="succeeded", progress=1.0, result_id=result_id)

    def _update(self, run_id: str, **values: object) -> None:
        with self.database.session_factory.begin() as session:
            run = session.get(RunORM, run_id)
            if run is None:
                return
            for key, value in values.items():
                setattr(run, key, value)
            run.updated_at = datetime.now(UTC)

    def get(self, run_id: str) -> dict[str, object] | None:
        with self.database.session_factory() as session:
            run = session.get(RunORM, run_id)
            if run is None:
                return None
            return self._serialize(run)

    def list(self, *, kind: str, limit: int = 20) -> list[dict[str, object]]:
        with self.database.session_factory() as session:
            runs = session.scalars(
                select(RunORM)
                .where(RunORM.kind == kind)
                .order_by(RunORM.created_at.desc(), RunORM.id.desc())
                .limit(limit)
            ).all()
            return [self._serialize(run) for run in runs]

    @staticmethod
    def _serialize(run: RunORM) -> dict[str, object]:
        return {
            "id": run.id,
            "kind": run.kind,
            "state": run.state,
            "progress": run.progress,
            "result_id": run.result_id,
            "error": run.error_json,
            "created_at": run.created_at,
            "updated_at": run.updated_at,
        }

    def shutdown(self) -> None:
        if self.executor is not None:
            self.executor.shutdown(wait=False, cancel_futures=False)
