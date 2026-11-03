from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from us_stock_quant.application.research_execution import assert_execution_authority
from us_stock_quant.domain.factor_discovery import public_evidence_ten_v1
from us_stock_quant.domain.research_protocol import (
    FactorRecipe,
    StrategyFactor,
    StrategyRecipe,
    StrategyVersion,
    canonical_factor_id,
    canonical_strategy_content_checksum,
    canonical_strategy_id,
)
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    ActiveStrategyORM,
    AgentTrialAttemptCompletionORM,
    AgentTrialAttemptORM,
    AgentTrialProposalORM,
    FactorCandidateLockCompletionORM,
    FactorCandidateLockORM,
    FactorDevelopmentEvaluationORM,
    FactorDiscoveryBatchORM,
    FactorDiscoveryCandidateORM,
    FactorDiscoveryEventORM,
    FactorEvaluationORM,
    FactorJudgeAttemptCompletionORM,
    FactorVersionORM,
    QuantResearchRunORM,
    ResearchContextSnapshotORM,
    StrategyVersionFactorORM,
    StrategyVersionORM,
)
from us_stock_quant.infrastructure.research_artifacts import ResearchArtifactStore
from us_stock_quant.infrastructure.research_repositories import (
    ResearchUnitOfWork,
    StrategyVersionFactorRecord,
    StrategyVersionRecord,
)

ALLOWED_PROPOSAL_KEYS = frozenset(
    {"factor_recipes", "factor_weights", "target_size", "rebalance_rule", "conclusion"}
)
_FACTOR_RECIPE_KEYS = frozenset(
    {
        "name",
        "family",
        "source_dependencies",
        "expression",
        "observation_policy",
        "expected_direction",
        "primary_horizon",
        "parent_factor_version_id",
    }
)
_REBALANCE_RULES = frozenset({"weekly", "biweekly", "monthly"})


def _invalid() -> ValueError:
    return ValueError("invalid Agent strategy proposal")


def _strict_text(value: object, *, maximum: int) -> str:
    if type(value) is not str:
        raise _invalid()
    normalized = " ".join(value.split())
    if not normalized or len(normalized) > maximum:
        raise _invalid()
    return normalized


@dataclass(frozen=True, slots=True)
class AgentStrategyProposal:
    factor_recipes: tuple[FactorRecipe, ...]
    factor_weights: Mapping[str, float]
    target_size: int
    rebalance_rule: str
    conclusion: str

    def __post_init__(self) -> None:
        recipes = tuple(self.factor_recipes)
        if not recipes or any(not isinstance(item, FactorRecipe) for item in recipes):
            raise _invalid()
        ids = tuple(canonical_factor_id(item) for item in recipes)
        if len(ids) != len(set(ids)):
            raise _invalid()
        weights = dict(self.factor_weights)
        if set(weights) != set(ids):
            raise _invalid()
        normalized: dict[str, float] = {}
        for factor_id, weight in weights.items():
            if (
                type(factor_id) is not str
                or type(weight) not in {int, float}
                or not math.isfinite(float(weight))
                or not 0 < float(weight) <= 1
            ):
                raise _invalid()
            normalized[factor_id] = float(weight)
        if not math.isclose(sum(normalized.values()), 1.0, rel_tol=0.0, abs_tol=1e-9):
            raise _invalid()
        if type(self.target_size) is not int or not 5 <= self.target_size <= 40:
            raise _invalid()
        if self.rebalance_rule not in _REBALANCE_RULES:
            raise _invalid()
        conclusion = _strict_text(self.conclusion, maximum=4000)
        object.__setattr__(self, "factor_recipes", recipes)
        object.__setattr__(self, "factor_weights", MappingProxyType(normalized))
        object.__setattr__(self, "conclusion", conclusion)

    def to_json(self) -> dict[str, object]:
        return {
            "factor_recipes": [item.to_json() for item in self.factor_recipes],
            "factor_weights": dict(self.factor_weights),
            "target_size": self.target_size,
            "rebalance_rule": self.rebalance_rule,
            "conclusion": self.conclusion,
        }


