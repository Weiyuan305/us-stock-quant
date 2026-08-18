"""Fixed, LIVE-only strategy-promotion backtest orchestration.

The module owns the immutable scenario registry and gate boundaries.  It is an
offline research boundary: it has no broker, order-submission, or provider
network capability.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from statistics import NormalDist
from typing import Literal, Protocol
from uuid import uuid4

import numpy as np
import pandas as pd
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from us_stock_quant.application.strategy_compiler import decode_agent_proposal
from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.factor_judge import (
    WalkForwardFold,
    evaluate_expression,
    purged_walk_forward,
)
from us_stock_quant.domain.research_protocol import (
    FACTOR_PROMOTION_V1,
    StrategyFactor,
    StrategyRecipe,
    canonical_factor_id,
    canonical_strategy_content_checksum,
    canonical_strategy_id,
)
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.domain.strategy_backtest import (
    ExecutionScenario,
    PortfolioBacktester,
    PortfolioBacktestEvidenceBundle,
    SimulationBounds,
    StrategyBacktestResult,
)
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    AgentTrialAttemptCompletionORM,
    AgentTrialAttemptORM,
    AgentTrialProposalORM,
    BacktestEquityORM,
    BacktestORM,
    BacktestRejectionORM,
    BacktestScenarioORM,
    BacktestScenarioPartitionORM,
    BacktestTradeORM,
    FactorCandidateLockCompletionORM,
    FactorCandidateLockORM,
    QuantResearchRunORM,
    ResearchContextSnapshotORM,
)
from us_stock_quant.infrastructure.research_artifacts import ResearchArtifactStore
from us_stock_quant.infrastructure.research_repositories import (
    BacktestRejectionRecord,
    BacktestScenarioRecord,
    ResearchUnitOfWork,
    StrategyBacktestTrialCompletionRecord,
    StrategyBacktestTrialRecord,
)

GateState = Literal["passed", "failed"]
ExecutionKind = Literal["next_open", "next_vwap", "delayed_open"]
RunStatus = Literal["completed", "failed"]
ScenarioStatus = Literal["completed", "unavailable"]


@dataclass(frozen=True, slots=True)
class ScenarioSpec:
    code: str
    execution: ExecutionKind
    cost_bps: float
    delay_sessions: int


PROMOTION_SCENARIOS = (
    ScenarioSpec("base_open", "next_open", 15.0, 0),
    ScenarioSpec("cost_30", "next_open", 30.0, 0),
    ScenarioSpec("cost_50", "next_open", 50.0, 0),
    ScenarioSpec("next_vwap", "next_vwap", 15.0, 0),
    ScenarioSpec("delay_one_session", "delayed_open", 15.0, 1),
)

_METRIC_FIELDS = (
    "holdout_sharpe",
    "holdout_sharpe_gain",
    "holdout_net_return_gain",
    "drawdown_degradation",
    "better_fold_ratio",
    "cost_30bps_ir",
    "stress_holdout_return",
    "delayed_excess_return",
    "breakeven_cost_multiple",
    "maximum_adv_participation",
    "deflated_sharpe_probability",
)


@dataclass(frozen=True, slots=True)
class StrategyPromotionMetrics:
    holdout_sharpe: float | None
    holdout_sharpe_gain: float | None
    holdout_net_return_gain: float | None
    drawdown_degradation: float | None
    better_fold_ratio: float | None
    cost_30bps_ir: float | None
    stress_holdout_return: float | None
    delayed_excess_return: float | None
    breakeven_cost_multiple: float | None
    maximum_adv_participation: float | None
    portfolio_valid: int | None
    deflated_sharpe_probability: float | None

    def __post_init__(self) -> None:
        for field in _METRIC_FIELDS:
            value = getattr(self, field)
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{field} must be finite or null")
            if not math.isfinite(float(value)):
                raise ValueError(f"{field} must be finite or null")
            object.__setattr__(self, field, float(value))
        if self.portfolio_valid is not None and (
            type(self.portfolio_valid) is not int or self.portfolio_valid not in {0, 1}
        ):
            raise ValueError("portfolio_valid must be zero, one, or null")

    def to_json(self) -> dict[str, float | int | None]:
        return {field: getattr(self, field) for field in self.__dataclass_fields__}


@dataclass(frozen=True, slots=True)
class StrategyDsrEvidence:
    formula: str
    fold_sharpes: tuple[float, ...]
    trial_count: int
    mean_sharpe: float
    dispersion: float
    standard_error: float
    penalty: float
    probability: float

    def to_json(self) -> dict[str, object]:
        return {
            "formula": self.formula,
            "fold_sharpes": list(self.fold_sharpes),
            "trial_count": self.trial_count,
            "mean_sharpe": self.mean_sharpe,
            "dispersion": self.dispersion,
            "standard_error": self.standard_error,
            "penalty": self.penalty,
            "probability": self.probability,
        }


def _deflated_strategy_sharpe(
    fold_sharpes: Sequence[float], *, trial_count: int
) -> StrategyDsrEvidence:
    values = tuple(float(value) for value in fold_sharpes)
    if (
        len(values) < 2
        or any(not math.isfinite(value) for value in values)
        or type(trial_count) is not int
        or trial_count < 1
    ):
        raise ValueError("strategy DSR requires finite folds and a durable positive trial count")
    mean = float(np.mean(values))
    dispersion = float(np.std(values, ddof=1))
    effective_dispersion = max(dispersion, 0.25)
    standard_error = effective_dispersion / math.sqrt(len(values))
    penalty = (
        0.0
        if trial_count == 1
        else effective_dispersion * math.sqrt(2.0 * math.log(float(trial_count)))
    )
    z_score = (mean - penalty) / standard_error
    probability = float(NormalDist().cdf(z_score))
    return StrategyDsrEvidence(
        "strategy-dsr-v1",
        values,
        trial_count,
        mean,
        dispersion,
        standard_error,
        penalty,
        probability,
    )


@dataclass(frozen=True, slots=True)
class StrategyGate:
    code: str
    state: GateState
    actual: float | int | None
    threshold: float | int
    reason: str


@dataclass(frozen=True, slots=True, init=False)
class StrategyBacktestInputs:
    strategy_version_id: str
    run_id: str | None
    parent_version_id: str | None
    context_snapshot_id: str
    context_checksum: str
    source_snapshot_id: str
    strategy: StrategyRecipe
    factor_scores: pd.DataFrame
    formal_strategy_version_id: str
    formal_strategy_content_checksum: str
    formal_strategy: StrategyRecipe
    formal_factor_scores: pd.DataFrame
    formal_evidence_checksum: str
    development_sessions: tuple[date, ...]
    holdout_sessions: tuple[date, ...]
    folds: tuple[WalkForwardFold, ...]
    evaluation_ids: tuple[str, ...]
    deflated_sharpe_probability: float
    generation: int
    authority_checksum: str
    checksum: str

    def validate(self) -> None:
        if not isinstance(self.strategy, StrategyRecipe):
            raise ValueError("strategy backtest requires an immutable strategy recipe")
        for field in (
            "strategy_version_id",
            "context_snapshot_id",
            "source_snapshot_id",
            "formal_strategy_version_id",
        ):
            value = getattr(self, field)
            if type(value) is not str or not value or value != value.strip() or len(value) > 64:
                raise ValueError(f"{field} is invalid")
        for field in (
            "context_checksum",
            "formal_strategy_content_checksum",
            "formal_evidence_checksum",
            "authority_checksum",
            "checksum",
        ):
            value = getattr(self, field)
            if (
                type(value) is not str
                or len(value) != 64
                or any(character not in "0123456789abcdef" for character in value)
            ):
                raise ValueError(f"{field} is invalid")
        if self.parent_version_id is not None and (
            type(self.parent_version_id) is not str or not self.parent_version_id.strip()
        ):
            raise ValueError("parent strategy version id is invalid")
        if self.run_id is not None and (
            type(self.run_id) is not str or not self.run_id.strip() or len(self.run_id) > 64
        ):
            raise ValueError("strategy research run id is invalid")
        if type(self.generation) is not int or self.generation < 1:
            raise ValueError("strategy generation is invalid")
        probability = self.deflated_sharpe_probability
        if (
            isinstance(probability, bool)
            or not isinstance(probability, (int, float))
            or not math.isfinite(float(probability))
            or not 0 <= float(probability) <= 1
        ):
            raise ValueError("deflated Sharpe probability is invalid")
        if len(self.holdout_sessions) != FACTOR_PROMOTION_V1.holdout_sessions:
            raise ValueError("strategy backtest requires the exact final holdout")
        all_sessions = self.development_sessions + self.holdout_sessions
        if (
            not self.development_sessions
            or tuple(sorted(set(all_sessions))) != all_sessions
            or any(type(session) is not date for session in all_sessions)
        ):
            raise ValueError("strategy backtest sessions must be canonical")
        calendar = TradingCalendar()
        if not calendar.is_session(all_sessions[0]) or any(
            calendar.next_session(prior) != current
            for prior, current in zip(all_sessions, all_sessions[1:], strict=False)
        ):
            raise ValueError("strategy backtest requires a contiguous XNYS session axis")
        folds = tuple(self.folds)
        if len(folds) != 5 or any(not isinstance(fold, WalkForwardFold) for fold in folds):
            raise ValueError("strategy backtest requires five canonical walk-forward folds")
        validation_sessions = tuple(session for fold in folds for session in fold.validation)
        if len(validation_sessions) != len(set(validation_sessions)) or not set(
            validation_sessions
        ).issubset(self.development_sessions):
            raise ValueError("strategy walk-forward folds are invalid")
        factor_ids = tuple(factor.factor_version_id for factor in self.strategy.factors)
        if len(self.evaluation_ids) != len(factor_ids) or len(set(self.evaluation_ids)) != len(
            self.evaluation_ids
        ):
            raise ValueError("strategy evaluation authority is incomplete")
        formal_factor_ids = tuple(
            factor.factor_version_id for factor in self.formal_strategy.factors
        )
        if not isinstance(self.formal_strategy, StrategyRecipe):
            raise ValueError("formal strategy backtest requires an immutable strategy recipe")
        if canonical_strategy_content_checksum(self.formal_strategy) != (
            self.formal_strategy_content_checksum
        ):
            raise ValueError("formal strategy content checksum is stale")
        closes = {
            session: pd.Timestamp(calendar.session_close(session)) for session in all_sessions
        }
        for label, frame, required_factor_ids in (
            ("candidate", self.factor_scores, factor_ids),
            ("formal", self.formal_factor_scores, formal_factor_ids),
        ):
            required = {"session", "ticker", "available_at", *required_factor_ids}
            if (
                not isinstance(frame, pd.DataFrame)
                or set(frame.columns) != required
                or frame.empty
                or frame.duplicated(["session", "ticker"]).any()
            ):
                raise ValueError(f"{label} strategy factor score evidence is invalid")
            if tuple(sorted(frame["session"].unique())) != all_sessions:
                raise ValueError(
                    f"{label} strategy factor scores must cover the exact session axis"
                )
            if any(type(value) is not date for value in frame["session"]):
                raise ValueError(f"{label} strategy factor score sessions are invalid")
            available = pd.to_datetime(frame["available_at"], utc=True, errors="raise")
            if available.isna().any():
                raise ValueError(f"{label} strategy factor score availability is invalid")
            expected_available = pd.Series(
                (closes[session] for session in frame["session"]),
                index=frame.index,
                dtype="datetime64[ns, UTC]",
            )
            if not available.equals(expected_available):
                raise ValueError(
                    f"{label} strategy factor scores must use the exact XNYS session close"
                )
            for factor_id in required_factor_ids:
                values = pd.to_numeric(frame[factor_id], errors="coerce")
                if values.replace([np.inf, -np.inf], np.nan).isna().all():
                    raise ValueError(
                        f"{label} strategy factor scores cannot be entirely unavailable"
                    )
        if canonical_checksum(_inputs_payload(self, include_checksum=False)) != self.checksum:
            raise ValueError("strategy backtest input checksum is stale")


def _frame_identity(frame: pd.DataFrame) -> dict[str, object]:
    ordered = frame.sort_values(["session", "ticker"], kind="stable")
    records: list[dict[str, object]] = []
    for record in ordered.to_dict(orient="records"):
        values: dict[str, object] = {}
        for key, value in sorted(record.items()):
            if value is None or (not isinstance(value, (str, date, datetime)) and pd.isna(value)):
                values[key] = None
            elif isinstance(value, (date, datetime, pd.Timestamp)):
                values[key] = value.isoformat()
            elif isinstance(value, np.generic):
                values[key] = value.item()
            else:
                values[key] = value
        records.append(values)
    return {
        "columns": sorted(frame.columns),
        "dtypes": {column: str(frame[column].dtype) for column in sorted(frame.columns)},
        "records": records,
    }


def _fold_json(fold: WalkForwardFold, index: int) -> dict[str, object]:
    return {
        "id": f"walk-forward-{index + 1}",
        "train_sessions": [item.isoformat() for item in fold.train],
        "purged_sessions": [item.isoformat() for item in fold.purged],
        "validation_sessions": [item.isoformat() for item in fold.validation],
        "embargoed_sessions": [item.isoformat() for item in fold.embargoed],
        "coverage": 1.0,
    }


def _inputs_payload(value: StrategyBacktestInputs, *, include_checksum: bool) -> dict[str, object]:
    payload = {
        "schema_version": 1,
        "strategy_version_id": value.strategy_version_id,
        "run_id": value.run_id,
        "parent_version_id": value.parent_version_id,
        "context_snapshot_id": value.context_snapshot_id,
        "context_checksum": value.context_checksum,
        "source_snapshot_id": value.source_snapshot_id,
        "strategy": value.strategy.to_json(),
        "factor_scores": _frame_identity(value.factor_scores),
        "formal_strategy_version_id": value.formal_strategy_version_id,
        "formal_strategy_content_checksum": value.formal_strategy_content_checksum,
        "formal_strategy": value.formal_strategy.to_json(),
        "formal_factor_scores": _frame_identity(value.formal_factor_scores),
        "formal_evidence_checksum": value.formal_evidence_checksum,
        "development_sessions": [item.isoformat() for item in value.development_sessions],
        "holdout_sessions": [item.isoformat() for item in value.holdout_sessions],
        "folds": [_fold_json(fold, index) for index, fold in enumerate(value.folds)],
        "evaluation_ids": list(value.evaluation_ids),
        "deflated_sharpe_probability": value.deflated_sharpe_probability,
        "generation": value.generation,
        "authority_checksum": value.authority_checksum,
    }
    if include_checksum:
        payload["checksum"] = value.checksum
    return payload


def _strategy_backtest_inputs(
    *,
    strategy_version_id: str,
    parent_version_id: str | None,
    context_snapshot_id: str,
    context_checksum: str,
    source_snapshot_id: str,
    strategy: StrategyRecipe,
    factor_scores: pd.DataFrame,
    development_sessions: Sequence[date],
    holdout_sessions: Sequence[date],
    folds: Sequence[WalkForwardFold],
    evaluation_ids: Sequence[str],
    deflated_sharpe_probability: float,
    generation: int,
    authority_checksum: str,
    run_id: str | None = None,
    formal_strategy_version_id: str | None = None,
    formal_strategy_content_checksum: str | None = None,
    formal_strategy: StrategyRecipe | None = None,
    formal_factor_scores: pd.DataFrame | None = None,
    formal_evidence_checksum: str | None = None,
) -> StrategyBacktestInputs:
    resolved_formal_strategy = formal_strategy or strategy
    resolved_formal_id = formal_strategy_version_id or parent_version_id or strategy_version_id
    resolved_formal_content = formal_strategy_content_checksum or (
        canonical_strategy_content_checksum(resolved_formal_strategy)
    )
    resolved_formal_scores = factor_scores if formal_factor_scores is None else formal_factor_scores
    resolved_formal_evidence = formal_evidence_checksum or canonical_checksum(
        {
            "authority": "northstar-formal-strategy-evidence-v1",
            "strategy_version_id": resolved_formal_id,
            "strategy_content_checksum": resolved_formal_content,
            "factor_scores": _frame_identity(resolved_formal_scores),
        }
    )
    value = object.__new__(StrategyBacktestInputs)
    fields: dict[str, object] = {
        "strategy_version_id": strategy_version_id,
        "run_id": run_id,
        "parent_version_id": parent_version_id,
        "context_snapshot_id": context_snapshot_id,
        "context_checksum": context_checksum,
        "source_snapshot_id": source_snapshot_id,
        "strategy": strategy,
        "factor_scores": factor_scores.copy(deep=True),
        "formal_strategy_version_id": resolved_formal_id,
        "formal_strategy_content_checksum": resolved_formal_content,
        "formal_strategy": resolved_formal_strategy,
        "formal_factor_scores": resolved_formal_scores.copy(deep=True),
        "formal_evidence_checksum": resolved_formal_evidence,
        "development_sessions": tuple(development_sessions),
        "holdout_sessions": tuple(holdout_sessions),
        "folds": tuple(folds),
        "evaluation_ids": tuple(evaluation_ids),
        "deflated_sharpe_probability": float(deflated_sharpe_probability),
        "generation": generation,
        "authority_checksum": authority_checksum,
    }
    for field, field_value in fields.items():
        object.__setattr__(value, field, field_value)
    object.__setattr__(
        value, "checksum", canonical_checksum(_inputs_payload(value, include_checksum=False))
    )
    value.validate()
    return value


class StrategyBacktestInputAuthority(Protocol):
    def load(
        self, strategy_version_id: str, context_snapshot_id: str
    ) -> StrategyBacktestInputs: ...

    def verify(self, value: StrategyBacktestInputs) -> None: ...


class PortfolioEvidenceRepository(Protocol):
    def load(self, context_snapshot_id: str) -> PortfolioBacktestEvidenceBundle: ...


class FullPanelBuilder(Protocol):
    def build(self, factor_version_id: str, context_snapshot_id: str, *, agent_visible: bool): ...  # type: ignore[no-untyped-def]


class DatabaseStrategyBacktestInputAuthority:
    """Reconstructs a compiled strategy only from its durable Task 6 authority."""

    def __init__(
        self,
        database: Database,
        panel_builder: FullPanelBuilder,
        artifact_store: ResearchArtifactStore,
    ) -> None:
        self.database = database
        self.panel_builder = panel_builder
        self.artifact_store = artifact_store

    @staticmethod
    def _aware(value: datetime) -> datetime:
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)

    def load(self, strategy_version_id: str, context_snapshot_id: str) -> StrategyBacktestInputs:
        try:
            with ResearchUnitOfWork(self.database) as unit:
                detail = unit.strategies.get_detail(strategy_version_id)
            if detail is None or detail.version.created_by_run_id is None:
                raise ValueError
            run_id = detail.version.created_by_run_id
            with self.database.session_factory() as session:
                run = session.get(QuantResearchRunORM, run_id)
                context = session.get(ResearchContextSnapshotORM, context_snapshot_id)
                lock = session.scalar(
                    select(FactorCandidateLockORM).where(FactorCandidateLockORM.run_id == run_id)
                )
                if run is None or context is None or lock is None:
                    raise ValueError
                proposal = decode_agent_proposal(lock.proposal_json)
                factor_ids = tuple(canonical_factor_id(item) for item in proposal.factor_recipes)
                if (
                    run.mode != "live"
                    or run.state != "succeeded"
                    or run.formal_state != "completed"
                    or run.context_id != context_snapshot_id
                    or run.formal_strategy_version_id != strategy_version_id
                    or tuple(run.formal_factor_version_ids_json or ()) != factor_ids
                    or context.run_id != run_id
                    or context.manifest_json.get("mode") != "live"
                    or context.manifest_json.get("strategy_id") != detail.version.parent_version_id
                ):
                    raise ValueError
                manifest_identity = {
                    key: value
                    for key, value in context.manifest_json.items()
                    if key != "context_checksum"
                }
                source_snapshot_id = context.manifest_json.get("snapshot_id")
                formal_strategy_version_id = context.manifest_json.get("strategy_id")
                if (
                    context.manifest_json.get("context_checksum") != context.checksum
                    or canonical_checksum(manifest_identity) != context.checksum
                    or type(source_snapshot_id) is not str
                    or type(formal_strategy_version_id) is not str
                    or detail.version.parent_version_id != formal_strategy_version_id
                ):
                    raise ValueError
                proposal_checksum = canonical_checksum(proposal.to_json())
                lock_payload = {
                    "authority": "northstar-factor-candidate-lock-v1",
                    "run_id": run_id,
                    "context_snapshot_id": context_snapshot_id,
                    "context_checksum": context.checksum,
                    "generation": lock.generation,
                    "proposal_checksum": proposal_checksum,
                    "proposal": proposal.to_json(),
                    "factor_version_ids": list(factor_ids),
                }
                expected_lock_checksum = canonical_checksum(lock_payload)
                if (
                    lock.id != canonical_checksum({"candidate_lock": expected_lock_checksum})
                    or lock.context_snapshot_id != context_snapshot_id
                    or lock.context_checksum != context.checksum
                    or lock.proposal_checksum != proposal_checksum
                    or lock.proposal_json != proposal.to_json()
                    or tuple(lock.factor_version_ids_json) != factor_ids
                    or lock.lock_checksum != expected_lock_checksum
                ):
                    raise ValueError
                attempt = session.scalar(
                    select(AgentTrialAttemptORM).where(
                        AgentTrialAttemptORM.run_id == run_id,
                        AgentTrialAttemptORM.context_snapshot_id == context_snapshot_id,
                        AgentTrialAttemptORM.sequence == lock.generation,
                    )
                )
                if attempt is None:
                    raise ValueError
                attempt_proposal = session.get(AgentTrialProposalORM, attempt.id)
                attempt_completion = session.get(AgentTrialAttemptCompletionORM, attempt.id)
                attempt_id = canonical_checksum(
                    {
                        "authority": "northstar-agent-trial-v1",
                        "run_id": run_id,
                        "context_snapshot_id": context_snapshot_id,
                        "sequence": lock.generation,
                    }
                )
                reservation_checksum = canonical_checksum(
                    {
                        "authority": "northstar-agent-trial-v1",
                        "attempt_id": attempt_id,
                        "run_id": run_id,
                        "context_snapshot_id": context_snapshot_id,
                        "sequence": lock.generation,
                    }
                )
                trial_evaluation_checksum = canonical_checksum(
                    {
                        "attempt_id": attempt_id,
                        "proposal_checksum": proposal_checksum,
                        "verdict": "KEEP",
                        "safe_error_code": None,
                    }
                )
                trial_completion_checksum = canonical_checksum(
                    {
                        "authority": "northstar-agent-trial-completion-v1",
                        "attempt_id": attempt_id,
                        "reservation_checksum": reservation_checksum,
                        "sequence": lock.generation,
                        "proposal_checksum": proposal_checksum,
                        "verdict": "KEEP",
                        "safe_error_code": None,
                        "evaluation_checksum": trial_evaluation_checksum,
                    }
                )
                if (
                    attempt.id != attempt_id
                    or attempt.reservation_checksum != reservation_checksum
                    or attempt_proposal is None
                    or attempt_proposal.proposal_json != proposal.to_json()
                    or attempt_proposal.proposal_checksum != proposal_checksum
                    or attempt_completion is None
                    or attempt_completion.verdict != "KEEP"
                    or attempt_completion.safe_error_code is not None
                    or attempt_completion.evaluation_checksum != trial_evaluation_checksum
                    or attempt_completion.completion_checksum != trial_completion_checksum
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
                    or tuple(run.formal_evaluation_ids_json or ()) != evaluation_ids
                ):
                    raise ValueError
            proposal_by_id = {
                canonical_factor_id(recipe): recipe for recipe in proposal.factor_recipes
            }
            expected_recipe = StrategyRecipe.create(
                factors=tuple(
                    StrategyFactor(
                        factor_id,
                        proposal.factor_weights[factor_id],
                        proposal_by_id[factor_id].expected_direction,
                    )
                    for factor_id in factor_ids
                ),
                target_size=proposal.target_size,
                rebalance_rule=proposal.rebalance_rule,
                hard_risk_policy_id="northstar-hard-risk-v1",
            )
            if (
                detail.domain != expected_recipe
                or detail.version.id
                != canonical_strategy_id(detail.version.parent_version_id, expected_recipe)
                or detail.version.content_checksum
                != canonical_strategy_content_checksum(expected_recipe)
                or {item.factor_version_id for item in detail.domain.factors} != set(factor_ids)
            ):
                raise ValueError
            with ResearchUnitOfWork(self.database) as unit:
                formal_detail = unit.strategies.get_detail(formal_strategy_version_id)
            if formal_detail is None:
                raise ValueError
            formal_factor_ids = tuple(
                factor.factor_version_id for factor in formal_detail.domain.factors
            )
            formal_panels = []
            formal_factor_checksums: list[str] = []
            for factor_id in formal_factor_ids:
                with ResearchUnitOfWork(self.database) as unit:
                    factor_detail = unit.factors.get_detail(factor_id)
                if factor_detail is None:
                    raise ValueError
                panel = self.panel_builder.build(
                    factor_id, context_snapshot_id, agent_visible=False
                )
                formal_panels.append(panel)
                formal_factor_checksums.append(factor_detail.version.code_checksum)
            panels = []
            evaluations = []
            for factor_id, evaluation_id in zip(factor_ids, evaluation_ids, strict=True):
                with ResearchUnitOfWork(self.database) as unit:
                    evaluation = unit.factors.get_evaluation(evaluation_id)
                if (
                    evaluation is None
                    or evaluation.factor_version_id != factor_id
                    or evaluation.context_snapshot_id != context_snapshot_id
                    or evaluation.verdict != "qualified"
                ):
                    raise ValueError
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
                        "created_at": evaluation.created_at.isoformat(),
                    },
                )
                panel = self.panel_builder.build(
                    factor_id, context_snapshot_id, agent_visible=False
                )
                if panel.manifest_checksum != evaluation.data_manifest_checksum:
                    raise ValueError
                panels.append(panel)
                evaluations.append(evaluation)
            first = panels[0]
            development = tuple(first.development_sessions)
            holdout = tuple(first.holdout_sessions)
            if len(holdout) != FACTOR_PROMOTION_V1.holdout_sessions:
                raise ValueError
            keys = first.features[["session", "ticker", "decision_at"]].copy()
            keys = keys.rename(columns={"decision_at": "available_at"})
            score_frame = keys
            for factor_id, recipe, panel in zip(
                factor_ids, proposal.factor_recipes, panels, strict=True
            ):
                if (
                    tuple(panel.development_sessions) != development
                    or tuple(panel.holdout_sessions) != holdout
                ):
                    raise ValueError
                frame = panel.features[["session", "ticker"]].copy()
                frame[factor_id] = evaluate_expression(recipe.expression, panel.features)
                score_frame = score_frame.merge(
                    frame, on=["session", "ticker"], how="inner", validate="one_to_one"
                )
            all_sessions = development + holdout
            if tuple(sorted(score_frame["session"].unique())) != all_sessions:
                raise ValueError
            formal_first = formal_panels[0]
            formal_score_frame = formal_first.features[["session", "ticker", "decision_at"]].copy()
            formal_score_frame = formal_score_frame.rename(columns={"decision_at": "available_at"})
            formal_recipe_by_id = {
                factor.factor_version_id: factor for factor in formal_detail.domain.factors
            }
            for factor_id, panel in zip(formal_factor_ids, formal_panels, strict=True):
                if (
                    tuple(panel.development_sessions) != development
                    or tuple(panel.holdout_sessions) != holdout
                ):
                    raise ValueError
                with ResearchUnitOfWork(self.database) as unit:
                    factor_detail = unit.factors.get_detail(factor_id)
                if factor_detail is None:
                    raise ValueError
                frame = panel.features[["session", "ticker"]].copy()
                frame[factor_id] = evaluate_expression(
                    factor_detail.domain.recipe.expression,
                    panel.features,
                )
                formal_score_frame = formal_score_frame.merge(
                    frame,
                    on=["session", "ticker"],
                    how="inner",
                    validate="one_to_one",
                )
            if tuple(sorted(formal_score_frame["session"].unique())) != all_sessions:
                raise ValueError
            if set(formal_recipe_by_id) != set(formal_factor_ids):
                raise ValueError
            formal_evidence_checksum = canonical_checksum(
                {
                    "authority": "northstar-formal-strategy-evidence-v1",
                    "strategy_version_id": formal_strategy_version_id,
                    "strategy_content_checksum": formal_detail.version.content_checksum,
                    "factor_version_ids": list(formal_factor_ids),
                    "factor_code_checksums": formal_factor_checksums,
                    "panel_manifest_checksums": [
                        panel.manifest_checksum for panel in formal_panels
                    ],
                    "factor_scores": _frame_identity(formal_score_frame),
                }
            )
            folds = purged_walk_forward(
                development,
                horizon=60,
                folds=5,
                purge=FACTOR_PROMOTION_V1.purge_sessions,
                embargo=FACTOR_PROMOTION_V1.embargo_sessions,
            )
            dsr_values = []
            for evaluation in evaluations:
                actual = evaluation.metrics_json.get("minimum_deflated_sharpe_probability")
                if isinstance(actual, bool) or not isinstance(actual, (int, float)):
                    raise ValueError
                dsr_values.append(float(actual))
            authority_checksum = canonical_checksum(
                {
                    "authority": "northstar-strategy-backtest-input-v1",
                    "strategy_version_id": strategy_version_id,
                    "strategy_content_checksum": detail.version.content_checksum,
                    "context_snapshot_id": context_snapshot_id,
                    "context_checksum": context.checksum,
                    "candidate_lock_checksum": lock.lock_checksum,
                    "candidate_completion_checksum": completion_checksum,
                    "generation": lock.generation,
                    "evaluation_ids": list(evaluation_ids),
                    "evaluation_checksums": [item.checksum for item in evaluations],
                    "panel_manifest_checksums": [item.manifest_checksum for item in panels],
                    "formal_strategy_version_id": formal_strategy_version_id,
                    "formal_strategy_content_checksum": formal_detail.version.content_checksum,
                    "formal_evidence_checksum": formal_evidence_checksum,
                }
            )
            return _strategy_backtest_inputs(
                strategy_version_id=strategy_version_id,
                run_id=run_id,
                parent_version_id=detail.version.parent_version_id,
                context_snapshot_id=context_snapshot_id,
                context_checksum=context.checksum,
                source_snapshot_id=source_snapshot_id,
                strategy=detail.domain,
                factor_scores=score_frame,
                development_sessions=development,
                holdout_sessions=holdout,
                folds=folds,
                evaluation_ids=evaluation_ids,
                deflated_sharpe_probability=min(dsr_values),
                generation=lock.generation,
                authority_checksum=authority_checksum,
                formal_strategy_version_id=formal_strategy_version_id,
                formal_strategy_content_checksum=formal_detail.version.content_checksum,
                formal_strategy=formal_detail.domain,
                formal_factor_scores=formal_score_frame,
                formal_evidence_checksum=formal_evidence_checksum,
            )
        except (KeyError, TypeError, ValueError):
            raise ValueError("compiled strategy backtest authority is invalid") from None

    def verify(self, value: StrategyBacktestInputs) -> None:
        current = self.load(value.strategy_version_id, value.context_snapshot_id)
        if current.checksum != value.checksum:
            raise ValueError("stale strategy backtest authority")


@dataclass(frozen=True, slots=True)
class ScenarioOutcome:
    code: str
    status: ScenarioStatus
    reason_code: str | None
    full_checksum: str
    fold_checksums: tuple[str, ...]
    holdout_checksum: str | None
    formal_full_checksum: str
    formal_fold_checksums: tuple[str, ...]
    formal_holdout_checksum: str | None


@dataclass(frozen=True, slots=True)
class PairedStrategyResult:
    partition: str
    expected_sessions: tuple[date, ...]
    candidate: StrategyBacktestResult
    formal: StrategyBacktestResult


@dataclass(frozen=True, slots=True)
class ScenarioComparison:
    full: PairedStrategyResult
    folds: tuple[PairedStrategyResult, ...]
    final_holdout: PairedStrategyResult

    def all_partitions(self) -> tuple[PairedStrategyResult, ...]:
        return (self.full, *self.folds, self.final_holdout)


@dataclass(frozen=True, slots=True)
class PartitionEvidence:
    id: str
    scenario_id: str
    partition: str
    start_session: date
    end_session: date
    axis_json: tuple[str, ...]
    axis_checksum: str
    candidate_result_json: Mapping[str, object]
    candidate_result_checksum: str
    formal_result_json: Mapping[str, object]
    formal_result_checksum: str
    comparison_metrics_json: Mapping[str, object]
    authority_json: Mapping[str, object]
    artifact_manifest_json: Mapping[str, object]
    checksum: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class StrategyBacktestRun:
    id: str
    strategy_version_id: str
    context_snapshot_id: str
    protocol: str
    status: RunStatus
    scenarios: tuple[ScenarioOutcome, ...]
    metrics: StrategyPromotionMetrics | None
    gates: tuple[StrategyGate, ...]
    persisted: bool
    checksum: str


_GATE_REASONS = {
    "positive_holdout_sharpe": "Final holdout net Sharpe must be positive.",
    "sharpe_improvement": "Final holdout Sharpe gain must be at least 0.10.",
    "net_return_improvement": "Final holdout net return must beat the formal strategy.",
    "drawdown_tolerance": "Maximum drawdown may degrade by at most two percentage points.",
    "walk_forward_majority": "At least 60% of walk-forward folds must have higher net Sharpe.",
    "cost_30bps_ir": "The 30 bps scenario must have positive information ratio.",
    "stress_50bps": "The 50 bps holdout net return must be nonnegative.",
    "delay_resilience": "One-session delayed holdout excess return must remain positive.",
    "breakeven_cost": "Breakeven cost must be at least twice the base cost.",
    "adv_capacity": "Every simulated fill must remain within five percent of ADV.",
    "portfolio_validity": (
        "Whole-share, cash and hard-risk constraints must form a valid portfolio."
    ),
    "deflated_sharpe": "Deflated Sharpe confidence must be at least 95%.",
}


def evaluate_strategy_gates(metrics: StrategyPromotionMetrics) -> tuple[StrategyGate, ...]:
    if not isinstance(metrics, StrategyPromotionMetrics):
        raise ValueError("strategy metrics must use the fixed promotion schema")
    policy = FACTOR_PROMOTION_V1
    definitions = (
        ("positive_holdout_sharpe", metrics.holdout_sharpe, policy.minimum_holdout_sharpe, "gt"),
        (
            "sharpe_improvement",
            metrics.holdout_sharpe_gain,
            policy.minimum_holdout_sharpe_gain,
            "ge",
        ),
        (
            "net_return_improvement",
            metrics.holdout_net_return_gain,
            policy.minimum_holdout_net_return_gain,
            "gt",
        ),
        (
            "drawdown_tolerance",
            metrics.drawdown_degradation,
            policy.maximum_drawdown_degradation,
            "le",
        ),
        (
            "walk_forward_majority",
            metrics.better_fold_ratio,
            policy.minimum_better_fold_ratio,
            "ge",
        ),
        ("cost_30bps_ir", metrics.cost_30bps_ir, policy.minimum_positive_ir, "gt"),
        (
            "stress_50bps",
            metrics.stress_holdout_return,
            policy.minimum_stress_holdout_return,
            "ge",
        ),
        (
            "delay_resilience",
            metrics.delayed_excess_return,
            policy.minimum_delayed_excess_return,
            "gt",
        ),
        (
            "breakeven_cost",
            metrics.breakeven_cost_multiple,
            policy.minimum_breakeven_cost_multiple,
            "ge",
        ),
        (
            "adv_capacity",
            metrics.maximum_adv_participation,
            policy.maximum_adv_participation,
            "le",
        ),
        ("portfolio_validity", metrics.portfolio_valid, 1, "eq"),
        (
            "deflated_sharpe",
            metrics.deflated_sharpe_probability,
            policy.minimum_deflated_sharpe_probability,
            "ge",
        ),
    )
    gates: list[StrategyGate] = []
    for code, actual, threshold, operator in definitions:
        passed = False
        if actual is not None:
            passed = {
                "gt": actual > threshold,
                "ge": actual >= threshold,
                "le": actual <= threshold,
                "eq": actual == threshold,
            }[operator]
        gates.append(
            StrategyGate(
                code,
                "passed" if passed else "failed",
                actual,
                threshold,
                _GATE_REASONS[code],
            )
        )
    return tuple(gates)


def _scenario(spec: ScenarioSpec) -> ExecutionScenario:
    factory = {
        "next_open": ExecutionScenario.next_open,
        "next_vwap": ExecutionScenario.next_vwap,
        "delayed_open": ExecutionScenario.delayed_open,
    }[spec.execution]
    return factory(
        cost_bps=spec.cost_bps,
        maximum_adv_participation=FACTOR_PROMOTION_V1.maximum_adv_participation,
        whole_shares=True,
    )


def _benchmark(result: StrategyBacktestResult, name: str = "formal_strategy") -> pd.Series:
    points = dict(result.benchmarks).get(name)
    if points is None or any(point.status != "valued" or point.value is None for point in points):
        return pd.Series(dtype=float)
    return pd.Series(
        [float(point.value) for point in points],
        index=pd.Index([point.session for point in points], name="session"),
        dtype=float,
    )


def _nav(result: StrategyBacktestResult) -> pd.Series:
    if result.status != "completed" or any(
        point.status != "valued" or point.nav is None for point in result.daily
    ):
        return pd.Series(dtype=float)
    return pd.Series(
        [float(point.nav) for point in result.daily],
        index=pd.Index([point.session for point in result.daily], name="session"),
        dtype=float,
    )


def _returns(values: pd.Series) -> pd.Series:
    if len(values) < 2 or values.isna().any() or (values <= 0).any():
        return pd.Series(dtype=float)
    result = values.pct_change(fill_method=None).iloc[1:]
    return result if np.isfinite(result).all() else pd.Series(dtype=float)


def _returns_from_initial(values: pd.Series, *, initial_cash: float) -> pd.Series:
    if values.empty or values.isna().any() or (values <= 0).any():
        return pd.Series(dtype=float)
    prior = pd.Series(
        [float(initial_cash), *values.iloc[:-1].astype(float).tolist()],
        index=values.index,
        dtype=float,
    )
    returns = values.astype(float).div(prior).sub(1.0)
    return returns if np.isfinite(returns).all() else pd.Series(dtype=float)


def _sharpe(returns: pd.Series) -> float | None:
    if len(returns) < 2:
        return None
    standard = float(returns.std(ddof=1))
    if not math.isfinite(standard) or standard <= 0:
        return None
    return float(returns.mean() / standard * math.sqrt(252.0))


def _total_return(values: pd.Series) -> float | None:
    if len(values) < 2 or not np.isfinite(values).all() or (values <= 0).any():
        return None
    return float(values.iloc[-1] / values.iloc[0] - 1.0)


def _drawdown_magnitude(values: pd.Series) -> float | None:
    if len(values) < 2 or not np.isfinite(values).all() or (values <= 0).any():
        return None
    drawdown = values.div(values.cummax()).sub(1.0)
    return float(abs(drawdown.min()))


def _paired_returns(
    pair: PairedStrategyResult, *, initial_cash: float
) -> tuple[pd.Series, pd.Series]:
    candidate = _nav(pair.candidate)
    formal = _nav(pair.formal)
    if candidate.empty or formal.empty:
        return pd.Series(dtype=float), pd.Series(dtype=float)
    aligned = pd.concat(
        (candidate.rename("candidate"), formal.rename("formal")), axis=1, join="inner"
    ).dropna()
    if tuple(aligned.index) != pair.expected_sessions:
        return pd.Series(dtype=float), pd.Series(dtype=float)
    return (
        _returns_from_initial(aligned["candidate"], initial_cash=initial_cash),
        _returns_from_initial(aligned["formal"], initial_cash=initial_cash),
    )


def _information_ratio(pair: PairedStrategyResult, *, initial_cash: float) -> float | None:
    candidate, formal = _paired_returns(pair, initial_cash=initial_cash)
    if len(candidate) < 2 or len(candidate) != len(formal):
        return None
    excess = candidate.sub(formal)
    standard = float(excess.std(ddof=1))
    if not math.isfinite(standard):
        return None
    if standard <= 1e-15:
        return 0.0 if abs(float(excess.mean())) <= 1e-15 else None
    return float(excess.mean() / standard * math.sqrt(252.0))


def _total_return_from_initial(
    result: StrategyBacktestResult, *, initial_cash: float
) -> float | None:
    values = _nav(result)
    if values.empty or values.isna().any() or (values <= 0).any():
        return None
    return float(values.iloc[-1] / initial_cash - 1.0)


def _drawdown_from_initial(result: StrategyBacktestResult, *, initial_cash: float) -> float | None:
    values = _nav(result)
    if values.empty or values.isna().any() or (values <= 0).any():
        return None
    with_initial = pd.Series([initial_cash, *values.tolist()], dtype=float)
    return _drawdown_magnitude(with_initial)


def _excess_return(pair: PairedStrategyResult, *, initial_cash: float) -> float | None:
    candidate = _total_return_from_initial(pair.candidate, initial_cash=initial_cash)
    formal = _total_return_from_initial(pair.formal, initial_cash=initial_cash)
    return None if candidate is None or formal is None else candidate - formal


def _portfolio_valid(
    results: Sequence[StrategyBacktestResult],
    *,
    target_size: int | None = None,
    eligible_count: int | None = None,
) -> int:
    for result in results:
        if result.status != "completed" or not result.daily or result.rejections:
            return 0
        for point in result.daily:
            if (
                point.status != "valued"
                or point.nav is None
                or point.nav <= 0
                or point.cash < -1e-9
                or any(shares < -1e-12 for _, shares in point.holdings)
                or any(weight < -1e-12 for _, weight in point.weights)
                or sum(weight for _, weight in point.weights) > 1.0 + 1e-9
            ):
                return 0
        if target_size is not None and eligible_count is not None and eligible_count >= target_size:
            invested = next((point for point in result.daily if point.holdings), None)
            if invested is None or len(invested.holdings) != target_size:
                return 0
            position_limit = 1.0 / target_size
            if any(weight > position_limit + 1e-9 for _, weight in invested.weights):
                return 0
            if invested.cash_weight is None or invested.cash_weight > max(
                0.05, position_limit + 0.01
            ):
                return 0
    return 1


def _maximum_adv(results: Sequence[StrategyBacktestResult]) -> float:
    maximum = 0.0
    for result in results:
        for trade in result.trades:
            if trade.adv_shares <= 0:
                return 1.0
            maximum = max(maximum, abs(trade.shares) / trade.adv_shares)
        for rejection in result.rejections:
            if abs(rejection.requested_shares) <= 1e-12:
                continue
            if rejection.participation is None:
                return 1.0
            maximum = max(maximum, min(1.0, rejection.participation))
    return min(1.0, maximum)


def _validate_result_axis(
    result: StrategyBacktestResult, expected_sessions: Sequence[date]
) -> None:
    expected = tuple(expected_sessions)
    actual = tuple(point.session for point in result.daily)
    benchmark_axes = tuple(
        tuple(point.session for point in points) for _name, points in result.benchmarks
    )
    if actual != expected or any(axis != expected for axis in benchmark_axes):
        raise ValueError("strategy result does not match the exact expected session axis")


def _sessions_between(bounds: SimulationBounds) -> tuple[date, ...]:
    calendar = TradingCalendar()
    values = [bounds.start_session]
    while values[-1] < bounds.end_session:
        values.append(calendar.next_session(values[-1]))
    if values[-1] != bounds.end_session:
        raise ValueError("simulation bounds do not form an exact XNYS session axis")
    return tuple(values)


def _promotion_metrics(
    inputs: StrategyBacktestInputs,
    results: Mapping[str, ScenarioComparison],
    *,
    trial_count: int,
) -> tuple[StrategyPromotionMetrics, StrategyDsrEvidence | None]:
    base = results["base_open"]
    holdout_returns, benchmark_returns = _paired_returns(
        base.final_holdout, initial_cash=StrategyBacktestService._INITIAL_CASH
    )
    holdout_sharpe = _sharpe(holdout_returns)
    benchmark_sharpe = _sharpe(benchmark_returns)
    sharpe_gain = (
        None
        if holdout_sharpe is None or benchmark_sharpe is None
        else holdout_sharpe - benchmark_sharpe
    )
    holdout_excess = _excess_return(
        base.final_holdout, initial_cash=StrategyBacktestService._INITIAL_CASH
    )
    candidate_drawdown = _drawdown_from_initial(
        base.final_holdout.candidate, initial_cash=StrategyBacktestService._INITIAL_CASH
    )
    benchmark_drawdown = _drawdown_from_initial(
        base.final_holdout.formal, initial_cash=StrategyBacktestService._INITIAL_CASH
    )
    drawdown_degradation = (
        None
        if candidate_drawdown is None or benchmark_drawdown is None
        else candidate_drawdown - benchmark_drawdown
    )
    fold_comparisons: list[bool] = []
    fold_sharpes: list[float] = []
    for pair in base.folds:
        candidate_returns, formal_returns = _paired_returns(
            pair, initial_cash=StrategyBacktestService._INITIAL_CASH
        )
        candidate_sharpe = _sharpe(candidate_returns)
        formal_sharpe = _sharpe(formal_returns)
        if candidate_sharpe is None or formal_sharpe is None:
            fold_comparisons = []
            fold_sharpes = []
            break
        fold_comparisons.append(candidate_sharpe > formal_sharpe)
        fold_sharpes.append(candidate_sharpe)
    better_fold_ratio = (
        float(sum(fold_comparisons) / len(fold_comparisons)) if fold_comparisons else None
    )
    cost_30 = results["cost_30"].final_holdout
    cost_50 = results["cost_50"].final_holdout
    delayed = results["delay_one_session"].final_holdout
    stress_return = _total_return_from_initial(
        cost_50.candidate, initial_cash=StrategyBacktestService._INITIAL_CASH
    )
    delayed_excess = _excess_return(delayed, initial_cash=StrategyBacktestService._INITIAL_CASH)
    excess_15 = holdout_excess
    excess_30 = _excess_return(cost_30, initial_cash=StrategyBacktestService._INITIAL_CASH)
    breakeven_multiple: float | None = None
    if excess_15 is not None and excess_30 is not None:
        if excess_15 <= 0:
            breakeven_multiple = 0.0
        else:
            slope = (excess_30 - excess_15) / (
                FACTOR_PROMOTION_V1.positive_ir_cost_bps - FACTOR_PROMOTION_V1.base_cost_bps
            )
            if slope < 0:
                breakeven_bps = FACTOR_PROMOTION_V1.base_cost_bps + excess_15 / -slope
                breakeven_multiple = max(
                    0.0, min(100.0, breakeven_bps / FACTOR_PROMOTION_V1.base_cost_bps)
                )
            else:
                breakeven_multiple = 100.0
    all_results = tuple(
        pair.candidate for comparison in results.values() for pair in comparison.all_partitions()
    )
    dsr = _deflated_strategy_sharpe(fold_sharpes, trial_count=trial_count) if fold_sharpes else None
    metrics = StrategyPromotionMetrics(
        holdout_sharpe=holdout_sharpe,
        holdout_sharpe_gain=sharpe_gain,
        holdout_net_return_gain=holdout_excess,
        drawdown_degradation=drawdown_degradation,
        better_fold_ratio=better_fold_ratio,
        cost_30bps_ir=_information_ratio(
            cost_30, initial_cash=StrategyBacktestService._INITIAL_CASH
        ),
        stress_holdout_return=stress_return,
        delayed_excess_return=delayed_excess,
        breakeven_cost_multiple=breakeven_multiple,
        maximum_adv_participation=_maximum_adv(all_results),
        portfolio_valid=_portfolio_valid(
            all_results,
            target_size=inputs.strategy.target_size,
            eligible_count=int(inputs.factor_scores["ticker"].nunique()),
        ),
        deflated_sharpe_probability=None if dsr is None else dsr.probability,
    )
    return metrics, dsr


def _protocol_json(inputs: StrategyBacktestInputs) -> dict[str, object]:
    return {
        "policy_version": FACTOR_PROMOTION_V1.version,
        "purge_sessions": FACTOR_PROMOTION_V1.purge_sessions,
        "embargo_sessions": FACTOR_PROMOTION_V1.embargo_sessions,
        "development_folds": [_fold_json(fold, index) for index, fold in enumerate(inputs.folds)],
        "final_holdout_sessions": [item.isoformat() for item in inputs.holdout_sessions],
    }


def _scenario_record(
    *,
    backtest_id: str,
    spec: ScenarioSpec,
    inputs: StrategyBacktestInputs,
    metrics: StrategyPromotionMetrics,
    comparison: ScenarioComparison,
    created_at: datetime,
) -> BacktestScenarioRecord:
    scenario_id = canonical_checksum({"backtest_id": backtest_id, "scenario": spec.code})
    payload: dict[str, object] = {
        "backtest_id": backtest_id,
        "strategy_version_id": inputs.strategy_version_id,
        "protocol": "promotion",
        "scenario": spec.code,
        "execution_protocol_json": {"execution": spec.execution, "whole_shares": True},
        "start_session": inputs.development_sessions[0],
        "end_session": inputs.holdout_sessions[-1],
        "folds_json": _protocol_json(inputs),
        "costs_json": {"cost_bps": spec.cost_bps},
        "delay_sessions": spec.delay_sessions,
        "capacity_json": {
            "maximum_adv_participation": FACTOR_PROMOTION_V1.maximum_adv_participation
        },
        "metrics_json": _scenario_metrics(comparison, metrics, inputs=inputs).to_json(),
    }
    return BacktestScenarioRecord(
        id=scenario_id,
        checksum=canonical_checksum(payload),
        created_at=created_at,
        **payload,  # type: ignore[arg-type]
    )


def _scenario_metrics(
    comparison: ScenarioComparison,
    aggregate: StrategyPromotionMetrics,
    *,
    inputs: StrategyBacktestInputs,
) -> StrategyPromotionMetrics:
    holdout_candidate, holdout_formal = _paired_returns(
        comparison.final_holdout,
        initial_cash=StrategyBacktestService._INITIAL_CASH,
    )
    candidate_sharpe = _sharpe(holdout_candidate)
    formal_sharpe = _sharpe(holdout_formal)
    fold_results: list[bool] = []
    for pair in comparison.folds:
        candidate, formal = _paired_returns(
            pair, initial_cash=StrategyBacktestService._INITIAL_CASH
        )
        candidate_fold = _sharpe(candidate)
        formal_fold = _sharpe(formal)
        if candidate_fold is None or formal_fold is None:
            fold_results = []
            break
        fold_results.append(candidate_fold > formal_fold)
    candidate_drawdown = _drawdown_from_initial(
        comparison.final_holdout.candidate,
        initial_cash=StrategyBacktestService._INITIAL_CASH,
    )
    formal_drawdown = _drawdown_from_initial(
        comparison.final_holdout.formal,
        initial_cash=StrategyBacktestService._INITIAL_CASH,
    )
    all_candidate_results = tuple(pair.candidate for pair in comparison.all_partitions())
    return StrategyPromotionMetrics(
        holdout_sharpe=candidate_sharpe,
        holdout_sharpe_gain=(
            None
            if candidate_sharpe is None or formal_sharpe is None
            else candidate_sharpe - formal_sharpe
        ),
        holdout_net_return_gain=_excess_return(
            comparison.final_holdout,
            initial_cash=StrategyBacktestService._INITIAL_CASH,
        ),
        drawdown_degradation=(
            None
            if candidate_drawdown is None or formal_drawdown is None
            else candidate_drawdown - formal_drawdown
        ),
        better_fold_ratio=(None if not fold_results else sum(fold_results) / len(fold_results)),
        cost_30bps_ir=_information_ratio(
            comparison.final_holdout,
            initial_cash=StrategyBacktestService._INITIAL_CASH,
        ),
        stress_holdout_return=_total_return_from_initial(
            comparison.final_holdout.candidate,
            initial_cash=StrategyBacktestService._INITIAL_CASH,
        ),
        delayed_excess_return=_excess_return(
            comparison.final_holdout,
            initial_cash=StrategyBacktestService._INITIAL_CASH,
        ),
        breakeven_cost_multiple=aggregate.breakeven_cost_multiple,
        maximum_adv_participation=_maximum_adv(all_candidate_results),
        portfolio_valid=_portfolio_valid(
            all_candidate_results,
            target_size=inputs.strategy.target_size,
            eligible_count=int(inputs.factor_scores["ticker"].nunique()),
        ),
        deflated_sharpe_probability=aggregate.deflated_sharpe_probability,
    )


def _rejection_records(
    *,
    records: Sequence[BacktestScenarioRecord],
    results: Mapping[str, ScenarioComparison],
    created_at: datetime,
) -> tuple[BacktestRejectionRecord, ...]:
    scenario_ids = {record.scenario: record.id for record in records}
    children: list[BacktestRejectionRecord] = []
    for scenario_code in sorted(results):
        comparison = results[scenario_code]
        scoped_results = (
            ("full", comparison.full.candidate),
            *(
                (f"fold-{index}", pair.candidate)
                for index, pair in enumerate(comparison.folds, start=1)
            ),
            ("final_holdout", comparison.final_holdout.candidate),
        )
        for scope, result in scoped_results:
            for index, rejection in enumerate(result.rejections):
                # Signal-data omissions have no executable order.  The fixed child
                # table is deliberately limited to rejected buy/sell orders.
                if abs(rejection.requested_shares) <= 1e-12:
                    continue
                details = dict(rejection.details)
                action = "buy" if rejection.requested_shares > 0 else "sell"
                requested_shares = abs(rejection.requested_shares)
                rejection_id = canonical_checksum(
                    {
                        "scenario_id": scenario_ids[scenario_code],
                        "scope": scope,
                        "result_checksum": result.checksum,
                        "index": index,
                        "signal_session": rejection.signal_session,
                        "execution_session": rejection.session,
                        "ticker": rejection.ticker,
                        "action": action,
                        "requested_shares": requested_shares,
                        "reason_code": rejection.code,
                        "details": details,
                    }
                )
                children.append(
                    BacktestRejectionRecord(
                        id=rejection_id,
                        scenario_id=scenario_ids[scenario_code],
                        signal_session=rejection.signal_session,
                        execution_session=rejection.session,
                        ticker=rejection.ticker,
                        action=action,
                        requested_shares=requested_shares,
                        reason_code=rejection.code,
                        details_json=details,
                        created_at=created_at,
                    )
                )
    return tuple(children)


def _rejection_semantics(record: BacktestRejectionRecord) -> tuple[object, ...]:
    return (
        record.scenario_id,
        record.signal_session,
        record.execution_session,
        record.ticker,
        record.action,
        record.requested_shares,
        record.reason_code,
        canonical_checksum(_plain_json(record.details_json)),
    )


def _run_payload(result: StrategyBacktestRun, *, include_checksum: bool) -> dict[str, object]:
    payload: dict[str, object] = {
        "id": result.id,
        "strategy_version_id": result.strategy_version_id,
        "context_snapshot_id": result.context_snapshot_id,
        "protocol": result.protocol,
        "status": result.status,
        "scenarios": [
            {
                "code": item.code,
                "status": item.status,
                "reason_code": item.reason_code,
                "full_checksum": item.full_checksum,
                "fold_checksums": list(item.fold_checksums),
                "holdout_checksum": item.holdout_checksum,
                "formal_full_checksum": item.formal_full_checksum,
                "formal_fold_checksums": list(item.formal_fold_checksums),
                "formal_holdout_checksum": item.formal_holdout_checksum,
            }
            for item in result.scenarios
        ],
        "metrics": None if result.metrics is None else result.metrics.to_json(),
        "gates": [
            {
                "code": gate.code,
                "state": gate.state,
                "actual": gate.actual,
                "threshold": gate.threshold,
                "reason": gate.reason,
            }
            for gate in result.gates
        ],
        "persisted": result.persisted,
    }
    if include_checksum:
        payload["checksum"] = result.checksum
    return payload


def _result(
    *,
    identity: str,
    inputs: StrategyBacktestInputs,
    protocol: str,
    status: RunStatus,
    outcomes: Sequence[ScenarioOutcome],
    metrics: StrategyPromotionMetrics | None,
    gates: Sequence[StrategyGate],
    persisted: bool,
) -> StrategyBacktestRun:
    value = StrategyBacktestRun(
        identity,
        inputs.strategy_version_id,
        inputs.context_snapshot_id,
        protocol,
        status,
        tuple(outcomes),
        metrics,
        tuple(gates),
        persisted,
        "",
    )
    return StrategyBacktestRun(
        value.id,
        value.strategy_version_id,
        value.context_snapshot_id,
        value.protocol,
        value.status,
        value.scenarios,
        value.metrics,
        value.gates,
        value.persisted,
        canonical_checksum(_run_payload(value, include_checksum=False)),
    )


def _scenario_outcomes_checksum(outcomes: Sequence[ScenarioOutcome]) -> str:
    return canonical_checksum(
        [
            {
                "code": item.code,
                "status": item.status,
                "reason_code": item.reason_code,
                "candidate": {
                    "full": item.full_checksum,
                    "folds": list(item.fold_checksums),
                    "final_holdout": item.holdout_checksum,
                },
                "formal": {
                    "full": item.formal_full_checksum,
                    "folds": list(item.formal_fold_checksums),
                    "final_holdout": item.formal_holdout_checksum,
                },
            }
            for item in sorted(outcomes, key=lambda value: value.code)
        ]
    )


def _jsonable(value: object) -> object:
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_jsonable(item) for item in value]
    if isinstance(value, (date, datetime, pd.Timestamp)):
        return value.isoformat()
    if isinstance(value, np.generic):
        return value.item()
    return value


def _strategy_result_json(result: StrategyBacktestResult) -> dict[str, object]:
    return _jsonable(
        {
            "strategy_checksum": result.strategy_checksum,
            "scenario": result.scenario.to_json(),
            "status": result.status,
            "reason_code": result.reason_code,
            "daily": [
                {
                    field: getattr(point, field)
                    for field in point.__dataclass_fields__  # type: ignore[attr-defined]
                }
                for point in result.daily
            ],
            "trades": [
                {
                    field: getattr(trade, field)
                    for field in trade.__dataclass_fields__  # type: ignore[attr-defined]
                }
                for trade in result.trades
            ],
            "rejections": [
                {
                    field: getattr(rejection, field)
                    for field in rejection.__dataclass_fields__  # type: ignore[attr-defined]
                }
                for rejection in result.rejections
            ],
            "benchmarks": [
                {
                    "name": name,
                    "points": [
                        {
                            "session": point.session,
                            "value": point.value,
                            "status": point.status,
                            "reason": point.reason,
                        }
                        for point in points
                    ],
                }
                for name, points in result.benchmarks
            ],
            "corporate_actions": [
                {
                    field: getattr(application, field)
                    for field in application.__dataclass_fields__  # type: ignore[attr-defined]
                }
                for application in result.corporate_actions
            ],
            "total_costs": result.total_costs,
            "turnover": result.turnover,
            "input_checksum": result.input_checksum,
            "checksum": result.checksum,
        }
    )  # type: ignore[return-value]


def _partition_metrics(pair: PairedStrategyResult, *, initial_cash: float) -> dict[str, object]:
    candidate_returns, formal_returns = _paired_returns(pair, initial_cash=initial_cash)
    return {
        "candidate_sharpe": _sharpe(candidate_returns),
        "formal_sharpe": _sharpe(formal_returns),
        "candidate_net_return": _total_return_from_initial(
            pair.candidate, initial_cash=initial_cash
        ),
        "formal_net_return": _total_return_from_initial(pair.formal, initial_cash=initial_cash),
        "candidate_drawdown": _drawdown_from_initial(pair.candidate, initial_cash=initial_cash),
        "formal_drawdown": _drawdown_from_initial(pair.formal, initial_cash=initial_cash),
        "candidate_cost": pair.candidate.total_costs,
        "formal_cost": pair.formal.total_costs,
        "candidate_trade_count": len(pair.candidate.trades),
        "formal_trade_count": len(pair.formal.trades),
        "candidate_rejection_count": len(pair.candidate.rejections),
        "formal_rejection_count": len(pair.formal.rejections),
    }


def _gates_checksum(gates: Sequence[StrategyGate]) -> str:
    return canonical_checksum(
        [
            {
                "code": gate.code,
                "state": gate.state,
                "actual": gate.actual,
                "threshold": gate.threshold,
                "reason": gate.reason,
            }
            for gate in gates
        ]
    )


class StrategyBacktestService:
    _INITIAL_CASH = 1_000_000.0

    def __init__(
        self,
        database: Database,
        input_authority: StrategyBacktestInputAuthority,
        evidence_repository: PortfolioEvidenceRepository,
        *,
        backtester: PortfolioBacktester | None = None,
        clock=lambda: datetime.now(UTC),  # type: ignore[no-untyped-def]
        artifact_root: Path | None = None,
    ) -> None:
        self.database = database
        self.input_authority = input_authority
        self.evidence_repository = evidence_repository
        self.backtester = backtester or PortfolioBacktester()
        self.clock = clock
        database_path = database.engine.url.database
        if artifact_root is None:
            if not database_path:
                raise ValueError("strategy backtest artifacts require a filesystem database")
            artifact_root = Path(database_path).resolve().parent / "strategy-backtest-artifacts"
        self.artifact_root = artifact_root.resolve()
        self.final_write_hook = lambda: None

    def _write_partition_artifact(
        self,
        *,
        backtest_id: str,
        scenario: str,
        partition: str,
        payload: Mapping[str, object],
    ) -> dict[str, object]:
        relative = Path(backtest_id) / scenario / f"{partition}.json"
        target = self.artifact_root / relative
        with self.database.session_factory() as session:
            existing_parent = session.get(BacktestORM, backtest_id) is not None
        if existing_parent and not target.is_file():
            raise ValueError("immutable strategy backtest artifact is missing")
        target.parent.mkdir(parents=True, exist_ok=True)
        if self.artifact_root.is_symlink() or target.parent.is_symlink():
            raise ValueError("strategy backtest artifact root is unsafe")
        encoded = (
            json.dumps(
                _jsonable(payload),
                ensure_ascii=False,
                allow_nan=False,
                separators=(",", ":"),
                sort_keys=True,
            )
            + "\n"
        ).encode("utf-8")
        checksum = hashlib.sha256(encoded).hexdigest()
        temporary = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(descriptor, "wb", closefd=True) as stream:
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            if target.exists():
                existing = target.read_bytes()
                if existing != encoded:
                    raise ValueError("immutable strategy backtest artifact conflict")
                temporary.unlink()
            else:
                os.replace(temporary, target)
            directory = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            if temporary.exists():
                temporary.unlink()
        return {
            "schema_version": 1,
            "relative_path": relative.as_posix(),
            "bytes": len(encoded),
            "checksum": checksum,
        }

    def _partition_evidence(
        self,
        *,
        identity: str,
        inputs: StrategyBacktestInputs,
        records: Sequence[BacktestScenarioRecord],
        results: Mapping[str, ScenarioComparison],
        created_at: datetime,
    ) -> tuple[PartitionEvidence, ...]:
        scenario_ids = {record.scenario: record.id for record in records}
        evidence: list[PartitionEvidence] = []
        for scenario_code, comparison in sorted(results.items()):
            for pair in comparison.all_partitions():
                axis_json = tuple(session.isoformat() for session in pair.expected_sessions)
                candidate_json = _strategy_result_json(pair.candidate)
                formal_json = _strategy_result_json(pair.formal)
                metrics_json = _partition_metrics(pair, initial_cash=self._INITIAL_CASH)
                authority_json = {
                    "candidate_strategy_version_id": inputs.strategy_version_id,
                    "candidate_content_checksum": canonical_strategy_content_checksum(
                        inputs.strategy
                    ),
                    "candidate_evidence_checksum": inputs.authority_checksum,
                    "formal_strategy_version_id": inputs.formal_strategy_version_id,
                    "formal_content_checksum": inputs.formal_strategy_content_checksum,
                    "formal_evidence_checksum": inputs.formal_evidence_checksum,
                    "context_snapshot_id": inputs.context_snapshot_id,
                    "context_checksum": inputs.context_checksum,
                    "portfolio_evidence_checksum": pair.candidate.input_checksum,
                    "scenario": scenario_code,
                    "partition": pair.partition,
                    "initial_cash": self._INITIAL_CASH,
                    "initial_portfolio_policy": "reset_cash_each_partition",
                    "return_axis_policy": "initial_nav_then_exact_xnys_daily",
                }
                artifact_payload = {
                    "schema_version": 1,
                    "backtest_id": identity,
                    "scenario_id": scenario_ids[scenario_code],
                    "scenario": scenario_code,
                    "partition": pair.partition,
                    "axis": list(axis_json),
                    "axis_checksum": canonical_checksum(axis_json),
                    "candidate": candidate_json,
                    "formal": formal_json,
                    "metrics": metrics_json,
                    "authority": authority_json,
                }
                manifest = self._write_partition_artifact(
                    backtest_id=identity,
                    scenario=scenario_code,
                    partition=pair.partition,
                    payload=artifact_payload,
                )
                row_payload = {**artifact_payload, "artifact_manifest": manifest}
                evidence.append(
                    PartitionEvidence(
                        id=canonical_checksum(
                            {
                                "scenario_id": scenario_ids[scenario_code],
                                "partition": pair.partition,
                            }
                        ),
                        scenario_id=scenario_ids[scenario_code],
                        partition=pair.partition,
                        start_session=pair.expected_sessions[0],
                        end_session=pair.expected_sessions[-1],
                        axis_json=axis_json,
                        axis_checksum=canonical_checksum(axis_json),
                        candidate_result_json=candidate_json,
                        candidate_result_checksum=pair.candidate.checksum,
                        formal_result_json=formal_json,
                        formal_result_checksum=pair.formal.checksum,
                        comparison_metrics_json=metrics_json,
                        authority_json=authority_json,
                        artifact_manifest_json=manifest,
                        checksum=canonical_checksum(row_payload),
                        created_at=created_at,
                    )
                )
        return tuple(evidence)

    def _verify_partition_files(self, partitions: Sequence[PartitionEvidence]) -> None:
        for partition in partitions:
            manifest = partition.artifact_manifest_json
            relative = manifest.get("relative_path")
            if type(relative) is not str:
                raise ValueError("strategy backtest artifact manifest is invalid")
            path = (self.artifact_root / relative).resolve()
            if self.artifact_root not in path.parents or path.is_symlink() or not path.is_file():
                raise ValueError("strategy backtest artifact is missing or unsafe")
            content = path.read_bytes()
            if len(content) != manifest.get("bytes") or hashlib.sha256(
                content
            ).hexdigest() != manifest.get("checksum"):
                raise ValueError("strategy backtest artifact checksum changed")

    def _verify_evidence(
        self,
        inputs: StrategyBacktestInputs,
        expected: PortfolioBacktestEvidenceBundle,
    ) -> None:
        current = self.evidence_repository.load(inputs.context_snapshot_id)
        if not isinstance(current, PortfolioBacktestEvidenceBundle):
            raise ValueError("portfolio evidence repository returned invalid evidence")
        current.validate()
        if (
            current.mode != "live"
            or current.context_snapshot_id != inputs.context_snapshot_id
            or current.context_checksum != inputs.context_checksum
            or current.calendar.checksum != expected.calendar.checksum
            or current.checksum != expected.checksum
        ):
            raise ValueError("stale portfolio backtest evidence")

    def run(
        self,
        strategy_version_id: str,
        context_snapshot_id: str,
        *,
        protocol: str,
    ) -> StrategyBacktestRun:
        if protocol not in {"exploration", "promotion"}:
            raise ValueError("invalid backtest protocol")
        inputs = self.input_authority.load(strategy_version_id, context_snapshot_id)
        if not isinstance(inputs, StrategyBacktestInputs):
            raise ValueError("strategy input authority returned invalid evidence")
        inputs.validate()
        evidence = self.evidence_repository.load(context_snapshot_id)
        if not isinstance(evidence, PortfolioBacktestEvidenceBundle):
            raise ValueError("portfolio evidence repository returned invalid evidence")
        evidence.validate()
        if evidence.mode != "live":
            raise ValueError("formal strategy backtests require LIVE repository evidence")
        if (
            evidence.context_snapshot_id != context_snapshot_id
            or evidence.context_checksum != inputs.context_checksum
        ):
            raise ValueError("portfolio evidence context identity changed")
        input_sessions = inputs.development_sessions + inputs.holdout_sessions
        evidence_sessions = tuple(item.session for item in evidence.calendar.sessions)
        calendar = TradingCalendar()
        if evidence_sessions != (
            *input_sessions,
            calendar.next_session(input_sessions[-1]),
        ):
            raise ValueError("portfolio evidence calendar does not match the strategy input axis")
        identity = canonical_checksum(
            {
                "authority": "northstar-strategy-backtest-v1",
                "strategy_inputs_checksum": inputs.checksum,
                "evidence_checksum": evidence.checksum,
                "calendar_checksum": evidence.calendar.checksum,
                "policy": FACTOR_PROMOTION_V1.version,
                "protocol": protocol,
                "initial_cash": self._INITIAL_CASH,
                "scenarios": [
                    {
                        "code": item.code,
                        "execution": item.execution,
                        "cost_bps": item.cost_bps,
                        "delay_sessions": item.delay_sessions,
                    }
                    for item in PROMOTION_SCENARIOS
                ],
            }
        )
        if protocol == "exploration":
            scenario = self.backtester.run(
                strategy=inputs.strategy,
                factor_scores=inputs.factor_scores.loc[
                    inputs.factor_scores["session"].isin(inputs.development_sessions)
                ],
                evidence=evidence,
                scenario=_scenario(PROMOTION_SCENARIOS[0]),
                initial_cash=self._INITIAL_CASH,
                simulation_bounds=SimulationBounds(
                    inputs.development_sessions[0], inputs.development_sessions[-1]
                ),
            )
            self.input_authority.verify(inputs)
            self._verify_evidence(inputs, evidence)
            outcome = ScenarioOutcome(
                "base_open",
                scenario.status,
                scenario.reason_code,
                scenario.checksum,
                (),
                None,
                scenario.checksum,
                (),
                None,
            )
            return _result(
                identity=identity,
                inputs=inputs,
                protocol=protocol,
                status="completed" if scenario.status == "completed" else "failed",
                outcomes=(outcome,),
                metrics=None,
                gates=(),
                persisted=False,
            )
        trial = self._reserve_trial(inputs, evidence)
        return self._run_promotion(identity, inputs, evidence, trial)

    def _reserve_trial(
        self,
        inputs: StrategyBacktestInputs,
        evidence: PortfolioBacktestEvidenceBundle,
    ) -> StrategyBacktestTrialRecord:
        created_at = self.clock()
        if not isinstance(created_at, datetime) or created_at.tzinfo is None:
            raise ValueError("strategy backtest clock must return an aware datetime")
        with ResearchUnitOfWork(self.database) as unit:
            session = unit.session
            if session is None:
                raise RuntimeError("research unit of work did not open a session")
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            trial = unit.backtests.reserve_strategy_trial(
                run_id=inputs.run_id,
                strategy_version_id=inputs.strategy_version_id,
                formal_strategy_version_id=inputs.formal_strategy_version_id,
                context_snapshot_id=inputs.context_snapshot_id,
                strategy_content_checksum=canonical_strategy_content_checksum(inputs.strategy),
                formal_strategy_content_checksum=inputs.formal_strategy_content_checksum,
                context_checksum=inputs.context_checksum,
                input_checksum=inputs.checksum,
                evidence_checksum=evidence.checksum,
                formal_evidence_checksum=inputs.formal_evidence_checksum,
                created_at=created_at,
            )
            unit.commit()
        return trial

    def _complete_trial(
        self,
        trial: StrategyBacktestTrialRecord,
        inputs: StrategyBacktestInputs,
        evidence: PortfolioBacktestEvidenceBundle,
        *,
        status: str,
        reason_code: str | None,
        outcomes: Sequence[ScenarioOutcome],
        gates: Sequence[StrategyGate],
        dsr_evidence: Mapping[str, object],
        unit: ResearchUnitOfWork | None = None,
    ) -> StrategyBacktestTrialCompletionRecord:
        scenario_checksum = _scenario_outcomes_checksum(outcomes)
        gate_checksum = _gates_checksum(gates)
        payload = {
            "authority": "northstar-strategy-backtest-trial-completion-v1",
            "trial_id": trial.id,
            "reservation_checksum": trial.reservation_checksum,
            "status": status,
            "reason_code": reason_code,
            "scenario_results_checksum": scenario_checksum,
            "gates_checksum": gate_checksum,
            "strategy_content_checksum": trial.strategy_content_checksum,
            "context_checksum": inputs.context_checksum,
            "evidence_checksum": evidence.checksum,
            "dsr_evidence": _plain_json(dsr_evidence),
        }
        record = StrategyBacktestTrialCompletionRecord(
            trial_id=trial.id,
            status=status,
            reason_code=reason_code,
            scenario_results_checksum=scenario_checksum,
            gates_checksum=gate_checksum,
            strategy_content_checksum=trial.strategy_content_checksum,
            context_checksum=inputs.context_checksum,
            evidence_checksum=evidence.checksum,
            dsr_evidence_json=dsr_evidence,
            completion_checksum=canonical_checksum(payload),
            completed_at=self.clock(),
        )
        if unit is not None:
            return unit.backtests.complete_strategy_trial(record)
        with ResearchUnitOfWork(self.database) as owned:
            session = owned.session
            if session is None:
                raise RuntimeError("research unit of work did not open a session")
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            stored = owned.backtests.complete_strategy_trial(record)
            owned.commit()
            return stored

    def _run_promotion(
        self,
        identity: str,
        inputs: StrategyBacktestInputs,
        evidence: PortfolioBacktestEvidenceBundle,
        trial: StrategyBacktestTrialRecord,
    ) -> StrategyBacktestRun:
        full_bounds = SimulationBounds(inputs.development_sessions[0], inputs.holdout_sessions[-1])
        holdout_bounds = SimulationBounds(inputs.holdout_sessions[0], inputs.holdout_sessions[-1])
        results: dict[str, ScenarioComparison] = {}
        outcomes: list[ScenarioOutcome] = []
        for spec in PROMOTION_SCENARIOS:
            scenario = _scenario(spec)
            full = self._run_pair(
                inputs,
                evidence,
                scenario,
                full_bounds,
                partition="full",
            )
            if full.candidate.status != "completed" or full.formal.status != "completed":
                unavailable = (
                    full.candidate if full.candidate.status != "completed" else full.formal
                )
                outcomes.append(
                    ScenarioOutcome(
                        spec.code,
                        "unavailable",
                        unavailable.reason_code,
                        full.candidate.checksum,
                        (),
                        None,
                        full.formal.checksum,
                        (),
                        None,
                    )
                )
                continue
            folds = tuple(
                self._run_pair(
                    inputs,
                    evidence,
                    scenario,
                    SimulationBounds(fold.validation[0], fold.validation[-1]),
                    partition=f"walk_forward_{index}",
                )
                for index, fold in enumerate(inputs.folds, start=1)
            )
            holdout = self._run_pair(
                inputs,
                evidence,
                scenario,
                holdout_bounds,
                partition="final_holdout",
            )
            all_parts = (*folds, holdout)
            unavailable = next(
                (
                    result
                    for pair in all_parts
                    for result in (pair.candidate, pair.formal)
                    if result.status != "completed"
                ),
                None,
            )
            if unavailable is not None:
                outcomes.append(
                    ScenarioOutcome(
                        spec.code,
                        "unavailable",
                        unavailable.reason_code,
                        full.candidate.checksum,
                        tuple(item.candidate.checksum for item in folds),
                        holdout.candidate.checksum,
                        full.formal.checksum,
                        tuple(item.formal.checksum for item in folds),
                        holdout.formal.checksum,
                    )
                )
                continue
            results[spec.code] = ScenarioComparison(full, folds, holdout)
            outcomes.append(
                ScenarioOutcome(
                    spec.code,
                    "completed",
                    None,
                    full.candidate.checksum,
                    tuple(item.candidate.checksum for item in folds),
                    holdout.candidate.checksum,
                    full.formal.checksum,
                    tuple(item.formal.checksum for item in folds),
                    holdout.formal.checksum,
                )
            )
        self.input_authority.verify(inputs)
        self._verify_evidence(inputs, evidence)
        if len(results) != len(PROMOTION_SCENARIOS):
            missing = {item.code for item in PROMOTION_SCENARIOS} - {item.code for item in outcomes}
            for code in sorted(missing):
                outcomes.append(
                    ScenarioOutcome(
                        code, "unavailable", None, identity, (), None, identity, (), None
                    )
                )
            null_metrics = StrategyPromotionMetrics(*((None,) * 12))
            null_gates = evaluate_strategy_gates(null_metrics)
            self._complete_trial(
                trial,
                inputs,
                evidence,
                status="unavailable",
                reason_code="mandatory_scenario_unavailable",
                outcomes=outcomes,
                gates=null_gates,
                dsr_evidence={
                    "formula": "strategy-dsr-v1",
                    "status": "unavailable",
                    "trial_count": trial.sequence,
                },
            )
            return _result(
                identity=identity,
                inputs=inputs,
                protocol="promotion",
                status="failed",
                outcomes=outcomes,
                metrics=null_metrics,
                gates=null_gates,
                persisted=False,
            )
        metrics, dsr = _promotion_metrics(inputs, results, trial_count=trial.sequence)
        gates = evaluate_strategy_gates(metrics)
        if any(gate.actual is None for gate in gates):
            self._complete_trial(
                trial,
                inputs,
                evidence,
                status="failed",
                reason_code="mandatory_metric_unavailable",
                outcomes=outcomes,
                gates=gates,
                dsr_evidence=(
                    dsr.to_json()
                    if dsr is not None
                    else {
                        "formula": "strategy-dsr-v1",
                        "status": "unavailable",
                        "trial_count": trial.sequence,
                    }
                ),
            )
            return _result(
                identity=identity,
                inputs=inputs,
                protocol="promotion",
                status="failed",
                outcomes=outcomes,
                metrics=metrics,
                gates=gates,
                persisted=False,
            )
        if dsr is None:
            raise RuntimeError("successful promotion metrics require strategy DSR evidence")
        created_at = self.clock()
        if not isinstance(created_at, datetime) or created_at.tzinfo is None:
            raise ValueError("strategy backtest clock must return an aware datetime")
        records = tuple(
            _scenario_record(
                backtest_id=identity,
                spec=spec,
                inputs=inputs,
                metrics=metrics,
                comparison=results[spec.code],
                created_at=created_at,
            )
            for spec in PROMOTION_SCENARIOS
        )
        rejections = _rejection_records(
            records=records,
            results=results,
            created_at=created_at,
        )
        self._persist(
            identity,
            inputs,
            evidence,
            records,
            rejections,
            results,
            metrics,
            gates,
            dsr,
            trial,
            tuple(outcomes),
            created_at,
        )
        return _result(
            identity=identity,
            inputs=inputs,
            protocol="promotion",
            status="completed",
            outcomes=outcomes,
            metrics=metrics,
            gates=gates,
            persisted=True,
        )

    def _run_pair(
        self,
        inputs: StrategyBacktestInputs,
        evidence: PortfolioBacktestEvidenceBundle,
        scenario: ExecutionScenario,
        bounds: SimulationBounds,
        *,
        partition: str,
    ) -> PairedStrategyResult:
        expected_sessions = _sessions_between(bounds)
        candidate = self.backtester.run(
            strategy=inputs.strategy,
            factor_scores=inputs.factor_scores,
            evidence=evidence,
            scenario=scenario,
            initial_cash=self._INITIAL_CASH,
            simulation_bounds=bounds,
        )
        formal = self.backtester.run(
            strategy=inputs.formal_strategy,
            factor_scores=inputs.formal_factor_scores,
            evidence=evidence,
            scenario=scenario,
            initial_cash=self._INITIAL_CASH,
            simulation_bounds=bounds,
        )
        if candidate.status == "completed":
            _validate_result_axis(candidate, expected_sessions)
        if formal.status == "completed":
            _validate_result_axis(formal, expected_sessions)
        return PairedStrategyResult(partition, expected_sessions, candidate, formal)

    def _persist(
        self,
        identity: str,
        inputs: StrategyBacktestInputs,
        evidence: PortfolioBacktestEvidenceBundle,
        records: tuple[BacktestScenarioRecord, ...],
        rejections: tuple[BacktestRejectionRecord, ...],
        results: Mapping[str, ScenarioComparison],
        metrics: StrategyPromotionMetrics,
        gates: tuple[StrategyGate, ...],
        dsr: StrategyDsrEvidence,
        trial: StrategyBacktestTrialRecord,
        outcomes: tuple[ScenarioOutcome, ...],
        created_at: datetime,
    ) -> None:
        parameters = {
            "schema_version": 1,
            "protocol": "promotion",
            "policy_version": FACTOR_PROMOTION_V1.version,
            "context_snapshot_id": inputs.context_snapshot_id,
            "context_checksum": inputs.context_checksum,
            "strategy_input_checksum": inputs.checksum,
            "evidence_checksum": evidence.checksum,
            "calendar_checksum": evidence.calendar.checksum,
            "initial_cash": self._INITIAL_CASH,
            "initial_portfolio_policy": "reset_cash_each_partition",
            "return_axis_policy": "initial_nav_then_exact_xnys_daily",
            "formal_strategy_version_id": inputs.formal_strategy_version_id,
            "formal_strategy_content_checksum": inputs.formal_strategy_content_checksum,
            "formal_evidence_checksum": inputs.formal_evidence_checksum,
            "scenario_specs": [
                {
                    "code": item.code,
                    "execution": item.execution,
                    "cost_bps": item.cost_bps,
                    "delay_sessions": item.delay_sessions,
                }
                for item in PROMOTION_SCENARIOS
            ],
        }
        stored_metrics = {
            "schema_version": 1,
            "promotion_metrics": metrics.to_json(),
            "gates": [
                {
                    "code": gate.code,
                    "state": gate.state,
                    "actual": gate.actual,
                    "threshold": gate.threshold,
                    "reason": gate.reason,
                }
                for gate in gates
            ],
            "deflated_sharpe_evidence": dsr.to_json(),
            "scenario_results": {
                code: {
                    "full": {
                        "candidate": comparison.full.candidate.checksum,
                        "formal": comparison.full.formal.checksum,
                    },
                    "folds": [
                        {
                            "candidate": item.candidate.checksum,
                            "formal": item.formal.checksum,
                        }
                        for item in comparison.folds
                    ],
                    "final_holdout": {
                        "candidate": comparison.final_holdout.candidate.checksum,
                        "formal": comparison.final_holdout.formal.checksum,
                    },
                }
                for code, comparison in sorted(results.items())
            },
        }
        checksum = canonical_checksum(
            {
                "id": identity,
                "snapshot_id": inputs.source_snapshot_id,
                "mode": "live",
                "strategy": inputs.strategy_version_id,
                "strategy_version_id": inputs.strategy_version_id,
                "parameters": parameters,
                "metrics": stored_metrics,
            }
        )
        base = results["base_open"].full
        partitions = self._partition_evidence(
            identity=identity,
            inputs=inputs,
            records=records,
            results=results,
            created_at=created_at,
        )
        self.final_write_hook()
        try:
            self._persist_once(
                identity,
                inputs,
                records,
                rejections,
                base,
                parameters,
                stored_metrics,
                checksum,
                evidence,
                trial,
                outcomes,
                dsr,
                partitions,
                created_at,
            )
        except IntegrityError:
            self._assert_existing(identity, records, rejections, partitions, checksum)

    def _persist_once(
        self,
        identity: str,
        inputs: StrategyBacktestInputs,
        records: tuple[BacktestScenarioRecord, ...],
        rejections: tuple[BacktestRejectionRecord, ...],
        base: PairedStrategyResult,
        parameters: Mapping[str, object],
        metrics: Mapping[str, object],
        checksum: str,
        evidence: PortfolioBacktestEvidenceBundle,
        trial: StrategyBacktestTrialRecord,
        outcomes: tuple[ScenarioOutcome, ...],
        dsr: StrategyDsrEvidence,
        partitions: tuple[PartitionEvidence, ...],
        created_at: datetime,
    ) -> None:
        existing_seen = False
        with ResearchUnitOfWork(self.database) as unit:
            session = unit.session
            if session is None:
                raise RuntimeError("research unit of work did not open a session")
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            self.input_authority.verify(inputs)
            self._verify_evidence(inputs, evidence)
            self._verify_partition_files(partitions)
            stored_trial = unit.backtests.get_strategy_trial(trial.id)
            if stored_trial != trial:
                raise ValueError("strategy trial reservation authority changed")
            existing = session.get(BacktestORM, identity)
            if existing is not None:
                unit.rollback()
                existing_seen = True
            else:
                session.add(
                    BacktestORM(
                        id=identity,
                        snapshot_id=inputs.source_snapshot_id,
                        mode="live",
                        strategy=inputs.strategy_version_id,
                        strategy_version_id=inputs.strategy_version_id,
                        parameters_json=dict(parameters),
                        metrics_json=dict(metrics),
                        checksum=checksum,
                        created_at=created_at,
                    )
                )
                session.flush()
                rejection_map = {
                    record.id: tuple(
                        rejection for rejection in rejections if rejection.scenario_id == record.id
                    )
                    for record in records
                }
                unit.backtests.add_promotion_scenarios(
                    records,
                    rejections=rejection_map,
                )
                session.add_all(
                    BacktestScenarioPartitionORM(
                        id=partition.id,
                        scenario_id=partition.scenario_id,
                        partition=partition.partition,
                        start_session=partition.start_session,
                        end_session=partition.end_session,
                        axis_json=list(partition.axis_json),
                        axis_checksum=partition.axis_checksum,
                        candidate_result_json=_plain_json(partition.candidate_result_json),
                        candidate_result_checksum=partition.candidate_result_checksum,
                        formal_result_json=_plain_json(partition.formal_result_json),
                        formal_result_checksum=partition.formal_result_checksum,
                        comparison_metrics_json=_plain_json(partition.comparison_metrics_json),
                        authority_json=_plain_json(partition.authority_json),
                        artifact_manifest_json=_plain_json(partition.artifact_manifest_json),
                        checksum=partition.checksum,
                        created_at=partition.created_at,
                    )
                    for partition in partitions
                )
                session.flush()
                nav = _nav(base.candidate)
                benchmark = _nav(base.formal)
                if nav.empty or benchmark.empty:
                    raise ValueError("complete base scenario lacks exact result evidence")
                aligned_benchmark = benchmark.reindex(nav.index)
                if aligned_benchmark.isna().any():
                    raise ValueError("complete base scenario benchmark is misaligned")
                drawdown_source = pd.Series([self._INITIAL_CASH, *nav.tolist()], dtype=float)
                drawdown_values = drawdown_source.div(drawdown_source.cummax()).sub(1.0).iloc[1:]
                drawdown_values.index = nav.index
                session.add_all(
                    BacktestEquityORM(
                        backtest_id=identity,
                        session=session_date,
                        nav=float(nav.loc[session_date]),
                        benchmark_nav=float(aligned_benchmark.loc[session_date]),
                        drawdown=float(drawdown_values.loc[session_date]),
                    )
                    for session_date in nav.index
                )
                session.add_all(
                    BacktestTradeORM(
                        backtest_id=identity,
                        signal_session=trade.signal_session,
                        session=trade.session,
                        ticker=trade.ticker,
                        shares=trade.shares,
                        price=trade.execution_price,
                        cost=trade.total_cost,
                    )
                    for trade in base.candidate.trades
                )
                self._complete_trial(
                    trial,
                    inputs,
                    evidence,
                    status="completed",
                    reason_code=None,
                    outcomes=outcomes,
                    gates=tuple(
                        StrategyGate(
                            item["code"],
                            item["state"],
                            item["actual"],
                            item["threshold"],
                            item["reason"],
                        )
                        for item in metrics["gates"]  # type: ignore[index]
                    ),
                    dsr_evidence=dsr.to_json(),
                    unit=unit,
                )
                unit.commit()
        if existing_seen:
            self._assert_existing(identity, records, rejections, partitions, checksum)

    def _assert_existing(
        self,
        identity: str,
        records: Sequence[BacktestScenarioRecord],
        rejections: Sequence[BacktestRejectionRecord],
        partitions: Sequence[PartitionEvidence],
        checksum: str,
    ) -> None:
        with self.database.session_factory() as session:
            parent = session.get(BacktestORM, identity)
            rows = tuple(
                session.scalars(
                    select(BacktestScenarioORM)
                    .where(BacktestScenarioORM.backtest_id == identity)
                    .order_by(BacktestScenarioORM.scenario)
                ).all()
            )
            rejection_rows = tuple(
                session.scalars(
                    select(BacktestRejectionORM)
                    .join(
                        BacktestScenarioORM,
                        BacktestScenarioORM.id == BacktestRejectionORM.scenario_id,
                    )
                    .where(BacktestScenarioORM.backtest_id == identity)
                ).all()
            )
            partition_rows = tuple(
                session.scalars(
                    select(BacktestScenarioPartitionORM)
                    .join(
                        BacktestScenarioORM,
                        BacktestScenarioORM.id == BacktestScenarioPartitionORM.scenario_id,
                    )
                    .where(BacktestScenarioORM.backtest_id == identity)
                    .order_by(
                        BacktestScenarioPartitionORM.scenario_id,
                        BacktestScenarioPartitionORM.partition,
                    )
                ).all()
            )
            equity_rows = tuple(
                session.scalars(
                    select(BacktestEquityORM)
                    .where(BacktestEquityORM.backtest_id == identity)
                    .order_by(BacktestEquityORM.session)
                ).all()
            )
            trade_rows = tuple(
                session.scalars(
                    select(BacktestTradeORM)
                    .where(BacktestTradeORM.backtest_id == identity)
                    .order_by(BacktestTradeORM.id)
                ).all()
            )
        self._verify_partition_files(partitions)
        expected = {record.scenario: record.checksum for record in records}
        actual: dict[str, str] = {}
        for row in rows:
            row_checksum = canonical_checksum(
                {
                    "backtest_id": row.backtest_id,
                    "strategy_version_id": row.strategy_version_id,
                    "protocol": row.protocol,
                    "scenario": row.scenario,
                    "execution_protocol_json": row.execution_protocol_json,
                    "start_session": row.start_session,
                    "end_session": row.end_session,
                    "folds_json": row.folds_json,
                    "costs_json": row.costs_json,
                    "delay_sessions": row.delay_sessions,
                    "capacity_json": row.capacity_json,
                    "metrics_json": row.metrics_json,
                }
            )
            if row_checksum != row.checksum:
                raise ValueError("immutable strategy backtest conflict")
            actual[row.scenario] = row.checksum
        expected_rejections = tuple(sorted(_rejection_semantics(item) for item in rejections))
        actual_rejections = tuple(
            sorted(
                (
                    row.scenario_id,
                    row.signal_session,
                    row.execution_session,
                    row.ticker,
                    row.action,
                    row.requested_shares,
                    row.reason_code,
                    canonical_checksum(row.details_json),
                )
                for row in rejection_rows
            )
        )
        expected_partitions = {
            (partition.scenario_id, partition.partition): partition for partition in partitions
        }
        actual_partitions: dict[tuple[str, str], str] = {}
        scenario_names = {row.id: row.scenario for row in rows}
        for row in partition_rows:
            scenario_name = scenario_names.get(row.scenario_id)
            if scenario_name is None:
                raise ValueError("immutable strategy backtest conflict")
            row_payload = {
                "schema_version": 1,
                "backtest_id": identity,
                "scenario_id": row.scenario_id,
                "scenario": scenario_name,
                "partition": row.partition,
                "axis": row.axis_json,
                "axis_checksum": row.axis_checksum,
                "candidate": row.candidate_result_json,
                "formal": row.formal_result_json,
                "metrics": row.comparison_metrics_json,
                "authority": row.authority_json,
                "artifact_manifest": row.artifact_manifest_json,
            }
            if canonical_checksum(row_payload) != row.checksum:
                raise ValueError("immutable strategy backtest conflict")
            proposed = expected_partitions.get((row.scenario_id, row.partition))
            if proposed is None or (
                row.start_session != proposed.start_session
                or row.end_session != proposed.end_session
                or tuple(row.axis_json) != proposed.axis_json
                or row.axis_checksum != proposed.axis_checksum
                or row.candidate_result_json != _plain_json(proposed.candidate_result_json)
                or row.candidate_result_checksum != proposed.candidate_result_checksum
                or row.formal_result_json != _plain_json(proposed.formal_result_json)
                or row.formal_result_checksum != proposed.formal_result_checksum
                or row.comparison_metrics_json != _plain_json(proposed.comparison_metrics_json)
                or row.authority_json != _plain_json(proposed.authority_json)
                or row.artifact_manifest_json != _plain_json(proposed.artifact_manifest_json)
                or row.checksum != proposed.checksum
            ):
                raise ValueError("immutable strategy backtest conflict")
            actual_partitions[(row.scenario_id, row.partition)] = row.checksum

        base_partition = next(
            partition
            for partition in partitions
            if partition.partition == "full"
            and scenario_names.get(partition.scenario_id) == "base_open"
        )
        candidate_daily = base_partition.candidate_result_json["daily"]
        formal_daily = base_partition.formal_result_json["daily"]
        candidate_nav = [float(item["nav"]) for item in candidate_daily]  # type: ignore[index]
        formal_nav = [float(item["nav"]) for item in formal_daily]  # type: ignore[index]
        drawdown_values = pd.Series([self._INITIAL_CASH, *candidate_nav], dtype=float)
        drawdown_values = drawdown_values.div(drawdown_values.cummax()).sub(1.0).iloc[1:]
        expected_equity = tuple(
            (
                date.fromisoformat(candidate["session"]),  # type: ignore[arg-type,index]
                candidate_value,
                formal_value,
                float(drawdown),
            )
            for candidate, candidate_value, formal_value, drawdown in zip(
                candidate_daily,
                candidate_nav,
                formal_nav,
                drawdown_values,
                strict=True,
            )
        )
        actual_equity = tuple(
            (row.session, row.nav, row.benchmark_nav, row.drawdown) for row in equity_rows
        )
        expected_trades = tuple(
            (
                date.fromisoformat(item["signal_session"]),  # type: ignore[arg-type,index]
                date.fromisoformat(item["session"]),  # type: ignore[arg-type,index]
                item["ticker"],  # type: ignore[index]
                item["shares"],  # type: ignore[index]
                item["execution_price"],  # type: ignore[index]
                item["total_cost"],  # type: ignore[index]
            )
            for item in base_partition.candidate_result_json["trades"]  # type: ignore[union-attr]
        )
        actual_trades = tuple(
            (row.signal_session, row.session, row.ticker, row.shares, row.price, row.cost)
            for row in trade_rows
        )
        parent_checksum = (
            None
            if parent is None
            else canonical_checksum(
                {
                    "id": parent.id,
                    "snapshot_id": parent.snapshot_id,
                    "mode": parent.mode,
                    "strategy": parent.strategy,
                    "strategy_version_id": parent.strategy_version_id,
                    "parameters": parent.parameters_json,
                    "metrics": parent.metrics_json,
                }
            )
        )
        if (
            parent is None
            or parent.checksum != checksum
            or parent_checksum != checksum
            or actual != expected
            or actual_rejections != expected_rejections
            or set(actual_partitions) != set(expected_partitions)
            or actual_equity != expected_equity
            or actual_trades != expected_trades
        ):
            raise ValueError("immutable strategy backtest conflict")


def _plain_json(value: object) -> object:
    if isinstance(value, Mapping):
        return {key: _plain_json(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_plain_json(item) for item in value]
    return value


__all__ = [
    "DatabaseStrategyBacktestInputAuthority",
    "PROMOTION_SCENARIOS",
    "ScenarioSpec",
    "ScenarioOutcome",
    "StrategyBacktestInputs",
    "StrategyBacktestRun",
    "StrategyBacktestService",
    "StrategyGate",
    "StrategyPromotionMetrics",
    "evaluate_strategy_gates",
    "_strategy_backtest_inputs",
]
