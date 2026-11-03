from __future__ import annotations

import inspect
import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Protocol

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from us_stock_quant.application.point_in_time import PanelView
from us_stock_quant.application.research_execution import assert_execution_authority
from us_stock_quant.application.strategy_compiler import (
    AgentStrategyProposal,
    decode_agent_proposal,
)
from us_stock_quant.domain.factor_judge import (
    FactorJudge,
    evaluate_expression,
    purged_walk_forward,
)
from us_stock_quant.domain.research_protocol import (
    FACTOR_PROMOTION_V1,
    FactorEvaluation,
    FactorRecipe,
    FactorVersion,
    canonical_factor_id,
)
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    AgentTrialAttemptCompletionORM,
    AgentTrialAttemptORM,
    AgentTrialProposalORM,
    AutoQuantContinuationORM,
    AutoQuantContinuationSessionORM,
    AutoQuantWorkspacePublicationORM,
    FactorCandidateLockCompletionORM,
    FactorCandidateLockORM,
    FactorDevelopmentEvaluationORM,
    FactorEvaluationORM,
    FactorJudgeAttemptCompletionORM,
    FactorJudgeAttemptFailureORM,
    FactorJudgeAttemptORM,
    FactorTrialFamilyORM,
    FactorVersionORM,
    QuantResearchRunORM,
    ResearchContextSnapshotORM,
)
from us_stock_quant.infrastructure.research_artifacts import ResearchArtifactStore
from us_stock_quant.infrastructure.research_repositories import (
    FactorEvaluationRecord,
    FactorRepository,
    FactorVersionRecord,
    ResearchUnitOfWork,
)

_RUNTIME_VERDICTS = frozenset({"KEEP", "REVERT", "CRASH"})
_SAFE_TRIAL_ERRORS = frozenset(
    {
        "agent_response_invalid",
        "agent_provider_failed",
        "agent_runtime_failed",
        "agent_artifact_failed",
        "agent_trial_failed",
        "agent_cancelled",
    }
)
_SAFE_JUDGE_ERRORS = frozenset(
    {
        "judge_panel_failed",
        "judge_execution_failed",
        "judge_artifact_failed",
        "judge_serialization_failed",
    }
)


class PanelBuilder(Protocol):
    def build(
        self,
        factor_version_id: str,
        context_snapshot_id: str,
        *,
        agent_visible: bool | None = None,
        view: PanelView | None = None,
    ): ...  # type: ignore[no-untyped-def]


@dataclass(frozen=True, slots=True)
class AgentTrialReservation:
    id: str
    run_id: str
    context_snapshot_id: str
    sequence: int
    reservation_checksum: str
    issued_at: datetime


@dataclass(frozen=True, slots=True)
class AgentTrialProposal:
    attempt_id: str
    proposal: AgentStrategyProposal
    proposal_checksum: str
    recorded_at: datetime


@dataclass(frozen=True, slots=True)
class AgentTrialCompletion:
    attempt_id: str
    sequence: int
    verdict: str
    safe_error_code: str | None
    evaluation_checksum: str
    completion_checksum: str
    completed_at: datetime


@dataclass(frozen=True, slots=True)
class AgentTrialState:
    reservation: AgentTrialReservation
    proposal: AgentTrialProposal | None
    completion: AgentTrialCompletion | None


@dataclass(frozen=True, slots=True)
class FactorFamilyTrial:
    id: str
    attempt_id: str
    sequence: int
    family: str
    parent_factor_version_id: str | None
    semantic_checksum: str
    recorded_at: datetime


@dataclass(frozen=True, slots=True)
class AutoQuantContinuationBoundary:
    id: str
    run_id: str
    context_snapshot_id: str
    round_offset: int
    generation: int
    workspace_relative: str
    staging_relative: str
    boundary_checksum: str
    prepared_at: datetime


@dataclass(frozen=True, slots=True)
class AutoQuantContinuationSession:
    continuation_id: str
    session_id: str
    session_checksum: str
    bound_at: datetime


@dataclass(frozen=True, slots=True)
class DevelopmentFactorEvaluation:
    id: str
    factor_version_id: str
    context_snapshot_id: str
    run_id: str
    agent_attempt_id: str | None
    protocol: str
    data_manifest_checksum: str
    metrics: Mapping[str, object]
    checksum: str
    created_at: datetime

    def __post_init__(self) -> None:
        object.__setattr__(self, "metrics", MappingProxyType(dict(self.metrics)))


@dataclass(frozen=True, slots=True)
class CandidateLockResult:
    lock_id: str
    run_id: str
    context_snapshot_id: str
    generation: int
    proposal_checksum: str
    factor_version_ids: tuple[str, ...]
    evaluations: tuple[FactorEvaluation, ...]