def decode_agent_proposal(value: object) -> AgentStrategyProposal:
    try:
        if not isinstance(value, Mapping) or set(value) != ALLOWED_PROPOSAL_KEYS:
            raise _invalid()
        raw_recipes = value["factor_recipes"]
        raw_weights = value["factor_weights"]
        if (
            not isinstance(raw_recipes, (tuple, list))
            or not raw_recipes
            or len(raw_recipes) > 32
            or not isinstance(raw_weights, Mapping)
        ):
            raise _invalid()
        recipes: list[FactorRecipe] = []
        for item in raw_recipes:
            if not isinstance(item, Mapping) or set(item) != _FACTOR_RECIPE_KEYS:
                raise _invalid()
            recipes.append(FactorRecipe.from_json(item))
        return AgentStrategyProposal(
            factor_recipes=tuple(recipes),
            factor_weights=raw_weights,  # type: ignore[arg-type]
            target_size=value["target_size"],  # type: ignore[arg-type]
            rebalance_rule=value["rebalance_rule"],  # type: ignore[arg-type]
            conclusion=value["conclusion"],  # type: ignore[arg-type]
        )
    except (KeyError, TypeError, ValueError):
        raise _invalid() from None


class StrategyCatalog(Protocol):
    def require_parent(self, version_id: str) -> None: ...

    def require_qualified_factor(
        self,
        version_id: str,
        *,
        run_id: str,
        proposal_checksum: str,
        parent_version_id: str,
    ): ...  # type: ignore[no-untyped-def]

    def save(
        self,
        version: StrategyVersion,
        factors: Sequence[StrategyVersionFactorRecord],
    ) -> None: ...

    def require_discovery_blend(
        self,
        *,
        batch_id: str,
        run_id: str,
        parent_version_id: str,
        factor_version_ids: tuple[str, ...],
        evaluation_ids: tuple[str, ...],
        weights: Mapping[str, float],
    ): ...  # type: ignore[no-untyped-def]


