from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import and_, or_, select

from us_stock_quant.domain.errors import DomainError
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import RunORM, RunRequestORM


class RunManager:
    def __init__(self, database: Database, *, inline: bool = False) -> None:
        self.database = database
        self.inline = inline
        self.executor = (
            None if inline else ThreadPoolExecutor(max_workers=2, thread_name_prefix="quant-run")
        )

    def submit(
        self,
        kind: str,
        operation: Callable[[], str | None],
        *,
        request: dict[str, object] | None = None,
        run_id: str | None = None,
    ) -> str:
        if run_id is None:
            run_id = f"run-{uuid4().hex}"
        elif (
            type(run_id) is not str
            or not run_id
            or len(run_id) > 64
            or run_id.strip() != run_id
            or any(not (character.isalnum() or character in "-_") for character in run_id)
        ):
            raise ValueError("invalid run id")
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
                    completed_at=None,
                    created_at=now,
                    updated_at=now,
                )
            )
            if request is not None:
                session.add(RunRequestORM(run_id=run_id, request_json=dict(request)))
        if self.inline:
            self._execute(run_id, operation)
        else:
            assert self.executor is not None
            self.executor.submit(self._execute, run_id, operation)
        return run_id

    def _execute(self, run_id: str, operation: Callable[[], str | None]) -> None:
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
                    "retryable": getattr(error, "retryable", False) is True,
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
        now = datetime.now(UTC)
        with self.database.session_factory.begin() as session:
            run = session.get(RunORM, run_id)
            if run is None:
                return
            for key, value in values.items():
                setattr(run, key, value)
            if values.get("state") in {"succeeded", "failed", "cancelled"}:
                run.completed_at = now
            run.updated_at = now

    def get(self, run_id: str) -> dict[str, object] | None:
        with self.database.session_factory() as session:
            run = session.get(RunORM, run_id)
            if run is None:
                return None
            return self._serialize(run)

    def list(
        self,
        *,
        kind: str,
        limit: int = 20,
        cursor: str | None = None,
    ) -> tuple[list[dict[str, object]], str | None]:
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError("invalid run limit")
        cursor_key = self._decode_cursor(cursor) if cursor is not None else None
        with self.database.session_factory() as session:
            statement = select(RunORM).where(RunORM.kind == kind)
            if cursor_key is not None:
                created_at, run_id = cursor_key
                statement = statement.where(
                    or_(
                        RunORM.created_at < created_at,
                        and_(RunORM.created_at == created_at, RunORM.id < run_id),
                    )
                )
            runs = session.scalars(
                statement.order_by(RunORM.created_at.desc(), RunORM.id.desc()).limit(limit + 1)
            ).all()
            visible = runs[:limit]
            request_by_run = {
                item.run_id: item.request_json
                for item in session.scalars(
                    select(RunRequestORM).where(
                        RunRequestORM.run_id.in_([run.id for run in visible])
                    )
                ).all()
            }
            next_cursor = (
                self._encode_cursor(visible[-1]) if len(runs) > limit and visible else None
            )
            serialized = []
            for run in visible:
                item = self._serialize(run)
                item["request"] = request_by_run.get(run.id)
                serialized.append(item)
            return serialized, next_cursor

    @staticmethod
    def _encode_cursor(run: RunORM) -> str:
        payload = json.dumps(
            {"created_at": run.created_at.isoformat(), "id": run.id},
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")

    @staticmethod
    def _decode_cursor(cursor: str) -> tuple[datetime, str]:
        try:
            if not cursor or len(cursor) > 512:
                raise ValueError
            padding = "=" * (-len(cursor) % 4)
            decoded = base64.b64decode(
                cursor + padding,
                altchars=b"-_",
                validate=True,
            )
            payload = json.loads(decoded.decode("utf-8"))
            if not isinstance(payload, dict) or set(payload) != {"created_at", "id"}:
                raise ValueError
            created_at = datetime.fromisoformat(payload["created_at"])
            run_id = payload["id"]
            if type(run_id) is not str or not run_id or len(run_id) > 64:
                raise ValueError
            return created_at, run_id
        except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError):
            raise ValueError("invalid run cursor") from None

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
