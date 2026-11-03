from __future__ import annotations

import base64
import binascii
import json
import logging
import math
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from sqlalchemy import and_, or_, select

from us_stock_quant.domain.errors import DomainError
from us_stock_quant.infrastructure.alpaca_sip_provider import EvidenceProviderError
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import RunORM, RunRequestORM
from us_stock_quant.infrastructure.provider_errors import ProviderError

logger = logging.getLogger(__name__)


_PROVIDER_FAILURE_CODES = {
    "authentication": "formal_provider_authentication_failed",
    "entitlement": "formal_provider_entitlement_unavailable",
    "configuration": "formal_provider_configuration_missing",
    "network": "formal_provider_network_unavailable",
    "rate_limited": "formal_provider_rate_limited",
    "schema_changed": "formal_provider_schema_changed",
    "point_in_time_incomplete": "formal_point_in_time_evidence_incomplete",
    "unavailable": "formal_provider_unavailable",
}


_PROVIDER_FAILURE_MESSAGES = {
    "authentication": "The formal data provider credentials were rejected.",
    "entitlement": "The formal data provider entitlement is unavailable.",
    "configuration": "The formal data provider is not configured.",
    "network": "The formal data provider could not be reached.",
    "rate_limited": "The formal data provider rate limit was reached.",
    "schema_changed": "The formal data provider response could not be validated.",
    "point_in_time_incomplete": "The point-in-time evidence is incomplete.",
    "unavailable": "The formal data provider is unavailable.",
}


_EVIDENCE_FAILURE_CATEGORIES = {
    "evidence_authentication_failed": "authentication",
    "evidence_entitlement_unavailable": "entitlement",
    "evidence_rate_limited": "rate_limited",
    "evidence_provider_unavailable": "network",
    "evidence_invalid_response": "schema_changed",
}