class CandidateLockAuthorityValidator:
    def __init__(self, database: Database, artifact_store: ResearchArtifactStore) -> None:
        self.database = database
        self.artifact_store = artifact_store

    @staticmethod
    def _db_time(value: datetime) -> datetime:
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)

    def validate(
        self,
        *,
        run_id: str,
        parent_version_id: str,
        proposal: AgentStrategyProposal,
        proposal_checksum: str,
    ) -> dict[str, object]:
        exact_proposal = proposal.to_json()
        factor_ids = tuple(canonical_factor_id(item) for item in proposal.factor_recipes)
        try:
            with self.database.session_factory() as session:
                run = session.get(QuantResearchRunORM, run_id)
                if run is None or run.mode != "live" or run.state != "running":
                    raise ValueError
                assert_execution_authority(run)
                context = (
                    None
                    if run.context_id is None
                    else session.get(ResearchContextSnapshotORM, run.context_id)
                )
                if (
                    context is None
                    or context.run_id != run_id
                    or context.manifest_json.get("mode") != "live"
                    or context.manifest_json.get("strategy_id") != parent_version_id
                ):
                    raise ValueError
                lock = session.scalar(
                    select(FactorCandidateLockORM).where(FactorCandidateLockORM.run_id == run_id)
                )
                if lock is None:
                    raise ValueError
                lock_payload = {
                    "authority": "northstar-factor-candidate-lock-v1",
                    "run_id": run_id,
                    "context_snapshot_id": context.id,
                    "context_checksum": context.checksum,
                    "generation": lock.generation,
                    "proposal_checksum": proposal_checksum,
                    "proposal": exact_proposal,
                    "factor_version_ids": list(factor_ids),
                }
                expected_lock_checksum = canonical_checksum(lock_payload)
                expected_lock_id = canonical_checksum({"candidate_lock": expected_lock_checksum})
                if (
                    type(lock.generation) is not int
                    or lock.generation < 1
                    or lock.id != expected_lock_id
                    or lock.context_snapshot_id != context.id
                    or lock.context_checksum != context.checksum
                    or lock.proposal_checksum != proposal_checksum
                    or lock.proposal_json != exact_proposal
                    or tuple(lock.factor_version_ids_json) != factor_ids
                    or lock.lock_checksum != expected_lock_checksum
                ):
                    raise ValueError
                attempt = session.scalar(
                    select(AgentTrialAttemptORM).where(
                        AgentTrialAttemptORM.run_id == run_id,
                        AgentTrialAttemptORM.context_snapshot_id == context.id,
                        AgentTrialAttemptORM.sequence == lock.generation,
                    )
                )
                if attempt is None:
                    raise ValueError
                reservation_payload = {
                    "authority": "northstar-agent-trial-v1",
                    "attempt_id": attempt.id,
                    "run_id": run_id,
                    "context_snapshot_id": context.id,
                    "sequence": lock.generation,
                }
                expected_attempt_id = canonical_checksum(
                    {
                        "authority": "northstar-agent-trial-v1",
                        "run_id": run_id,
                        "context_snapshot_id": context.id,
                        "sequence": lock.generation,
                    }
                )
                if (
                    attempt.id != expected_attempt_id
                    or attempt.reservation_checksum != canonical_checksum(reservation_payload)
                ):
                    raise ValueError
                stored_proposal = session.get(AgentTrialProposalORM, attempt.id)
                trial_completion = session.get(AgentTrialAttemptCompletionORM, attempt.id)
                if (
                    stored_proposal is None
                    or stored_proposal.proposal_json != exact_proposal
                    or stored_proposal.proposal_checksum != proposal_checksum
                    or trial_completion is None
                    or trial_completion.verdict != "KEEP"
                    or trial_completion.safe_error_code is not None
                ):
                    raise ValueError
                trial_evaluation_checksum = canonical_checksum(
                    {
                        "attempt_id": attempt.id,
                        "proposal_checksum": proposal_checksum,
                        "verdict": "KEEP",
                        "safe_error_code": None,
                    }
                )
                trial_completion_checksum = canonical_checksum(
                    {
                        "authority": "northstar-agent-trial-completion-v1",
                        "attempt_id": attempt.id,
                        "reservation_checksum": attempt.reservation_checksum,
                        "sequence": attempt.sequence,
                        "proposal_checksum": proposal_checksum,
                        "verdict": "KEEP",
                        "safe_error_code": None,
                        "evaluation_checksum": trial_evaluation_checksum,
                    }
                )
                if (
                    trial_completion.evaluation_checksum != trial_evaluation_checksum
                    or trial_completion.completion_checksum != trial_completion_checksum
                ):
                    raise ValueError
                for factor_id, recipe in zip(factor_ids, proposal.factor_recipes, strict=True):
                    factor = session.get(FactorVersionORM, factor_id)
                    if factor is None:
                        raise ValueError
                    code_checksum = canonical_checksum(
                        {"compiler": "bounded-factor-expression-v1", "recipe": recipe.to_json()}
                    )
                    if (
                        factor.id != canonical_factor_id(recipe)
                        or factor.code_checksum != code_checksum
                    ):
                        raise ValueError
                    development = session.scalar(
                        select(FactorDevelopmentEvaluationORM).where(
                            FactorDevelopmentEvaluationORM.factor_version_id == factor_id,
                            FactorDevelopmentEvaluationORM.context_snapshot_id == context.id,
                            FactorDevelopmentEvaluationORM.run_id == run_id,
                            FactorDevelopmentEvaluationORM.agent_attempt_id == attempt.id,
                        )
                    )
                    if development is None:
                        raise ValueError
                    development_payload = {
                        "id": development.id,
                        "factor_version_id": factor_id,
                        "context_snapshot_id": context.id,
                        "run_id": run_id,
                        "agent_attempt_id": attempt.id,
                        "protocol": "development",
                        "data_manifest_checksum": development.data_manifest_checksum,
                        "metrics": development.metrics_json,
                        "created_at": self._db_time(development.created_at),
                    }
                    expected_development_id = canonical_checksum(
                        {
                            "protocol": "development",
                            "factor_version_id": factor_id,
                            "context_snapshot_id": context.id,
                            "agent_attempt_id": attempt.id,
                        }
                    )
                    if (
                        development.id != expected_development_id
                        or development.protocol != "development"
                        or development.checksum != canonical_checksum(development_payload)
                    ):
                        raise ValueError
                lock_completion = session.get(FactorCandidateLockCompletionORM, lock.id)
                if lock_completion is None:
                    raise ValueError
                evaluation_ids = tuple(lock_completion.evaluation_ids_json)
                completion_checksum = canonical_checksum(
                    {
                        "lock_id": lock.id,
                        "lock_checksum": lock.lock_checksum,
                        "evaluation_ids": list(evaluation_ids),
                    }
                )
                if (
                    len(evaluation_ids) != len(factor_ids)
                    or lock_completion.completion_checksum != completion_checksum
                ):
                    raise ValueError
            evaluations: dict[str, object] = {}
            with ResearchUnitOfWork(self.database) as unit:
                for factor_id, evaluation_id in zip(factor_ids, evaluation_ids, strict=True):
                    version = unit.factors.get_version(factor_id)
                    evaluation = unit.factors.get_evaluation(evaluation_id)
                    if (
                        version is None
                        or version.to_domain().recipe
                        != proposal.factor_recipes[factor_ids.index(factor_id)]
                        or evaluation is None
                        or evaluation.factor_version_id != factor_id
                        or evaluation.context_snapshot_id != context.id
                        or evaluation.verdict != "qualified"
                    ):
                        raise ValueError
                    evaluations[factor_id] = evaluation
            for factor_id in factor_ids:
                evaluation = evaluations[factor_id]
                self.artifact_store.read_evaluation(
                    evaluation.id,  # type: ignore[attr-defined]
                    expected_manifest=evaluation.artifacts_manifest_json,  # type: ignore[attr-defined]
                    expected_metadata={
                        "schema_version": 1,
                        "mode": "live",
                        "evaluation_id": evaluation.id,  # type: ignore[attr-defined]
                        "factor_version_id": evaluation.factor_version_id,  # type: ignore[attr-defined]
                        "context_snapshot_id": evaluation.context_snapshot_id,  # type: ignore[attr-defined]
                        "data_manifest_checksum": evaluation.data_manifest_checksum,  # type: ignore[attr-defined]
                        "judge_policy_version": evaluation.judge_policy_version,  # type: ignore[attr-defined]
                        "verdict": evaluation.verdict,  # type: ignore[attr-defined]
                        "created_at": evaluation.created_at.isoformat(),  # type: ignore[attr-defined]
                    },
                )
            return {"factor_ids": factor_ids, "evaluations": evaluations}
        except (KeyError, TypeError, ValueError):
            raise ValueError("candidate lock authority is invalid") from None


