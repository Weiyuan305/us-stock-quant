from __future__ import annotations

import base64
import binascii
import json
import sqlite3
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol, TypedDict
from uuid import uuid4

from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError

from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    QuantResearchRunORM,
    QuantResearchTimelineORM,
    ResearchContextSnapshotORM,
)

TERMINAL_STATES = frozenset({"stopped_early", "succeeded", "rejected", "cancelled", "failed"})


@dataclass(frozen=True)
class ResearchContextArtifact:
    id: str
    checksum: str
    relative_path: str
    manifest: dict[str, Any]


@dataclass(frozen=True)
class HarnessResult:
    campaign_id: str
    status: str
    reason: str
    rounds_completed: int
    verdicts: dict[str, int]
    report: dict[str, Any]
    trials: tuple[dict[str, Any], ...]


class ContextExporter(Protocol):
    def freeze(
        self,
        run_id: str,
        *,
        question: str,
        include_trading_reports: bool,
    ) -> ResearchContextArtifact: ...


class ResearchHarness(Protocol):
    def run(
        self,
        context: ResearchContextArtifact,
        *,
        question: str,
        max_rounds: int,
        run_id: str,
    ) -> HarnessResult: ...


class QuantResearchState(TypedDict, total=False):
    run_id: str
    question: str
    max_rounds: int
    include_trading_reports: bool
    context_id: str
    context_checksum: str
    context_relative_path: str
    context_manifest: dict[str, Any]
    diagnostics: list[dict[str, Any]]
    approved: bool


