"""Deterministic, offline factor promotion statistics.

The Deflated Sharpe Ratio follows Bailey and Lopez de Prado's normal
approximation.  For the exact immutable trial registry, the expected maximum
Sharpe is estimated from the registry's OOS Sharpe dispersion and the
Euler-Mascheroni weighted normal quantiles.  The observed non-overlapping
horizon return Sharpe is standardized with effective sample size, skewness,
and Pearson kurtosis before applying the standard normal CDF.  No random
simulation or request-provided trial count is used.  The fixed promotion
policy applies a 0.25 annualized Sharpe dispersion floor and, from the second
issued attempt onward, a 0.10 annualized penalty floor.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from statistics import NormalDist
from types import MappingProxyType

import exchange_calendars as xcals
import numpy as np
import pandas as pd

from us_stock_quant.application.point_in_time import ResearchPanel
from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.research_protocol import (
    FACTOR_GATE_REGISTRY_V1,
    FACTOR_PROMOTION_V1,
    FactorEvaluation,
    FactorGate,
    FactorRecipe,
    FactorSource,
    PromotionPolicy,
    canonical_factor_id,
    validate_promotion_policy,
)
from us_stock_quant.domain.signals import canonical_checksum

_HORIZONS = (1, 5, 20, 60)
_EULER_MASCHERONI = 0.5772156649015329
_METRIC_CACHE: dict[tuple[str, str, str], FactorMetricResult] = {}


def _checksum(value: str, *, field: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ValueError(f"{field} must be a canonical SHA-256 checksum")
    return value


def _finite(value: object, *, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be finite")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{field} must be finite")
    return result


@dataclass(frozen=True, slots=True)
class ExistingFactorEvidence:
    factor_version_id: str
    direction: int
    weight: float | None
    aligned_values: tuple[tuple[date, str, float], ...]
    aligned_series_checksum: str

    def __post_init__(self) -> None:
        if not isinstance(self.factor_version_id, str) or not self.factor_version_id.strip():
            raise ValueError("existing factor version id must be non-blank")
        if type(self.direction) is not int or self.direction not in {-1, 1}:
            raise ValueError("existing factor direction must be -1 or 1")
        weight = (
            None if self.weight is None else _finite(self.weight, field="existing factor weight")
        )
        if weight is not None and weight <= 0:
            raise ValueError("existing factor weight must be positive")
        rows = tuple(self.aligned_values)
        normalized: list[tuple[date, str, float]] = []
        for session, ticker, value in rows:
            if type(session) is not date or not isinstance(ticker, str) or not ticker.strip():
                raise ValueError("existing factor aligned key is invalid")
            normalized.append((session, ticker, _finite(value, field="existing factor value")))
        materialized = tuple(normalized)
        keys = tuple((session, ticker) for session, ticker, _ in materialized)
        if tuple(sorted(set(keys))) != keys:
            raise ValueError("existing factor aligned keys must be complete and canonical")
        expected = canonical_checksum(
            {
                "factor_version_id": self.factor_version_id,
                "direction": self.direction,
                "weight": weight,
                "aligned_values": [
                    [session.isoformat(), ticker, value] for session, ticker, value in materialized
                ],
            }
        )
        if self.aligned_series_checksum != expected:
            raise ValueError("existing factor aligned series checksum is stale")
        object.__setattr__(self, "weight", weight)
        object.__setattr__(self, "aligned_values", materialized)

    @classmethod
    def create(
        cls,
        *,
        factor_version_id: str,
        direction: int,
        aligned_values: Sequence[tuple[date, str, float]],
        weight: float | None = None,
    ) -> ExistingFactorEvidence:
        rows = tuple(
            (session, ticker, _finite(value, field="existing factor value"))
            for session, ticker, value in aligned_values
        )
        normalized_weight = (
            None if weight is None else _finite(weight, field="existing factor weight")
        )
        checksum = canonical_checksum(
            {
                "factor_version_id": factor_version_id,
                "direction": direction,
                "weight": normalized_weight,
                "aligned_values": [
                    [session.isoformat(), ticker, value] for session, ticker, value in rows
                ],
            }
        )
        return cls(factor_version_id, direction, normalized_weight, rows, checksum)


@dataclass(frozen=True, slots=True)
class ExistingFactorRegistryEvidence:
    full_key_grid: tuple[tuple[date, str], ...]
    factors: tuple[ExistingFactorEvidence, ...]
    registry_checksum: str

    def __post_init__(self) -> None:
        keys = tuple(self.full_key_grid)
        if tuple(sorted(set(keys))) != keys or any(
            type(session) is not date or not isinstance(ticker, str) or not ticker.strip()
            for session, ticker in keys
        ):
            raise ValueError("existing factor full key grid must be canonical")
        factors = tuple(self.factors)
        ids = tuple(item.factor_version_id for item in factors)
        if tuple(sorted(ids)) != ids or len(ids) != len(set(ids)):
            raise ValueError("existing factor registry ids must be unique and canonical")
        for factor in factors:
            factor_keys = tuple((session, ticker) for session, ticker, _ in factor.aligned_values)
            if factor_keys != keys:
                raise ValueError("existing factor registry must cover the complete OOS key grid")
        supplied_weights = tuple(factor.weight for factor in factors)
        if any(weight is not None for weight in supplied_weights) and any(
            weight is None for weight in supplied_weights
        ):
            raise ValueError("existing factor registry weights must be all fixed or all omitted")
        payload = {
            "full_key_grid": [[session.isoformat(), ticker] for session, ticker in keys],
            "factors": [
                {
                    "factor_version_id": factor.factor_version_id,
                    "direction": factor.direction,
                    "weight": factor.weight,
                    "aligned_series_checksum": factor.aligned_series_checksum,
                }
                for factor in factors
            ],
        }
        if self.registry_checksum != canonical_checksum(payload):
            raise ValueError("existing factor registry checksum is stale")
        object.__setattr__(self, "full_key_grid", keys)
        object.__setattr__(self, "factors", factors)

    @classmethod
    def create(
        cls,
        full_key_grid: Sequence[tuple[date, str]],
        factors: Sequence[ExistingFactorEvidence],
    ) -> ExistingFactorRegistryEvidence:
        keys = tuple(full_key_grid)
        ordered = tuple(factors)
        payload = {
            "full_key_grid": [[session.isoformat(), ticker] for session, ticker in keys],
            "factors": [
                {
                    "factor_version_id": factor.factor_version_id,
                    "direction": factor.direction,
                    "weight": factor.weight,
                    "aligned_series_checksum": factor.aligned_series_checksum,
                }
                for factor in ordered
            ],
        }
        return cls(keys, ordered, canonical_checksum(payload))

    @classmethod
    def empty(cls, full_key_grid: Sequence[tuple[date, str]]) -> ExistingFactorRegistryEvidence:
        return cls.create(full_key_grid, ())


@dataclass(frozen=True, slots=True)
class TrialEvidence:
    trial_id: str
    sequence: int
    state: str
    oos_sharpe: float | None
    evaluation_checksum: str

    def __post_init__(self) -> None:
        if not isinstance(self.trial_id, str) or not self.trial_id.strip():
            raise ValueError("trial id must be non-blank")
        _exact_positive_integer(self.sequence, field="trial sequence")
        if self.state != "COMPLETED":
            raise ValueError("historical trial state must be COMPLETED")
        if self.oos_sharpe is not None:
            object.__setattr__(
                self, "oos_sharpe", _finite(self.oos_sharpe, field="trial OOS Sharpe")
            )
        _checksum(self.evaluation_checksum, field="trial evaluation checksum")

    @classmethod
    def create(
        cls,
        *,
        trial_id: str,
        sequence: int,
        oos_sharpe: float | None,
        evaluation_checksum: str,
    ) -> TrialEvidence:
        return cls(trial_id, sequence, "COMPLETED", oos_sharpe, evaluation_checksum)


@dataclass(frozen=True, slots=True)
class TrialRegistryEvidence:
    trials: tuple[TrialEvidence, ...]
    registry_checksum: str

    def __post_init__(self) -> None:
        trials = tuple(self.trials)
        ids = tuple(item.trial_id for item in trials)
        if len(ids) != len(set(ids)):
            raise ValueError("trial registry ids must be unique")
        sequences = tuple(item.sequence for item in trials)
        if tuple(sorted(set(sequences))) != sequences:
            raise ValueError("completed trial sequences must be unique and append-only")
        payload = [
            {
                "trial_id": trial.trial_id,
                "sequence": trial.sequence,
                "state": trial.state,
                "oos_sharpe": trial.oos_sharpe,
                "evaluation_checksum": trial.evaluation_checksum,
            }
            for trial in trials
        ]
        if self.registry_checksum != canonical_checksum(payload):
            raise ValueError("trial registry checksum is stale")
        object.__setattr__(self, "trials", trials)

    @classmethod
    def create(cls, trials: Sequence[TrialEvidence]) -> TrialRegistryEvidence:
        ordered = tuple(trials)
        payload = [
            {
                "trial_id": trial.trial_id,
                "sequence": trial.sequence,
                "state": trial.state,
                "oos_sharpe": trial.oos_sharpe,
                "evaluation_checksum": trial.evaluation_checksum,
            }
            for trial in ordered
        ]
        return cls(ordered, canonical_checksum(payload))

    @classmethod
    def empty(cls) -> TrialRegistryEvidence:
        return cls.create(())


def _initial_registry_checksum(full_key_grid: Sequence[tuple[date, str]]) -> str:
    return canonical_checksum(
        {
            "existing_factor_registry_checksum": ExistingFactorRegistryEvidence.empty(
                full_key_grid
            ).registry_checksum,
            "completed_trial_registry_checksum": TrialRegistryEvidence.empty().registry_checksum,
        }
    )


@dataclass(frozen=True, slots=True)
class JudgeRegistrySnapshot:
    context_snapshot_id: str
    factor_version_id: str
    existing_factors: ExistingFactorRegistryEvidence
    completed_trials: TrialRegistryEvidence
    current_attempt_id: str
    current_attempt_sequence: int
    initial_registry_checksum: str
    context_registry_checksum: str
    penalty_floor: float
    dispersion_floor: float
    snapshot_checksum: str
    data_manifest_checksum: str
    panel_evidence_checksum: str
    factor_recipe_checksum: str
    judge_policy_version: str
    judge_policy_checksum: str
    context_checksum: str
    context_manifest_checksum: str
    authority_lineage_checksum: str

    def __post_init__(self) -> None:
        if not isinstance(self.context_snapshot_id, str) or not self.context_snapshot_id.strip():
            raise ValueError("Judge snapshot context id must be non-blank")
        if not isinstance(self.factor_version_id, str) or not self.factor_version_id.strip():
            raise ValueError("Judge snapshot factor id must be non-blank")
        if not isinstance(self.existing_factors, ExistingFactorRegistryEvidence):
            raise ValueError("Judge snapshot existing factors must be typed")
        if not isinstance(self.completed_trials, TrialRegistryEvidence):
            raise ValueError("Judge snapshot completed trials must be typed")
        if not isinstance(self.current_attempt_id, str) or not self.current_attempt_id.strip():
            raise ValueError("Judge current attempt id must be non-blank")
        if self.current_attempt_id in {trial.trial_id for trial in self.completed_trials.trials}:
            raise ValueError("Judge current attempt must not duplicate a historical trial")
        sequence = _exact_positive_integer(
            self.current_attempt_sequence, field="current attempt sequence"
        )
        completed_sequences = tuple(trial.sequence for trial in self.completed_trials.trials)
        if completed_sequences and sequence <= completed_sequences[-1]:
            raise ValueError("current attempt sequence must follow all completed trials")
        for field, value in (
            ("data manifest checksum", self.data_manifest_checksum),
            ("panel evidence checksum", self.panel_evidence_checksum),
            ("factor recipe checksum", self.factor_recipe_checksum),
            ("Judge policy checksum", self.judge_policy_checksum),
            ("context checksum", self.context_checksum),
            ("context manifest checksum", self.context_manifest_checksum),
            ("authority lineage checksum", self.authority_lineage_checksum),
        ):
            _checksum(value, field=field)
        if self.factor_recipe_checksum != self.factor_version_id:
            raise ValueError("Judge factor recipe checksum is stale")
        if self.judge_policy_version != FACTOR_PROMOTION_V1.version:
            raise ValueError("Judge policy version is stale")
        if self.judge_policy_checksum != canonical_checksum(asdict(FACTOR_PROMOTION_V1)):
            raise ValueError("Judge policy checksum is stale")
        expected_initial = _initial_registry_checksum(self.existing_factors.full_key_grid)
        if self.initial_registry_checksum != expected_initial:
            raise ValueError("Judge initial registry checksum is stale")
        context_payload = {
            "initial_registry_checksum": expected_initial,
            "existing_factor_registry_checksum": self.existing_factors.registry_checksum,
            "completed_trial_registry_checksum": self.completed_trials.registry_checksum,
            "current_attempt_id": self.current_attempt_id,
            "current_attempt_sequence": sequence,
            "data_manifest_checksum": self.data_manifest_checksum,
            "panel_evidence_checksum": self.panel_evidence_checksum,
            "factor_recipe_checksum": self.factor_recipe_checksum,
            "judge_policy_version": self.judge_policy_version,
            "judge_policy_checksum": self.judge_policy_checksum,
            "context_checksum": self.context_checksum,
            "context_manifest_checksum": self.context_manifest_checksum,
            "authority_lineage_checksum": self.authority_lineage_checksum,
        }
        expected_context = canonical_checksum(context_payload)
        if self.context_registry_checksum != expected_context:
            raise ValueError("Judge context registry checksum is stale")
        penalty_floor = _finite(self.penalty_floor, field="trial penalty floor")
        dispersion_floor = _finite(self.dispersion_floor, field="trial dispersion floor")
        if penalty_floor < 0 or dispersion_floor < 0:
            raise ValueError("trial penalty and dispersion floors must be nonnegative")
        snapshot_payload = {
            "context_snapshot_id": self.context_snapshot_id,
            "factor_version_id": self.factor_version_id,
            "context_registry_checksum": expected_context,
            "penalty_floor": penalty_floor,
            "dispersion_floor": dispersion_floor,
            "data_manifest_checksum": self.data_manifest_checksum,
            "panel_evidence_checksum": self.panel_evidence_checksum,
            "factor_recipe_checksum": self.factor_recipe_checksum,
            "judge_policy_version": self.judge_policy_version,
            "judge_policy_checksum": self.judge_policy_checksum,
            "context_checksum": self.context_checksum,
            "context_manifest_checksum": self.context_manifest_checksum,
            "authority_lineage_checksum": self.authority_lineage_checksum,
        }
        if self.snapshot_checksum != canonical_checksum(snapshot_payload):
            raise ValueError("Judge registry snapshot checksum is stale")
        object.__setattr__(self, "penalty_floor", penalty_floor)
        object.__setattr__(self, "dispersion_floor", dispersion_floor)


_REPOSITORY_JUDGE_PROVIDER_SEAL = object()


class JudgeEvidenceProvider:
    """Nominal sealed authority; production construction belongs to FactorRepository."""

    __slots__ = ()

    def __init_subclass__(cls, *, _seal: object | None = None, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)
        if _seal is not None and _seal is not _REPOSITORY_JUDGE_PROVIDER_SEAL:
            raise TypeError("Judge evidence provider implementations are sealed")

    def load_snapshot(self, *, recipe: FactorRecipe, panel: ResearchPanel) -> JudgeRegistrySnapshot:
        raise NotImplementedError

    def verify_snapshot(self, snapshot: JudgeRegistrySnapshot) -> None:
        raise NotImplementedError


def _make_judge_registry_snapshot(
    *,
    context_snapshot_id: str,
    factor_version_id: str,
    existing_factors: ExistingFactorRegistryEvidence,
    completed_trials: TrialRegistryEvidence,
    current_attempt_id: str,
    current_attempt_sequence: int,
    penalty_floor: float,
    dispersion_floor: float,
    data_manifest_checksum: str | None = None,
    panel_evidence_checksum: str | None = None,
    factor_recipe_checksum: str | None = None,
    judge_policy_version: str = FACTOR_PROMOTION_V1.version,
    judge_policy_checksum: str | None = None,
    context_checksum: str | None = None,
    context_manifest_checksum: str | None = None,
    authority_lineage_checksum: str | None = None,
) -> JudgeRegistrySnapshot:
    data_manifest_checksum = data_manifest_checksum or canonical_checksum(
        {"test_panel": context_snapshot_id, "factor_version_id": factor_version_id}
    )
    panel_evidence_checksum = panel_evidence_checksum or canonical_checksum(
        {
            "test_panel_evidence": context_snapshot_id,
            "factor_version_id": factor_version_id,
        }
    )
    factor_recipe_checksum = factor_recipe_checksum or factor_version_id
    judge_policy_checksum = judge_policy_checksum or canonical_checksum(asdict(FACTOR_PROMOTION_V1))
    context_checksum = context_checksum or canonical_checksum({"context": context_snapshot_id})
    context_manifest_checksum = context_manifest_checksum or canonical_checksum(
        {"context_manifest": context_snapshot_id}
    )
    authority_lineage_checksum = authority_lineage_checksum or canonical_checksum(
        {"authority": "factor-judge-initial-lineage-v1", "context": context_snapshot_id}
    )
    initial = _initial_registry_checksum(existing_factors.full_key_grid)
    context = canonical_checksum(
        {
            "initial_registry_checksum": initial,
            "existing_factor_registry_checksum": existing_factors.registry_checksum,
            "completed_trial_registry_checksum": completed_trials.registry_checksum,
            "current_attempt_id": current_attempt_id,
            "current_attempt_sequence": current_attempt_sequence,
            "data_manifest_checksum": data_manifest_checksum,
            "panel_evidence_checksum": panel_evidence_checksum,
            "factor_recipe_checksum": factor_recipe_checksum,
            "judge_policy_version": judge_policy_version,
            "judge_policy_checksum": judge_policy_checksum,
            "context_checksum": context_checksum,
            "context_manifest_checksum": context_manifest_checksum,
            "authority_lineage_checksum": authority_lineage_checksum,
        }
    )
    snapshot = canonical_checksum(
        {
            "context_snapshot_id": context_snapshot_id,
            "factor_version_id": factor_version_id,
            "context_registry_checksum": context,
            "penalty_floor": float(penalty_floor),
            "dispersion_floor": float(dispersion_floor),
            "data_manifest_checksum": data_manifest_checksum,
            "panel_evidence_checksum": panel_evidence_checksum,
            "factor_recipe_checksum": factor_recipe_checksum,
            "judge_policy_version": judge_policy_version,
            "judge_policy_checksum": judge_policy_checksum,
            "context_checksum": context_checksum,
            "context_manifest_checksum": context_manifest_checksum,
            "authority_lineage_checksum": authority_lineage_checksum,
        }
    )
    return JudgeRegistrySnapshot(
        context_snapshot_id,
        factor_version_id,
        existing_factors,
        completed_trials,
        current_attempt_id,
        current_attempt_sequence,
        initial,
        context,
        penalty_floor,
        dispersion_floor,
        snapshot,
        data_manifest_checksum,
        panel_evidence_checksum,
        factor_recipe_checksum,
        judge_policy_version,
        judge_policy_checksum,
        context_checksum,
        context_manifest_checksum,
        authority_lineage_checksum,
    )


@dataclass(frozen=True, slots=True)
class WalkForwardFold:
    train: tuple[date, ...]
    validation: tuple[date, ...]
    purged: tuple[date, ...]
    embargoed: tuple[date, ...]


@dataclass(frozen=True, slots=True)
class FactorMetricResult:
    pearson_ic: Mapping[int, float | None]
    rank_ic: Mapping[int, float | None]
    icir: Mapping[int, float | None]
    direction_hit_rate: Mapping[int, float | None]
    quintile_spreads: Mapping[int, float | None]
    quintile_fold_ratio: float | None
    neutralized_rank_ic: float | None
    maximum_rank_correlation: float | None
    ablation_sharpe_gain: float | None
    turnover: float | None
    coverage: Mapping[str, float | int | None]
    deflated_sharpe_probability: float | None
    observed_oos_sharpe: float | None
    oos_sessions: tuple[date, ...]
    holdout_metrics: Mapping[str, object]
    authority_snapshot_checksum: str
    current_attempt_id: str
    current_attempt_sequence: int
    initial_registry_checksum: str
    context_registry_checksum: str
    existing_factor_registry_checksum: str
    completed_trial_registry_checksum: str
    dsr_penalty: float
    dsr_dispersion: float
    ablation_evidence: Mapping[str, float | None]
    evidence_available_at: datetime

    def __post_init__(self) -> None:
        for field in (
            "pearson_ic",
            "rank_ic",
            "icir",
            "direction_hit_rate",
            "quintile_spreads",
            "coverage",
            "holdout_metrics",
            "ablation_evidence",
        ):
            object.__setattr__(self, field, MappingProxyType(dict(getattr(self, field))))
        object.__setattr__(self, "oos_sessions", tuple(self.oos_sessions))


def _exact_positive_integer(value: object, *, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{field} must be an exact positive integer")
    return value


def purged_walk_forward(
    sessions: Sequence[date],
    *,
    horizon: int,
    folds: int,
    purge: int,
    embargo: int,
) -> tuple[WalkForwardFold, ...]:
    """Split an already ordered XNYS session axis using positions only."""

    horizon = _exact_positive_integer(horizon, field="horizon")
    folds = _exact_positive_integer(folds, field="folds")
    purge = _exact_positive_integer(purge, field="purge")
    if isinstance(embargo, bool) or not isinstance(embargo, int) or embargo < 0:
        raise ValueError("embargo must be a nonnegative integer")
    ordered = tuple(sessions)
    if purge < horizon:
        raise ValueError("purge must be at least the horizon")
    if any(type(session) is not date for session in ordered):
        raise ValueError("sessions must contain dates")
    if tuple(sorted(set(ordered))) != ordered:
        raise ValueError("sessions must be unique and strictly ordered")
    if ordered:
        calendar = xcals.get_calendar("XNYS")
        expected = tuple(
            timestamp.date() for timestamp in calendar.sessions_in_range(ordered[0], ordered[-1])
        )
        if expected != ordered:
            raise ValueError("sessions must be an exact contiguous XNYS session axis")
    initial_training = max(horizon + purge, len(ordered) // (folds + 1))
    validation_count = len(ordered) - initial_training - folds * embargo
    if validation_count < folds:
        raise ValueError("insufficient sessions for walk-forward folds")
    validation_lengths = tuple(
        len(block) for block in np.array_split(np.arange(validation_count, dtype=int), folds)
    )
    result: list[WalkForwardFold] = []
    start = initial_training
    for validation_length in validation_lengths:
        end = start + validation_length
        validation = ordered[start:end]
        purge_start = max(0, start - purge)
        purged = ordered[purge_start:start]
        train = ordered[:purge_start]
        embargoed = ordered[end : end + embargo]
        if len(train) < horizon:
            raise ValueError("insufficient sessions for walk-forward training")
        result.append(WalkForwardFold(train, validation, purged, embargoed))
        start = end + embargo
    return tuple(result)


def _numeric(values: pd.Series) -> pd.Series:
    return pd.to_numeric(values, errors="coerce").replace([np.inf, -np.inf], np.nan).astype(float)


def _frame_identity(frame: pd.DataFrame) -> dict[str, object]:
    def scalar(value: object) -> object:
        if value is None or (not isinstance(value, (tuple, list, dict)) and bool(pd.isna(value))):
            return None
        if isinstance(value, (date, datetime, pd.Timestamp)):
            return value.isoformat()
        if isinstance(value, np.generic):
            return value.item()
        return value

    records = [
        {column: scalar(value) for column, value in record.items()}
        for record in frame.copy(deep=True).to_dict(orient="records")
    ]
    return {
        "sha256": canonical_checksum({"columns": list(frame.columns), "rows": records}),
        "schema": {column: str(dtype) for column, dtype in frame.dtypes.items()},
    }


def _require_keys(expression: Mapping[str, object], keys: set[str]) -> None:
    if set(expression) != keys:
        raise ValueError("expression operator does not match its exact schema")


def evaluate_expression(expression: Mapping[str, object], features: pd.DataFrame) -> pd.Series:
    """Evaluate the exact Task 1 AST without filling missing observations."""

    if not isinstance(expression, Mapping):
        raise ValueError("expression must be an object")
    required = {"session", "ticker"}
    if not required <= set(features) or features.duplicated(["session", "ticker"]).any():
        raise ValueError("features require unique session and ticker keys")

    def evaluate(node: object, depth: int = 0) -> pd.Series:
        if not isinstance(node, Mapping) or depth > 16:
            raise ValueError("expression is invalid")
        operator = node.get("operator")
        if operator == "column":
            _require_keys(node, {"operator", "name"})
            name = node.get("name")
            if not isinstance(name, str) or not name or name not in features:
                raise ValueError("expression column is unavailable")
            return _numeric(features[name])
        if operator in {"return", "rolling_mean", "rolling_std"}:
            field = "period" if operator == "return" else "window"
            _require_keys(node, {"operator", "input", field})
            width = node.get(field)
            if isinstance(width, bool) or not isinstance(width, int) or not 1 <= width <= 2520:
                raise ValueError(f"expression {field} is invalid")
            values = evaluate(node.get("input"), depth + 1)
            ordered = pd.DataFrame(
                {
                    "session": features["session"],
                    "ticker": features["ticker"],
                    "value": values,
                    "_position": np.arange(len(features)),
                }
            ).sort_values(["ticker", "session", "_position"], kind="stable")
            grouped = ordered.groupby("ticker", sort=True)["value"]
            if operator == "return":
                computed = grouped.pct_change(periods=width, fill_method=None)
            elif operator == "rolling_mean":
                computed = grouped.transform(
                    lambda series: series.rolling(width, min_periods=width).mean()
                )
            else:
                computed = grouped.transform(
                    lambda series: series.rolling(width, min_periods=width).std(ddof=1)
                )
            ordered["computed"] = _numeric(computed)
            return ordered.sort_values("_position", kind="stable")["computed"].set_axis(
                features.index
            )
        if operator in {"ratio", "difference"}:
            _require_keys(node, {"operator", "left", "right"})
            left = evaluate(node.get("left"), depth + 1)
            right = evaluate(node.get("right"), depth + 1)
            if operator == "ratio":
                return _numeric(left.div(right.replace(0.0, np.nan)))
            return _numeric(left.sub(right))
        if operator in {"negate", "zscore"}:
            _require_keys(node, {"operator", "input"})
            values = evaluate(node.get("input"), depth + 1)
            if operator == "negate":
                return -values
            mean = values.groupby(features["session"], sort=False).transform("mean")
            standard = values.groupby(features["session"], sort=False).transform("std")
            return _numeric(values.sub(mean).div(standard.replace(0.0, np.nan)))
        if operator == "winsorize":
            _require_keys(node, {"operator", "input", "lower", "upper"})
            lower = node.get("lower")
            upper = node.get("upper")
            if (
                isinstance(lower, bool)
                or isinstance(upper, bool)
                or not isinstance(lower, (float, int))
                or not isinstance(upper, (float, int))
                or not 0 <= float(lower) < float(upper) <= 1
            ):
                raise ValueError("expression winsorize bounds are invalid")
            values = evaluate(node.get("input"), depth + 1)

            def clip(group: pd.Series) -> pd.Series:
                usable = group.dropna()
                if usable.empty:
                    return group
                return group.clip(usable.quantile(float(lower)), usable.quantile(float(upper)))

            return _numeric(
                values.groupby(features["session"], sort=False, group_keys=False).apply(clip)
            )
        if operator == "weighted_sum":
            _require_keys(node, {"operator", "terms"})
            terms = node.get("terms")
            if not isinstance(terms, (tuple, list)) or not 1 <= len(terms) <= 32:
                raise ValueError("expression weighted_sum terms are invalid")
            result: pd.Series | None = None
            for term in terms:
                if not isinstance(term, Mapping) or set(term) != {"weight", "input"}:
                    raise ValueError("expression weighted_sum term is invalid")
                weight = term.get("weight")
                if (
                    isinstance(weight, bool)
                    or not isinstance(weight, (float, int))
                    or not math.isfinite(float(weight))
                ):
                    raise ValueError("expression weight is invalid")
                component = evaluate(term.get("input"), depth + 1).mul(float(weight))
                result = component if result is None else result.add(component)
            assert result is not None
            return _numeric(result)
        raise ValueError("expression operator is invalid")

    return evaluate(expression).rename("factor_value")


def _correlation(left: pd.Series, right: pd.Series) -> float | None:
    aligned = pd.DataFrame({"left": _numeric(left), "right": _numeric(right)}).dropna()
    if len(aligned) < 3 or aligned["left"].nunique() < 2 or aligned["right"].nunique() < 2:
        return None
    value = float(aligned["left"].corr(aligned["right"]))
    return value if math.isfinite(value) else None


def _session_statistic(frame: pd.DataFrame, return_column: str, *, rank: bool) -> pd.Series:
    usable = frame[["session", "ticker", "factor_value", return_column]].copy()
    usable["left"] = _numeric(usable.pop("factor_value"))
    usable["right"] = _numeric(usable.pop(return_column))
    usable = usable.dropna(subset=["left", "right"])
    if usable.empty:
        return pd.Series(dtype=float)
    grouped = usable.groupby("session", sort=True)
    valid = (
        grouped.size().ge(3) & grouped["left"].nunique().ge(2) & grouped["right"].nunique().ge(2)
    )
    usable = usable.loc[usable["session"].isin(valid.index[valid])]
    if usable.empty:
        return pd.Series(dtype=float)
    if rank:
        usable[["left", "right"]] = usable.groupby("session", sort=False)[["left", "right"]].rank(
            method="average", na_option="keep"
        )
    correlations = usable.groupby("session", sort=True)[["left", "right"]].corr()
    result = correlations.loc[(slice(None), "left"), "right"]
    result.index = result.index.droplevel(1)
    return _numeric(result).dropna().sort_index()


def _quintile_returns(frame: pd.DataFrame, return_column: str, direction: int) -> pd.Series:
    usable = frame[["session", "ticker", "factor_value", return_column]].copy()
    usable["factor_value"] = _numeric(usable["factor_value"])
    usable[return_column] = _numeric(usable[return_column])
    usable = usable.dropna()
    if usable.empty:
        return pd.Series(dtype=float)
    grouped = usable.groupby("session", sort=True)
    valid = grouped.size().ge(5) & grouped["factor_value"].nunique().ge(2)
    usable = usable.loc[usable["session"].isin(valid.index[valid])]
    if usable.empty:
        return pd.Series(dtype=float)
    usable = usable.sort_values(["session", "factor_value", "ticker"], kind="stable")
    grouped = usable.groupby("session", sort=False)
    usable["quintile"] = (grouped.cumcount() * 5 // grouped["ticker"].transform("size")).astype(int)
    means = usable.groupby(["session", "quintile"], sort=True)[return_column].mean().unstack()
    complete = means.loc[means.get(0).notna() & means.get(4).notna()]
    return _numeric((complete[4] - complete[0]) * direction).dropna().sort_index()


def _validate_panel(
    recipe: FactorRecipe, panel: ResearchPanel
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    if panel.factor_version_id != canonical_factor_id(recipe):
        raise ValueError("panel factor version does not match recipe")
    manifest = dict(panel.manifest)
    raw_mode = manifest.get("mode")
    if (
        not isinstance(raw_mode, str)
        or raw_mode.lower() != DataMode.LIVE.value
        or canonical_checksum(manifest) != panel.manifest_checksum
    ):
        raise ValueError("panel manifest authority is invalid")
    coverage_identity = {
        "applicable_sources": list(panel.coverage.applicable_sources),
        "price_market_sessions": panel.coverage.price_market_sessions,
        "sec_quarters": panel.coverage.sec_quarters,
        "news_sessions": panel.coverage.news_sessions,
        "news_clusters": panel.coverage.news_clusters,
        "median_coverage": panel.coverage.median_coverage,
        "fold_coverages": list(panel.coverage.fold_coverages),
        "minimum_fold_coverage": panel.coverage.minimum_fold_coverage,
        "source_qualified": dict(panel.coverage.source_qualified),
        "missing_by_feature": dict(panel.coverage.missing_by_feature),
        "qualified": panel.coverage.qualified,
    }
    if manifest.get("coverage") != coverage_identity:
        raise ValueError("panel coverage authority is stale")
    raw_features = panel.features
    raw_returns = panel.forward_returns
    raw_universe = panel.universe
    expected_outputs = {
        "features": _frame_identity(raw_features),
        "forward_returns": _frame_identity(raw_returns),
        "universe": _frame_identity(raw_universe),
    }
    if manifest.get("outputs") != expected_outputs:
        raise ValueError("panel output authority is stale")
    features = raw_features.sort_values(["session", "ticker"], kind="stable").reset_index(drop=True)
    returns = raw_returns.sort_values(["session", "ticker"], kind="stable").reset_index(drop=True)
    if (
        features.duplicated(["session", "ticker"]).any()
        or returns.duplicated(["session", "ticker"]).any()
    ):
        raise ValueError("panel keys are not unique")
    required_returns = {
        name
        for horizon in _HORIZONS
        for name in (f"forward_return_{horizon}d", f"outcome_session_{horizon}d")
    }
    if not {"session", "ticker"} | required_returns <= set(returns):
        raise ValueError("panel horizon columns are missing")
    visible_sessions = panel.development_sessions + panel.holdout_sessions
    calendar = xcals.get_calendar("XNYS")
    if visible_sessions:
        exact_visible = tuple(
            timestamp.date()
            for timestamp in calendar.sessions_in_range(visible_sessions[0], visible_sessions[-1])
        )
        if exact_visible != visible_sessions:
            raise ValueError("panel sessions must be an exact contiguous XNYS axis")
    axis = tuple(
        timestamp.date()
        for timestamp in calendar.sessions_in_range(
            visible_sessions[0],
            max(
                outcome
                for horizon in _HORIZONS
                for outcome in returns[f"outcome_session_{horizon}d"].dropna()
            ),
        )
    )
    positions = {session: index for index, session in enumerate(axis)}
    for horizon in _HORIZONS:
        outcome_column = f"outcome_session_{horizon}d"
        for session, group in returns.groupby("session", sort=True):
            outcomes = tuple(group[outcome_column].dropna().unique())
            if len(outcomes) > 1:
                raise ValueError("outcome session identity is inconsistent")
            if (
                outcomes
                and positions.get(outcomes[0]) != positions.get(session, -horizon) + horizon
            ):
                raise ValueError("outcome session reverses or misaligns its horizon")
    return (
        features,
        returns,
        raw_universe.sort_values(["session", "ticker"], kind="stable").reset_index(drop=True),
    )


def _canonical_split(panel: ResearchPanel) -> tuple[WalkForwardFold, ...]:
    return purged_walk_forward(
        panel.development_sessions,
        horizon=60,
        folds=5,
        purge=FACTOR_PROMOTION_V1.purge_sessions,
        embargo=FACTOR_PROMOTION_V1.embargo_sessions,
    )


def _validate_registry_grid(
    registry: ExistingFactorRegistryEvidence,
    features: pd.DataFrame,
    split: tuple[WalkForwardFold, ...],
) -> None:
    validation = {session for fold in split for session in fold.validation}
    expected = tuple(
        map(
            tuple,
            features.loc[features["session"].isin(validation), ["session", "ticker"]].itertuples(
                index=False, name=None
            ),
        )
    )
    if registry.full_key_grid != expected:
        raise ValueError("existing factor registry must match the complete OOS key grid")


def _outcome_availability(returns: pd.DataFrame, sessions: Sequence[date]) -> datetime:
    scoped = returns.loc[returns["session"].isin(sessions)]
    outcomes = [
        outcome
        for column in scoped
        if column.startswith("outcome_session_")
        for outcome in scoped[column].dropna()
    ]
    evidence_session = max(outcomes, default=max(sessions))
    return (
        xcals.get_calendar("XNYS")
        .session_close(pd.Timestamp(evidence_session))
        .to_pydatetime()
        .astimezone(UTC)
    )


def _coverage_metrics(
    values: pd.DataFrame,
    panel: ResearchPanel,
    split: tuple[WalkForwardFold, ...],
    universe: pd.DataFrame,
) -> Mapping[str, float | int | None]:
    validation_sessions = tuple(session for fold in split for session in fold.validation)
    scoped = values.loc[values["session"].isin(validation_sessions)]
    universe = universe.loc[universe["session"].isin(validation_sessions)]
    merged = universe.merge(
        scoped[["session", "ticker", "factor_value"]],
        on=["session", "ticker"],
        how="left",
        validate="one_to_one",
    )
    coverages = merged.groupby("session", sort=True)["factor_value"].apply(
        lambda series: float(_numeric(series).notna().mean())
    )
    median = float(coverages.median()) if not coverages.empty else None
    fold_coverages = [float(coverages.reindex(fold.validation).mean()) for fold in split]
    minimum_fold = min(fold_coverages) if len(fold_coverages) == 5 else None
    manifest_coverage = panel.manifest["coverage"]
    assert isinstance(manifest_coverage, Mapping)
    price_market_sessions = manifest_coverage.get("price_market_sessions")
    return MappingProxyType(
        {
            "median": median,
            "minimum_fold": minimum_fold,
            "price_market_sessions": price_market_sessions,
            "validation_sessions": len(validation_sessions),
        }
    )


def _neutralized_rank_ic(frame: pd.DataFrame, horizon: int) -> float | None:
    industry = next((column for column in ("industry", "sector") if column in frame), None)
    size = next(
        (column for column in ("log_market_cap", "market_cap", "size") if column in frame),
        None,
    )
    beta = next((column for column in ("beta_252d", "beta") if column in frame), None)
    if industry is None or size is None or beta is None:
        return None
    return_column = f"forward_return_{horizon}d"
    statistics: list[float] = []
    for _, group in frame.groupby("session", sort=True):
        usable = group[["ticker", "factor_value", return_column, industry, size, beta]].copy()
        usable["factor_value"] = _numeric(usable["factor_value"])
        usable[return_column] = _numeric(usable[return_column])
        usable[size] = _numeric(usable[size])
        usable[beta] = _numeric(usable[beta])
        usable = usable.dropna().sort_values("ticker", kind="stable")
        if (
            not len(group)
            or len(usable) / len(group) < FACTOR_PROMOTION_V1.minimum_median_coverage
            or len(usable) < 5
            or usable[industry].nunique() < 2
        ):
            return None
        size_values = usable[size].to_numpy(dtype=float)
        if size == "market_cap":
            if (size_values <= 0).any():
                return None
            size_values = np.log(size_values)
        dummies = pd.get_dummies(usable[industry], drop_first=True, dtype=float)
        design = np.column_stack(
            [np.ones(len(usable)), dummies.to_numpy(), size_values, usable[beta].to_numpy()]
        )
        if len(usable) <= design.shape[1] or np.linalg.matrix_rank(design) < design.shape[1]:
            return None
        factor = usable["factor_value"].to_numpy()
        residual = factor - design @ np.linalg.lstsq(design, factor, rcond=None)[0]
        statistic = _correlation(
            pd.Series(residual).rank(method="average"),
            usable[return_column].reset_index(drop=True).rank(method="average"),
        )
        if statistic is None:
            return None
        statistics.append(statistic)
    return float(np.mean(statistics)) if statistics else None


def _existing_frame(factor: ExistingFactorEvidence) -> pd.DataFrame:
    return pd.DataFrame(
        factor.aligned_values,
        columns=("session", "ticker", "existing_value"),
    )


def _maximum_correlation(
    values: pd.DataFrame, registry: ExistingFactorRegistryEvidence
) -> tuple[float | None, list[tuple[ExistingFactorEvidence, pd.DataFrame]]]:
    if not registry.factors:
        return 0.0, []
    correlations: list[float] = []
    aligned_factors: list[tuple[ExistingFactorEvidence, pd.DataFrame]] = []
    for factor in registry.factors:
        existing = _existing_frame(factor)
        aligned = values[["session", "ticker", "factor_value"]].merge(
            existing, on=["session", "ticker"], how="left", validate="one_to_one"
        )
        session_correlations = _session_statistic(
            aligned.rename(columns={"existing_value": "_existing_return"}),
            "_existing_return",
            rank=True,
        )
        if session_correlations.empty:
            return None, aligned_factors
        correlations.append(float(session_correlations.abs().mean()))
        aligned_factors.append((factor, existing))
    return max(correlations), aligned_factors


def _long_only_portfolio(
    frame: pd.DataFrame,
    score_column: str,
    return_column: str,
    outcome_column: str,
) -> tuple[pd.Series, pd.Series]:
    returns: dict[date, float] = {}
    portfolios: list[tuple[date, date, dict[str, float], dict[str, float]]] = []
    for session, group in frame.groupby("session", sort=True):
        usable = (
            group[["ticker", score_column, return_column, outcome_column]]
            .assign(
                **{
                    score_column: _numeric(group[score_column]),
                    return_column: _numeric(group[return_column]),
                }
            )
            .dropna()
            .sort_values([score_column, "ticker"], kind="stable")
        )
        if len(usable) < 5 or usable[score_column].nunique() < 2:
            continue
        quintile = np.floor(np.arange(len(usable)) * 5 / len(usable)).astype(int)
        selected = usable.loc[quintile == 4]
        if selected.empty:
            continue
        outcomes = tuple(selected[outcome_column].drop_duplicates())
        if len(outcomes) != 1 or type(outcomes[0]) is not date:
            raise ValueError("portfolio outcome session identity must be exact")
        weights = {ticker: 1.0 / len(selected) for ticker in selected["ticker"]}
        asset_returns = dict(selected[["ticker", return_column]].itertuples(index=False, name=None))
        portfolios.append((session, outcomes[0], weights, asset_returns))
        returns[session] = float(
            sum(
                weights[ticker] * value
                for ticker, value in selected[["ticker", return_column]].itertuples(
                    index=False, name=None
                )
            )
        )
    turnover: dict[date, float] = {}
    for index, (session, _, current, _) in enumerate(portfolios):
        if index == 0:
            turnover[session] = sum(current.values())
            continue
        previous_session, previous_outcome, previous, previous_returns = portfolios[index - 1]
        if session < previous_outcome:
            raise ValueError("portfolio cohorts must not overlap")
        if session > previous_outcome:
            turnover[previous_session] += sum(previous.values())
            turnover[session] = sum(current.values())
            continue
        ending_value = sum(
            weight * (1.0 + previous_returns[ticker]) for ticker, weight in previous.items()
        )
        if ending_value <= 0:
            turnover[session] = sum(current.values())
            continue
        previous = {
            ticker: weight * (1.0 + previous_returns[ticker]) / ending_value
            for ticker, weight in previous.items()
        }
        turnover[session] = 0.5 * sum(
            abs(current.get(ticker, 0.0) - previous.get(ticker, 0.0))
            for ticker in set(previous) | set(current)
        )
    return pd.Series(returns, dtype=float).sort_index(), pd.Series(
        turnover, dtype=float
    ).sort_index()


def _sharpe(returns: pd.Series, horizon: int) -> float | None:
    usable = _numeric(returns).dropna()
    if len(usable) < 2:
        return None
    standard = float(usable.std(ddof=1))
    if standard <= 0:
        return None
    return float(usable.mean() / standard * math.sqrt(252 / horizon))


def _global_nonoverlap(series: pd.Series, horizon: int, returns: pd.DataFrame) -> pd.Series:
    """Greedily select non-overlapping start/outcome intervals on one XNYS axis."""

    if series.empty:
        return pd.Series(dtype=float)
    outcome_column = f"outcome_session_{horizon}d"
    if not {"session", outcome_column} <= set(returns):
        raise ValueError("outcome session identity is missing")
    identities = returns[["session", outcome_column]].dropna().drop_duplicates()
    if identities.duplicated("session").any():
        raise ValueError("outcome session identity is inconsistent")
    outcomes = identities.set_index("session")[outcome_column].to_dict()
    selected: dict[date, float] = {}
    prior_outcome: date | None = None
    for session, value in _numeric(series).dropna().sort_index().items():
        outcome = outcomes.get(session)
        if type(session) is not date or type(outcome) is not date:
            continue
        if prior_outcome is not None and session < prior_outcome:
            continue
        selected[session] = float(value)
        prior_outcome = outcome
    return pd.Series(selected, dtype=float).sort_index()


def _ablation_gain(
    values: pd.DataFrame,
    aligned_factors: list[tuple[ExistingFactorEvidence, pd.DataFrame]],
    horizon: int,
    direction: int,
) -> tuple[float | None, Mapping[str, float | None]]:
    if not aligned_factors:
        return None, MappingProxyType(
            {
                "baseline_gross_sharpe": None,
                "baseline_net_sharpe": None,
                "baseline_turnover": None,
                "baseline_cost": None,
                "combined_gross_sharpe": None,
                "combined_net_sharpe": None,
                "combined_turnover": None,
                "combined_cost": None,
            }
        )
    return_column = f"forward_return_{horizon}d"
    outcome_column = f"outcome_session_{horizon}d"
    working = values[["session", "ticker", "factor_value", return_column, outcome_column]].copy()
    existing_columns: list[str] = []
    directions: list[int] = []
    explicit_weights: list[float | None] = []
    for index, (factor_evidence, factor) in enumerate(aligned_factors):
        column = f"existing_{index}"
        working = working.merge(
            factor.rename(columns={"existing_value": column}),
            on=["session", "ticker"],
            how="left",
            validate="one_to_one",
        )
        existing_columns.append(column)
        directions.append(factor_evidence.direction)
        explicit_weights.append(factor_evidence.weight)
    common_columns = ["factor_value", *existing_columns, return_column]
    for column in common_columns:
        working[column] = _numeric(working[column])
    working = working.dropna(subset=[*common_columns, outcome_column]).copy()
    for column in ["factor_value", *existing_columns]:
        working[column] = working.groupby("session", sort=False)[column].rank(
            method="first", pct=True
        )
    if all(weight is None for weight in explicit_weights):
        weights = np.repeat(1.0 / len(existing_columns), len(existing_columns))
    else:
        raw = np.asarray(explicit_weights, dtype=float)
        weights = raw / raw.sum()
    working["baseline"] = sum(
        working[column] * existing_direction * weight
        for column, existing_direction, weight in zip(
            existing_columns, directions, weights, strict=True
        )
    )
    working["candidate"] = working["factor_value"] * direction
    working["combined"] = 0.5 * working["baseline"] + 0.5 * working["candidate"]
    baseline_gross, baseline_turnover = _long_only_portfolio(
        working, "baseline", return_column, outcome_column
    )
    combined_gross, combined_turnover = _long_only_portfolio(
        working, "combined", return_column, outcome_column
    )
    cost_rate = FACTOR_PROMOTION_V1.base_cost_bps / 10_000.0
    baseline_net = baseline_gross.sub(baseline_turnover * cost_rate, fill_value=0.0)
    combined_net = combined_gross.sub(combined_turnover * cost_rate, fill_value=0.0)
    baseline_gross_sharpe = _sharpe(baseline_gross, horizon)
    baseline_net_sharpe = _sharpe(baseline_net, horizon)
    combined_gross_sharpe = _sharpe(combined_gross, horizon)
    combined_net_sharpe = _sharpe(combined_net, horizon)
    gain = (
        combined_net_sharpe - baseline_net_sharpe
        if baseline_net_sharpe is not None and combined_net_sharpe is not None
        else None
    )
    evidence = MappingProxyType(
        {
            "baseline_gross_sharpe": baseline_gross_sharpe,
            "baseline_net_sharpe": baseline_net_sharpe,
            "baseline_turnover": (
                float(baseline_turnover.mean()) if not baseline_turnover.empty else None
            ),
            "baseline_cost": (
                float(baseline_turnover.mean() * cost_rate) if not baseline_turnover.empty else None
            ),
            "combined_gross_sharpe": combined_gross_sharpe,
            "combined_net_sharpe": combined_net_sharpe,
            "combined_turnover": (
                float(combined_turnover.mean()) if not combined_turnover.empty else None
            ),
            "combined_cost": (
                float(combined_turnover.mean() * cost_rate) if not combined_turnover.empty else None
            ),
        }
    )
    return gain, evidence


def _turnover(frame: pd.DataFrame, direction: int) -> float | None:
    portfolios: list[dict[str, float]] = []
    for _, group in frame.groupby("session", sort=True):
        usable = group[["ticker", "factor_value"]].dropna().copy()
        if len(usable) < 5 or usable["factor_value"].nunique() < 2:
            continue
        usable["selection"] = usable["factor_value"] * direction
        usable = usable.sort_values(["selection", "ticker"], kind="stable")
        quintile = np.floor(np.arange(len(usable)) * 5 / len(usable)).astype(int)
        selected = tuple(usable.loc[quintile == 4, "ticker"])
        portfolios.append({ticker: 1.0 / len(selected) for ticker in selected})
    changes = [
        0.5
        * sum(
            abs(current.get(ticker, 0.0) - previous.get(ticker, 0.0))
            for ticker in set(previous) | set(current)
        )
        for previous, current in zip(portfolios, portfolios[1:], strict=False)
    ]
    return float(np.mean(changes)) if changes else None


def _trial_penalty(snapshot: JudgeRegistrySnapshot, *, horizon: int) -> tuple[float, float]:
    trial_values = [
        trial.oos_sharpe
        for trial in snapshot.completed_trials.trials
        if trial.oos_sharpe is not None
    ]
    estimated_dispersion = float(np.std(trial_values, ddof=1)) if len(trial_values) >= 2 else 0.0
    dispersion = max(
        snapshot.dispersion_floor,
        FACTOR_PROMOTION_V1.dsr_annualized_sharpe_dispersion_floor,
        estimated_dispersion,
    )
    trial_count = snapshot.current_attempt_sequence
    estimated_penalty = 0.0
    if trial_count > 1 and dispersion > 0:
        normal = NormalDist()
        estimated_penalty = dispersion * (
            (1.0 - _EULER_MASCHERONI) * normal.inv_cdf(1.0 - 1.0 / trial_count)
            + _EULER_MASCHERONI * normal.inv_cdf(1.0 - 1.0 / (trial_count * math.e))
        )
    policy_penalty_floor = (
        FACTOR_PROMOTION_V1.dsr_annualized_sharpe_penalty_floor if trial_count > 1 else 0.0
    )
    return max(snapshot.penalty_floor, policy_penalty_floor, estimated_penalty), dispersion


def _annualized_sharpe(returns: pd.Series, *, horizon: int) -> float | None:
    usable = _numeric(returns).dropna()
    if len(usable) < 2:
        return None
    standard = float(usable.std(ddof=1))
    if not math.isfinite(standard) or standard <= 0:
        return None
    result = float(usable.mean() / standard * math.sqrt(252 / horizon))
    return result if math.isfinite(result) else None


def _deflated_sharpe_probability(
    returns: pd.Series, *, horizon: int, snapshot: JudgeRegistrySnapshot
) -> float | None:
    usable = _numeric(returns).dropna()
    if len(usable) < 3:
        return None
    standard = float(usable.std(ddof=1))
    if standard <= 0:
        return None
    observed = float(usable.mean() / standard)
    skewness = float(usable.skew())
    kurtosis = float(usable.kurt() + 3.0)
    variance = (1.0 - skewness * observed + ((kurtosis - 1.0) / 4.0) * observed * observed) / (
        len(usable) - 1
    )
    if not math.isfinite(variance) or variance <= 0:
        return None
    annualized_penalty, _ = _trial_penalty(snapshot, horizon=horizon)
    expected_maximum = annualized_penalty / math.sqrt(252 / horizon)
    probability = NormalDist().cdf((observed - expected_maximum) / math.sqrt(variance))
    return min(1.0, max(0.0, float(probability)))


def calculate_factor_metrics(
    recipe: FactorRecipe,
    panel: ResearchPanel,
    snapshot: JudgeRegistrySnapshot,
) -> FactorMetricResult:
    if not isinstance(recipe, FactorRecipe) or not isinstance(panel, ResearchPanel):
        raise ValueError("recipe and panel types are invalid")
    if not isinstance(snapshot, JudgeRegistrySnapshot):
        raise ValueError("metrics require a trusted Judge registry snapshot")
    if (
        snapshot.context_snapshot_id != panel.context_snapshot_id
        or snapshot.factor_version_id != canonical_factor_id(recipe)
    ):
        raise ValueError("Judge registry snapshot identity does not match the evaluation")
    existing_factors = snapshot.existing_factors
    features, returns, universe = _validate_panel(recipe, panel)
    cache_key = (
        canonical_factor_id(recipe),
        panel.manifest_checksum,
        snapshot.snapshot_checksum,
    )
    cached = _METRIC_CACHE.get(cache_key)
    if cached is not None:
        return cached
    split = _canonical_split(panel)
    _validate_registry_grid(existing_factors, features, split)
    validation_sessions = tuple(session for fold in split for session in fold.validation)
    validation_set = set(validation_sessions)
    factor_values = evaluate_expression(recipe.expression, features)
    joined = features.copy()
    joined["factor_value"] = factor_values
    joined = joined.merge(returns, on=["session", "ticker"], how="left", validate="one_to_one")
    oos = joined.loc[joined["session"].isin(validation_set)].copy()

    pearson: dict[int, float | None] = {}
    rank: dict[int, float | None] = {}
    icir: dict[int, float | None] = {}
    hit_rate: dict[int, float | None] = {}
    spreads: dict[int, float | None] = {}
    spread_series: dict[int, pd.Series] = {}
    for horizon in _HORIZONS:
        return_column = f"forward_return_{horizon}d"
        pearson_series = _session_statistic(oos, return_column, rank=False)
        rank_series = _session_statistic(oos, return_column, rank=True)
        pearson[horizon] = float(pearson_series.mean()) if not pearson_series.empty else None
        rank[horizon] = float(rank_series.mean()) if not rank_series.empty else None
        independent_rank = _global_nonoverlap(rank_series, horizon, returns)
        rank_standard = (
            float(independent_rank.std(ddof=1)) if len(independent_rank) >= 2 else math.nan
        )
        icir[horizon] = (
            float(independent_rank.mean() / rank_standard * math.sqrt(252 / horizon))
            if math.isfinite(rank_standard) and rank_standard > 0
            else None
        )
        hit_rate[horizon] = (
            float((rank_series * recipe.expected_direction > 0).mean())
            if not rank_series.empty
            else None
        )
        spread_series[horizon] = _quintile_returns(oos, return_column, recipe.expected_direction)
        spreads[horizon] = (
            float(spread_series[horizon].mean()) if not spread_series[horizon].empty else None
        )

    fold_spreads = [
        spread_series[recipe.primary_horizon].reindex(fold.validation).dropna() for fold in split
    ]
    fold_ratio = (
        float(np.mean([float(values.mean()) > 0 for values in fold_spreads]))
        if all(not values.empty for values in fold_spreads)
        else None
    )

    neutralized = _neutralized_rank_ic(oos, recipe.primary_horizon)
    maximum_correlation, aligned_factors = _maximum_correlation(oos, existing_factors)
    primary_independent = _global_nonoverlap(
        spread_series[recipe.primary_horizon], recipe.primary_horizon, returns
    )
    primary_cohort = set(primary_independent.index)
    ablation, ablation_evidence = (
        _ablation_gain(
            oos.loc[oos["session"].isin(primary_cohort)],
            aligned_factors,
            recipe.primary_horizon,
            recipe.expected_direction,
        )
        if maximum_correlation is not None
        and maximum_correlation > FACTOR_PROMOTION_V1.maximum_rank_correlation
        else (
            None,
            MappingProxyType(
                {
                    "baseline_gross_sharpe": None,
                    "baseline_net_sharpe": None,
                    "baseline_turnover": None,
                    "baseline_cost": None,
                    "combined_gross_sharpe": None,
                    "combined_net_sharpe": None,
                    "combined_turnover": None,
                    "combined_cost": None,
                }
            ),
        )
    )
    coverage = _coverage_metrics(oos, panel, split, universe)
    dsr = _deflated_sharpe_probability(
        primary_independent, horizon=recipe.primary_horizon, snapshot=snapshot
    )
    observed_oos_sharpe = _annualized_sharpe(primary_independent, horizon=recipe.primary_horizon)
    dsr_penalty, dsr_dispersion = _trial_penalty(snapshot, horizon=recipe.primary_horizon)

    holdout = joined.loc[joined["session"].isin(panel.holdout_sessions)]
    holdout_metrics: dict[str, object] = {
        "session_count": len(panel.holdout_sessions),
        "sessions_checksum": canonical_checksum(
            [session.isoformat() for session in panel.holdout_sessions]
        ),
    }
    evidence_available_at = _outcome_availability(
        returns, panel.development_sessions + panel.holdout_sessions
    )
    holdout_metrics["available_at"] = evidence_available_at.isoformat()
    for horizon in _HORIZONS:
        return_column = f"forward_return_{horizon}d"
        holdout_pearson = _session_statistic(holdout, return_column, rank=False)
        holdout_rank = _session_statistic(holdout, return_column, rank=True)
        holdout_spread = _quintile_returns(holdout, return_column, recipe.expected_direction)
        if horizon == recipe.primary_horizon:
            holdout_universe = universe.loc[
                universe["session"].isin(panel.holdout_sessions), ["session", "ticker"]
            ].merge(
                holdout[["session", "ticker", "factor_value", return_column]],
                on=["session", "ticker"],
                how="left",
                validate="one_to_one",
            )
            holdout_universe["usable"] = (
                _numeric(holdout_universe["factor_value"]).notna()
                & _numeric(holdout_universe[return_column]).notna()
            )
            session_coverages = (
                holdout_universe.groupby("session", sort=True)["usable"]
                .mean()
                .reindex(panel.holdout_sessions)
                .fillna(0.0)
                .astype(float)
            )
            exact_spreads = holdout_spread.reindex(panel.holdout_sessions)
            eligible_sessions = session_coverages.index[
                session_coverages >= FACTOR_PROMOTION_V1.minimum_fold_coverage
            ]
            holdout_spread = exact_spreads.reindex(eligible_sessions).dropna()
            holdout_metrics["primary_quintile_horizon"] = recipe.primary_horizon
            holdout_metrics["primary_quintile_usable_sessions"] = len(holdout_spread)
            holdout_metrics["primary_quintile_coverage_ratio"] = float(
                len(holdout_spread) / len(panel.holdout_sessions)
            )
            holdout_metrics["primary_quintile_direction_pass"] = (
                bool(float(holdout_spread.mean()) > 0) if not holdout_spread.empty else None
            )
            holdout_metrics["primary_quintile_coverages_checksum"] = canonical_checksum(
                [
                    [session.isoformat(), float(session_coverages.loc[session])]
                    for session in panel.holdout_sessions
                ]
            )
            holdout_metrics["primary_quintile_spreads_checksum"] = canonical_checksum(
                [
                    [
                        session.isoformat(),
                        (
                            None
                            if pd.isna(exact_spreads.loc[session])
                            else float(exact_spreads.loc[session])
                        ),
                    ]
                    for session in panel.holdout_sessions
                ]
            )
        independent_holdout_rank = _global_nonoverlap(holdout_rank, horizon, returns)
        independent_standard = (
            float(independent_holdout_rank.std(ddof=1))
            if len(independent_holdout_rank) >= 2
            else math.nan
        )
        holdout_metrics[f"pearson_ic_{horizon}d"] = (
            float(holdout_pearson.mean()) if not holdout_pearson.empty else None
        )
        holdout_metrics[f"rank_ic_{horizon}d"] = (
            float(holdout_rank.mean()) if not holdout_rank.empty else None
        )
        holdout_metrics[f"icir_{horizon}d"] = (
            float(independent_holdout_rank.mean() / independent_standard * math.sqrt(252 / horizon))
            if math.isfinite(independent_standard) and independent_standard > 0
            else None
        )
        holdout_metrics[f"direction_hit_rate_{horizon}d"] = (
            float((holdout_rank * recipe.expected_direction > 0).mean())
            if not holdout_rank.empty
            else None
        )
        holdout_metrics[f"quintile_spread_{horizon}d"] = (
            float(holdout_spread.mean()) if not holdout_spread.empty else None
        )
    holdout_metrics["neutralized_rank_ic"] = _neutralized_rank_ic(holdout, recipe.primary_horizon)
    holdout_metrics["turnover"] = _turnover(holdout, recipe.expected_direction)
    holdout_metrics["evidence_checksum"] = canonical_checksum(holdout_metrics)
    result = FactorMetricResult(
        pearson_ic=pearson,
        rank_ic=rank,
        icir=icir,
        direction_hit_rate=hit_rate,
        quintile_spreads=spreads,
        quintile_fold_ratio=fold_ratio,
        neutralized_rank_ic=neutralized,
        maximum_rank_correlation=maximum_correlation,
        ablation_sharpe_gain=ablation,
        turnover=_turnover(oos, recipe.expected_direction),
        coverage=coverage,
        deflated_sharpe_probability=dsr,
        observed_oos_sharpe=observed_oos_sharpe,
        oos_sessions=validation_sessions,
        holdout_metrics=holdout_metrics,
        authority_snapshot_checksum=snapshot.snapshot_checksum,
        current_attempt_id=snapshot.current_attempt_id,
        current_attempt_sequence=snapshot.current_attempt_sequence,
        initial_registry_checksum=snapshot.initial_registry_checksum,
        context_registry_checksum=snapshot.context_registry_checksum,
        existing_factor_registry_checksum=existing_factors.registry_checksum,
        completed_trial_registry_checksum=snapshot.completed_trials.registry_checksum,
        dsr_penalty=dsr_penalty,
        dsr_dispersion=dsr_dispersion,
        ablation_evidence=ablation_evidence,
        evidence_available_at=evidence_available_at,
    )
    if len(_METRIC_CACHE) >= 32:
        _METRIC_CACHE.pop(next(iter(_METRIC_CACHE)))
    _METRIC_CACHE[cache_key] = result
    return result


def _gate(
    code: str,
    actual: float | int | None,
    *,
    applicable: bool = True,
) -> FactorGate:
    definition = next(item for item in FACTOR_GATE_REGISTRY_V1 if item.code == code)
    if not applicable:
        return FactorGate(
            code, "not_applicable", None, None, definition.hard, definition.not_applicable_reason
        )
    if actual is None:
        state = "failed" if definition.hard else "warning"
        return FactorGate(
            code, state, None, definition.threshold, definition.hard, definition.missing_reason
        )
    passed = (
        actual >= definition.threshold
        if definition.direction == "minimum"
        else actual <= definition.threshold
    )
    state = "passed" if passed else ("failed" if definition.hard else "warning")
    return FactorGate(code, state, actual, definition.threshold, definition.hard, definition.reason)


def rank_ic_gate(actual: float | None, policy: PromotionPolicy) -> FactorGate:
    validate_promotion_policy(policy)
    return _gate("minimum_rank_ic_20d", actual)


def _evaluation_evidence(
    recipe: FactorRecipe,
    panel: ResearchPanel,
    metrics: FactorMetricResult,
) -> tuple[dict[str, object], tuple[FactorGate, ...]]:
    source_set = set(recipe.source_dependencies)
    manifest_coverage = panel.manifest["coverage"]
    assert isinstance(manifest_coverage, Mapping)
    optional_sources = tuple(
        sorted(
            (
                FactorSource(source)
                for source in panel.coverage.applicable_sources
                if FactorSource(source) not in source_set
            ),
            key=lambda source: source.value,
        )
    )
    coverage = metrics.coverage
    holdout_coverage = metrics.holdout_metrics.get("primary_quintile_coverage_ratio")
    holdout_direction_pass = metrics.holdout_metrics.get("primary_quintile_direction_pass")
    if holdout_direction_pass is False:
        quintile_gate_actual = 0.0
    elif (
        metrics.quintile_fold_ratio is not None
        and metrics.quintile_fold_ratio < FACTOR_PROMOTION_V1.minimum_quintile_fold_ratio
    ):
        quintile_gate_actual = metrics.quintile_fold_ratio
    elif (
        not isinstance(holdout_coverage, (int, float))
        or float(holdout_coverage) < FACTOR_PROMOTION_V1.minimum_fold_coverage
        or holdout_direction_pass is not True
    ):
        quintile_gate_actual = None
    else:
        quintile_gate_actual = metrics.quintile_fold_ratio
    values: dict[str, float | int | None] = {
        "minimum_price_market_sessions": (
            coverage.get("price_market_sessions")
            if source_set & {FactorSource.PRICE_VOLUME, FactorSource.MARKET}
            else None
        ),
        "minimum_sec_quarters": manifest_coverage.get("sec_quarters"),
        "minimum_news_sessions": manifest_coverage.get("news_sessions"),
        "minimum_news_clusters": manifest_coverage.get("news_clusters"),
        "minimum_median_coverage": coverage.get("median"),
        "minimum_fold_coverage": coverage.get("minimum_fold"),
        "minimum_rank_ic_20d": (
            abs(metrics.rank_ic[20]) if metrics.rank_ic[20] is not None else None
        ),
        "minimum_icir": (
            metrics.icir[recipe.primary_horizon] * recipe.expected_direction
            if metrics.icir[recipe.primary_horizon] is not None
            else None
        ),
        "minimum_direction_hit_rate": (metrics.direction_hit_rate[recipe.primary_horizon]),
        "minimum_aligned_horizons": (
            sum(
                value * recipe.expected_direction > 0
                for value in metrics.rank_ic.values()
                if value is not None
            )
        ),
        "maximum_reverse_rank_ic": (
            max(
                [0.0]
                + [
                    -value * recipe.expected_direction
                    for value in metrics.rank_ic.values()
                    if value is not None
                ]
            )
        ),
        "minimum_quintile_fold_ratio": quintile_gate_actual,
        "minimum_neutralized_rank_ic": (
            metrics.neutralized_rank_ic * recipe.expected_direction
            if metrics.neutralized_rank_ic is not None
            else None
        ),
        "maximum_rank_correlation": metrics.maximum_rank_correlation,
        "minimum_ablation_sharpe_gain": metrics.ablation_sharpe_gain,
        "minimum_deflated_sharpe_probability": metrics.deflated_sharpe_probability,
        "optional_source_coverage": (
            coverage.get("median")
            if optional_sources and coverage.get("median") not in {None, 0}
            else None
        ),
    }
    gates: list[FactorGate] = []
    for definition in FACTOR_GATE_REGISTRY_V1:
        code = definition.code
        applicable = True
        if code == "minimum_price_market_sessions":
            applicable = bool(source_set & {FactorSource.PRICE_VOLUME, FactorSource.MARKET})
        elif code == "minimum_sec_quarters":
            applicable = FactorSource.SEC in source_set
        elif code in {"minimum_news_sessions", "minimum_news_clusters"}:
            applicable = FactorSource.NEWS_AI in source_set
        elif code == "minimum_ablation_sharpe_gain":
            correlation = values["maximum_rank_correlation"]
            applicable = (
                correlation is None or correlation > FACTOR_PROMOTION_V1.maximum_rank_correlation
            )
        elif code == "optional_source_coverage":
            applicable = bool(optional_sources)
        gates.append(_gate(code, values[code], applicable=applicable))
    evidence: dict[str, object] = {
        **values,
        "source_dependencies": tuple(source.value for source in recipe.source_dependencies),
        "optional_source_dependencies": tuple(source.value for source in optional_sources),
        "judge_evidence": {
            "authority_snapshot_checksum": metrics.authority_snapshot_checksum,
            "current_attempt_id": metrics.current_attempt_id,
            "current_attempt_sequence": metrics.current_attempt_sequence,
            "initial_registry_checksum": metrics.initial_registry_checksum,
            "context_registry_checksum": metrics.context_registry_checksum,
            "existing_factor_registry_checksum": metrics.existing_factor_registry_checksum,
            "completed_trial_registry_checksum": metrics.completed_trial_registry_checksum,
            "observed_oos_sharpe": metrics.observed_oos_sharpe,
            "penalty_floor": metrics.dsr_penalty,
            "dispersion_floor": metrics.dsr_dispersion,
            "policy_penalty_floor": (FACTOR_PROMOTION_V1.dsr_annualized_sharpe_penalty_floor),
            "policy_dispersion_floor": (FACTOR_PROMOTION_V1.dsr_annualized_sharpe_dispersion_floor),
            "available_at": metrics.evidence_available_at.isoformat(),
            "oos": {
                "session_count": len(metrics.oos_sessions),
                "sessions_checksum": canonical_checksum(
                    [session.isoformat() for session in metrics.oos_sessions]
                ),
            },
            "holdout": dict(metrics.holdout_metrics),
            "ablation": dict(metrics.ablation_evidence),
        },
    }
    return evidence, tuple(gates)


def _verdict(gates: tuple[FactorGate, ...]) -> str:
    by_code = {gate.code: gate for gate in gates}
    failed = {
        gate.code
        for gate in gates
        if gate.state == "failed"
        and gate.code not in {"maximum_rank_correlation", "minimum_ablation_sharpe_gain"}
    }
    correlation = by_code["maximum_rank_correlation"]
    ablation = by_code["minimum_ablation_sharpe_gain"]
    if not (
        correlation.state == "passed"
        or (correlation.actual is not None and ablation.state == "passed")
    ):
        failed.update({correlation.code, ablation.code})
    history = {
        "minimum_price_market_sessions",
        "minimum_sec_quarters",
        "minimum_news_sessions",
        "minimum_news_clusters",
        "minimum_median_coverage",
        "minimum_fold_coverage",
    }
    if any(by_code[code].actual is None for code in failed) or failed & history:
        return "blocked"
    if failed:
        return "failed"
    if by_code["optional_source_coverage"].state == "warning":
        return "limited"
    return "qualified"


class FactorJudge:
    def __init__(
        self,
        evidence_provider: JudgeEvidenceProvider,
        *,
        policy: PromotionPolicy = FACTOR_PROMOTION_V1,
    ) -> None:
        if type(evidence_provider) is JudgeEvidenceProvider or not isinstance(
            evidence_provider, JudgeEvidenceProvider
        ):
            raise ValueError("Judge requires a repository-backed evidence authority")
        self.evidence_provider = evidence_provider
        self.policy = validate_promotion_policy(policy)

    def evaluate(
        self,
        recipe: FactorRecipe,
        panel: ResearchPanel,
    ) -> FactorEvaluation:
        if bool(panel.manifest.get("agent_visible")) or not panel.holdout_sessions:
            raise ValueError("factor-promotion-v1 requires the Judge-only holdout panel")
        snapshot = self.evidence_provider.load_snapshot(recipe=recipe, panel=panel)
        if not isinstance(snapshot, JudgeRegistrySnapshot):
            raise ValueError("Judge evidence provider returned an invalid snapshot")
        self.evidence_provider.verify_snapshot(snapshot)
        if (
            snapshot.context_snapshot_id != panel.context_snapshot_id
            or snapshot.factor_version_id != canonical_factor_id(recipe)
            or snapshot.factor_recipe_checksum != canonical_factor_id(recipe)
            or snapshot.data_manifest_checksum != panel.manifest_checksum
            or snapshot.judge_policy_version != self.policy.version
        ):
            raise ValueError("Judge registry snapshot context or factor identity is stale")
        return _evaluate_with_snapshot(recipe, panel, snapshot, policy=self.policy)


def _evaluate_with_snapshot(
    recipe: FactorRecipe,
    panel: ResearchPanel,
    snapshot: JudgeRegistrySnapshot,
    *,
    policy: PromotionPolicy = FACTOR_PROMOTION_V1,
) -> FactorEvaluation:
    policy = validate_promotion_policy(policy)
    if (
        snapshot.context_snapshot_id != panel.context_snapshot_id
        or snapshot.factor_version_id != canonical_factor_id(recipe)
        or snapshot.factor_recipe_checksum != canonical_factor_id(recipe)
        or snapshot.data_manifest_checksum != panel.manifest_checksum
        or snapshot.judge_policy_version != policy.version
    ):
        raise ValueError("Judge registry snapshot context or factor identity is stale")
    if bool(panel.manifest.get("agent_visible")) or not panel.holdout_sessions:
        raise ValueError("factor-promotion-v1 requires the Judge-only holdout panel")
    metrics = calculate_factor_metrics(recipe, panel, snapshot)
    created_at = metrics.evidence_available_at
    evidence, gates = _evaluation_evidence(recipe, panel, metrics)
    verdict = _verdict(gates)
    visible_sessions = panel.development_sessions + panel.holdout_sessions
    if not visible_sessions:
        raise ValueError("panel has no visible sessions")
    evaluation_id = snapshot.current_attempt_id
    return FactorEvaluation.create(
        recipe=recipe,
        id=evaluation_id,
        factor_version_id=panel.factor_version_id,
        context_snapshot_id=panel.context_snapshot_id,
        data_manifest_checksum=panel.manifest_checksum,
        judge_policy_version=policy.version,
        metrics=evidence,
        gates=gates,
        artifacts={},
        verdict=verdict,
        created_at=created_at,
    )