class RunManager:
    def __init__(self, database: Database, *, inline: bool = False) -> None:
        self.database = database
        self.inline = inline
        self._submit_lock = threading.Lock()
        self.executor = (
            None if inline else ThreadPoolExecutor(max_workers=2, thread_name_prefix="quant-run")
        )

    def recover_abandoned(self) -> int:
        """Terminalize work owned by the previous API process.

        This is deliberately explicit: short-lived CLI processes share the same
        runtime database with the API and must not invalidate work that the API
        is still executing.
        """
        now = datetime.now(UTC)
        recovered = 0
        with self.database.session_factory.begin() as session:
            abandoned = session.scalars(
                select(RunORM).where(RunORM.state.in_(("queued", "running")))
            ).all()
            for run in abandoned:
                run.state = "failed"
                run.progress = 1.0
                run.result_id = None
                run.error_json = {
                    "code": "run_interrupted_by_restart",
                    "message": "The background operation was interrupted by a service restart.",
                    "details": {"reason": "service_restart"},
                    "retryable": True,
                }
                run.completed_at = now
                run.updated_at = now
                recovered += 1
        if recovered:
            logger.warning("recovered abandoned background runs: count=%s", recovered)
        return recovered

    def submit(
        self,
        kind: str,
        operation: Callable[[], str | None],
        *,
        request: dict[str, object] | None = None,
        run_id: str | None = None,
        reuse_active: bool = False,
    ) -> str:
        return self._submit(
            kind,
            lambda _run_id: operation,
            request=request,
            run_id=run_id,
            reuse_active=reuse_active,
        )

    def submit_progressive(
        self,
        kind: str,
        operation: Callable[[Callable[[float], None]], str | None],
        *,
        request: dict[str, object] | None = None,
        run_id: str | None = None,
        reuse_active: bool = False,
    ) -> str:
        return self._submit(
            kind,
            lambda registered_id: (
                lambda: operation(lambda progress: self._advance(registered_id, progress))
            ),
            request=request,
            run_id=run_id,
            reuse_active=reuse_active,
        )

    def _submit(
        self,
        kind: str,
        bind_operation: Callable[[str], Callable[[], str | None]],
        *,
        request: dict[str, object] | None,
        run_id: str | None,
        reuse_active: bool,
    ) -> str:
        if type(reuse_active) is not bool:
            raise ValueError("reuse active must be a boolean")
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
        normalized_request = None if request is None else dict(request)
        with self._submit_lock:
            now = datetime.now(UTC)
            with self.database.session_factory.begin() as session:
                if reuse_active:
                    active_id = self._matching_active_run_id(
                        session,
                        kind=kind,
                        request=normalized_request,
                    )
                    if active_id is not None:
                        return active_id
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
                if normalized_request is not None:
                    session.add(RunRequestORM(run_id=run_id, request_json=normalized_request))
        bound = bind_operation(run_id)
        if self.inline:
            self._execute(run_id, kind, bound)
        else:
            assert self.executor is not None
            self.executor.submit(self._execute, run_id, kind, bound)
        return run_id

    @staticmethod
    def _matching_active_run_id(
        session,  # type: ignore[no-untyped-def]
        *,
        kind: str,
        request: dict[str, object] | None,
    ) -> str | None:
        active = session.scalars(
            select(RunORM)
            .where(
                RunORM.kind == kind,
                RunORM.state.in_(("queued", "running")),
            )
            .order_by(RunORM.created_at, RunORM.id)
        ).all()
        for run in active:
            stored = session.get(RunRequestORM, run.id)
            stored_request = None if stored is None else stored.request_json
            if stored_request == request:
                return run.id
        return None

    def _execute(
        self,
        run_id: str,
        kind: str,
        operation: Callable[[], str | None],
    ) -> None:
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
        except EvidenceProviderError as error:
            category = _EVIDENCE_FAILURE_CATEGORIES[error.code]
            details: dict[str, object] = {"category": category}
            if error.provider is not None and error.dataset is not None:
                details.update({"provider": error.provider, "dataset": error.dataset})
            self._update(
                run_id,
                state="failed",
                progress=1.0,
                error_json={
                    "code": _PROVIDER_FAILURE_CODES[category],
                    "message": _PROVIDER_FAILURE_MESSAGES[category],
                    "details": details,
                    "retryable": error.retryable,
                },
            )
        except ProviderError as error:
            details: dict[str, object] = {"category": error.category}
            if error.provider is not None and error.dataset is not None:
                details.update({"provider": error.provider, "dataset": error.dataset})
            if error.retry_after_seconds is not None:
                details["retry_after_seconds"] = error.retry_after_seconds
            self._update(
                run_id,
                state="failed",
                progress=1.0,
                error_json={
                    "code": _PROVIDER_FAILURE_CODES.get(
                        error.category, "formal_provider_unavailable"
                    ),
                    "message": _PROVIDER_FAILURE_MESSAGES.get(
                        error.category, _PROVIDER_FAILURE_MESSAGES["unavailable"]
                    ),
                    "details": details,
                    "retryable": error.retryable,
                },
            )
        except Exception as error:  # the boundary records a fixed safe failure for clients
            traceback = error.__traceback__
            while traceback is not None and traceback.tb_next is not None:
                traceback = traceback.tb_next
            origin = (
                "unknown"
                if traceback is None
                else (
                    f"{Path(traceback.tb_frame.f_code.co_filename).name}:"
                    f"{traceback.tb_lineno}:{traceback.tb_frame.f_code.co_name}"
                )
            )
            logger.error(
                "background run failed: kind=%s run_id=%s exception_type=%s origin=%s",
                kind,
                run_id,
                type(error).__name__,
                origin,
            )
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

    def _advance(self, run_id: str, progress: float) -> None:
        if (
            type(progress) not in {int, float}
            or not math.isfinite(float(progress))
            or not 0 < float(progress) < 1
        ):
            raise ValueError("running progress must be above 0 and below 1")
        value = float(progress)
        now = datetime.now(UTC)
        with self.database.session_factory.begin() as session:
            run = session.get(RunORM, run_id)
            if run is None or run.state != "running":
                raise RuntimeError("run progress requires an active running run")
            current = float(run.progress)
            if value < current:
                raise ValueError("run progress cannot move backwards")
            if value == current:
                return
            run.progress = value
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
