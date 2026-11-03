from __future__ import annotations

import base64
import binascii
import fcntl
import json
import os
import sqlite3
import stat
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
from sqlalchemy.orm import Session

from us_stock_quant.application.autoquant_model_researcher import validate_agent_context
from us_stock_quant.application.factor_research import (
    AgentTrialLedger,
    FactorResearchService,
)
from us_stock_quant.application.research_execution import (
    ResearchExecutionAuthority,
    assert_execution_authority,
    bind_execution_authority,
    current_execution_authority,
    reset_execution_authority,
)
from us_stock_quant.application.strategy_compiler import (
    StrategyCompiler,
    decode_agent_proposal,
)
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    QuantResearchRunORM,
    QuantResearchTimelineORM,
    ResearchContextSnapshotORM,
)

TERMINAL_STATES = frozenset({"stopped_early", "succeeded", "rejected", "cancelled", "failed"})
_FORMAL_STATES = (
    "pending",
    "agent_running",
    "agent_completed",
    "formalizing",
    "candidate_completed",
    "strategy_compiled",
    "completed",
)


@dataclass(frozen=True)
class ResearchContextArtifact:
    id: str
    checksum: str
    relative_path: str
    manifest: dict[str, Any]
    agent_relative_path: str | None = None
    agent_manifest: dict[str, Any] | None = None
    execution_owner_id: str | None = None
    execution_fence: int | None = None
    publication_state: str = "unbound"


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


class FactorLifecycleOrchestrator(Protocol):
    def schedule(self, **kwargs: object) -> object: ...

    def run(self, job_id: str) -> object: ...


class QuantResearchState(TypedDict, total=False):
    run_id: str
    question: str
    max_rounds: int
    include_trading_reports: bool
    context_id: str
    context_checksum: str
    context_relative_path: str
    context_manifest: dict[str, Any]
    agent_context_relative_path: str
    agent_context_manifest: dict[str, Any]
    diagnostics: list[dict[str, Any]]
    approved: bool


