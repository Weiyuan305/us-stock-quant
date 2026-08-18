"""Fixed, LIVE-only strategy-promotion backtest orchestration.

The module owns the immutable scenario registry and gate boundaries.  It is an
offline research boundary: it has no broker, order-submission, or provider
network capability.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Literal, Protocol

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
class StrategyGate:
    code: str
    state: GateState
    actual: float | int | None
    threshold: float | int
    reason: str


@dataclass(frozen=True, slots=True, init=False)
class StrategyBacktestInputs:
    strategy_version_id: str
    parent_version_id: str | None
    context_snapshot_id: str
    context_checksum: str
    source_snapshot_id: str
    strategy: StrategyRecipe
    factor_scores: pd.DataFrame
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
        ):
            value = getattr(self, field)
            if type(value) is not str or not value or value != value.strip() or len(value) > 64:
                raise ValueError(f"{field} is invalid")
        for field in ("context_checksum", "authority_checksum", "checksum"):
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
        required = {"session", "ticker", "available_at", *factor_ids}
        frame = self.factor_scores
        if (
            not isinstance(frame, pd.DataFrame)
            or set(frame.columns) != required
            or frame.empty
            or frame.duplicated(["session", "ticker"]).any()
        ):
            raise ValueError("strategy factor score evidence is invalid")
        if tuple(sorted(frame["session"].unique())) != all_sessions:
            raise ValueError("strategy factor scores must cover the exact session axis")
        if any(type(value) is not date for value in frame["session"]):
            raise ValueError("strategy factor score sessions are invalid")
        available = pd.to_datetime(frame["available_at"], utc=True, errors="raise")
        if available.isna().any():
            raise ValueError("strategy factor score availability is invalid")
        closes = {
            session: pd.Timestamp(calendar.session_close(session)) for session in all_sessions
        }
        expected_available = pd.Series(
            (closes[session] for session in frame["session"]),
            index=frame.index,
            dtype="datetime64[ns, UTC]",
        )
        if not available.equals(expected_available):
            raise ValueError("strategy factor scores must use the exact XNYS session close")
        for factor_id in factor_ids:
            values = pd.to_numeric(frame[factor_id], errors="coerce")
            if values.replace([np.inf, -np.inf], np.nan).isna().all():
                raise ValueError("strategy factor scores cannot be entirely unavailable")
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
        "parent_version_id": value.parent_version_id,
        "context_snapshot_id": value.context_snapshot_id,
        "context_checksum": value.context_checksum,
        "source_snapshot_id": value.source_snapshot_id,
        "strategy": value.strategy.to_json(),
        "factor_scores": _frame_identity(value.factor_scores),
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
) -> StrategyBacktestInputs:
    value = object.__new__(StrategyBacktestInputs)
    fields: dict[str, object] = {
        "strategy_version_id": strategy_version_id,
        "parent_version_id": parent_version_id,
        "context_snapshot_id": context_snapshot_id,
        "context_checksum": context_checksum,
        "source_snapshot_id": source_snapshot_id,
        "strategy": strategy,
        "factor_scores": factor_scores.copy(deep=True),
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
                if (
                    context.manifest_json.get("context_checksum") != context.checksum
                    or canonical_checksum(manifest_identity) != context.checksum
                    or type(source_snapshot_id) is not str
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
                }
            )
            return _strategy_backtest_inputs(
                strategy_version_id=strategy_version_id,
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


def _aligned_returns(result: StrategyBacktestResult) -> tuple[pd.Series, pd.Series]:
    candidate = _nav(result)
    benchmark = _benchmark(result)
    if candidate.empty or benchmark.empty:
        return pd.Series(dtype=float), pd.Series(dtype=float)
    aligned = pd.concat(
        (candidate.rename("candidate"), benchmark.rename("benchmark")), axis=1, join="inner"
    ).dropna()
    return _returns(aligned["candidate"]), _returns(aligned["benchmark"])


def _information_ratio(result: StrategyBacktestResult) -> float | None:
    candidate, benchmark = _aligned_returns(result)
    if len(candidate) < 2 or len(candidate) != len(benchmark):
        return None
    excess = candidate.sub(benchmark)
    standard = float(excess.std(ddof=1))
    if not math.isfinite(standard) or standard <= 0:
        return None
    return float(excess.mean() / standard * math.sqrt(252.0))


def _excess_return(result: StrategyBacktestResult) -> float | None:
    candidate = _total_return(_nav(result))
    benchmark = _total_return(_benchmark(result))
    return None if candidate is None or benchmark is None else candidate - benchmark


def _portfolio_valid(results: Sequence[StrategyBacktestResult]) -> int:
    for result in results:
        if result.status != "completed" or not result.daily:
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
    return 1


def _maximum_adv(results: Sequence[StrategyBacktestResult]) -> float:
    maximum = 0.0
    for result in results:
        for trade in result.trades:
            if trade.adv_shares <= 0:
                return math.inf
            maximum = max(maximum, abs(trade.shares) / trade.adv_shares)
    return maximum


def _promotion_metrics(
    inputs: StrategyBacktestInputs,
    results: Mapping[
        str,
        tuple[StrategyBacktestResult, tuple[StrategyBacktestResult, ...], StrategyBacktestResult],
    ],
) -> StrategyPromotionMetrics:
    base_full, base_folds, base_holdout = results["base_open"]
    del base_full
    holdout_returns, benchmark_returns = _aligned_returns(base_holdout)
    holdout_sharpe = _sharpe(holdout_returns)
    benchmark_sharpe = _sharpe(benchmark_returns)
    sharpe_gain = (
        None
        if holdout_sharpe is None or benchmark_sharpe is None
        else holdout_sharpe - benchmark_sharpe
    )
    holdout_excess = _excess_return(base_holdout)
    candidate_drawdown = _drawdown_magnitude(_nav(base_holdout))
    benchmark_drawdown = _drawdown_magnitude(_benchmark(base_holdout))
    drawdown_degradation = (
        None
        if candidate_drawdown is None or benchmark_drawdown is None
        else candidate_drawdown - benchmark_drawdown
    )
    fold_comparisons: list[bool] = []
    for result in base_folds:
        candidate_returns, formal_returns = _aligned_returns(result)
        candidate_sharpe = _sharpe(candidate_returns)
        formal_sharpe = _sharpe(formal_returns)
        if candidate_sharpe is None or formal_sharpe is None:
            fold_comparisons = []
            break
        fold_comparisons.append(candidate_sharpe > formal_sharpe)
    better_fold_ratio = (
        float(sum(fold_comparisons) / len(fold_comparisons)) if fold_comparisons else None
    )
    cost_30 = results["cost_30"][2]
    cost_50 = results["cost_50"][2]
    delayed = results["delay_one_session"][2]
    stress_return = _total_return(_nav(cost_50))
    delayed_excess = _excess_return(delayed)
    excess_15 = holdout_excess
    excess_30 = _excess_return(cost_30)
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
        result for full, folds, holdout in results.values() for result in (full, *folds, holdout)
    )
    return StrategyPromotionMetrics(
        holdout_sharpe=holdout_sharpe,
        holdout_sharpe_gain=sharpe_gain,
        holdout_net_return_gain=holdout_excess,
        drawdown_degradation=drawdown_degradation,
        better_fold_ratio=better_fold_ratio,
        cost_30bps_ir=_information_ratio(cost_30),
        stress_holdout_return=stress_return,
        delayed_excess_return=delayed_excess,
        breakeven_cost_multiple=breakeven_multiple,
        maximum_adv_participation=_maximum_adv(all_results),
        portfolio_valid=_portfolio_valid(all_results),
        deflated_sharpe_probability=inputs.deflated_sharpe_probability,
    )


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
        "metrics_json": metrics.to_json(),
    }
    return BacktestScenarioRecord(
        id=scenario_id,
        checksum=canonical_checksum(payload),
        created_at=created_at,
        **payload,  # type: ignore[arg-type]
    )


def _rejection_records(
    *,
    records: Sequence[BacktestScenarioRecord],
    results: Mapping[
        str,
        tuple[StrategyBacktestResult, tuple[StrategyBacktestResult, ...], StrategyBacktestResult],
    ],
    created_at: datetime,
) -> tuple[BacktestRejectionRecord, ...]:
    scenario_ids = {record.scenario: record.id for record in records}
    children: list[BacktestRejectionRecord] = []
    for scenario_code in sorted(results):
        full, folds, holdout = results[scenario_code]
        scoped_results = (
            ("full", full),
            *((f"fold-{index}", result) for index, result in enumerate(folds, start=1)),
            ("final_holdout", holdout),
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
    ) -> None:
        self.database = database
        self.input_authority = input_authority
        self.evidence_repository = evidence_repository
        self.backtester = backtester or PortfolioBacktester()
        self.clock = clock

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
        return self._run_promotion(identity, inputs, evidence)

    def _run_promotion(
        self,
        identity: str,
        inputs: StrategyBacktestInputs,
        evidence: PortfolioBacktestEvidenceBundle,
    ) -> StrategyBacktestRun:
        full_bounds = SimulationBounds(inputs.development_sessions[0], inputs.holdout_sessions[-1])
        holdout_bounds = SimulationBounds(inputs.holdout_sessions[0], inputs.holdout_sessions[-1])
        results: dict[
            str,
            tuple[
                StrategyBacktestResult, tuple[StrategyBacktestResult, ...], StrategyBacktestResult
            ],
        ] = {}
        outcomes: list[ScenarioOutcome] = []
        for spec in PROMOTION_SCENARIOS:
            scenario = _scenario(spec)
            full = self.backtester.run(
                strategy=inputs.strategy,
                factor_scores=inputs.factor_scores,
                evidence=evidence,
                scenario=scenario,
                initial_cash=self._INITIAL_CASH,
                simulation_bounds=full_bounds,
            )
            if full.status != "completed":
                outcomes.append(
                    ScenarioOutcome(
                        spec.code,
                        "unavailable",
                        full.reason_code,
                        full.checksum,
                        (),
                        None,
                    )
                )
                continue
            folds = tuple(
                self.backtester.run(
                    strategy=inputs.strategy,
                    factor_scores=inputs.factor_scores,
                    evidence=evidence,
                    scenario=scenario,
                    initial_cash=self._INITIAL_CASH,
                    simulation_bounds=SimulationBounds(fold.validation[0], fold.validation[-1]),
                )
                for fold in inputs.folds
            )
            holdout = self.backtester.run(
                strategy=inputs.strategy,
                factor_scores=inputs.factor_scores,
                evidence=evidence,
                scenario=scenario,
                initial_cash=self._INITIAL_CASH,
                simulation_bounds=holdout_bounds,
            )
            all_parts = (*folds, holdout)
            unavailable = next((item for item in all_parts if item.status != "completed"), None)
            if unavailable is not None:
                outcomes.append(
                    ScenarioOutcome(
                        spec.code,
                        "unavailable",
                        unavailable.reason_code,
                        full.checksum,
                        tuple(item.checksum for item in folds),
                        holdout.checksum,
                    )
                )
                continue
            results[spec.code] = (full, folds, holdout)
            outcomes.append(
                ScenarioOutcome(
                    spec.code,
                    "completed",
                    None,
                    full.checksum,
                    tuple(item.checksum for item in folds),
                    holdout.checksum,
                )
            )
        self.input_authority.verify(inputs)
        self._verify_evidence(inputs, evidence)
        if len(results) != len(PROMOTION_SCENARIOS):
            missing = {item.code for item in PROMOTION_SCENARIOS} - {item.code for item in outcomes}
            for code in sorted(missing):
                outcomes.append(ScenarioOutcome(code, "unavailable", None, identity, (), None))
            null_metrics = StrategyPromotionMetrics(*((None,) * 12))
            return _result(
                identity=identity,
                inputs=inputs,
                protocol="promotion",
                status="failed",
                outcomes=outcomes,
                metrics=null_metrics,
                gates=evaluate_strategy_gates(null_metrics),
                persisted=False,
            )
        metrics = _promotion_metrics(inputs, results)
        gates = evaluate_strategy_gates(metrics)
        if any(gate.actual is None for gate in gates):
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
        created_at = self.clock()
        if not isinstance(created_at, datetime) or created_at.tzinfo is None:
            raise ValueError("strategy backtest clock must return an aware datetime")
        records = tuple(
            _scenario_record(
                backtest_id=identity,
                spec=spec,
                inputs=inputs,
                metrics=metrics,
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

    def _persist(
        self,
        identity: str,
        inputs: StrategyBacktestInputs,
        evidence: PortfolioBacktestEvidenceBundle,
        records: tuple[BacktestScenarioRecord, ...],
        rejections: tuple[BacktestRejectionRecord, ...],
        results: Mapping[
            str,
            tuple[
                StrategyBacktestResult, tuple[StrategyBacktestResult, ...], StrategyBacktestResult
            ],
        ],
        metrics: StrategyPromotionMetrics,
        gates: tuple[StrategyGate, ...],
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
            "scenario_results": {
                code: {
                    "full": full.checksum,
                    "folds": [item.checksum for item in folds],
                    "final_holdout": holdout.checksum,
                }
                for code, (full, folds, holdout) in sorted(results.items())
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
        base = results["base_open"][0]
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
                created_at,
            )
        except IntegrityError:
            self._assert_existing(identity, records, rejections, checksum)

    def _persist_once(
        self,
        identity: str,
        inputs: StrategyBacktestInputs,
        records: tuple[BacktestScenarioRecord, ...],
        rejections: tuple[BacktestRejectionRecord, ...],
        base: StrategyBacktestResult,
        parameters: Mapping[str, object],
        metrics: Mapping[str, object],
        checksum: str,
        created_at: datetime,
    ) -> None:
        existing_seen = False
        with ResearchUnitOfWork(self.database) as unit:
            session = unit.session
            if session is None:
                raise RuntimeError("research unit of work did not open a session")
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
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
                nav = _nav(base)
                benchmark = _benchmark(base)
                if nav.empty or benchmark.empty:
                    raise ValueError("complete base scenario lacks exact result evidence")
                aligned_benchmark = benchmark.reindex(nav.index)
                if aligned_benchmark.isna().any():
                    raise ValueError("complete base scenario benchmark is misaligned")
                drawdown = nav.div(nav.cummax()).sub(1.0)
                session.add_all(
                    BacktestEquityORM(
                        backtest_id=identity,
                        session=session_date,
                        nav=float(nav.loc[session_date]),
                        benchmark_nav=float(aligned_benchmark.loc[session_date]),
                        drawdown=float(drawdown.loc[session_date]),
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
                    for trade in base.trades
                )
                unit.commit()
        if existing_seen:
            self._assert_existing(identity, records, rejections, checksum)

    def _assert_existing(
        self,
        identity: str,
        records: Sequence[BacktestScenarioRecord],
        rejections: Sequence[BacktestRejectionRecord],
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
        expected = {record.scenario: record.checksum for record in records}
        actual = {row.scenario: row.checksum for row in rows}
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
        if (
            parent is None
            or parent.checksum != checksum
            or actual != expected
            or actual_rejections != expected_rejections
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