class _DatabaseStrategyCatalog:
    def __init__(self, database: Database, artifact_store: ResearchArtifactStore) -> None:
        self.database = database
        self.artifact_store = artifact_store
        self.validator = CandidateLockAuthorityValidator(database, artifact_store)

    @staticmethod
    def _db_time(value: datetime) -> datetime:
        """Restore UTC lost when SQLite round-trips timezone-aware timestamps."""

        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)

    def require_parent(self, version_id: str) -> None:
        with ResearchUnitOfWork(self.database) as unit:
            if unit.strategies.get_detail(version_id) is None:
                raise ValueError("parent strategy version is unavailable")

    def require_qualified_factor(  # type: ignore[no-untyped-def]
        self,
        version_id: str,
        *,
        run_id: str,
        proposal_checksum: str,
        parent_version_id: str,
    ):
        decoded = decode_agent_proposal(self._proposal_for(run_id, proposal_checksum))
        authority = self.validator.validate(
            run_id=run_id,
            parent_version_id=parent_version_id,
            proposal=decoded,
            proposal_checksum=proposal_checksum,
        )
        if version_id not in authority["factor_ids"]:
            raise ValueError("candidate lock authority is invalid")
        with ResearchUnitOfWork(self.database) as unit:
            detail = unit.factors.get_detail(version_id)
        if detail is None:
            raise ValueError("candidate lock authority is invalid")
        return detail.domain

    def require_discovery_blend(
        self,
        *,
        batch_id: str,
        run_id: str,
        parent_version_id: str,
        factor_version_ids: tuple[str, ...],
        evaluation_ids: tuple[str, ...],
        weights: Mapping[str, float],
    ):  # type: ignore[no-untyped-def]
        """Verify the immutable ten-candidate batch before strategy compilation."""

        try:
            template = public_evidence_ten_v1()
            with self.database.session_factory() as session:
                batch = session.get(FactorDiscoveryBatchORM, batch_id)
                run = session.get(QuantResearchRunORM, run_id)
                active = session.get(ActiveStrategyORM, "live")
                if batch is None or run is None or active is None:
                    raise ValueError
                context = session.get(ResearchContextSnapshotORM, batch.context_snapshot_id)
                candidates = tuple(
                    session.scalars(
                        select(FactorDiscoveryCandidateORM)
                        .where(FactorDiscoveryCandidateORM.batch_id == batch_id)
                        .order_by(FactorDiscoveryCandidateORM.sequence)
                    ).all()
                )
                events = tuple(
                    session.scalars(
                        select(FactorDiscoveryEventORM)
                        .where(FactorDiscoveryEventORM.batch_id == batch_id)
                        .order_by(FactorDiscoveryEventORM.sequence)
                    ).all()
                )
                if (
                    batch.template_id != template.id
                    or batch.template_checksum != template.checksum
                    or batch.preregistered_trial_count != 10
                    or len(candidates) != 10
                    or context is None
                    or context.run_id != run_id
                    or run.mode != "live"
                    or run.state != "running"
                    or run.context_id != context.id
                    or context.manifest_json.get("mode") != "live"
                    or context.manifest_json.get("strategy_id") != parent_version_id
                    or active.strategy_version_id != parent_version_id
                ):
                    raise ValueError
                assert_execution_authority(run)
                previous: str | None = None
                projected: dict[str, tuple[str, dict[str, object]]] = {}
                blend_payload: dict[str, object] | None = None
                for sequence, event in enumerate(events, start=1):
                    body = {
                        "batch_id": batch_id,
                        "candidate_id": event.candidate_id,
                        "sequence": sequence,
                        "event_type": event.event_type,
                        "from_state": event.from_state,
                        "to_state": event.to_state,
                        "payload": event.payload_json,
                        "previous_checksum": previous,
                    }
                    if (
                        event.sequence != sequence
                        or event.previous_checksum != previous
                        or event.checksum != canonical_checksum(body)
                    ):
                        raise ValueError
                    previous = event.checksum
                    if event.candidate_id is not None:
                        prior_payload = projected.get(event.candidate_id, ("", {}))[1]
                        projected[event.candidate_id] = (
                            event.to_state,
                            {**prior_payload, **event.payload_json},
                        )
                    elif event.event_type == "blend_created":
                        blend_payload = dict(event.payload_json)
                if blend_payload is None or blend_payload.get("state") != "created":
                    raise ValueError
                if tuple(
                    blend_payload.get("included_factor_ids", ())
                ) != factor_version_ids or dict(blend_payload.get("weights", {})) != dict(weights):
                    raise ValueError
                source_evaluations = blend_payload.get("source_evaluations")
                if not isinstance(source_evaluations, dict):
                    raise ValueError
                expected_evaluations = tuple(
                    source_evaluations.get(item) for item in factor_version_ids
                )
                if expected_evaluations != evaluation_ids:
                    raise ValueError
                by_factor = {item.factor_version_id: item for item in candidates}
                if set(factor_version_ids) - set(by_factor):
                    raise ValueError
                rows: list[tuple[FactorEvaluationORM, FactorJudgeAttemptCompletionORM]] = []
                for factor_id, evaluation_id in zip(
                    factor_version_ids, evaluation_ids, strict=True
                ):
                    candidate = by_factor[factor_id]
                    state, evidence = projected.get(candidate.id, ("", {}))
                    evaluation = session.get(FactorEvaluationORM, evaluation_id)
                    completion = session.get(FactorJudgeAttemptCompletionORM, evaluation_id)
                    if (
                        state != "qualified"
                        or evidence.get("evaluation_id") != evaluation_id
                        or evaluation is None
                        or evaluation.factor_version_id != factor_id
                        or evaluation.context_snapshot_id != context.id
                        or evaluation.verdict != "qualified"
                        or completion is None
                        or completion.evaluation_id != evaluation_id
                        or completion.evaluation_checksum != evaluation.checksum
                    ):
                        raise ValueError
                    rows.append((evaluation, completion))
            versions = []
            with ResearchUnitOfWork(self.database) as unit:
                parent = unit.strategies.get_detail(parent_version_id)
                if parent is None:
                    raise ValueError
                for factor_id in factor_version_ids:
                    detail = unit.factors.get_detail(factor_id)
                    if detail is None:
                        raise ValueError
                    versions.append(detail.domain)
            for evaluation, _completion in rows:
                self.artifact_store.read_evaluation(
                    evaluation.id,
                    expected_manifest=evaluation.artifacts_manifest_json,
                    expected_metadata={
                        "schema_version": 1,
                        "mode": "live",
                        "evaluation_id": evaluation.id,
                        "factor_version_id": evaluation.factor_version_id,
                        "context_snapshot_id": evaluation.context_snapshot_id,
                        "data_manifest_checksum": evaluation.data_manifest_checksum,
                        "judge_policy_version": evaluation.judge_policy_version,
                        "verdict": evaluation.verdict,
                        "created_at": self._db_time(evaluation.created_at).isoformat(),
                    },
                )
            return tuple(versions), parent.domain.target_size
        except (KeyError, TypeError, ValueError):
            raise ValueError("factor discovery blend authority is invalid") from None

    def _proposal_for(self, run_id: str, proposal_checksum: str) -> object:
        with self.database.session_factory() as session:
            lock = session.scalar(
                select(FactorCandidateLockORM).where(FactorCandidateLockORM.run_id == run_id)
            )
            if lock is None or lock.proposal_checksum != proposal_checksum:
                raise ValueError("candidate lock authority is invalid")
            return lock.proposal_json

    def save(
        self,
        version: StrategyVersion,
        factors: Sequence[StrategyVersionFactorRecord],
    ) -> None:
        record = StrategyVersionRecord(
            id=version.id,
            parent_version_id=version.parent_version_id,
            target_size=version.recipe.target_size,
            rebalance_rule=version.recipe.rebalance_rule,
            hard_risk_policy_id=version.recipe.hard_risk_policy_id,
            created_by_run_id=version.created_by_run_id,
            content_checksum=version.content_checksum,
            created_at=version.created_at,
        )
        ordered = tuple(sorted(factors, key=lambda item: item.factor_version_id))
        engine = self.database.engine
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            session = Session(bind=connection, expire_on_commit=False)
            try:
                run = (
                    None
                    if version.created_by_run_id is None
                    else session.get(QuantResearchRunORM, version.created_by_run_id)
                )
                if run is None or run.mode != "live" or run.state != "running":
                    raise ValueError("strategy creator must be an active LIVE research run")
                assert_execution_authority(run)
                existing = session.get(StrategyVersionORM, record.id)
                if existing is None:
                    session.add(
                        StrategyVersionORM(
                            id=record.id,
                            parent_version_id=record.parent_version_id,
                            target_size=record.target_size,
                            rebalance_rule=record.rebalance_rule,
                            hard_risk_policy_id=record.hard_risk_policy_id,
                            created_by_run_id=record.created_by_run_id,
                            content_checksum=record.content_checksum,
                            created_at=record.created_at,
                        )
                    )
                    session.flush()
                    for item in ordered:
                        if item.strategy_version_id != record.id:
                            raise ValueError("strategy factor does not match its version")
                        session.add(
                            StrategyVersionFactorORM(
                                strategy_version_id=item.strategy_version_id,
                                factor_version_id=item.factor_version_id,
                                weight=item.weight,
                                direction=item.direction,
                                transform_json=dict(item.transform_json),
                                missing_policy_json=dict(item.missing_policy_json),
                            )
                        )
                    session.flush()
                else:
                    stored_version = (
                        existing.parent_version_id,
                        existing.target_size,
                        existing.rebalance_rule,
                        existing.hard_risk_policy_id,
                        existing.content_checksum,
                    )
                    incoming_version = (
                        record.parent_version_id,
                        record.target_size,
                        record.rebalance_rule,
                        record.hard_risk_policy_id,
                        record.content_checksum,
                    )
                    stored_factors = tuple(
                        (
                            item.strategy_version_id,
                            item.factor_version_id,
                            item.weight,
                            item.direction,
                            item.transform_json,
                            item.missing_policy_json,
                        )
                        for item in session.scalars(
                            select(StrategyVersionFactorORM)
                            .where(StrategyVersionFactorORM.strategy_version_id == record.id)
                            .order_by(StrategyVersionFactorORM.factor_version_id)
                        ).all()
                    )
                    incoming_factors = tuple(
                        (
                            item.strategy_version_id,
                            item.factor_version_id,
                            item.weight,
                            item.direction,
                            dict(item.transform_json),
                            dict(item.missing_policy_json),
                        )
                        for item in ordered
                    )
                    if stored_version != incoming_version or stored_factors != incoming_factors:
                        raise ValueError("immutable strategy version conflict")
                connection.exec_driver_sql("COMMIT")
            except BaseException:
                if connection.in_transaction():
                    connection.exec_driver_sql("ROLLBACK")
                raise
            finally:
                session.close()