class QuantResearchService:
    """Durable LangGraph runtime for bounded, LIVE-only quantitative research."""

    _SIZING_CHALLENGER_GATES = (
        "walk_forward",
        "point_in_time",
        "transaction_costs",
        "five_scenarios",
        "dsr_pbo",
        "shadow_observation",
        "human_activation",
    )

    @classmethod
    def sizing_challenger_gates(cls) -> tuple[str, ...]:
        """Return the complete gate sequence; computation alone never promotes a policy."""

        return cls._SIZING_CHALLENGER_GATES

    def __init__(
        self,
        database: Database,
        runtime_root: Path,
        *,
        exporter: ContextExporter,
        harness: ResearchHarness,
        factor_research: FactorResearchService | None = None,
        strategy_compiler: StrategyCompiler | None = None,
        trial_ledger: AgentTrialLedger | None = None,
        lifecycle: FactorLifecycleOrchestrator | None = None,
        inline: bool = False,
    ) -> None:
        self.database = database
        self.runtime_root = runtime_root.resolve()
        self.runtime_root.mkdir(parents=True, exist_ok=True)
        self._execution_lock_root = self.runtime_root / "execution-locks"
        self._execution_lock_root.mkdir(parents=True, exist_ok=True)
        self.exporter = exporter
        self.harness = harness
        formal_dependencies = (factor_research, strategy_compiler, trial_ledger)
        if any(item is not None for item in formal_dependencies) and not all(
            item is not None for item in formal_dependencies
        ):
            raise ValueError("formal factor research dependencies must be configured together")
        self.factor_research = factor_research
        self.strategy_compiler = strategy_compiler
        self.trial_ledger = trial_ledger
        self.lifecycle = lifecycle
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
                    runtime_round_offset=0,
                    formal_state="pending",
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

    def create_factor_discovery_context(self) -> tuple[str, str]:
        """Synchronously freeze one LIVE context without invoking a generative Agent."""

        question = "Evaluate the fixed public-evidence ten-factor discovery batch."
        run_id = f"factor-discovery-run-{uuid4().hex}"
        now = datetime.now(UTC)
        with self.database.session_factory.begin() as session:
            session.add(
                QuantResearchRunORM(
                    id=run_id,
                    mode="live",
                    question=question,
                    max_rounds=15,
                    include_trading_reports=False,
                    state="running",
                    current_node="factor_discovery",
                    completed_rounds=0,
                    runtime_round_offset=0,
                    formal_state="pending",
                    context_id=None,
                    campaign_id=None,
                    stop_reason=None,
                    error_json=None,
                    report_json=None,
                    created_at=now,
                    updated_at=now,
                )
            )
        try:
            state = self._freeze_context(
                {
                    "run_id": run_id,
                    "question": question,
                    "max_rounds": 15,
                    "include_trading_reports": False,
                }
            )
        except BaseException:
            self._fail(run_id)
            raise
        context_id = state.get("context_id")
        if type(context_id) is not str:
            self._fail(run_id)
            raise RuntimeError("factor discovery context was not frozen")
        return run_id, context_id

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
        self._execute_with_lease(run_id, self._invoke_owned, state, run_id)

    def _invoke_owned(self, state: QuantResearchState, run_id: str) -> None:
        try:
            self._graph.invoke(state, config=self._config(run_id))
        except Exception:
            self._fail(run_id)

    def approve(self, run_id: str, *, approved: bool = True, note: str | None = None) -> None:
        if type(approved) is not bool:
            raise ValueError("approval must be boolean")
        safe_note = None
        if note is not None:
            if type(note) is not str or not note.strip() or len(note.strip()) > 500:
                raise ValueError("approval note is invalid")
            safe_note = note.strip()
        dispatch = False
        engine = self.database.engine
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            session = Session(bind=connection, expire_on_commit=False)
            try:
                row = session.get(QuantResearchRunORM, run_id)
                if row is None:
                    raise KeyError(run_id)
                if row.state == "awaiting_approval":
                    row.state = "queued"
                    row.current_node = "approval_resume"
                    row.updated_at = datetime.now(UTC)
                    dispatch = True
                elif row.state not in {"queued", "running"}:
                    raise ValueError("run is not awaiting approval")
                session.flush()
                connection.exec_driver_sql("COMMIT")
            except BaseException:
                if connection.in_transaction():
                    connection.exec_driver_sql("ROLLBACK")
                raise
            finally:
                session.close()
        if not dispatch:
            return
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
        self._execute_with_lease(run_id, self._resume_approval_owned, run_id, approved)

    def _resume_approval_owned(self, run_id: str, approved: bool) -> None:
        try:
            self._graph.invoke(Command(resume=approved), config=self._config(run_id))
        except Exception:
            self._fail(run_id)

    def resume(self, run_id: str) -> str:
        dispatch = False
        engine = self.database.engine
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            session = Session(bind=connection, expire_on_commit=False)
            try:
                row = session.get(QuantResearchRunORM, run_id)
                if row is None:
                    raise KeyError(run_id)
                if row.state == "paused":
                    row.state = "queued"
                    row.current_node = "resume"
                    row.updated_at = datetime.now(UTC)
                    dispatch = True
                elif row.state not in {"queued", "running"}:
                    raise ValueError("run is not paused")
                session.flush()
                state = row.state
                connection.exec_driver_sql("COMMIT")
            except BaseException:
                if connection.in_transaction():
                    connection.exec_driver_sql("ROLLBACK")
                raise
            finally:
                session.close()
        if dispatch:
            self._dispatch(self._resume_from_checkpoint, run_id)
        return state

    def _resume_from_checkpoint(self, run_id: str) -> None:
        self._execute_with_lease(run_id, self._resume_from_checkpoint_owned, run_id)

    def _resume_from_checkpoint_owned(self, run_id: str) -> None:
        try:
            self._graph.invoke(None, config=self._config(run_id))
        except Exception:
            self._fail(run_id)

    def _execute_with_lease(self, run_id: str, operation, *args: object) -> bool:  # type: ignore[no-untyped-def]
        if (
            type(run_id) is not str
            or not run_id
            or len(run_id) > 64
            or any(
                character not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_"
                for character in run_id
            )
        ):
            raise ValueError("invalid quantitative research run identity")
        lock_path = self._execution_lock_root / f"{run_id}.lock"
        descriptor = os.open(
            lock_path,
            os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        try:
            metadata = os.fstat(descriptor)
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
                raise RuntimeError("quantitative research execution lock is invalid")
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            owner_id = uuid4().hex
            engine = self.database.engine
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
                connection.exec_driver_sql("BEGIN IMMEDIATE")
                session = Session(bind=connection, expire_on_commit=False)
                try:
                    row = session.get(QuantResearchRunORM, run_id)
                    if row is None:
                        raise KeyError(run_id)
                    if row.state in {*TERMINAL_STATES, "cancel_requested", "paused"}:
                        connection.exec_driver_sql("COMMIT")
                        return False
                    row.execution_fence += 1
                    row.execution_owner_id = owner_id
                    row.updated_at = datetime.now(UTC)
                    session.flush()
                    authority = ResearchExecutionAuthority(run_id, owner_id, row.execution_fence)
                    connection.exec_driver_sql("COMMIT")
                except BaseException:
                    if connection.in_transaction():
                        connection.exec_driver_sql("ROLLBACK")
                    raise
                finally:
                    session.close()
            token = bind_execution_authority(authority)
            try:
                operation(*args)
            finally:
                reset_execution_authority(token)
                with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
                    connection.exec_driver_sql("BEGIN IMMEDIATE")
                    session = Session(bind=connection, expire_on_commit=False)
                    try:
                        row = session.get(QuantResearchRunORM, run_id)
                        if (
                            row is not None
                            and row.execution_owner_id == authority.owner_id
                            and row.execution_fence == authority.fence
                        ):
                            row.execution_owner_id = None
                            row.updated_at = datetime.now(UTC)
                            session.flush()
                        connection.exec_driver_sql("COMMIT")
                    except BaseException:
                        if connection.in_transaction():
                            connection.exec_driver_sql("ROLLBACK")
                        raise
                    finally:
                        session.close()
            return True
        finally:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
            finally:
                os.close(descriptor)

    def cancel(self, run_id: str) -> None:
        transitioned = False
        engine = self.database.engine
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            session = Session(bind=connection, expire_on_commit=False)
            try:
                row = session.get(QuantResearchRunORM, run_id)
                if row is None:
                    raise KeyError(run_id)
                if row.state in TERMINAL_STATES:
                    connection.exec_driver_sql("COMMIT")
                    return
                row.state = "cancel_requested"
                row.current_node = "cancel_requested"
                ledger = self.trial_ledger or AgentTrialLedger(self.database)
                offset = ledger.cancel_open_in_session(session, row)
                if self.factor_research is not None:
                    self.factor_research.cancel_open_judge_attempts_in_session(session, row)
                row.completed_rounds = offset
                row.state = "cancelled"
                row.current_node = "cancelled"
                row.execution_owner_id = None
                row.stop_reason = "Cancelled by user"
                row.updated_at = datetime.now(UTC)
                session.flush()
                connection.exec_driver_sql("COMMIT")
                transitioned = True
            except BaseException:
                if connection.in_transaction():
                    connection.exec_driver_sql("ROLLBACK")
                raise
            finally:
                session.close()
        if not transitioned:
            return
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
        run_ids: list[str] = []
        with self.database.session_factory.begin() as session:
            rows = session.scalars(
                select(QuantResearchRunORM).where(
                    QuantResearchRunORM.state.in_(("queued", "running"))
                )
            ).all()
            now = datetime.now(UTC)
            for row in rows:
                run_ids.append(row.id)
                row.state = "paused"
                row.current_node = "resume"
                row.stop_reason = "Application restarted; resume is required."
                row.updated_at = now
        return len(run_ids)

    def _freeze_context(self, state: QuantResearchState) -> QuantResearchState:
        run_id = state["run_id"]
        self._ensure_active(run_id)
        self._update(run_id, state="running", current_node="freeze_context")
        context = self.exporter.freeze(
            run_id,
            question=state["question"],
            include_trading_reports=state["include_trading_reports"],
        )
        agent_manifest = context.agent_manifest or context.manifest
        self._require_agent_safe_context(agent_manifest)
        now = datetime.now(UTC)
        raw_context_created_at = context.manifest.get("created_at")
        if type(raw_context_created_at) is not str:
            raise ValueError("research context manifest created_at is invalid")
        try:
            context_created_at = datetime.fromisoformat(raw_context_created_at)
        except ValueError:
            raise ValueError("research context manifest created_at is invalid") from None
        if (
            context_created_at.tzinfo is None
            or context_created_at.utcoffset() is None
            or raw_context_created_at != context_created_at.astimezone(UTC).isoformat()
            or context_created_at > now
        ):
            raise ValueError("research context manifest created_at is invalid")
        context_created_at = context_created_at.astimezone(UTC)
        linked = False
        try:
            engine = self.database.engine
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
                connection.exec_driver_sql("BEGIN IMMEDIATE")
                session = Session(bind=connection, expire_on_commit=False)
                try:
                    row = session.get(QuantResearchRunORM, run_id)
                    if row is None or row.state != "running":
                        raise RuntimeError("quantitative research run is not active")
                    assert_execution_authority(row)
                    verifier = getattr(self.exporter, "verify_publication", None)
                    if callable(verifier):
                        verifier(context)
                    stored = session.get(ResearchContextSnapshotORM, context.id)
                    if stored is None:
                        session.add(
                            ResearchContextSnapshotORM(
                                id=context.id,
                                run_id=run_id,
                                checksum=context.checksum,
                                relative_path=context.relative_path,
                                manifest_json=context.manifest,
                                created_at=context_created_at,
                            )
                        )
                    elif (
                        stored.run_id != run_id
                        or stored.checksum != context.checksum
                        or stored.relative_path != context.relative_path
                        or stored.manifest_json != context.manifest
                    ):
                        raise ValueError("immutable research context publication conflict")
                    if row.context_id not in {None, context.id}:
                        raise ValueError("quantitative research run context changed")
                    row.context_id = context.id
                    row.updated_at = now
                    session.flush()
                    connection.exec_driver_sql("COMMIT")
                    linked = True
                except BaseException:
                    if connection.in_transaction():
                        connection.exec_driver_sql("ROLLBACK")
                    raise
                finally:
                    session.close()
        except BaseException:
            if not linked and self._context_binding_state(run_id, context) == "unbound":
                discard = getattr(self.exporter, "discard", None)
                if callable(discard):
                    discard(context)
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
            "agent_context_relative_path": context.agent_relative_path or context.relative_path,
            "agent_context_manifest": agent_manifest,
        }

    def _context_binding_state(
        self,
        run_id: str,
        artifact: ResearchContextArtifact,
    ) -> str:
        try:
            with self.database.session_factory() as session:
                run = session.get(QuantResearchRunORM, run_id)
                stored = session.get(ResearchContextSnapshotORM, artifact.id)
                if (
                    run is not None
                    and stored is not None
                    and run.context_id == artifact.id
                    and stored.run_id == run_id
                    and stored.checksum == artifact.checksum
                    and stored.relative_path == artifact.relative_path
                    and stored.manifest_json == artifact.manifest
                ):
                    return "bound"
                if run is not None and stored is None and run.context_id is None:
                    return "unbound"
        except Exception:
            return "unknown"
        return "unknown"

    @classmethod
    def _require_agent_safe_context(cls, value: object) -> None:
        try:
            validate_agent_context(value)
        except ValueError:
            raise ValueError("research context is not an explicit Agent-safe DTO") from None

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
        self._update(
            run_id,
            only_if_active=True,
            state="running",
            current_node="autoquant_session",
        )
        self._advance_formal_state(run_id, "agent_running")
        context = ResearchContextArtifact(
            id=state["context_id"],
            checksum=state["context_checksum"],
            relative_path=state["context_relative_path"],
            manifest=state["context_manifest"],
            agent_relative_path=state["agent_context_relative_path"],
            agent_manifest=state["agent_context_manifest"],
            execution_owner_id=None,
            execution_fence=None,
            publication_state="recovered_bound",
        )
        authority = current_execution_authority(run_id)
        if authority is not None:
            context = ResearchContextArtifact(
                id=context.id,
                checksum=context.checksum,
                relative_path=context.relative_path,
                manifest=context.manifest,
                agent_relative_path=context.agent_relative_path,
                agent_manifest=context.agent_manifest,
                execution_owner_id=authority.owner_id,
                execution_fence=authority.fence,
                publication_state=context.publication_state,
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
        self._advance_formal_state(run_id, "agent_completed")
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
        formal = self._complete_formal_research(run_id, context, result)
        if formal is None:
            terminal_state = (
                "stopped_early"
                if result.status == "stopped" and result.rounds_completed < state["max_rounds"]
                else "succeeded"
            )
            report = self._safe_report(result.report)
            formal_factor_ids: list[str] | None = None
            formal_evaluation_ids: list[str] | None = None
            formal_strategy_id = None
        else:
            terminal_state, report, formal_factor_ids, formal_evaluation_ids, formal_strategy_id = (
                formal
            )
        self._update(
            run_id,
            only_if_active=True,
            state=terminal_state,
            current_node="complete",
            completed_rounds=result.rounds_completed,
            campaign_id=result.campaign_id,
            stop_reason=self._safe_text(result.reason, 1000),
            report_json=report,
            formal_factor_version_ids_json=formal_factor_ids,
            formal_evaluation_ids_json=formal_evaluation_ids,
            formal_strategy_version_id=formal_strategy_id,
            formal_state="completed",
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
        if terminal_state == "succeeded" and formal_strategy_id is not None:
            assert formal_factor_ids is not None
            assert formal_evaluation_ids is not None
            self._run_factor_lifecycle(
                run_id=run_id,
                context=context,
                strategy_version_id=formal_strategy_id,
                factor_version_ids=formal_factor_ids,
                evaluation_ids=formal_evaluation_ids,
            )
        return {}

    def _run_factor_lifecycle(
        self,
        *,
        run_id: str,
        context: ResearchContextArtifact,
        strategy_version_id: str,
        factor_version_ids: list[str],
        evaluation_ids: list[str],
    ) -> None:
        if self.lifecycle is None:
            return
        sequence = self._next_sequence(run_id)
        input_checksum = canonical_checksum(
            {
                "authority": "northstar-factor-lifecycle-input-v1",
                "run_id": run_id,
                "context_snapshot_id": context.id,
                "context_checksum": context.checksum,
                "strategy_version_id": strategy_version_id,
                "factor_version_ids": factor_version_ids,
                "evaluation_ids": evaluation_ids,
            }
        )
        try:
            job = self.lifecycle.schedule(
                run_id=run_id,
                context_snapshot_id=context.id,
                strategy_version_id=strategy_version_id,
                input_checksum=input_checksum,
            )
            job_id = getattr(job, "id", None)
            if type(job_id) is not str or not job_id:
                raise ValueError("factor lifecycle schedule returned invalid authority")
            self._append_timeline(
                run_id,
                sequence,
                "backtest_queued",
                "queued",
                "Fixed challenger backtest queued",
                "The qualified factor is waiting for the immutable five-scenario backtest.",
                {"job_id": job_id, "input_checksum": input_checksum},
            )
            result = self.lifecycle.run(job_id)
            lifecycle_state = getattr(getattr(result, "state", None), "value", None)
            safe_failure = getattr(result, "safe_failure_code", None)
            if lifecycle_state in {"pending_backtest", "backtest_running"}:
                node, state = "backtest_failed", "retryable"
            elif lifecycle_state == "inconclusive":
                node, state = "backtest_inconclusive", "inconclusive"
            else:
                node, state = "backtest_completed", "completed"
            self._append_timeline(
                run_id,
                sequence + 1,
                node,
                state,
                "Fixed challenger backtest updated",
                "The lifecycle state is recorded without changing the active strategy.",
                {
                    "job_id": job_id,
                    "lifecycle_state": lifecycle_state,
                    "safe_failure_code": safe_failure,
                },
            )
        except Exception:
            self._append_timeline(
                run_id,
                sequence,
                "backtest_failed",
                "retryable",
                "Fixed challenger backtest could not start",
                "The research result remains saved and startup recovery will retry safely.",
                {"safe_failure_code": "execution_failed"},
            )

    def _complete_formal_research(
        self,
        run_id: str,
        context: ResearchContextArtifact,
        result: HarnessResult,
    ) -> tuple[str, dict[str, Any], list[str], list[str], str | None] | None:
        if self.factor_research is None:
            return None
        self._ensure_active(run_id)
        assert self.strategy_compiler is not None
        assert self.trial_ledger is not None
        self._advance_formal_state(run_id, "formalizing")
        completions = self.trial_ledger.completed_trials(context.id)
        if len(completions) != result.rounds_completed:
            raise ValueError("harness trial ledger count does not match completed rounds")
        by_attempt = {item.attempt_id: item for item in completions}
        keep_trials: list[tuple[int, str, dict[str, Any]]] = []
        proposal_trials = 0
        for trial in result.trials:
            if "attempt_id" not in trial or "proposal" not in trial:
                continue
            proposal_trials += 1
            sequence = trial.get("round")
            attempt_id = trial.get("attempt_id")
            if type(sequence) is not int or type(attempt_id) is not str:
                raise ValueError("invalid formal harness trial identity")
            reservation = self.trial_ledger.reservation_for(
                run_id,
                context.id,
                sequence,
            )
            completion = by_attempt.get(attempt_id)
            recorded = self.trial_ledger.proposal(attempt_id)
            decoded = decode_agent_proposal(trial["proposal"])
            exact_proposal = decoded.to_json()
            if (
                reservation.id != attempt_id
                or completion is None
                or completion.verdict != trial.get("verdict")
                or recorded.proposal_checksum != canonical_checksum(exact_proposal)
                or recorded.proposal.to_json() != exact_proposal
            ):
                raise ValueError("formal harness trial does not match its durable authority")
            self._ensure_active(run_id)
            self.factor_research.process_trial(reservation.run_id, attempt_id)
            self._ensure_active(run_id)
            if completion.verdict == "KEEP":
                keep_trials.append((sequence, attempt_id, exact_proposal))
        if proposal_trials != sum(
            item.verdict in {"KEEP", "REVERT", "CRASH"} for item in completions
        ):
            raise ValueError("harness omitted a durable Agent proposal")
        if result.status == "failed":
            raise RuntimeError("AutoQuant campaign failed before the formal boundary")
        if not keep_trials:
            conclusion = self._safe_text(result.report.get("conclusion"), 4000)
            return (
                "stopped_early",
                {
                    "conclusion": conclusion,
                    "factor_version_ids": [],
                    "evaluation_ids": [],
                    "strategy_version_id": None,
                },
                [],
                [],
                None,
            )
        _sequence, attempt_id, proposal = max(keep_trials, key=lambda item: item[0])
        run_id = self.trial_ledger.reservation_for(
            run_id,
            context.id,
            _sequence,
        ).run_id
        self._ensure_active(run_id)
        locked = self.factor_research.lock_candidate(run_id, proposal, attempt_id=attempt_id)
        self._advance_formal_state(run_id, "candidate_completed")
        self._ensure_active(run_id)
        factor_ids = list(locked.factor_version_ids)
        evaluation_ids = [item.id for item in locked.evaluations]
        if any(item.verdict != "qualified" for item in locked.evaluations):
            return (
                "rejected",
                {
                    "conclusion": proposal["conclusion"],
                    "factor_version_ids": factor_ids,
                    "evaluation_ids": evaluation_ids,
                    "strategy_version_id": None,
                },
                factor_ids,
                evaluation_ids,
                None,
            )
        parent_strategy_id = context.manifest.get("strategy_id")
        if type(parent_strategy_id) is not str or not parent_strategy_id:
            raise ValueError("formal context lacks a parent strategy version")
        self._ensure_active(run_id)
        strategy = self.strategy_compiler.compile(parent_strategy_id, proposal, run_id)
        self._advance_formal_state(run_id, "strategy_compiled")
        self._ensure_active(run_id)
        return (
            "succeeded",
            {
                "conclusion": proposal["conclusion"],
                "factor_version_ids": factor_ids,
                "evaluation_ids": evaluation_ids,
                "strategy_version_id": strategy.id,
            },
            factor_ids,
            evaluation_ids,
            strategy.id,
        )

    @staticmethod
    def _safe_text(value: object, maximum: int) -> str:
        if type(value) is not str or not value.strip() or len(value.strip()) > maximum:
            raise ValueError("unsafe harness text")
        return value.strip()

    @classmethod
    def _safe_trial(cls, value: Mapping[str, Any], *, expected_round: int) -> dict[str, Any]:
        legacy_keys = {"round", "hypothesis", "verdict", "experiment_id"}
        formal_keys = {"round", "verdict", "experiment_id", "attempt_id", "proposal"}
        terminal_keys = {
            "round",
            "verdict",
            "experiment_id",
            "attempt_id",
            "safe_error_code",
        }
        keys = frozenset(value)
        if keys not in {
            frozenset(legacy_keys),
            frozenset(formal_keys),
            frozenset(terminal_keys),
        }:
            raise ValueError("invalid harness trial")
        if value["round"] != expected_round:
            raise ValueError("invalid harness trial sequence")
        verdict = value["verdict"]
        if keys == frozenset(terminal_keys):
            safe_error = value["safe_error_code"]
            if (
                verdict not in {"FAILED", "INVALID"}
                or safe_error
                not in {
                    "agent_response_invalid",
                    "agent_provider_failed",
                    "agent_runtime_failed",
                    "agent_artifact_failed",
                    "agent_trial_failed",
                    "agent_cancelled",
                }
                or type(value["attempt_id"]) is not str
                or len(value["attempt_id"]) != 64
                or any(character not in "0123456789abcdef" for character in value["attempt_id"])
            ):
                raise ValueError("invalid harness terminal trial")
            return {
                "round": expected_round,
                "hypothesis": "Agent trial ended at a safe terminal boundary.",
                "verdict": verdict,
                "experiment_id": cls._safe_text(value["experiment_id"], 128),
                "safe_error_code": safe_error,
            }
        if verdict not in {"KEEP", "REVERT", "CRASH"}:
            raise ValueError("invalid harness verdict")
        experiment_id = cls._safe_text(value["experiment_id"], 128)
        hypothesis = (
            cls._safe_text(value["hypothesis"], 1000)
            if "hypothesis" in value
            else decode_agent_proposal(value["proposal"]).conclusion
        )
        return {
            "round": expected_round,
            "hypothesis": hypothesis,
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
            if row is None or row.state in {*TERMINAL_STATES, "cancel_requested"}:
                raise RuntimeError("quantitative research run is not active")
            assert_execution_authority(row)

    def _fail(self, run_id: str) -> None:
        run = self.get(run_id)
        if run is None or run["state"] in TERMINAL_STATES:
            return
        completed_rounds = int(run["completed_rounds"])
        if self.trial_ledger is not None:
            try:
                self.trial_ledger.close_open_for_run(run_id)
            except (KeyError, ValueError):
                pass
            with self.database.session_factory() as session:
                stored = session.get(QuantResearchRunORM, run_id)
                if stored is not None:
                    completed_rounds = max(completed_rounds, stored.runtime_round_offset)
        try:
            self._update(
                run_id,
                only_if_active=True,
                state="failed",
                current_node="failed",
                completed_rounds=completed_rounds,
                error_json={
                    "code": "quant_research_failed",
                    "message": "The quantitative research run failed.",
                    "details": {},
                    "retryable": False,
                },
            )
        except RuntimeError:
            current = self.get(run_id)
            if current is not None and current["state"] in TERMINAL_STATES:
                return
            raise
        self._append_timeline(
            run_id,
            self._next_sequence(run_id),
            "failed",
            "failed",
            "Quantitative research failed",
            "The run stopped at a safe boundary. The formal strategy was not changed.",
            {},
        )

    def _update(
        self,
        run_id: str,
        *,
        only_if_active: bool = False,
        **values: object,
    ) -> None:
        with self.database.session_factory.begin() as session:
            row = session.get(QuantResearchRunORM, run_id)
            if row is None:
                raise KeyError(run_id)
            if only_if_active and row.state in {*TERMINAL_STATES, "cancel_requested"}:
                raise RuntimeError("quantitative research run is not active")
            assert_execution_authority(row)
            for key, value in values.items():
                setattr(row, key, value)
            row.updated_at = datetime.now(UTC)

    def _advance_formal_state(self, run_id: str, target: str) -> None:
        try:
            target_index = _FORMAL_STATES.index(target)
        except ValueError:
            raise ValueError("invalid formal research state") from None
        with self.database.session_factory.begin() as session:
            row = session.get(QuantResearchRunORM, run_id)
            if row is None:
                raise KeyError(run_id)
            if row.state in {*TERMINAL_STATES, "cancel_requested"}:
                raise RuntimeError("quantitative research run is not active")
            assert_execution_authority(row)
            try:
                current_index = _FORMAL_STATES.index(row.formal_state)
            except ValueError:
                raise ValueError("persisted formal research state is invalid") from None
            if current_index < target_index:
                row.formal_state = target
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
                run = session.get(QuantResearchRunORM, run_id)
                if run is None:
                    raise KeyError(run_id)
                if current_execution_authority(run_id) is not None:
                    assert_execution_authority(run)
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

    @classmethod
    def _serialize(
        cls,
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
            "report": cls._read_report(row.report_json) if include_report else None,
            "formal_factor_version_ids": list(row.formal_factor_version_ids_json or []),
            "formal_evaluation_ids": list(row.formal_evaluation_ids_json or []),
            "formal_strategy_version_id": row.formal_strategy_version_id,
            "created_at": row.created_at,
            "updated_at": row.updated_at,
        }

    @classmethod
    def _read_report(cls, value: object) -> dict[str, Any] | None:
        if value is None:
            return None
        if not isinstance(value, dict):
            raise ValueError("invalid persisted quantitative research report")
        if set(value) == {"conclusion", "shadow_strategy_id"}:
            shadow_id = value["shadow_strategy_id"]
            if shadow_id is not None and type(shadow_id) is not str:
                raise ValueError("invalid persisted quantitative research report")
            return {
                "conclusion": cls._safe_text(value["conclusion"], 4000),
                "factor_version_ids": [],
                "evaluation_ids": [],
                "strategy_version_id": None,
            }
        if set(value) != {
            "conclusion",
            "factor_version_ids",
            "evaluation_ids",
            "strategy_version_id",
        }:
            raise ValueError("invalid persisted quantitative research report")
        factor_ids = value["factor_version_ids"]
        evaluation_ids = value["evaluation_ids"]
        strategy_id = value["strategy_version_id"]
        if (
            not isinstance(factor_ids, list)
            or not isinstance(evaluation_ids, list)
            or any(type(item) is not str or not item for item in factor_ids)
            or any(type(item) is not str or not item for item in evaluation_ids)
            or (strategy_id is not None and (type(strategy_id) is not str or not strategy_id))
        ):
            raise ValueError("invalid persisted quantitative research report")
        return {
            "conclusion": cls._safe_text(value["conclusion"], 4000),
            "factor_version_ids": list(factor_ids),
            "evaluation_ids": list(evaluation_ids),
            "strategy_version_id": strategy_id,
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