def _from_db_time(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class AgentTrialLedger:
    """Append-only reservation/proposal/outcome ledger written before Agent feedback."""

    def __init__(
        self,
        database: Database,
        *,
        clock=lambda: datetime.now(UTC),  # type: ignore[no-untyped-def]
        execution_owner_id: str | None = None,
        execution_fence: int | None = None,
    ) -> None:
        if (execution_owner_id is None) != (execution_fence is None):
            raise ValueError("Agent trial execution authority is incomplete")
        if execution_fence is not None and (
            type(execution_fence) is not int or execution_fence < 1
        ):
            raise ValueError("Agent trial execution fence is invalid")
        self.database = database
        self.clock = clock
        self.execution_owner_id = execution_owner_id
        self.execution_fence = execution_fence

    def _assert_execution(self, run: QuantResearchRunORM) -> None:
        assert_execution_authority(
            run,
            owner_id=self.execution_owner_id,
            fence=self.execution_fence,
        )

    @staticmethod
    def _semantic_family(value: str) -> str:
        normalized = " ".join(value.split()).casefold()
        if not normalized or len(normalized) > 80:
            raise ValueError("factor trial family authority is invalid")
        return normalized

    @staticmethod
    def _family_payload(
        *,
        attempt_id: str,
        family: str,
        parent_factor_version_id: str | None,
    ) -> dict[str, object]:
        return {
            "authority": "northstar-factor-trial-family-v1",
            "attempt_id": attempt_id,
            "family": family,
            "parent_factor_version_id": parent_factor_version_id,
        }

    @staticmethod
    def _attempt_id(run_id: str, context_id: str, sequence: int) -> str:
        return canonical_checksum(
            {
                "authority": "northstar-agent-trial-v1",
                "run_id": run_id,
                "context_snapshot_id": context_id,
                "sequence": sequence,
            }
        )

    @staticmethod
    def _reservation_payload(row: AgentTrialAttemptORM) -> dict[str, object]:
        return {
            "authority": "northstar-agent-trial-v1",
            "attempt_id": row.id,
            "run_id": row.run_id,
            "context_snapshot_id": row.context_snapshot_id,
            "sequence": row.sequence,
        }

    @classmethod
    def _reservation(cls, row: AgentTrialAttemptORM) -> AgentTrialReservation:
        expected_id = cls._attempt_id(row.run_id, row.context_snapshot_id, row.sequence)
        expected_checksum = canonical_checksum(cls._reservation_payload(row))
        if row.id != expected_id or row.reservation_checksum != expected_checksum:
            raise ValueError("persisted Agent trial reservation is invalid")
        return AgentTrialReservation(
            row.id,
            row.run_id,
            row.context_snapshot_id,
            row.sequence,
            row.reservation_checksum,
            _from_db_time(row.issued_at),
        )

    def reserve(self, run_id: str, context_id: str, sequence: int) -> AgentTrialReservation:
        if type(run_id) is not str or not run_id or type(context_id) is not str or not context_id:
            raise ValueError("Agent trial identity is invalid")
        if type(sequence) is not int or sequence < 1:
            raise ValueError("Agent trial sequence is invalid")
        engine = self.database.engine
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            session = Session(bind=connection, expire_on_commit=False)
            try:
                run = session.get(QuantResearchRunORM, run_id)
                context = session.get(ResearchContextSnapshotORM, context_id)
                if (
                    run is None
                    or run.mode != "live"
                    or run.state != "running"
                    or run.context_id != context_id
                    or context is None
                    or context.run_id != run_id
                ):
                    if run is not None and run.state != "running":
                        raise RuntimeError("quantitative research run is not active")
                    raise ValueError("Agent trial requires the run's frozen LIVE context")
                self._assert_execution(run)
                if (
                    session.scalar(
                        select(FactorCandidateLockORM).where(
                            FactorCandidateLockORM.run_id == run_id
                        )
                    )
                    is not None
                ):
                    raise ValueError("locked research run cannot reserve a new Agent trial")
                attempts = session.scalars(
                    select(AgentTrialAttemptORM)
                    .where(AgentTrialAttemptORM.run_id == run_id)
                    .order_by(AgentTrialAttemptORM.sequence)
                ).all()
                existing = next((item for item in attempts if item.sequence == sequence), None)
                if existing is not None:
                    result = self._reservation(existing)
                else:
                    if sequence != len(attempts) + 1:
                        raise ValueError("Agent trial sequence must be contiguous")
                    if any(
                        session.get(AgentTrialAttemptCompletionORM, item.id) is None
                        for item in attempts
                    ):
                        raise ValueError(
                            "an open Agent trial must be completed before reserving another"
                        )
                    attempt_id = self._attempt_id(run_id, context_id, sequence)
                    row = AgentTrialAttemptORM(
                        id=attempt_id,
                        run_id=run_id,
                        context_snapshot_id=context_id,
                        sequence=sequence,
                        reservation_checksum="",
                        issued_at=self.clock(),
                    )
                    row.reservation_checksum = canonical_checksum(self._reservation_payload(row))
                    session.add(row)
                    session.flush()
                    result = self._reservation(row)
                connection.exec_driver_sql("COMMIT")
                return result
            except BaseException:
                if connection.in_transaction():
                    connection.exec_driver_sql("ROLLBACK")
                raise
            finally:
                session.close()

    def reserve_batch(
        self,
        run_id: str,
        context_id: str,
        *,
        count: int = 10,
    ) -> tuple[AgentTrialReservation, ...]:
        """Atomically preregister a fixed experiment family before any proposal runs."""

        if type(run_id) is not str or not run_id or type(context_id) is not str or not context_id:
            raise ValueError("Agent trial identity is invalid")
        if type(count) is not int or count != 10:
            raise ValueError("factor discovery requires exactly ten Agent trials")
        engine = self.database.engine
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            session = Session(bind=connection, expire_on_commit=False)
            try:
                run = session.get(QuantResearchRunORM, run_id)
                context = session.get(ResearchContextSnapshotORM, context_id)
                if (
                    run is None
                    or run.mode != "live"
                    or run.state != "running"
                    or run.context_id != context_id
                    or context is None
                    or context.run_id != run_id
                ):
                    if run is not None and run.state != "running":
                        raise RuntimeError("quantitative research run is not active")
                    raise ValueError("Agent trial requires the run's frozen LIVE context")
                self._assert_execution(run)
                if (
                    session.scalar(
                        select(FactorCandidateLockORM).where(
                            FactorCandidateLockORM.run_id == run_id
                        )
                    )
                    is not None
                ):
                    raise ValueError("locked research run cannot reserve a new Agent trial")
                attempts = session.scalars(
                    select(AgentTrialAttemptORM)
                    .where(AgentTrialAttemptORM.run_id == run_id)
                    .order_by(AgentTrialAttemptORM.sequence)
                ).all()
                if attempts:
                    if len(attempts) != count or tuple(item.sequence for item in attempts) != tuple(
                        range(1, count + 1)
                    ):
                        raise ValueError("partial Agent trial batch cannot be preregistered")
                    results = tuple(self._reservation(item) for item in attempts)
                    connection.exec_driver_sql("COMMIT")
                    return results
                issued_at = self.clock()
                rows: list[AgentTrialAttemptORM] = []
                for sequence in range(1, count + 1):
                    row = AgentTrialAttemptORM(
                        id=self._attempt_id(run_id, context_id, sequence),
                        run_id=run_id,
                        context_snapshot_id=context_id,
                        sequence=sequence,
                        reservation_checksum="",
                        issued_at=issued_at,
                    )
                    row.reservation_checksum = canonical_checksum(self._reservation_payload(row))
                    session.add(row)
                    rows.append(row)
                session.flush()
                results = tuple(self._reservation(item) for item in rows)
                connection.exec_driver_sql("COMMIT")
                return results
            except BaseException:
                if connection.in_transaction():
                    connection.exec_driver_sql("ROLLBACK")
                raise
            finally:
                session.close()

    def record_proposal(
        self, attempt_id: str, proposal: AgentStrategyProposal | object
    ) -> AgentTrialProposal:
        decoded = (
            proposal
            if isinstance(proposal, AgentStrategyProposal)
            else decode_agent_proposal(proposal)
        )
        payload = decoded.to_json()
        checksum = canonical_checksum(payload)
        now = self.clock()
        engine = self.database.engine
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            session = Session(bind=connection, expire_on_commit=False)
            try:
                attempt = session.get(AgentTrialAttemptORM, attempt_id)
                if attempt is None:
                    raise KeyError(attempt_id)
                run = session.get(QuantResearchRunORM, attempt.run_id)
                if run is None or run.state != "running":
                    raise RuntimeError("quantitative research run is not active")
                self._assert_execution(run)
                existing = session.get(AgentTrialProposalORM, attempt_id)
                if existing is None:
                    if session.get(AgentTrialAttemptCompletionORM, attempt_id) is not None:
                        raise ValueError("completed Agent trial cannot gain a proposal")
                    session.add(
                        AgentTrialProposalORM(
                            attempt_id=attempt_id,
                            proposal_json=payload,
                            proposal_checksum=checksum,
                            recorded_at=now,
                        )
                    )
                elif existing.proposal_json != payload or existing.proposal_checksum != checksum:
                    raise ValueError("immutable Agent trial proposal conflict")
                families: dict[str, set[str | None]] = {}
                for recipe in decoded.factor_recipes:
                    family = self._semantic_family(recipe.family)
                    families.setdefault(family, set()).add(recipe.parent_factor_version_id)
                for family, parents in sorted(families.items()):
                    parent_factor_version_id = next(iter(parents)) if len(parents) == 1 else None
                    family_payload = self._family_payload(
                        attempt_id=attempt_id,
                        family=family,
                        parent_factor_version_id=parent_factor_version_id,
                    )
                    semantic_checksum = canonical_checksum(family_payload)
                    family_id = canonical_checksum({"factor_trial_family": semantic_checksum})
                    existing_family = session.get(FactorTrialFamilyORM, family_id)
                    if existing_family is None:
                        session.add(
                            FactorTrialFamilyORM(
                                id=family_id,
                                attempt_id=attempt_id,
                                family=family,
                                parent_factor_version_id=parent_factor_version_id,
                                semantic_checksum=semantic_checksum,
                                recorded_at=now,
                            )
                        )
                    elif (
                        existing_family.attempt_id != attempt_id
                        or existing_family.family != family
                        or existing_family.parent_factor_version_id != parent_factor_version_id
                        or existing_family.semantic_checksum != semantic_checksum
                    ):
                        raise ValueError("factor trial family authority is invalid")
                session.flush()
                connection.exec_driver_sql("COMMIT")
            except BaseException:
                if connection.in_transaction():
                    connection.exec_driver_sql("ROLLBACK")
                raise
            finally:
                session.close()
        return self.proposal(attempt_id)

    def family_trials(self, family: str) -> tuple[FactorFamilyTrial, ...]:
        normalized = self._semantic_family(family)
        with self.database.session_factory() as session:
            rows = session.execute(
                select(FactorTrialFamilyORM, AgentTrialAttemptORM)
                .join(
                    AgentTrialAttemptORM,
                    AgentTrialAttemptORM.id == FactorTrialFamilyORM.attempt_id,
                )
                .where(FactorTrialFamilyORM.family == normalized)
                .order_by(AgentTrialAttemptORM.issued_at, AgentTrialAttemptORM.sequence)
            ).all()
            result: list[FactorFamilyTrial] = []
            for row, attempt in rows:
                proposal = session.get(AgentTrialProposalORM, attempt.id)
                payload = self._family_payload(
                    attempt_id=attempt.id,
                    family=normalized,
                    parent_factor_version_id=row.parent_factor_version_id,
                )
                expected_checksum = canonical_checksum(payload)
                expected_id = canonical_checksum({"factor_trial_family": expected_checksum})
                try:
                    decoded = (
                        None if proposal is None else decode_agent_proposal(proposal.proposal_json)
                    )
                    proposal_families = (
                        set()
                        if decoded is None
                        else {
                            self._semantic_family(recipe.family)
                            for recipe in decoded.factor_recipes
                        }
                    )
                except ValueError:
                    proposal_families = set()
                if (
                    row.id != expected_id
                    or row.attempt_id != attempt.id
                    or row.family != normalized
                    or row.semantic_checksum != expected_checksum
                    or proposal is None
                    or canonical_checksum(proposal.proposal_json) != proposal.proposal_checksum
                    or normalized not in proposal_families
                ):
                    raise ValueError("factor trial family authority is invalid")
                result.append(
                    FactorFamilyTrial(
                        row.id,
                        attempt.id,
                        attempt.sequence,
                        normalized,
                        row.parent_factor_version_id,
                        row.semantic_checksum,
                        _from_db_time(row.recorded_at),
                    )
                )
            return tuple(result)

    def family_trial_count(self, family: str) -> int:
        return len(self.family_trials(family))

    def proposal(self, attempt_id: str) -> AgentTrialProposal:
        with self.database.session_factory() as session:
            row = session.get(AgentTrialProposalORM, attempt_id)
            if row is None:
                raise KeyError(attempt_id)
            decoded = decode_agent_proposal(row.proposal_json)
            if canonical_checksum(decoded.to_json()) != row.proposal_checksum:
                raise ValueError("persisted Agent trial proposal is invalid")
            return AgentTrialProposal(
                row.attempt_id,
                decoded,
                row.proposal_checksum,
                _from_db_time(row.recorded_at),
            )

    @staticmethod
    def _completion_payload(
        attempt: AgentTrialAttemptORM,
        proposal_checksum: str | None,
        verdict: str,
        safe_error_code: str | None,
        evaluation_checksum: str,
    ) -> dict[str, object]:
        return {
            "authority": "northstar-agent-trial-completion-v1",
            "attempt_id": attempt.id,
            "reservation_checksum": attempt.reservation_checksum,
            "sequence": attempt.sequence,
            "proposal_checksum": proposal_checksum,
            "verdict": verdict,
            "safe_error_code": safe_error_code,
            "evaluation_checksum": evaluation_checksum,
        }

    def _complete(
        self,
        attempt_id: str,
        *,
        verdict: str,
        safe_error_code: str | None,
    ) -> AgentTrialCompletion:
        engine = self.database.engine
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            session = Session(bind=connection, expire_on_commit=False)
            try:
                attempt = session.get(AgentTrialAttemptORM, attempt_id)
                if attempt is None:
                    raise KeyError(attempt_id)
                run = session.get(QuantResearchRunORM, attempt.run_id)
                if run is None or run.state != "running":
                    raise RuntimeError("quantitative research run is not active")
                self._assert_execution(run)
                result = self._complete_in_session(
                    session,
                    attempt,
                    verdict=verdict,
                    safe_error_code=safe_error_code,
                )
                self._advance_runtime_offset(session, run)
                session.flush()
                connection.exec_driver_sql("COMMIT")
                return result
            except BaseException:
                if connection.in_transaction():
                    connection.exec_driver_sql("ROLLBACK")
                raise
            finally:
                session.close()

    def _complete_in_session(
        self,
        session: Session,
        attempt: AgentTrialAttemptORM,
        *,
        verdict: str,
        safe_error_code: str | None,
    ) -> AgentTrialCompletion:
        proposal = session.get(AgentTrialProposalORM, attempt.id)
        if verdict in _RUNTIME_VERDICTS and proposal is None:
            raise ValueError("runtime Agent trial completion requires its exact proposal")
        proposal_checksum = None if proposal is None else proposal.proposal_checksum
        evaluation_checksum = canonical_checksum(
            {
                "attempt_id": attempt.id,
                "proposal_checksum": proposal_checksum,
                "verdict": verdict,
                "safe_error_code": safe_error_code,
            }
        )
        payload = self._completion_payload(
            attempt,
            proposal_checksum,
            verdict,
            safe_error_code,
            evaluation_checksum,
        )
        checksum = canonical_checksum(payload)
        existing = session.get(AgentTrialAttemptCompletionORM, attempt.id)
        if existing is not None:
            result = self._completion(session, attempt, existing)
            if (
                result.verdict != verdict
                or result.safe_error_code != safe_error_code
                or result.evaluation_checksum != evaluation_checksum
                or result.completion_checksum != checksum
            ):
                raise ValueError("immutable Agent trial completion conflict")
            return result
        row = AgentTrialAttemptCompletionORM(
            attempt_id=attempt.id,
            verdict=verdict,
            safe_error_code=safe_error_code,
            evaluation_checksum=evaluation_checksum,
            completion_checksum=checksum,
            completed_at=self.clock(),
        )
        session.add(row)
        session.flush()
        return self._completion(session, attempt, row)

    @staticmethod
    def _advance_runtime_offset(session: Session, run: QuantResearchRunORM) -> int:
        attempts = session.scalars(
            select(AgentTrialAttemptORM)
            .where(AgentTrialAttemptORM.run_id == run.id)
            .order_by(AgentTrialAttemptORM.sequence)
        ).all()
        offset = 0
        for attempt in attempts:
            if attempt.sequence != offset + 1:
                raise ValueError("persisted Agent trial sequence is not contiguous")
            if session.get(AgentTrialAttemptCompletionORM, attempt.id) is None:
                break
            offset += 1
        run.runtime_round_offset = offset
        return offset

    def cancel_open_in_session(self, session: Session, run: QuantResearchRunORM) -> int:
        attempts = session.scalars(
            select(AgentTrialAttemptORM)
            .where(AgentTrialAttemptORM.run_id == run.id)
            .order_by(AgentTrialAttemptORM.sequence)
        ).all()
        for attempt in attempts:
            if session.get(AgentTrialAttemptCompletionORM, attempt.id) is None:
                self._complete_in_session(
                    session,
                    attempt,
                    verdict="FAILED",
                    safe_error_code="agent_cancelled",
                )
        return self._advance_runtime_offset(session, run)

    def complete(self, attempt_id: str, *, verdict: str) -> AgentTrialCompletion:
        if verdict not in _RUNTIME_VERDICTS:
            raise ValueError("Agent trial verdict is invalid")
        return self._complete(attempt_id, verdict=verdict, safe_error_code=None)

    def complete_batch(
        self,
        completions: tuple[tuple[str, str], ...],
    ) -> tuple[AgentTrialCompletion, ...]:
        if (
            not completions
            or any(
                type(attempt_id) is not str or verdict not in _RUNTIME_VERDICTS
                for attempt_id, verdict in completions
            )
            or len({attempt_id for attempt_id, _verdict in completions}) != len(completions)
        ):
            raise ValueError("Agent trial completion batch is invalid")
        engine = self.database.engine
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            session = Session(bind=connection, expire_on_commit=False)
            try:
                attempts: list[tuple[AgentTrialAttemptORM, str]] = []
                runs: dict[str, QuantResearchRunORM] = {}
                for attempt_id, verdict in completions:
                    attempt = session.get(AgentTrialAttemptORM, attempt_id)
                    if attempt is None:
                        raise KeyError(attempt_id)
                    run = session.get(QuantResearchRunORM, attempt.run_id)
                    if run is None or run.state != "running":
                        raise RuntimeError("quantitative research run is not active")
                    self._assert_execution(run)
                    attempts.append((attempt, verdict))
                    runs[run.id] = run
                if len(runs) != 1:
                    raise ValueError("Agent trial completion batch must bind one run")
                result = tuple(
                    self._complete_in_session(
                        session,
                        attempt,
                        verdict=verdict,
                        safe_error_code=None,
                    )
                    for attempt, verdict in attempts
                )
                for run in runs.values():
                    self._advance_runtime_offset(session, run)
                session.flush()
                connection.exec_driver_sql("COMMIT")
                return result
            except BaseException:
                if connection.in_transaction():
                    connection.exec_driver_sql("ROLLBACK")
                raise
            finally:
                session.close()

    def fail(self, attempt_id: str, *, code: str = "agent_trial_failed") -> AgentTrialCompletion:
        if code not in _SAFE_TRIAL_ERRORS:
            raise ValueError("Agent trial safe error code is invalid")
        return self._complete(attempt_id, verdict="FAILED", safe_error_code=code)

    def _completion(
        self,
        session: Session,
        attempt: AgentTrialAttemptORM,
        row: AgentTrialAttemptCompletionORM,
    ) -> AgentTrialCompletion:
        self._reservation(attempt)
        proposal = session.get(AgentTrialProposalORM, attempt.id)
        proposal_checksum = None if proposal is None else proposal.proposal_checksum
        expected_evaluation = canonical_checksum(
            {
                "attempt_id": attempt.id,
                "proposal_checksum": proposal_checksum,
                "verdict": row.verdict,
                "safe_error_code": row.safe_error_code,
            }
        )
        expected_completion = canonical_checksum(
            self._completion_payload(
                attempt,
                proposal_checksum,
                row.verdict,
                row.safe_error_code,
                expected_evaluation,
            )
        )
        if (
            row.verdict not in {*_RUNTIME_VERDICTS, "FAILED", "INVALID"}
            or (row.verdict in _RUNTIME_VERDICTS) != (row.safe_error_code is None)
            or (
                row.verdict in {"FAILED", "INVALID"}
                and row.safe_error_code not in _SAFE_TRIAL_ERRORS
            )
            or row.evaluation_checksum != expected_evaluation
            or row.completion_checksum != expected_completion
        ):
            raise ValueError("persisted Agent trial completion is invalid")
        return AgentTrialCompletion(
            attempt.id,
            attempt.sequence,
            row.verdict,
            row.safe_error_code,
            row.evaluation_checksum,
            row.completion_checksum,
            _from_db_time(row.completed_at),
        )

    def completed_trials(self, context_id: str) -> tuple[AgentTrialCompletion, ...]:
        with self.database.session_factory() as session:
            attempts = session.scalars(
                select(AgentTrialAttemptORM)
                .where(AgentTrialAttemptORM.context_snapshot_id == context_id)
                .order_by(AgentTrialAttemptORM.sequence)
            ).all()
            if tuple(item.sequence for item in attempts) != tuple(range(1, len(attempts) + 1)):
                raise ValueError("persisted Agent trial sequence is not contiguous")
            result = []
            for attempt in attempts:
                completion = session.get(AgentTrialAttemptCompletionORM, attempt.id)
                if completion is None:
                    raise ValueError(
                        "an open Agent trial must be completed before final evaluation"
                    )
                result.append(self._completion(session, attempt, completion))
            return tuple(result)

    def reservation_for(self, run_id: str, context_id: str, sequence: int) -> AgentTrialReservation:
        with self.database.session_factory() as session:
            row = session.scalar(
                select(AgentTrialAttemptORM).where(
                    AgentTrialAttemptORM.run_id == run_id,
                    AgentTrialAttemptORM.context_snapshot_id == context_id,
                    AgentTrialAttemptORM.sequence == sequence,
                )
            )
            if row is None:
                raise KeyError((run_id, context_id, sequence))
            return self._reservation(row)

    def completion(self, attempt_id: str) -> AgentTrialCompletion:
        with self.database.session_factory() as session:
            attempt = session.get(AgentTrialAttemptORM, attempt_id)
            completion = session.get(AgentTrialAttemptCompletionORM, attempt_id)
            if attempt is None or completion is None:
                raise KeyError(attempt_id)
            return self._completion(session, attempt, completion)

    def trial_states(self, run_id: str, context_id: str) -> tuple[AgentTrialState, ...]:
        with self.database.session_factory() as session:
            run = session.get(QuantResearchRunORM, run_id)
            if run is None or run.context_id != context_id:
                raise ValueError("Agent trial state lacks run/context authority")
            attempts = session.scalars(
                select(AgentTrialAttemptORM)
                .where(
                    AgentTrialAttemptORM.run_id == run_id,
                    AgentTrialAttemptORM.context_snapshot_id == context_id,
                )
                .order_by(AgentTrialAttemptORM.sequence)
            ).all()
            states: list[AgentTrialState] = []
            completed_prefix = 0
            open_seen = False
            for expected, attempt in enumerate(attempts, start=1):
                if attempt.sequence != expected or open_seen:
                    raise ValueError("persisted Agent trial sequence is not resumable")
                reservation = self._reservation(attempt)
                proposal_row = session.get(AgentTrialProposalORM, attempt.id)
                proposal = None
                if proposal_row is not None:
                    decoded = decode_agent_proposal(proposal_row.proposal_json)
                    if canonical_checksum(decoded.to_json()) != proposal_row.proposal_checksum:
                        raise ValueError("persisted Agent trial proposal is invalid")
                    proposal = AgentTrialProposal(
                        attempt.id,
                        decoded,
                        proposal_row.proposal_checksum,
                        _from_db_time(proposal_row.recorded_at),
                    )
                completion_row = session.get(AgentTrialAttemptCompletionORM, attempt.id)
                completion = (
                    None
                    if completion_row is None
                    else self._completion(session, attempt, completion_row)
                )
                if completion is None:
                    open_seen = True
                else:
                    completed_prefix += 1
                states.append(AgentTrialState(reservation, proposal, completion))
            if run.runtime_round_offset != completed_prefix:
                raise ValueError("persisted runtime round cursor is invalid")
            return tuple(states)

    def close_open_for_run(
        self, run_id: str, *, code: str = "agent_runtime_failed"
    ) -> tuple[AgentTrialCompletion, ...]:
        with self.database.session_factory() as session:
            attempts = session.scalars(
                select(AgentTrialAttemptORM)
                .where(AgentTrialAttemptORM.run_id == run_id)
                .order_by(AgentTrialAttemptORM.sequence)
            ).all()
            open_ids = [
                item.id
                for item in attempts
                if session.get(AgentTrialAttemptCompletionORM, item.id) is None
            ]
        return tuple(self.fail(attempt_id, code=code) for attempt_id in open_ids)

    @staticmethod
    def _continuation_payload(row: AutoQuantContinuationORM) -> dict[str, object]:
        return {
            "authority": "northstar-autoquant-continuation-v1",
            "continuation_id": row.id,
            "run_id": row.run_id,
            "context_snapshot_id": row.context_snapshot_id,
            "round_offset": row.round_offset,
            "generation": row.generation,
            "workspace_relative": row.workspace_relative,
            "staging_relative": row.staging_relative,
        }

    @classmethod
    def _continuation(cls, row: AutoQuantContinuationORM) -> AutoQuantContinuationBoundary:
        expected_id = canonical_checksum(
            {
                "authority": "northstar-autoquant-continuation-id-v1",
                "run_id": row.run_id,
                "context_snapshot_id": row.context_snapshot_id,
                "round_offset": row.round_offset,
                "generation": row.generation,
                "workspace_relative": row.workspace_relative,
                "staging_relative": row.staging_relative,
            }
        )
        if row.id != expected_id or row.boundary_checksum != canonical_checksum(
            cls._continuation_payload(row)
        ):
            raise ValueError("persisted AutoQuant continuation boundary is invalid")
        return AutoQuantContinuationBoundary(
            row.id,
            row.run_id,
            row.context_snapshot_id,
            row.round_offset,
            row.generation,
            row.workspace_relative,
            row.staging_relative,
            row.boundary_checksum,
            _from_db_time(row.prepared_at),
        )

    def prepare_continuation(
        self,
        run_id: str,
        context_id: str,
        round_offset: int,
        workspace_relative: str,
    ) -> AutoQuantContinuationBoundary:
        if type(round_offset) is not int or round_offset < 0:
            raise ValueError("AutoQuant continuation offset is invalid")
        if (
            type(workspace_relative) is not str
            or not workspace_relative
            or len(workspace_relative) > 480
            or workspace_relative.startswith("/")
            or ".." in workspace_relative.split("/")
        ):
            raise ValueError("AutoQuant continuation workspace is invalid")
        engine = self.database.engine
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            session = Session(bind=connection, expire_on_commit=False)
            try:
                run = session.get(QuantResearchRunORM, run_id)
                context = session.get(ResearchContextSnapshotORM, context_id)
                if (
                    run is None
                    or run.state != "running"
                    or run.context_id != context_id
                    or context is None
                    or context.run_id != run_id
                ):
                    raise RuntimeError("quantitative research run is not active")
                self._assert_execution(run)
                row = session.scalar(
                    select(AutoQuantContinuationORM).where(
                        AutoQuantContinuationORM.run_id == run_id,
                        AutoQuantContinuationORM.round_offset == round_offset,
                    )
                )
                if row is None:
                    generation = 1
                    staging_relative = (
                        f"{workspace_relative}.staging-"
                        + canonical_checksum(
                            {
                                "authority": "northstar-autoquant-workspace-staging-v1",
                                "run_id": run_id,
                                "context_snapshot_id": context_id,
                                "round_offset": round_offset,
                                "generation": generation,
                                "workspace_relative": workspace_relative,
                            }
                        )[:16]
                    )
                    identity = canonical_checksum(
                        {
                            "authority": "northstar-autoquant-continuation-id-v1",
                            "run_id": run_id,
                            "context_snapshot_id": context_id,
                            "round_offset": round_offset,
                            "generation": generation,
                            "workspace_relative": workspace_relative,
                            "staging_relative": staging_relative,
                        }
                    )
                    row = AutoQuantContinuationORM(
                        id=identity,
                        run_id=run_id,
                        context_snapshot_id=context_id,
                        round_offset=round_offset,
                        generation=generation,
                        workspace_relative=workspace_relative,
                        staging_relative=staging_relative,
                        boundary_checksum="",
                        prepared_at=self.clock(),
                    )
                    row.boundary_checksum = canonical_checksum(self._continuation_payload(row))
                    session.add(row)
                    session.flush()
                result = self._continuation(row)
                if (
                    result.context_snapshot_id != context_id
                    or result.workspace_relative != workspace_relative
                ):
                    raise ValueError("immutable AutoQuant continuation boundary conflict")
                connection.exec_driver_sql("COMMIT")
                return result
            except BaseException:
                if connection.in_transaction():
                    connection.exec_driver_sql("ROLLBACK")
                raise
            finally:
                session.close()

    def publish_continuation_workspace(
        self,
        continuation_id: str,
        tree_checksum: str,
    ) -> None:
        if (
            type(tree_checksum) is not str
            or len(tree_checksum) != 64
            or any(character not in "0123456789abcdef" for character in tree_checksum)
        ):
            raise ValueError("AutoQuant workspace checksum is invalid")
        engine = self.database.engine
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            session = Session(bind=connection, expire_on_commit=False)
            try:
                boundary = session.get(AutoQuantContinuationORM, continuation_id)
                if boundary is None:
                    raise KeyError(continuation_id)
                run = session.get(QuantResearchRunORM, boundary.run_id)
                if run is None or run.state != "running":
                    raise RuntimeError("quantitative research run is not active")
                self._assert_execution(run)
                payload = {
                    "authority": "northstar-autoquant-workspace-publication-v1",
                    "continuation_id": boundary.id,
                    "boundary_checksum": boundary.boundary_checksum,
                    "canonical_relative": boundary.workspace_relative,
                    "staging_relative": boundary.staging_relative,
                    "tree_checksum": tree_checksum,
                }
                checksum = canonical_checksum(payload)
                existing = session.get(AutoQuantWorkspacePublicationORM, continuation_id)
                if existing is None:
                    session.add(
                        AutoQuantWorkspacePublicationORM(
                            continuation_id=continuation_id,
                            canonical_relative=boundary.workspace_relative,
                            staging_relative=boundary.staging_relative,
                            tree_checksum=tree_checksum,
                            publication_checksum=checksum,
                            published_at=self.clock(),
                        )
                    )
                elif (
                    existing.canonical_relative != boundary.workspace_relative
                    or existing.staging_relative != boundary.staging_relative
                    or existing.tree_checksum != tree_checksum
                    or existing.publication_checksum != checksum
                ):
                    raise ValueError("immutable AutoQuant workspace publication conflict")
                session.flush()
                connection.exec_driver_sql("COMMIT")
            except BaseException:
                if connection.in_transaction():
                    connection.exec_driver_sql("ROLLBACK")
                raise
            finally:
                session.close()

    @staticmethod
    def _continuation_session_payload(
        boundary: AutoQuantContinuationORM, session_id: str
    ) -> dict[str, object]:
        return {
            "authority": "northstar-autoquant-continuation-session-v1",
            "continuation_id": boundary.id,
            "boundary_checksum": boundary.boundary_checksum,
            "session_id": session_id,
        }

    def bind_continuation_session(
        self, continuation_id: str, session_id: str
    ) -> AutoQuantContinuationSession:
        if (
            type(session_id) is not str
            or not session_id.startswith("session-")
            or len(session_id) > 128
        ):
            raise ValueError("AutoQuant continuation session is invalid")
        engine = self.database.engine
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            session = Session(bind=connection, expire_on_commit=False)
            try:
                boundary = session.get(AutoQuantContinuationORM, continuation_id)
                if boundary is None:
                    raise KeyError(continuation_id)
                run = session.get(QuantResearchRunORM, boundary.run_id)
                if run is None or run.state != "running":
                    raise RuntimeError("quantitative research run is not active")
                self._assert_execution(run)
                checksum = canonical_checksum(
                    self._continuation_session_payload(boundary, session_id)
                )
                row = session.get(AutoQuantContinuationSessionORM, continuation_id)
                if row is None:
                    row = AutoQuantContinuationSessionORM(
                        continuation_id=continuation_id,
                        session_id=session_id,
                        session_checksum=checksum,
                        bound_at=self.clock(),
                    )
                    session.add(row)
                    session.flush()
                elif row.session_id != session_id or row.session_checksum != checksum:
                    raise ValueError("immutable AutoQuant continuation session conflict")
                result = AutoQuantContinuationSession(
                    row.continuation_id,
                    row.session_id,
                    row.session_checksum,
                    _from_db_time(row.bound_at),
                )
                connection.exec_driver_sql("COMMIT")
                return result
            except BaseException:
                if connection.in_transaction():
                    connection.exec_driver_sql("ROLLBACK")
                raise
            finally:
                session.close()

    def continuation_session(self, continuation_id: str) -> AutoQuantContinuationSession | None:
        with self.database.session_factory() as session:
            boundary = session.get(AutoQuantContinuationORM, continuation_id)
            if boundary is None:
                raise KeyError(continuation_id)
            self._continuation(boundary)
            row = session.get(AutoQuantContinuationSessionORM, continuation_id)
            if row is None:
                return None
            expected = canonical_checksum(
                self._continuation_session_payload(boundary, row.session_id)
            )
            if row.session_checksum != expected:
                raise ValueError("persisted AutoQuant continuation session is invalid")
            return AutoQuantContinuationSession(
                row.continuation_id,
                row.session_id,
                row.session_checksum,
                _from_db_time(row.bound_at),
            )

    def continuations(
        self, run_id: str, context_id: str
    ) -> tuple[AutoQuantContinuationBoundary, ...]:
        with self.database.session_factory() as session:
            rows = session.scalars(
                select(AutoQuantContinuationORM)
                .where(
                    AutoQuantContinuationORM.run_id == run_id,
                    AutoQuantContinuationORM.context_snapshot_id == context_id,
                )
                .order_by(AutoQuantContinuationORM.round_offset)
            ).all()
            return tuple(self._continuation(row) for row in rows)


class FactorResearchService:
    """Development evaluation plus a private, durably locked final-Judge boundary."""

    def __init__(
        self,
        database: Database,
        *,
        panel_builder: PanelBuilder | None,
        artifact_store: ResearchArtifactStore | None,
        trial_ledger: AgentTrialLedger | None = None,
        clock=lambda: datetime.now(UTC),  # type: ignore[no-untyped-def]
    ) -> None:
        self.database = database
        self.panel_builder = panel_builder
        self.artifact_store = artifact_store
        self.trial_ledger = trial_ledger or AgentTrialLedger(database, clock=clock)
        self.clock = clock

    def register(self, recipe: FactorRecipe, run_id: str) -> FactorVersion:
        return self.register_candidates((recipe,), run_id)[0]

    def register_candidates(
        self,
        recipes: tuple[FactorRecipe, ...],
        run_id: str,
    ) -> tuple[FactorVersion, ...]:
        if not isinstance(recipes, tuple) or not recipes:
            raise ValueError("factor recipes are required")
        if any(not isinstance(recipe, FactorRecipe) for recipe in recipes):
            raise ValueError("factor recipe is required")
        if type(run_id) is not str or not run_id.strip():
            raise ValueError("research run id is required")
        identities = tuple(canonical_factor_id(recipe) for recipe in recipes)
        if len(identities) != len(set(identities)):
            raise ValueError("factor recipes must be unique")
        engine = self.database.engine
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            session = Session(bind=connection, expire_on_commit=False)
            try:
                run = session.get(QuantResearchRunORM, run_id)
                if run is None:
                    raise KeyError(run_id)
                if run.state != "running":
                    raise RuntimeError("quantitative research run is not active")
                assert_execution_authority(run)
                if run.mode != "live":
                    raise ValueError("factor creator must be a LIVE research run")
                locked = session.scalar(
                    select(FactorCandidateLockORM).where(FactorCandidateLockORM.run_id == run_id)
                )
                if locked is not None and any(
                    factor_id not in locked.factor_version_ids_json for factor_id in identities
                ):
                    raise ValueError("locked research run cannot register a new factor generation")
                results: list[FactorVersion] = []
                for recipe, factor_id in zip(recipes, identities, strict=True):
                    recipe_payload = recipe.to_json()
                    code_checksum = canonical_checksum(
                        {"compiler": "bounded-factor-expression-v1", "recipe": recipe_payload}
                    )
                    record = FactorVersionRecord(
                        id=factor_id,
                        name=recipe.name,
                        family=recipe.family,
                        source_dependencies_json=tuple(
                            source.value for source in recipe.source_dependencies
                        ),
                        expression_json=recipe_payload["expression"],  # type: ignore[arg-type]
                        observation_policy_json=recipe_payload["observation_policy"],  # type: ignore[arg-type]
                        expected_direction=recipe.expected_direction,
                        primary_horizon=recipe.primary_horizon,
                        code_checksum=code_checksum,
                        parent_factor_version_id=recipe.parent_factor_version_id,
                        created_by_run_id=run_id,
                        created_at=self.clock(),
                    )
                    if (
                        recipe.parent_factor_version_id is not None
                        and session.get(FactorVersionORM, recipe.parent_factor_version_id) is None
                    ):
                        raise ValueError("parent factor generation is unavailable")
                    existing = session.get(FactorVersionORM, factor_id)
                    if existing is None:
                        if locked is not None:
                            raise ValueError("locked candidate references an unavailable factor")
                        session.add(
                            FactorVersionORM(
                                id=record.id,
                                name=record.name,
                                family=record.family,
                                source_dependencies_json=recipe_payload["source_dependencies"],
                                expression_json=recipe_payload["expression"],
                                observation_policy_json=recipe_payload["observation_policy"],
                                expected_direction=record.expected_direction,
                                primary_horizon=record.primary_horizon,
                                code_checksum=record.code_checksum,
                                parent_factor_version_id=record.parent_factor_version_id,
                                created_by_run_id=record.created_by_run_id,
                                created_at=record.created_at,
                            )
                        )
                        session.flush()
                        results.append(record.to_domain())
                        continue
                    stored = FactorVersionRecord(
                        id=existing.id,
                        name=existing.name,
                        family=existing.family,
                        source_dependencies_json=tuple(existing.source_dependencies_json),
                        expression_json=existing.expression_json,
                        observation_policy_json=existing.observation_policy_json,
                        expected_direction=existing.expected_direction,
                        primary_horizon=existing.primary_horizon,
                        code_checksum=existing.code_checksum,
                        parent_factor_version_id=existing.parent_factor_version_id,
                        created_by_run_id=existing.created_by_run_id,
                        created_at=_from_db_time(existing.created_at),
                    ).to_domain()
                    if stored.recipe != recipe or stored.code_checksum != code_checksum:
                        raise ValueError("immutable factor version conflict")
                    results.append(stored)
                connection.exec_driver_sql("COMMIT")
                return tuple(results)
            except BaseException:
                if connection.in_transaction():
                    connection.exec_driver_sql("ROLLBACK")
                raise
            finally:
                session.close()

    def evaluate(
        self,
        version_id: str,
        context_id: str,
        *,
        attempt_id: str | None = None,
    ) -> DevelopmentFactorEvaluation:
        """Evaluate only development/walk-forward evidence; never construct final holdout."""

        if self.panel_builder is None:
            raise RuntimeError("factor evaluation services are unavailable")
        with self.database.session_factory() as session:
            factor = session.get(FactorVersionORM, version_id)
            context = session.get(ResearchContextSnapshotORM, context_id)
            if factor is None:
                raise KeyError(version_id)
            if context is None:
                raise KeyError(context_id)
            run_id = context.run_id
            if attempt_id is None and factor.created_by_run_id != run_id:
                raise ValueError("development evaluation requires one run and context")
            if attempt_id is not None:
                attempt = session.get(AgentTrialAttemptORM, attempt_id)
                proposal = session.get(AgentTrialProposalORM, attempt_id)
                if (
                    attempt is None
                    or attempt.run_id != run_id
                    or attempt.context_snapshot_id != context_id
                    or proposal is None
                    or version_id
                    not in {
                        canonical_factor_id(item)
                        for item in decode_agent_proposal(proposal.proposal_json).factor_recipes
                    }
                ):
                    raise ValueError("development evaluation lacks Agent attempt authority")
        identity = canonical_checksum(
            {
                "protocol": "development",
                "factor_version_id": version_id,
                "context_snapshot_id": context_id,
                "agent_attempt_id": attempt_id,
            }
        )
        with self.database.session_factory() as session:
            existing = session.get(FactorDevelopmentEvaluationORM, identity)
            if existing is not None:
                return self._development_from_row(existing)
        panel = self._build_panel(version_id, context_id, PanelView.AGENT)
        if panel.holdout_sessions or panel.manifest.get("agent_visible") is not True:
            raise ValueError("development evaluation received final-sample evidence")
        recipe = self._recipe(version_id)
        metrics = self._development_metrics(recipe, panel)
        created_at = self.clock()
        payload = {
            "id": identity,
            "factor_version_id": version_id,
            "context_snapshot_id": context_id,
            "run_id": run_id,
            "agent_attempt_id": attempt_id,
            "protocol": "development",
            "data_manifest_checksum": panel.manifest_checksum,
            "metrics": metrics,
            "created_at": created_at,
        }
        checksum = canonical_checksum(payload)
        row = FactorDevelopmentEvaluationORM(
            id=identity,
            factor_version_id=version_id,
            context_snapshot_id=context_id,
            run_id=run_id,
            agent_attempt_id=attempt_id,
            protocol="development",
            data_manifest_checksum=panel.manifest_checksum,
            metrics_json=metrics,
            checksum=checksum,
            created_at=created_at,
        )
        engine = self.database.engine
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            session = Session(bind=connection, expire_on_commit=False)
            try:
                run = session.get(QuantResearchRunORM, run_id)
                if run is None or run.state != "running":
                    raise RuntimeError("quantitative research run is not active")
                assert_execution_authority(run)
                stored = session.get(FactorDevelopmentEvaluationORM, identity)
                if stored is None:
                    session.add(row)
                    session.flush()
                    stored = row
                connection.exec_driver_sql("COMMIT")
                return self._development_from_row(stored)
            except BaseException:
                if connection.in_transaction():
                    connection.exec_driver_sql("ROLLBACK")
                raise
            finally:
                session.close()

    def process_trial(
        self,
        run_id: str,
        attempt_id: str,
    ) -> tuple[DevelopmentFactorEvaluation, ...]:
        proposal = self.trial_ledger.proposal(attempt_id).proposal
        with self.database.session_factory() as session:
            run = session.get(QuantResearchRunORM, run_id)
            if run is None or run.context_id is None:
                raise ValueError("Agent trial run lacks a frozen context")
            context_id = run.context_id
        evaluations = []
        for recipe in proposal.factor_recipes:
            version = self.register(recipe, run_id)
            evaluations.append(self.evaluate(version.id, context_id, attempt_id=attempt_id))
        return tuple(evaluations)

    def cancel_open_judge_attempts_in_session(
        self,
        session: Session,
        run: QuantResearchRunORM,
    ) -> int:
        """Seal every issued final-Judge authority while the run cancellation is locked."""
        context_ids = tuple(
            session.scalars(
                select(ResearchContextSnapshotORM.id).where(
                    ResearchContextSnapshotORM.run_id == run.id
                )
            ).all()
        )
        if not context_ids:
            return 0
        attempts = session.scalars(
            select(FactorJudgeAttemptORM)
            .where(FactorJudgeAttemptORM.context_snapshot_id.in_(context_ids))
            .order_by(FactorJudgeAttemptORM.sequence, FactorJudgeAttemptORM.id)
        ).all()
        sealed = 0
        for attempt in attempts:
            completion = session.get(FactorJudgeAttemptCompletionORM, attempt.id)
            failure = session.get(FactorJudgeAttemptFailureORM, attempt.id)
            if completion is not None:
                if failure is not None:
                    raise ValueError("Judge attempt has conflicting terminal evidence")
                continue
            FactorRepository.complete_issued_judge_failure_in_session(
                session,
                attempt.id,
                terminal_state="cancelled",
                safe_error_code="run_cancelled",
                completed_at=self.clock() if failure is None else failure.completed_at,
            )
            if failure is None:
                sealed += 1
        session.flush()
        return sealed

    def lock_candidate(
        self,
        run_id: str,
        proposal: object,
        *,
        attempt_id: str,
    ) -> CandidateLockResult:
        if self.panel_builder is None or self.artifact_store is None:
            raise RuntimeError("factor evaluation services are unavailable")
        if type(attempt_id) is not str or not attempt_id:
            raise ValueError("candidate lock requires exact completed KEEP attempt authority")
        decoded = decode_agent_proposal(proposal)
        exact_proposal = decoded.to_json()
        proposal_checksum = canonical_checksum(exact_proposal)
        factor_ids = tuple(canonical_factor_id(item) for item in decoded.factor_recipes)
        with self.database.session_factory() as session:
            run = session.get(QuantResearchRunORM, run_id)
            if run is None:
                raise KeyError(run_id)
            if run.mode != "live" or run.context_id is None:
                raise ValueError("candidate lock requires a frozen LIVE context")
            context = session.get(ResearchContextSnapshotORM, run.context_id)
            if context is None or context.run_id != run_id:
                raise ValueError("candidate lock context authority is unavailable")
            for factor_id in factor_ids:
                factor = session.get(FactorVersionORM, factor_id)
                development = session.scalar(
                    select(FactorDevelopmentEvaluationORM).where(
                        FactorDevelopmentEvaluationORM.factor_version_id == factor_id,
                        FactorDevelopmentEvaluationORM.context_snapshot_id == run.context_id,
                        FactorDevelopmentEvaluationORM.run_id == run_id,
                        FactorDevelopmentEvaluationORM.agent_attempt_id == attempt_id,
                    )
                )
                if factor is None or development is None:
                    raise ValueError(
                        "candidate lock requires exact registered and developed factors"
                    )
            generation = self._lock_generation(
                session,
                run_id,
                run.context_id,
                proposal_checksum,
                attempt_id,
            )
            context_id = run.context_id
            context_checksum = context.checksum
        lock_payload = {
            "authority": "northstar-factor-candidate-lock-v1",
            "run_id": run_id,
            "context_snapshot_id": context_id,
            "context_checksum": context_checksum,
            "generation": generation,
            "proposal_checksum": proposal_checksum,
            "proposal": exact_proposal,
            "factor_version_ids": list(factor_ids),
        }
        lock_checksum = canonical_checksum(lock_payload)
        lock_id = canonical_checksum({"candidate_lock": lock_checksum})
        self._cas_candidate_lock(
            FactorCandidateLockORM(
                id=lock_id,
                run_id=run_id,
                context_snapshot_id=context_id,
                context_checksum=context_checksum,
                generation=generation,
                proposal_checksum=proposal_checksum,
                proposal_json=exact_proposal,
                factor_version_ids_json=list(factor_ids),
                lock_checksum=lock_checksum,
                locked_at=self.clock(),
            )
        )
        with self.artifact_store.evaluation_lock():
            evaluations = tuple(
                self._evaluate_final_locked(factor_id, context_id) for factor_id in factor_ids
            )
            self._complete_candidate_lock(lock_id, evaluations)
        return CandidateLockResult(
            lock_id,
            run_id,
            context_id,
            generation,
            proposal_checksum,
            factor_ids,
            evaluations,
        )

    def _lock_generation(
        self,
        session: Session,
        run_id: str,
        context_id: str,
        proposal_checksum: str,
        attempt_id: str,
    ) -> int:
        attempt = session.get(AgentTrialAttemptORM, attempt_id)
        proposal = session.get(AgentTrialProposalORM, attempt_id)
        completion = session.get(AgentTrialAttemptCompletionORM, attempt_id)
        if (
            attempt is None
            or attempt.run_id != run_id
            or attempt.context_snapshot_id != context_id
            or proposal is None
            or proposal.proposal_checksum != proposal_checksum
            or completion is None
            or completion.verdict != "KEEP"
        ):
            raise ValueError("candidate lock lacks exact completed KEEP attempt authority")
        return attempt.sequence

    def _cas_candidate_lock(self, incoming: FactorCandidateLockORM) -> None:
        engine = self.database.engine
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            session = Session(bind=connection, expire_on_commit=False)
            try:
                run = session.get(QuantResearchRunORM, incoming.run_id)
                if run is None or run.state != "running":
                    raise RuntimeError("quantitative research run is not active")
                assert_execution_authority(run)
                existing = session.scalar(
                    select(FactorCandidateLockORM).where(
                        FactorCandidateLockORM.run_id == incoming.run_id
                    )
                )
                if existing is None:
                    session.add(incoming)
                    session.flush()
                elif self._lock_content(existing) != self._lock_content(incoming):
                    raise ValueError(
                        "locked candidate content changed; fork a new run and frozen context"
                    )
                connection.exec_driver_sql("COMMIT")
            except BaseException:
                if connection.in_transaction():
                    connection.exec_driver_sql("ROLLBACK")
                raise
            finally:
                session.close()

    @staticmethod
    def _lock_content(row: FactorCandidateLockORM) -> tuple[object, ...]:
        return (
            row.id,
            row.run_id,
            row.context_snapshot_id,
            row.context_checksum,
            row.generation,
            row.proposal_checksum,
            row.proposal_json,
            row.factor_version_ids_json,
            row.lock_checksum,
        )

    def _complete_candidate_lock(
        self, lock_id: str, evaluations: tuple[FactorEvaluation, ...]
    ) -> None:
        evaluation_ids = [item.id for item in evaluations]
        engine = self.database.engine
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            session = Session(bind=connection, expire_on_commit=False)
            try:
                lock = session.get(FactorCandidateLockORM, lock_id)
                if lock is None:
                    raise ValueError("candidate lock authority is unavailable")
                run = session.get(QuantResearchRunORM, lock.run_id)
                if run is None or run.state != "running":
                    raise RuntimeError("quantitative research run is not active")
                assert_execution_authority(run)
                payload = {
                    "lock_id": lock_id,
                    "lock_checksum": lock.lock_checksum,
                    "evaluation_ids": evaluation_ids,
                }
                completion_checksum = canonical_checksum(payload)
                existing = session.get(FactorCandidateLockCompletionORM, lock_id)
                if existing is not None:
                    if (
                        existing.evaluation_ids_json != evaluation_ids
                        or existing.completion_checksum != completion_checksum
                    ):
                        raise ValueError("immutable candidate lock completion conflict")
                else:
                    session.add(
                        FactorCandidateLockCompletionORM(
                            lock_id=lock_id,
                            evaluation_ids_json=evaluation_ids,
                            completion_checksum=completion_checksum,
                            completed_at=self.clock(),
                        )
                    )
                    session.flush()
                connection.exec_driver_sql("COMMIT")
            except BaseException:
                if connection.in_transaction():
                    connection.exec_driver_sql("ROLLBACK")
                raise
            finally:
                session.close()

    def _evaluate_final_locked(
        self,
        version_id: str,
        context_id: str,
        *,
        terminalize_run_on_failure: bool = True,
    ) -> FactorEvaluation:
        assert self.panel_builder is not None
        assert self.artifact_store is not None
        self._require_active_context(context_id)
        with ResearchUnitOfWork(self.database) as unit:
            detail = unit.factors.get_detail(version_id)
        if detail is None:
            raise KeyError(version_id)
        existing = next(
            (
                item.to_domain()
                for item in detail.evaluations
                if item.context_snapshot_id == context_id
            ),
            None,
        )
        if existing is not None:
            self.artifact_store.read_evaluation(
                existing.id,
                expected_manifest=existing.artifacts,
                expected_metadata=self._artifact_metadata(existing),
            )
            return existing
        failure_code = "judge_panel_failed"
        published_id: str | None = None
        try:
            panel = self._build_panel(version_id, context_id, PanelView.FACTOR_JUDGE)
            self._require_active_context(context_id)
            failure_code = "judge_execution_failed"
            with ResearchUnitOfWork(self.database) as unit:
                judged = FactorJudge(unit.factors.judge_evidence_provider()).evaluate(
                    detail.domain.recipe, panel
                )
                self._require_active_context(context_id)
                published_id = judged.id
                failure_code = "judge_artifact_failed"
                artifacts = self.artifact_store.write_evaluation(
                    judged.id, self._artifact_frames(judged)
                )
                self._require_active_context(context_id)
                failure_code = "judge_serialization_failed"
                evaluation = FactorEvaluation.create(
                    recipe=judged.recipe,
                    id=judged.id,
                    factor_version_id=judged.factor_version_id,
                    context_snapshot_id=judged.context_snapshot_id,
                    data_manifest_checksum=judged.data_manifest_checksum,
                    judge_policy_version=judged.judge_policy_version,
                    metrics=judged.metrics,
                    gates=judged.gates,
                    artifacts=artifacts,
                    verdict=judged.verdict,
                    created_at=judged.created_at,
                )
                unit.factors.add_evaluation(FactorEvaluationRecord.from_domain(evaluation))
                unit.commit()
            return evaluation
        except BaseException:
            if published_id is not None:
                with self.database.session_factory() as session:
                    referenced = session.get(FactorEvaluationORM, published_id) is not None
                if not referenced:
                    self.artifact_store.discard_evaluation(published_id)
            if terminalize_run_on_failure:
                self._seal_final_judge_failure(version_id, context_id, failure_code)
            else:
                self._seal_candidate_judge_failure(version_id, context_id, failure_code)
            raise

    def evaluate_final_candidate(
        self,
        version_id: str,
        context_id: str,
    ) -> FactorEvaluation:
        """Open the fixed Judge for one preregistered candidate.

        Batch orchestration uses this narrow entry point so every candidate keeps its
        own immutable evaluation while reusing the same Judge and artifact authority.
        """

        return self._evaluate_final_locked(
            version_id,
            context_id,
            terminalize_run_on_failure=False,
        )

    def _seal_candidate_judge_failure(
        self,
        factor_version_id: str,
        context_id: str,
        safe_error_code: str,
    ) -> None:
        """Close only this candidate's issued Judge authority.

        A discovery batch contains independent preregistered hypotheses.  An
        operational failure in one candidate must remain auditable without
        cancelling the shared run that still owns the other candidates.
        """

        if safe_error_code not in _SAFE_JUDGE_ERRORS:
            raise ValueError("Judge safe error code is invalid")
        engine = self.database.engine
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            session = Session(bind=connection, expire_on_commit=False)
            try:
                context = session.get(ResearchContextSnapshotORM, context_id)
                run = None if context is None else session.get(QuantResearchRunORM, context.run_id)
                if run is None or run.state != "running":
                    raise RuntimeError("quantitative research run is not active")
                assert_execution_authority(run)
                attempts = session.scalars(
                    select(FactorJudgeAttemptORM)
                    .where(
                        FactorJudgeAttemptORM.context_snapshot_id == context_id,
                        FactorJudgeAttemptORM.factor_version_id == factor_version_id,
                    )
                    .order_by(FactorJudgeAttemptORM.sequence)
                ).all()
                for attempt in attempts:
                    completion = session.get(FactorJudgeAttemptCompletionORM, attempt.id)
                    failure = session.get(FactorJudgeAttemptFailureORM, attempt.id)
                    if completion is not None:
                        if failure is not None:
                            raise ValueError("Judge attempt has conflicting terminal evidence")
                        continue
                    if failure is None:
                        FactorRepository.complete_issued_judge_failure_in_session(
                            session,
                            attempt.id,
                            terminal_state="failed",
                            safe_error_code=safe_error_code,
                            completed_at=self.clock(),
                        )
                    elif (
                        failure.terminal_state != "failed"
                        or failure.safe_error_code != safe_error_code
                    ):
                        raise ValueError("immutable Judge failure conflict")
                session.flush()
                connection.exec_driver_sql("COMMIT")
            except BaseException:
                if connection.in_transaction():
                    connection.exec_driver_sql("ROLLBACK")
                raise
            finally:
                session.close()

    def _build_panel(
        self,
        version_id: str,
        context_id: str,
        view: PanelView,
    ):  # type: ignore[no-untyped-def]
        assert self.panel_builder is not None
        parameters = inspect.signature(self.panel_builder.build).parameters
        if "view" in parameters or any(
            item.kind is inspect.Parameter.VAR_KEYWORD for item in parameters.values()
        ):
            return self.panel_builder.build(version_id, context_id, view=view)
        return self.panel_builder.build(
            version_id,
            context_id,
            agent_visible=view is PanelView.AGENT,
        )

    def _seal_final_judge_failure(
        self,
        factor_version_id: str,
        context_id: str,
        safe_error_code: str,
    ) -> None:
        if safe_error_code not in _SAFE_JUDGE_ERRORS:
            raise ValueError("Judge safe error code is invalid")
        engine = self.database.engine
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            session = Session(bind=connection, expire_on_commit=False)
            try:
                context = session.get(ResearchContextSnapshotORM, context_id)
                run = None if context is None else session.get(QuantResearchRunORM, context.run_id)
                if run is None:
                    raise RuntimeError("quantitative research context authority is unavailable")
                if run.state in {
                    "stopped_early",
                    "succeeded",
                    "rejected",
                    "cancelled",
                    "failed",
                    "cancel_requested",
                }:
                    connection.exec_driver_sql("COMMIT")
                    return
                if run.state != "running":
                    raise RuntimeError("quantitative research run is not active")
                assert_execution_authority(run)
                attempts = session.scalars(
                    select(FactorJudgeAttemptORM)
                    .where(FactorJudgeAttemptORM.context_snapshot_id == context_id)
                    .order_by(FactorJudgeAttemptORM.sequence)
                ).all()
                for attempt in attempts:
                    completion = session.get(FactorJudgeAttemptCompletionORM, attempt.id)
                    failure = session.get(FactorJudgeAttemptFailureORM, attempt.id)
                    if completion is not None:
                        if failure is not None:
                            raise ValueError("Judge attempt has conflicting terminal evidence")
                        continue
                    if failure is None:
                        FactorRepository.complete_issued_judge_failure_in_session(
                            session,
                            attempt.id,
                            terminal_state="failed",
                            safe_error_code=safe_error_code,
                            completed_at=self.clock(),
                        )
                    elif (
                        failure.terminal_state != "failed"
                        or failure.safe_error_code != safe_error_code
                    ):
                        raise ValueError("immutable Judge failure conflict")
                    else:
                        FactorRepository.complete_issued_judge_failure_in_session(
                            session,
                            attempt.id,
                            terminal_state="failed",
                            safe_error_code=safe_error_code,
                            completed_at=failure.completed_at,
                        )
                run.state = "failed"
                run.current_node = "failed"
                run.stop_reason = "The fixed Judge stopped at a safe terminal boundary."
                run.error_json = {
                    "code": "quant_research_failed",
                    "message": "The quantitative research run failed.",
                    "details": {},
                    "retryable": False,
                }
                run.updated_at = self.clock()
                session.flush()
                connection.exec_driver_sql("COMMIT")
            except BaseException:
                if connection.in_transaction():
                    connection.exec_driver_sql("ROLLBACK")
                raise
            finally:
                session.close()

    def _require_active_context(self, context_id: str) -> str:
        with self.database.session_factory() as session:
            context = session.get(ResearchContextSnapshotORM, context_id)
            run = None if context is None else session.get(QuantResearchRunORM, context.run_id)
            if run is None or run.state != "running":
                raise RuntimeError("quantitative research run is not active")
            assert_execution_authority(run)
            return run.id

    def _recipe(self, version_id: str) -> FactorRecipe:
        with ResearchUnitOfWork(self.database) as unit:
            record = unit.factors.get_version(version_id)
        if record is None:
            raise KeyError(version_id)
        return record.to_domain().recipe

    @staticmethod
    def _development_metrics(recipe: FactorRecipe, panel: object) -> dict[str, object]:
        features = panel.features  # type: ignore[attr-defined]
        returns = panel.forward_returns  # type: ignore[attr-defined]
        horizon = recipe.primary_horizon
        value_column = f"forward_return_{horizon}d"
        values = evaluate_expression(recipe.expression, features)
        working = features[["session", "ticker"]].copy()
        working["factor_value"] = values
        working = working.merge(
            returns[["session", "ticker", value_column]],
            on=["session", "ticker"],
            how="inner",
            validate="one_to_one",
        )
        rank_ics: list[float] = []
        spreads: list[tuple[object, float]] = []
        for session_value, group in working.groupby("session", sort=True):
            usable = group[["factor_value", value_column]].dropna()
            if len(usable) < 5 or usable["factor_value"].nunique() < 2:
                continue
            rank_ic = (
                usable["factor_value"]
                .rank(method="average")
                .corr(usable[value_column].rank(method="average"))
            )
            if pd.notna(rank_ic):
                rank_ics.append(float(rank_ic))
            ranks = usable["factor_value"].rank(method="first", pct=True)
            low = usable.loc[ranks.le(0.2), value_column]
            high = usable.loc[ranks.gt(0.8), value_column]
            if not low.empty and not high.empty:
                spreads.append(
                    (
                        session_value,
                        float((high.mean() - low.mean()) * recipe.expected_direction),
                    )
                )
        rank_mean = float(pd.Series(rank_ics).mean()) if rank_ics else None
        spread_values = [item[1] for item in spreads]
        spread_mean = float(pd.Series(spread_values).mean()) if spread_values else None
        standard = (
            float(pd.Series(spread_values).std(ddof=1)) if len(spread_values) > 1 else math.nan
        )
        observed = (
            float(spread_mean / standard * math.sqrt(252 / horizon))
            if spread_mean is not None and math.isfinite(standard) and standard > 0
            else None
        )
        rank_series = pd.Series(rank_ics, dtype=float)
        fold_means: list[float | None] = []
        for fold in range(5):
            start = len(rank_series) * fold // 5
            end = len(rank_series) * (fold + 1) // 5
            values_in_fold = rank_series.iloc[start:end].dropna()
            fold_means.append(float(values_in_fold.mean()) if not values_in_fold.empty else None)
        split = purged_walk_forward(
            panel.development_sessions,  # type: ignore[attr-defined]
            horizon=60,
            folds=5,
            purge=FACTOR_PROMOTION_V1.purge_sessions,
            embargo=FACTOR_PROMOTION_V1.embargo_sessions,
        )
        validation_sessions = tuple(session for fold in split for session in fold.validation)
        validation_set = set(validation_sessions)
        oos_returns = [
            [session_value.isoformat(), spread]
            for session_value, spread in spreads
            if session_value in validation_set
        ]
        return {
            "primary_horizon": horizon,
            "rank_ic": rank_mean,
            "quintile_spread": spread_mean,
            "observed_oos_sharpe": observed,
            "walk_forward_fold_rank_ic": fold_means,
            "walk_forward_validation_sessions": [
                session.isoformat() for session in validation_sessions
            ],
            "walk_forward_oos_returns": oos_returns,
            "coverage_qualified": bool(panel.coverage.qualified),  # type: ignore[attr-defined]
        }

    @staticmethod
    def _development_from_row(row: FactorDevelopmentEvaluationORM) -> DevelopmentFactorEvaluation:
        payload = {
            "id": row.id,
            "factor_version_id": row.factor_version_id,
            "context_snapshot_id": row.context_snapshot_id,
            "run_id": row.run_id,
            "agent_attempt_id": row.agent_attempt_id,
            "protocol": row.protocol,
            "data_manifest_checksum": row.data_manifest_checksum,
            "metrics": row.metrics_json,
            "created_at": _from_db_time(row.created_at),
        }
        if row.protocol != "development" or canonical_checksum(payload) != row.checksum:
            raise ValueError("persisted development evaluation is invalid")
        return DevelopmentFactorEvaluation(
            row.id,
            row.factor_version_id,
            row.context_snapshot_id,
            row.run_id,
            row.agent_attempt_id,
            row.protocol,
            row.data_manifest_checksum,
            row.metrics_json,
            row.checksum,
            _from_db_time(row.created_at),
        )

    @staticmethod
    def _artifact_frames(evaluation: FactorEvaluation) -> dict[str, object]:
        judge = evaluation.metrics["judge_evidence"]
        assert isinstance(judge, Mapping)
        holdout = judge["holdout"]
        ablation = judge["ablation"]
        assert isinstance(holdout, Mapping)
        assert isinstance(ablation, Mapping)
        rolling_rows = []
        quintile_rows = []
        for horizon in (1, 5, 20, 60):
            rolling_rows.append(
                {
                    "horizon": horizon,
                    "pearson_ic": holdout[f"pearson_ic_{horizon}d"],
                    "rank_ic": holdout[f"rank_ic_{horizon}d"],
                    "icir": holdout[f"icir_{horizon}d"],
                    "direction_hit_rate": holdout[f"direction_hit_rate_{horizon}d"],
                }
            )
            quintile_rows.append(
                {
                    "horizon": horizon,
                    "quintile_spread": holdout[f"quintile_spread_{horizon}d"],
                }
            )
        rolling = pd.DataFrame(rolling_rows)
        quintiles = pd.DataFrame(quintile_rows)
        neutralization = pd.DataFrame(
            [
                {
                    "neutralized_rank_ic": holdout["neutralized_rank_ic"],
                    "turnover": holdout["turnover"],
                }
            ]
        )
        for frame in (rolling, quintiles, neutralization):
            for column in (item for item in frame.columns if item != "horizon"):
                frame[column] = pd.to_numeric(frame[column], errors="coerce").astype(float)
        rolling["horizon"] = rolling["horizon"].astype("int64")
        quintiles["horizon"] = quintiles["horizon"].astype("int64")
        return {
            "rolling_metrics": rolling,
            "quintile_returns": quintiles,
            "neutralization_residuals": neutralization,
            "gate_evidence": {
                "gates": [
                    {
                        "code": gate.code,
                        "state": gate.state,
                        "actual": gate.actual,
                        "threshold": gate.threshold,
                        "hard": gate.hard,
                        "reason": gate.reason,
                    }
                    for gate in evaluation.gates
                ],
                "ablation": dict(ablation),
            },
            "evaluation_metadata": FactorResearchService._artifact_metadata(evaluation),
        }

    @staticmethod
    def _artifact_metadata(evaluation: FactorEvaluation) -> dict[str, object]:
        return {
            "schema_version": 1,
            "mode": "live",
            "evaluation_id": evaluation.id,
            "factor_version_id": evaluation.factor_version_id,
            "context_snapshot_id": evaluation.context_snapshot_id,
            "data_manifest_checksum": evaluation.data_manifest_checksum,
            "judge_policy_version": evaluation.judge_policy_version,
            "verdict": evaluation.verdict,
            "created_at": evaluation.created_at.isoformat(),
        }


__all__ = [
    "AgentTrialCompletion",
    "AgentTrialLedger",
    "AgentTrialProposal",
    "AgentTrialReservation",
    "AgentTrialState",
    "AutoQuantContinuationBoundary",
    "AutoQuantContinuationSession",
    "CandidateLockResult",
    "DevelopmentFactorEvaluation",
    "FactorFamilyTrial",
    "FactorResearchService",
]