class StrategyCompiler:
    def __init__(
        self,
        catalog: StrategyCatalog | Database,
        *,
        artifact_store: ResearchArtifactStore | None = None,
        clock=lambda: datetime.now(UTC),  # type: ignore[no-untyped-def]
    ) -> None:
        if isinstance(catalog, Database):
            if artifact_store is None:
                raise ValueError("strategy compiler requires the verified artifact store")
            self.catalog: StrategyCatalog = _DatabaseStrategyCatalog(catalog, artifact_store)
        else:
            self.catalog = catalog
        self.clock = clock

    def compile(
        self,
        parent_version_id: str,
        proposal: object,
        run_id: str,
    ) -> StrategyVersion:
        if type(parent_version_id) is not str or not parent_version_id.strip():
            raise ValueError("parent strategy version is required")
        if type(run_id) is not str or not run_id.strip():
            raise ValueError("research run id is required")
        decoded = decode_agent_proposal(proposal)
        proposal_checksum = canonical_checksum(decoded.to_json())
        self.catalog.require_parent(parent_version_id)
        factors: list[StrategyFactor] = []
        for proposed_recipe in decoded.factor_recipes:
            factor_id = canonical_factor_id(proposed_recipe)
            qualified = self.catalog.require_qualified_factor(
                factor_id,
                run_id=run_id,
                proposal_checksum=proposal_checksum,
                parent_version_id=parent_version_id,
            )
            if qualified.recipe != proposed_recipe:
                raise ValueError("qualified factor recipe identity changed")
            factors.append(
                StrategyFactor(
                    factor_id,
                    decoded.factor_weights[factor_id],
                    proposed_recipe.expected_direction,
                )
            )
        recipe = StrategyRecipe.create(
            factors=tuple(factors),
            target_size=decoded.target_size,
            rebalance_rule=decoded.rebalance_rule,
            hard_risk_policy_id="northstar-hard-risk-v1",
        )
        version_id = canonical_strategy_id(parent_version_id, recipe)
        version = StrategyVersion(
            id=version_id,
            parent_version_id=parent_version_id,
            recipe=recipe,
            created_by_run_id=run_id,
            content_checksum=canonical_strategy_content_checksum(recipe),
            created_at=self.clock(),
        )
        records = tuple(
            StrategyVersionFactorRecord(
                id=None,
                strategy_version_id=version_id,
                factor_version_id=item.factor_version_id,
                weight=item.weight,
                direction=item.direction,
                transform_json={"operator": "identity"},
                missing_policy_json={"missing": None},
            )
            for item in recipe.factors
        )
        self.catalog.save(version, records)
        return version

    def compile_discovery(
        self,
        *,
        parent_version_id: str,
        batch_id: str,
        run_id: str,
        factor_version_ids: tuple[str, ...],
        evaluation_ids: tuple[str, ...],
        weights: Mapping[str, float],
    ) -> StrategyVersion:
        """Compile a preregistered discovery blend without outcome weight search."""

        factor_ids = tuple(factor_version_ids)
        evaluation_ids = tuple(evaluation_ids)
        normalized_weights = {key: float(value) for key, value in weights.items()}
        if (
            not parent_version_id
            or not batch_id
            or not run_id
            or len(factor_ids) < 3
            or len(factor_ids) != len(set(factor_ids))
            or len(evaluation_ids) != len(factor_ids)
            or set(normalized_weights) != set(factor_ids)
            or any(not math.isfinite(value) or value <= 0 for value in normalized_weights.values())
            or not math.isclose(sum(normalized_weights.values()), 1.0, abs_tol=1e-9)
        ):
            raise ValueError("factor discovery blend authority is invalid")
        versions, target_size = self.catalog.require_discovery_blend(
            batch_id=batch_id,
            run_id=run_id,
            parent_version_id=parent_version_id,
            factor_version_ids=factor_ids,
            evaluation_ids=evaluation_ids,
            weights=normalized_weights,
        )
        recipes = tuple(item.recipe for item in versions)
        if (
            tuple(canonical_factor_id(item) for item in recipes) != factor_ids
            or type(target_size) is not int
            or not 5 <= target_size <= 40
        ):
            raise ValueError("factor discovery blend authority is invalid")
        recipe = StrategyRecipe.create(
            factors=tuple(
                StrategyFactor(
                    factor_id,
                    normalized_weights[factor_id],
                    factor_recipe.expected_direction,
                )
                for factor_id, factor_recipe in zip(factor_ids, recipes, strict=True)
            ),
            target_size=target_size,
            rebalance_rule="biweekly",
            hard_risk_policy_id="northstar-hard-risk-v1",
        )
        version_id = canonical_strategy_id(parent_version_id, recipe)
        version = StrategyVersion(
            id=version_id,
            parent_version_id=parent_version_id,
            recipe=recipe,
            created_by_run_id=run_id,
            content_checksum=canonical_strategy_content_checksum(recipe),
            created_at=self.clock(),
        )
        self.catalog.save(
            version,
            tuple(
                StrategyVersionFactorRecord(
                    id=None,
                    strategy_version_id=version_id,
                    factor_version_id=item.factor_version_id,
                    weight=item.weight,
                    direction=item.direction,
                    transform_json={"operator": "identity"},
                    missing_policy_json={"missing": None},
                )
                for item in recipe.factors
            ),
        )
        return version


__all__ = [
    "ALLOWED_PROPOSAL_KEYS",
    "AgentStrategyProposal",
    "StrategyCompiler",
    "decode_agent_proposal",
]