class QuantResearchService:
    """Durable LangGraph runtime for bounded, LIVE-only quantitative research."""

    def __init__(
        self,
        database: Database,
        runtime_root: Path,
        *,
        exporter: ContextExporter,
        harness: ResearchHarness,
        inline: bool = False,
    ) -> None:
        self.database = database
        self.runtime_root = runtime_root.resolve()
        self.runtime_root.mkdir(parents=True, exist_ok=True)
        self.exporter = exporter
        self.harness = harness
        checkpoint_path = self.runtime_root / "agent-checkpoints.sqlite3"
        self._checkpoint_connection = sqlite3.connect(
            checkpoint_path,
            check_same_thread=False,
        )
        self._checkpointer = SqliteSaver(
            self._checkpoint_connection,
            serde=JsonPlusSerializer(
                pickle_fallback=False,
                allowed_json_modules=None,
                allowed_msgpack_modules=None,
            ),
        )
        self._graph = self._build_graph()
        self.inline = inline
        self._executor = (
            None
            if inline
            else ThreadPoolExecutor(
                max_workers=1,
                thread_name_prefix="quant-research",
            )
        )

    def _build_graph(self):  # type: ignore[no-untyped-def]
        builder = StateGraph(QuantResearchState)
        builder.add_node("freeze_context", self._freeze_context)
        builder.add_node("diagnose", self._diagnose)
        builder.add_node("approval", self._approval)
        builder.add_node("autoquant", self._run_harness)
        builder.add_edge(START, "freeze_context")
        builder.add_edge("freeze_context", "diagnose")
        builder.add_edge("diagnose", "approval")
        builder.add_conditional_edges(
            "approval",
            lambda state: "autoquant" if state.get("approved") is True else END,
            {"autoquant": "autoquant", END: END},
        )
        builder.add_edge("autoquant", END)
        return builder.compile(checkpointer=self._checkpointer)

    @staticmethod
    def _config(run_id: str) -> dict[str, dict[str, str]]:
        return {"configurable": {"thread_id": run_id}}

    def create(
        self,
        *,
        question: str,
        max_rounds: int = 8,
        include_trading_reports: bool = False,
    ) -> str:
        normalized_question = self._validate_question(question)
        if type(max_rounds) is not int or not 3 <= max_rounds <= 20:
            raise ValueError("max_rounds must be from 3 to 20")
        if type(include_trading_reports) is not bool:
            raise ValueError("include_trading_reports must be boolean")
        run_id = f"quant-run-{uuid4().hex}"
        now = datetime.now(UTC)
        with self.database.session_factory.begin() as session:
            session.add(
                QuantResearchRunORM(
                    id=run_id,
                    mode="live",
                    question=normalized_question,
                    max_rounds=max_rounds,
                    include_trading_reports=include_trading_reports,
                    state="queued",
                    current_node="queued",
                    completed_rounds=0,
                    context_id=None,
                    campaign_id=None,
                    stop_reason=None,
                    error_json=None,
                    report_json=None,
                    created_at=now,
                    updated_at=now,
                )
            )
        state: QuantResearchState = {
            "run_id": run_id,
            "question": normalized_question,
            "max_rounds": max_rounds,
            "include_trading_reports": include_trading_reports,
        }
        self._dispatch(self._invoke, state, run_id)
        return run_id

    @staticmethod
    def _validate_question(value: str) -> str:
        if type(value) is not str:
            raise ValueError("research question must be text")
        normalized = " ".join(value.split())
        if not 8 <= len(normalized) <= 2000:
            raise ValueError("research question must contain 8 to 2000 characters")
        return normalized

    def _dispatch(self, operation, *args: object) -> None:  # type: ignore[no-untyped-def]
        if self.inline:
            operation(*args)
            return
        assert self._executor is not None
        self._executor.submit(operation, *args)

    def _invoke(self, state: QuantResearchState, run_id: str) -> None:
        try:
            self._graph.invoke(state, config=self._config(run_id))
        except Exception:
            self._fail(run_id)

    def approve(self, run_id: str, *, approved: bool = True, note: str | None = None) -> None:
        if type(approved) is not bool:
            raise ValueError("approval must be boolean")
        run = self.get(run_id)
        if run is None:
            raise KeyError(run_id)
        if run["state"] != "awaiting_approval":
            raise ValueError("run is not awaiting approval")
        safe_note = None
        if note is not None:
            if type(note) is not str or not note.strip() or len(note.strip()) > 500:
                raise ValueError("approval note is invalid")
            safe_note = note.strip()
        self._append_timeline(
            run_id,
            4,
            "approval_decision",
            "running" if approved else "rejected",
            "Research approved" if approved else "Research rejected",
            safe_note or ("Proceed to the fixed Judge." if approved else "Stopped by user."),
            {"approved": approved},
        )
        self._dispatch(self._resume_approval, run_id, approved)

    def _resume_approval(self, run_id: str, approved: bool) -> None:
        try:
            self._graph.invoke(Command(resume=approved), config=self._config(run_id))
        except Exception:
            self._fail(run_id)

    def resume(self, run_id: str) -> None:
        run = self.get(run_id)
        if run is None:
            raise KeyError(run_id)
        if run["state"] != "paused":
            raise ValueError("run is not paused")
        self._update(run_id, state="queued", current_node="resume")
        self._dispatch(self._resume_from_checkpoint, run_id)

    def _resume_from_checkpoint(self, run_id: str) -> None:
        try:
            self._graph.invoke(None, config=self._config(run_id))
        except Exception:
            self._fail(run_id)

    def cancel(self, run_id: str) -> None:
        run = self.get(run_id)
        if run is None:
            raise KeyError(run_id)
        if run["state"] in TERMINAL_STATES:
            return
        self._update(
            run_id,
            state="cancelled",
            current_node="cancelled",
            stop_reason="Cancelled by user",
        )
        self._append_timeline(
            run_id,
            self._next_sequence(run_id),
            "cancelled",
            "cancelled",
            "Research cancelled",
            "The user cancelled the bounded research run.",
            {},
        )

    def recover_interrupted(self) -> int:
        with self.database.session_factory.begin() as session:
            rows = session.scalars(
                select(QuantResearchRunORM).where(
                    QuantResearchRunORM.state.in_(("queued", "running"))
                )
            ).all()
            now = datetime.now(UTC)
            for row in rows:
                row.state = "paused"
                row.current_node = "resume"
                row.stop_reason = "Application restarted; resume is required."
                row.updated_at = now
            return len(rows)

    def _freeze_context(self, state: QuantResearchState) -> QuantResearchState:
        run_id = state["run_id"]
        self._ensure_active(run_id)
        self._update(run_id, state="running", current_node="freeze_context")
        context = self.exporter.freeze(
            run_id,
            question=state["question"],
            include_trading_reports=state["include_trading_reports"],
        )
        self._require_agent_safe_context(context.manifest)
        now = datetime.now(UTC)
        try:
            with self.database.session_factory.begin() as session:
                session.add(
                    ResearchContextSnapshotORM(
                        id=context.id,
                        run_id=run_id,
                        checksum=context.checksum,
                        relative_path=context.relative_path,
                        manifest_json=context.manifest,
                        created_at=now,
                    )
                )
                row = session.get(QuantResearchRunORM, run_id)
                if row is None:
                    raise KeyError(run_id)
                row.context_id = context.id
                row.updated_at = now
        except IntegrityError:
            stored = self._context_for_run(run_id)
            if stored is None or stored.checksum != context.checksum:
                raise
        self._append_timeline(
            run_id,
            1,
            "freeze_context",
            "running",
            "LIVE research context frozen",
            "The run is bound to one immutable market snapshot.",
            {"context_id": context.id, "checksum": context.checksum},
        )
        return {
            "context_id": context.id,
            "context_checksum": context.checksum,
            "context_relative_path": context.relative_path,
            "context_manifest": context.manifest,
        }

    @classmethod
    def _require_agent_safe_context(cls, value: object) -> None:
        if isinstance(value, Mapping):
            for key, item in value.items():
                if type(key) is not str or "holdout" in key.casefold():
                    raise ValueError("research context contains final-sample evidence")
                cls._require_agent_safe_context(item)
        elif isinstance(value, (tuple, list)):
            for item in value:
                cls._require_agent_safe_context(item)

    def _diagnose(self, state: QuantResearchState) -> QuantResearchState:
        run_id = state["run_id"]
        self._ensure_active(run_id)
        self._update(run_id, state="running", current_node="diagnose")
        manifest = state["context_manifest"]
        diagnostics = [
            {
                "code": "live_context",
                "state": "passed" if manifest.get("mode") == "live" else "failed",
            },
            {
                "code": "strategy_bound",
                "state": "passed" if manifest.get("strategy_id") else "failed",
            },
        ]
        if any(item["state"] != "passed" for item in diagnostics):
            raise RuntimeError("research context diagnostics failed")
        self._append_timeline(
            run_id,
            2,
            "diagnose",
            "running",
            "Fixed context diagnostics passed",
            "LIVE mode and the formal strategy version are both bound.",
            {"checks": diagnostics},
        )
        return {"diagnostics": diagnostics}

    def _approval(self, state: QuantResearchState) -> QuantResearchState:
        run_id = state["run_id"]
        self._ensure_active(run_id)
        self._update(run_id, state="awaiting_approval", current_node="approval")
        self._append_timeline(
            run_id,
            3,
            "approval",
            "awaiting_approval",
            "Waiting for research approval",
            "Approve to spend the bounded model and Judge budget.",
            {"max_rounds": state["max_rounds"]},
        )
        approved = interrupt(
            {
                "run_id": run_id,
                "question": state["question"],
                "max_rounds": state["max_rounds"],
                "context_id": state["context_id"],
            }
        )
        if approved is not True:
            self._update(
                run_id,
                state="rejected",
                current_node="complete",
                stop_reason="Rejected by user",
            )
            return {"approved": False}
        self._update(run_id, state="running", current_node="autoquant_session")
        return {"approved": True}

    def _run_harness(self, state: QuantResearchState) -> QuantResearchState:
        run_id = state["run_id"]
        self._ensure_active(run_id)
        context = ResearchContextArtifact(
            id=state["context_id"],
            checksum=state["context_checksum"],
            relative_path=state["context_relative_path"],
            manifest=state["context_manifest"],
        )
        self._append_timeline(
            run_id,
            5,
            "autoquant_session",
            "running",
            "AutoQuant fixed Judge started",
            "The candidate loop is running inside the frozen context.",
            {"context_id": context.id, "max_rounds": state["max_rounds"]},
        )
        result = self.harness.run(
            context,
            question=state["question"],
            max_rounds=state["max_rounds"],
            run_id=run_id,
        )
        # A subprocess cannot always be interrupted immediately. Discard any
        # result that arrives after the durable run was cancelled.
        self._ensure_active(run_id)
        if not 0 <= result.rounds_completed <= state["max_rounds"]:
            raise ValueError("harness returned an invalid round count")
        for index, trial in enumerate(result.trials, start=1):
            evidence = self._safe_trial(trial, expected_round=index)
            self._append_timeline(
                run_id,
                5 + index,
                f"judge_round_{index}",
                "running",
                f"Round {index}: {evidence['verdict']}",
                evidence["hypothesis"],
                evidence,
            )
        terminal_state = (
            "stopped_early"
            if result.status == "stopped" and result.rounds_completed < state["max_rounds"]
            else "succeeded"
        )
        self._update(
            run_id,
            state=terminal_state,
            current_node="complete",
            completed_rounds=result.rounds_completed,
            campaign_id=result.campaign_id,
            stop_reason=self._safe_text(result.reason, 1000),
            report_json=self._safe_report(result.report),
        )
        self._append_timeline(
            run_id,
            6 + len(result.trials),
            "complete",
            terminal_state,
            "Bounded research completed",
            self._safe_text(result.reason, 1000),
            {
                "campaign_id": result.campaign_id,
                "rounds_completed": result.rounds_completed,
                "verdicts": self._safe_verdicts(result.verdicts),
            },
        )
        return {}

    @staticmethod
    def _safe_text(value: object, maximum: int) -> str:
        if type(value) is not str or not value.strip() or len(value.strip()) > maximum:
            raise ValueError("unsafe harness text")
        return value.strip()

    @classmethod
    def _safe_trial(cls, value: Mapping[str, Any], *, expected_round: int) -> dict[str, Any]:
        if set(value) != {"round", "hypothesis", "verdict", "experiment_id"}:
            raise ValueError("invalid harness trial")
        if value["round"] != expected_round:
            raise ValueError("invalid harness trial sequence")
        verdict = value["verdict"]
        if verdict not in {"KEEP", "REVERT", "CRASH"}:
            raise ValueError("invalid harness verdict")
        experiment_id = cls._safe_text(value["experiment_id"], 128)
        return {
            "round": expected_round,
            "hypothesis": cls._safe_text(value["hypothesis"], 1000),
            "verdict": verdict,
            "experiment_id": experiment_id,
        }

    @staticmethod
    def _safe_verdicts(value: Mapping[str, Any]) -> dict[str, int]:
        if set(value) != {"KEEP", "REVERT", "CRASH"}:
            raise ValueError("invalid harness verdict counts")
        result: dict[str, int] = {}
        for key in ("KEEP", "REVERT", "CRASH"):
            count = value[key]
            if type(count) is not int or count < 0:
                raise ValueError("invalid harness verdict count")
            result[key] = count
        return result

    @classmethod
    def _safe_report(cls, value: Mapping[str, Any]) -> dict[str, Any]:
        if set(value) != {"conclusion", "shadow_strategy_id"}:
            raise ValueError("invalid harness report")
        shadow_id = value["shadow_strategy_id"]
        if shadow_id is not None:
            shadow_id = cls._safe_text(shadow_id, 128)
        return {
            "conclusion": cls._safe_text(value["conclusion"], 4000),
            "shadow_strategy_id": shadow_id,
        }

    def _ensure_active(self, run_id: str) -> None:
        with self.database.session_factory() as session:
            row = session.get(QuantResearchRunORM, run_id)
            if row is None or row.state == "cancelled":
                raise RuntimeError("quantitative research run is not active")

    def _fail(self, run_id: str) -> None:
        run = self.get(run_id)
        if run is None or run["state"] in TERMINAL_STATES:
            return
        self._update(
            run_id,
            state="failed",
            current_node="failed",
            error_json={
                "code": "quant_research_failed",
                "message": "The quantitative research run failed.",
                "details": {},
                "retryable": False,
            },
        )
        self._append_timeline(
            run_id,
            self._next_sequence(run_id),
            "failed",
            "failed",
            "Quantitative research failed",
            "The run stopped at a safe boundary. The formal strategy was not changed.",
            {},
        )

    def _update(self, run_id: str, **values: object) -> None:
        with self.database.session_factory.begin() as session:
            row = session.get(QuantResearchRunORM, run_id)
            if row is None:
                raise KeyError(run_id)
            for key, value in values.items():
                setattr(row, key, value)
            row.updated_at = datetime.now(UTC)

    def _append_timeline(
        self,
        run_id: str,
        sequence: int,
        node: str,
        state: str,
        title: str,
        detail: str,
        evidence: dict[str, Any],
    ) -> None:
        try:
            with self.database.session_factory.begin() as session:
                session.add(
                    QuantResearchTimelineORM(
                        id=f"{run_id}-{sequence:04d}",
                        run_id=run_id,
                        sequence=sequence,
                        node=node,
                        state=state,
                        title=title,
                        detail=detail,
                        evidence_json=evidence,
                        occurred_at=datetime.now(UTC),
                    )
                )
        except IntegrityError:
            with self.database.session_factory() as session:
                existing = session.scalar(
                    select(QuantResearchTimelineORM).where(
                        QuantResearchTimelineORM.run_id == run_id,
                        QuantResearchTimelineORM.sequence == sequence,
                    )
                )
                if (
                    existing is None
                    or existing.node != node
                    or existing.state != state
                    or existing.title != title
                    or existing.detail != detail
                    or existing.evidence_json != evidence
                ):
                    raise

    def _next_sequence(self, run_id: str) -> int:
        items = self.timeline(run_id)
        return int(items[-1]["sequence"]) + 1 if items else 1

    def _context_for_run(self, run_id: str) -> ResearchContextSnapshotORM | None:
        with self.database.session_factory() as session:
            return session.scalar(
                select(ResearchContextSnapshotORM).where(
                    ResearchContextSnapshotORM.run_id == run_id
                )
            )

    def get(self, run_id: str) -> dict[str, Any] | None:
        with self.database.session_factory() as session:
            row = session.get(QuantResearchRunORM, run_id)
            if row is None:
                return None
            context = (
                session.get(ResearchContextSnapshotORM, row.context_id)
                if row.context_id is not None
                else None
            )
            return self._serialize(row, context, include_report=True)

    def list(
        self,
        *,
        limit: int = 20,
        cursor: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError("invalid research run limit")
        cursor_key = self._decode_cursor(cursor) if cursor is not None else None
        with self.database.session_factory() as session:
            statement = select(QuantResearchRunORM)
            if cursor_key is not None:
                created_at, run_id = cursor_key
                statement = statement.where(
                    or_(
                        QuantResearchRunORM.created_at < created_at,
                        and_(
                            QuantResearchRunORM.created_at == created_at,
                            QuantResearchRunORM.id < run_id,
                        ),
                    )
                )
            rows = session.scalars(
                statement.order_by(
                    QuantResearchRunORM.created_at.desc(),
                    QuantResearchRunORM.id.desc(),
                ).limit(limit + 1)
            ).all()
            visible = rows[:limit]
            context_ids = [row.context_id for row in visible if row.context_id is not None]
            contexts = {
                item.id: item
                for item in session.scalars(
                    select(ResearchContextSnapshotORM).where(
                        ResearchContextSnapshotORM.id.in_(context_ids)
                    )
                ).all()
            }
            items = [
                self._serialize(row, contexts.get(row.context_id), include_report=False)
                for row in visible
            ]
            next_cursor = (
                self._encode_cursor(visible[-1]) if len(rows) > limit and visible else None
            )
            return items, next_cursor

    def timeline(self, run_id: str) -> list[dict[str, Any]]:
        if self.get(run_id) is None:
            raise KeyError(run_id)
        with self.database.session_factory() as session:
            rows = session.scalars(
                select(QuantResearchTimelineORM)
                .where(QuantResearchTimelineORM.run_id == run_id)
                .order_by(QuantResearchTimelineORM.sequence)
            ).all()
            return [
                {
                    "id": row.id,
                    "sequence": row.sequence,
                    "node": row.node,
                    "state": row.state,
                    "title": row.title,
                    "detail": row.detail,
                    "evidence": row.evidence_json,
                    "occurred_at": row.occurred_at,
                }
                for row in rows
            ]

    def report(self, run_id: str) -> dict[str, Any] | None:
        run = self.get(run_id)
        if run is None:
            raise KeyError(run_id)
        return run["report"]

    @staticmethod
    def _serialize(
        row: QuantResearchRunORM,
        context: ResearchContextSnapshotORM | None,
        *,
        include_report: bool,
    ) -> dict[str, Any]:
        context_summary = None
        if context is not None:
            manifest = context.manifest_json
            context_summary = {
                "id": context.id,
                "checksum": context.checksum,
                "mode": manifest.get("mode"),
                "snapshot_id": manifest.get("snapshot_id"),
                "strategy_id": manifest.get("strategy_id"),
                "latest_session": manifest.get("latest_session"),
            }
        return {
            "id": row.id,
            "mode": row.mode,
            "question": row.question,
            "max_rounds": row.max_rounds,
            "include_trading_reports": row.include_trading_reports,
            "state": row.state,
            "current_node": row.current_node,
            "completed_rounds": row.completed_rounds,
            "campaign_id": row.campaign_id,
            "stop_reason": row.stop_reason,
            "context": context_summary,
            "error": row.error_json,
            "report": row.report_json if include_report else None,
            "created_at": row.created_at,
            "updated_at": row.updated_at,
        }

    @staticmethod
    def _encode_cursor(row: QuantResearchRunORM) -> str:
        value = json.dumps(
            {"created_at": row.created_at.isoformat(), "id": row.id},
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        ).encode()
        return base64.urlsafe_b64encode(value).decode().rstrip("=")

    @staticmethod
    def _decode_cursor(value: str) -> tuple[datetime, str]:
        try:
            if not value or len(value) > 512:
                raise ValueError
            decoded = base64.b64decode(
                value + "=" * (-len(value) % 4),
                altchars=b"-_",
                validate=True,
            )
            payload = json.loads(decoded.decode())
            if not isinstance(payload, dict) or set(payload) != {"created_at", "id"}:
                raise ValueError
            created_at = datetime.fromisoformat(payload["created_at"])
            run_id = payload["id"]
            if type(run_id) is not str or not run_id or len(run_id) > 64:
                raise ValueError
            return created_at, run_id
        except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError):
            raise ValueError("invalid research run cursor") from None

    def close(self) -> None:
        if self._executor is not None:
            self._executor.shutdown(wait=False, cancel_futures=False)
        self._checkpoint_connection.close()
