from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import PurePosixPath
from types import MappingProxyType

from us_stock_quant.domain.signals import canonical_checksum

REFERENCE_BASELINE_STRATEGY_ID = "strategy-price-baseline-v2"


class FactorSource(StrEnum):
    PRICE_VOLUME = "price_volume"
    MARKET = "market"
    SEC = "sec"
    NEWS_AI = "news_ai"


_EXPRESSION_OPERATORS = frozenset(
    {
        "column",
        "return",
        "rolling_mean",
        "rolling_std",
        "ratio",
        "difference",
        "negate",
        "winsorize",
        "zscore",
        "weighted_sum",
    }
)
_APPROVED_FAILURE_CODES = frozenset(
    {
        "insufficient_history",
        "point_in_time_invalid",
        "lookahead_detected",
        "provider_coverage_low",
        "judge_gate_failed",
        "backtest_execution_failed",
        "stale_evidence",
        "activation_conflict",
        "shadow_evidence_incomplete",
        "live_refresh_failed",
        "agent_failed",
    }
)
_GATE_STATES = frozenset({"passed", "failed", "warning", "not_applicable"})
_VERDICTS = frozenset({"blocked", "failed", "limited", "qualified"})
_REBALANCE_RULES = frozenset({"weekly", "biweekly", "monthly"})
_HARD_RISK_POLICY_ID = "northstar-hard-risk-v1"
_FIXED_OBSERVATION_POLICY = MappingProxyType(
    {"as_of": "session_close", "lag_sessions": 1, "missing": None}
)
_FAILURE_SAFE_MESSAGES = MappingProxyType(
    {
        "insufficient_history": "Insufficient history is available.",
        "point_in_time_invalid": "Point-in-time validation failed.",
        "lookahead_detected": "Look-ahead validation failed.",
        "provider_coverage_low": "Provider coverage is insufficient.",
        "judge_gate_failed": "Promotion gate validation failed.",
        "backtest_execution_failed": "Backtest execution failed.",
        "stale_evidence": "Research evidence is stale.",
        "activation_conflict": "Activation conflicts with the current state.",
        "shadow_evidence_incomplete": "Hard shadow evidence is incomplete.",
        "live_refresh_failed": "Live refresh failed.",
        "agent_failed": "Agent operation failed.",
    }
)
_POLICY_INTEGER_FIELDS = frozenset(
    {
        "minimum_price_market_sessions",
        "minimum_sec_quarters",
        "minimum_news_sessions",
        "minimum_news_clusters",
        "holdout_sessions",
        "strategy_holdout_sessions",
        "purge_sessions",
        "embargo_sessions",
        "minimum_aligned_horizons",
    }
)


def _require_nonblank(value: str, *, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be non-blank")
    return value


def _require_integer(value: object, *, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field} must be an integer")
    return value


def _require_finite(value: object, *, field: str) -> float | int:
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value):
        raise ValueError(f"{field} must be finite")
    return value


def _require_direction(value: object, *, field: str) -> int:
    direction = _require_integer(value, field=field)
    if direction not in {-1, 1}:
        raise ValueError(f"{field} must be -1 or 1")
    return direction


def _validate_observation_policy(value: object) -> Mapping[str, object]:
    if not isinstance(value, Mapping) or set(value) != set(_FIXED_OBSERVATION_POLICY):
        raise ValueError("observation policy must use the fixed schema")
    if value["as_of"] != "session_close":
        raise ValueError("observation policy as_of is immutable")
    if _require_integer(value["lag_sessions"], field="observation policy lag sessions") != 1:
        raise ValueError("observation policy lag sessions is immutable")
    if value["missing"] is not None:
        raise ValueError("observation policy missing must be null")
    return MappingProxyType(dict(_FIXED_OBSERVATION_POLICY))


def _safe_gate_reason(code: str) -> str:
    definition = _FACTOR_GATE_BY_CODE.get(code)
    if definition is None:
        raise ValueError("gate code must be registered by factor-promotion-v1")
    return definition.reason


def _require_checksum(value: str, *, field: str) -> str:
    _require_nonblank(value, field=field)
    if len(value) != 64 or any(character not in "0123456789abcdef" for character in value):
        raise ValueError(f"{field} must be a SHA-256 checksum")
    return value


def _thaw_json(value: object) -> object:
    if isinstance(value, Mapping):
        return {key: _thaw_json(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw_json(item) for item in value]
    return value


def _freeze_json(value: object, *, field: str) -> object:
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, (float, int)):
        return _require_finite(value, field=field)
    if isinstance(value, Mapping):
        frozen: dict[str, object] = {}
        for key, item in value.items():
            _require_nonblank(key, field=f"{field} key")
            frozen[key] = _freeze_json(item, field=field)
        return MappingProxyType(frozen)
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_json(item, field=field) for item in value)
    raise ValueError(f"{field} must contain canonical JSON values")


def _validate_expression(expression: object, *, depth: int = 0) -> Mapping[str, object]:
    if not isinstance(expression, Mapping):
        raise ValueError("expression must be an object")
    if depth > 16:
        raise ValueError("expression nesting is out of bounds")
    operator = expression.get("operator")
    if operator not in _EXPRESSION_OPERATORS:
        raise ValueError("expression operator is invalid")
    exact_keys = {
        "column": frozenset({"operator", "name"}),
        "return": frozenset({"operator", "input", "period"}),
        "rolling_mean": frozenset({"operator", "input", "window"}),
        "rolling_std": frozenset({"operator", "input", "window"}),
        "ratio": frozenset({"operator", "left", "right"}),
        "difference": frozenset({"operator", "left", "right"}),
        "negate": frozenset({"operator", "input"}),
        "winsorize": frozenset({"operator", "input", "lower", "upper"}),
        "zscore": frozenset({"operator", "input"}),
        "weighted_sum": frozenset({"operator", "terms"}),
    }[operator]
    if set(expression) != exact_keys:
        raise ValueError("expression operator does not match its exact schema")
    if operator == "column":
        name = _require_nonblank(expression.get("name"), field="expression column name")
        if len(name) > 120:
            raise ValueError("expression column name is out of bounds")
    elif operator == "return":
        _validate_expression(expression.get("input"), depth=depth + 1)
        period = _require_integer(expression.get("period"), field="expression period")
        if not 1 <= period <= 2520:
            raise ValueError("expression period is out of bounds")
    elif operator in {"rolling_mean", "rolling_std"}:
        _validate_expression(expression.get("input"), depth=depth + 1)
        window = _require_integer(expression.get("window"), field="expression window")
        if not 1 <= window <= 2520:
            raise ValueError("expression window is out of bounds")
    elif operator in {"ratio", "difference"}:
        _validate_expression(expression.get("left"), depth=depth + 1)
        _validate_expression(expression.get("right"), depth=depth + 1)
    elif operator in {"negate", "zscore"}:
        _validate_expression(expression.get("input"), depth=depth + 1)
    elif operator == "winsorize":
        _validate_expression(expression.get("input"), depth=depth + 1)
        lower = _require_finite(expression.get("lower"), field="expression lower")
        upper = _require_finite(expression.get("upper"), field="expression upper")
        if not 0.0 <= lower < upper <= 1.0:
            raise ValueError("expression winsorize bounds are invalid")
    else:
        terms = expression.get("terms")
        if not isinstance(terms, (tuple, list)) or not 1 <= len(terms) <= 32:
            raise ValueError("expression weighted_sum terms are out of bounds")
        for term in terms:
            if not isinstance(term, Mapping):
                raise ValueError("expression weighted_sum term is invalid")
            if set(term) != {"weight", "input"}:
                raise ValueError("expression weighted_sum term does not match its exact schema")
            weight = _require_finite(term.get("weight"), field="expression weight")
            if not -1000.0 <= weight <= 1000.0:
                raise ValueError("expression weight is out of bounds")
            _validate_expression(term.get("input"), depth=depth + 1)
    return expression


@dataclass(frozen=True, slots=True)
class PromotionPolicy:
    version: str
    minimum_price_market_sessions: int
    minimum_sec_quarters: int
    minimum_news_sessions: int
    minimum_news_clusters: int
    minimum_median_coverage: float
    minimum_fold_coverage: float
    holdout_sessions: int
    strategy_holdout_sessions: int
    purge_sessions: int
    embargo_sessions: int
    minimum_rank_ic_20d: float
    minimum_icir: float
    minimum_direction_hit_rate: float
    minimum_aligned_horizons: int
    maximum_reverse_rank_ic: float
    minimum_quintile_fold_ratio: float
    minimum_neutralized_rank_ic: float
    maximum_rank_correlation: float
    minimum_ablation_sharpe_gain: float
    minimum_deflated_sharpe_probability: float
    dsr_annualized_sharpe_dispersion_floor: float
    dsr_annualized_sharpe_penalty_floor: float
    minimum_holdout_sharpe: float
    minimum_holdout_sharpe_gain: float
    minimum_holdout_net_return_gain: float
    maximum_drawdown_degradation: float
    minimum_better_fold_ratio: float
    base_cost_bps: float
    positive_ir_cost_bps: float
    minimum_positive_ir: float
    stress_cost_bps: float
    minimum_stress_holdout_return: float
    minimum_delayed_excess_return: float
    minimum_breakeven_cost_multiple: float
    maximum_adv_participation: float

    def __post_init__(self) -> None:
        _require_nonblank(self.version, field="policy version")
        for field in _POLICY_INTEGER_FIELDS:
            _require_integer(getattr(self, field), field=field.replace("_", " "))
        for field in self.__dataclass_fields__:
            if field not in _POLICY_INTEGER_FIELDS and field != "version":
                _require_finite(getattr(self, field), field=field.replace("_", " "))


FACTOR_PROMOTION_V1 = PromotionPolicy(
    version="factor-promotion-v1",
    minimum_price_market_sessions=1260,
    minimum_sec_quarters=12,
    minimum_news_sessions=504,
    minimum_news_clusters=200,
    minimum_median_coverage=0.80,
    minimum_fold_coverage=0.70,
    holdout_sessions=252,
    strategy_holdout_sessions=252,
    purge_sessions=60,
    embargo_sessions=20,
    minimum_rank_ic_20d=0.02,
    minimum_icir=0.30,
    minimum_direction_hit_rate=0.55,
    minimum_aligned_horizons=3,
    maximum_reverse_rank_ic=0.01,
    minimum_quintile_fold_ratio=0.60,
    minimum_neutralized_rank_ic=0.015,
    maximum_rank_correlation=0.85,
    minimum_ablation_sharpe_gain=0.10,
    minimum_deflated_sharpe_probability=0.95,
    dsr_annualized_sharpe_dispersion_floor=0.25,
    dsr_annualized_sharpe_penalty_floor=0.10,
    minimum_holdout_sharpe=0.0,
    minimum_holdout_sharpe_gain=0.10,
    minimum_holdout_net_return_gain=0.0,
    maximum_drawdown_degradation=0.02,
    minimum_better_fold_ratio=0.60,
    base_cost_bps=15.0,
    positive_ir_cost_bps=30.0,
    minimum_positive_ir=0.0,
    stress_cost_bps=50.0,
    minimum_stress_holdout_return=0.0,
    minimum_delayed_excess_return=0.0,
    minimum_breakeven_cost_multiple=2.0,
    maximum_adv_participation=0.05,
)


def validate_promotion_policy(policy: PromotionPolicy) -> PromotionPolicy:
    if type(policy) is not PromotionPolicy or policy != FACTOR_PROMOTION_V1:
        raise ValueError("promotion policy must be the canonical factor-promotion-v1 policy")
    return FACTOR_PROMOTION_V1


@dataclass(frozen=True, slots=True)
class FactorGateDefinition:
    code: str
    threshold: float | int
    hard: bool
    direction: str
    reason: str
    missing_reason: str
    not_applicable_reason: str

    def __post_init__(self) -> None:
        _require_nonblank(self.code, field="gate definition code")
        _require_finite(self.threshold, field="gate definition threshold")
        if type(self.hard) is not bool:
            raise ValueError("factor-promotion-v1 gate hard flag must be boolean")
        if self.direction not in {"minimum", "maximum"}:
            raise ValueError("gate definition direction is invalid")
        _require_nonblank(self.reason, field="gate definition reason")
        _require_nonblank(self.missing_reason, field="gate definition missing reason")
        _require_nonblank(self.not_applicable_reason, field="gate definition not applicable reason")


_FACTOR_GATE_FIELDS = (
    "minimum_price_market_sessions",
    "minimum_sec_quarters",
    "minimum_news_sessions",
    "minimum_news_clusters",
    "minimum_median_coverage",
    "minimum_fold_coverage",
    "minimum_rank_ic_20d",
    "minimum_icir",
    "minimum_direction_hit_rate",
    "minimum_aligned_horizons",
    "maximum_reverse_rank_ic",
    "minimum_quintile_fold_ratio",
    "minimum_neutralized_rank_ic",
    "maximum_rank_correlation",
    "minimum_ablation_sharpe_gain",
    "minimum_deflated_sharpe_probability",
    "optional_source_coverage",
)
FACTOR_GATE_REGISTRY_V1 = tuple(
    FactorGateDefinition(
        code=code,
        threshold=(
            FACTOR_PROMOTION_V1.minimum_median_coverage
            if code == "optional_source_coverage"
            else getattr(FACTOR_PROMOTION_V1, code)
        ),
        hard=code != "optional_source_coverage",
        direction="maximum" if code.startswith("maximum_") else "minimum",
        reason=f"{code.replace('_', ' ').capitalize()} was evaluated.",
        missing_reason=f"{code.replace('_', ' ').capitalize()} evidence is missing.",
        not_applicable_reason=f"{code.replace('_', ' ').capitalize()} is not applicable.",
    )
    for code in _FACTOR_GATE_FIELDS
)
_FACTOR_GATE_BY_CODE = MappingProxyType(
    {definition.code: definition for definition in FACTOR_GATE_REGISTRY_V1}
)
_HISTORY_GATE_CODES = frozenset(_FACTOR_GATE_FIELDS[:6])
_JUDGE_EVIDENCE_KEYS = frozenset(
    {
        "authority_snapshot_checksum",
        "current_attempt_id",
        "current_attempt_sequence",
        "initial_registry_checksum",
        "context_registry_checksum",
        "existing_factor_registry_checksum",
        "completed_trial_registry_checksum",
        "observed_oos_sharpe",
        "penalty_floor",
        "dispersion_floor",
        "policy_penalty_floor",
        "policy_dispersion_floor",
        "available_at",
        "oos",
        "holdout",
        "ablation",
    }
)
_HOLDOUT_EVIDENCE_KEYS = frozenset(
    {
        "session_count",
        "sessions_checksum",
        "available_at",
        "neutralized_rank_ic",
        "turnover",
        "primary_quintile_horizon",
        "primary_quintile_usable_sessions",
        "primary_quintile_coverage_ratio",
        "primary_quintile_direction_pass",
        "primary_quintile_coverages_checksum",
        "primary_quintile_spreads_checksum",
        "evidence_checksum",
    }
    | {
        f"{metric}_{horizon}d"
        for metric in (
            "pearson_ic",
            "rank_ic",
            "icir",
            "direction_hit_rate",
            "quintile_spread",
        )
        for horizon in (1, 5, 20, 60)
    }
)
_ABLATION_EVIDENCE_KEYS = frozenset(
    {
        "baseline_gross_sharpe",
        "baseline_net_sharpe",
        "baseline_turnover",
        "baseline_cost",
        "combined_gross_sharpe",
        "combined_net_sharpe",
        "combined_turnover",
        "combined_cost",
    }
)


def _validate_judge_evidence(value: object) -> Mapping[str, object]:
    if not isinstance(value, Mapping) or set(value) != _JUDGE_EVIDENCE_KEYS:
        raise ValueError("evaluation Judge evidence must match its exact schema")
    for key in (
        "authority_snapshot_checksum",
        "initial_registry_checksum",
        "context_registry_checksum",
        "existing_factor_registry_checksum",
        "completed_trial_registry_checksum",
    ):
        _require_checksum(value[key], field=key.replace("_", " "))  # type: ignore[arg-type]
    _require_nonblank(value["current_attempt_id"], field="current attempt id")  # type: ignore[arg-type]
    if _require_integer(value["current_attempt_sequence"], field="current attempt sequence") <= 0:
        raise ValueError("current attempt sequence must be positive")
    observed_oos_sharpe = value["observed_oos_sharpe"]
    if observed_oos_sharpe is not None:
        _require_finite(observed_oos_sharpe, field="observed OOS Sharpe")
    for key in ("penalty_floor", "dispersion_floor"):
        if _require_finite(value[key], field=key.replace("_", " ")) < 0:
            raise ValueError("Judge penalty and dispersion floors must be nonnegative")
    if (
        value["policy_penalty_floor"] != FACTOR_PROMOTION_V1.dsr_annualized_sharpe_penalty_floor
        or value["policy_dispersion_floor"]
        != FACTOR_PROMOTION_V1.dsr_annualized_sharpe_dispersion_floor
    ):
        raise ValueError("Judge DSR floors must match the fixed promotion policy")
    if value["dispersion_floor"] < FACTOR_PROMOTION_V1.dsr_annualized_sharpe_dispersion_floor:
        raise ValueError("Judge DSR dispersion must honor the fixed promotion floor")
    if (
        value["current_attempt_sequence"] > 1
        and value["penalty_floor"] < FACTOR_PROMOTION_V1.dsr_annualized_sharpe_penalty_floor
    ):
        raise ValueError("multiple Judge attempts must honor the fixed DSR penalty floor")
    available_at = value["available_at"]
    if not isinstance(available_at, str):
        raise ValueError("Judge evidence available_at must be an aware timestamp")
    try:
        parsed_available_at = datetime.fromisoformat(available_at)
    except ValueError as error:
        raise ValueError("Judge evidence available_at must be an aware timestamp") from error
    if parsed_available_at.tzinfo is None or parsed_available_at.utcoffset() is None:
        raise ValueError("Judge evidence available_at must be an aware timestamp")
    oos = value["oos"]
    holdout = value["holdout"]
    ablation = value["ablation"]
    if not isinstance(oos, Mapping) or set(oos) != {"session_count", "sessions_checksum"}:
        raise ValueError("evaluation OOS evidence must match its exact schema")
    if _require_integer(oos["session_count"], field="OOS session count") <= 0:
        raise ValueError("OOS session count must be positive")
    _require_checksum(oos["sessions_checksum"], field="OOS sessions checksum")  # type: ignore[arg-type]
    if not isinstance(holdout, Mapping) or set(holdout) != _HOLDOUT_EVIDENCE_KEYS:
        raise ValueError("evaluation holdout evidence must match its exact schema")
    if _require_integer(holdout["session_count"], field="holdout session count") != 252:
        raise ValueError("holdout evidence must contain exactly 252 sessions")
    _require_checksum(holdout["sessions_checksum"], field="holdout sessions checksum")  # type: ignore[arg-type]
    for key in _HOLDOUT_EVIDENCE_KEYS - {
        "session_count",
        "sessions_checksum",
        "available_at",
        "primary_quintile_horizon",
        "primary_quintile_usable_sessions",
        "primary_quintile_direction_pass",
        "primary_quintile_coverages_checksum",
        "primary_quintile_spreads_checksum",
        "evidence_checksum",
    }:
        metric = holdout[key]
        if metric is not None:
            _require_finite(metric, field=f"holdout metric {key}")
    holdout_available_at = holdout["available_at"]
    if not isinstance(holdout_available_at, str):
        raise ValueError("holdout evidence available_at must be an aware timestamp")
    try:
        parsed_holdout_available_at = datetime.fromisoformat(holdout_available_at)
    except ValueError as error:
        raise ValueError("holdout evidence available_at must be an aware timestamp") from error
    if (
        parsed_holdout_available_at.tzinfo is None
        or parsed_holdout_available_at.utcoffset() is None
    ):
        raise ValueError("holdout evidence available_at must be an aware timestamp")
    if holdout_available_at != available_at:
        raise ValueError("holdout and Judge evidence available_at must match")
    primary_horizon = _require_integer(
        holdout["primary_quintile_horizon"], field="primary quintile horizon"
    )
    if primary_horizon not in {1, 5, 20, 60}:
        raise ValueError("primary quintile horizon is invalid")
    _require_checksum(
        holdout["primary_quintile_coverages_checksum"],  # type: ignore[arg-type]
        field="primary quintile coverages checksum",
    )
    _require_checksum(
        holdout["primary_quintile_spreads_checksum"],  # type: ignore[arg-type]
        field="primary quintile spreads checksum",
    )
    usable_sessions = _require_integer(
        holdout["primary_quintile_usable_sessions"],
        field="primary quintile usable sessions",
    )
    if not 0 <= usable_sessions <= 252:
        raise ValueError("primary quintile usable sessions must be within the holdout")
    coverage_ratio = _require_finite(
        holdout["primary_quintile_coverage_ratio"], field="primary quintile coverage ratio"
    )
    if coverage_ratio != usable_sessions / 252:
        raise ValueError("primary quintile coverage ratio must match its fixed holdout count")
    direction_pass = holdout["primary_quintile_direction_pass"]
    primary_spread = holdout[f"quintile_spread_{primary_horizon}d"]
    if direction_pass is None:
        if usable_sessions != 0 or primary_spread is not None:
            raise ValueError(
                "missing primary quintile direction requires zero usable sessions and null spread"
            )
    elif type(direction_pass) is not bool:
        raise ValueError("primary quintile direction pass must be a boolean or null")
    elif primary_spread is None or direction_pass != (float(primary_spread) > 0):
        raise ValueError("primary quintile direction must match the strict primary spread")
    holdout_checksum = _require_checksum(
        holdout["evidence_checksum"],
        field="holdout evidence checksum",  # type: ignore[arg-type]
    )
    if holdout_checksum != canonical_checksum(
        {key: item for key, item in holdout.items() if key != "evidence_checksum"}
    ):
        raise ValueError("holdout evidence checksum is stale")
    if not isinstance(ablation, Mapping) or set(ablation) != _ABLATION_EVIDENCE_KEYS:
        raise ValueError("evaluation ablation evidence must match its exact schema")
    for key, metric in ablation.items():
        if metric is not None:
            _require_finite(metric, field=f"ablation metric {key}")
    return value


def _gate_passes(definition: FactorGateDefinition, actual: float | int) -> bool:
    if definition.direction == "minimum":
        return actual >= definition.threshold
    return actual <= definition.threshold


def _derived_factor_verdict(gates: tuple[FactorGate, ...]) -> str:
    by_code = {gate.code: gate for gate in gates}
    failed = {
        gate.code
        for gate in gates
        if gate.state == "failed"
        and gate.code not in {"maximum_rank_correlation", "minimum_ablation_sharpe_gain"}
    }
    correlation = by_code["maximum_rank_correlation"]
    ablation = by_code["minimum_ablation_sharpe_gain"]
    redundancy_passes = correlation.state == "passed" or (
        correlation.actual is not None and ablation.state == "passed"
    )
    if not redundancy_passes:
        failed.update({correlation.code, ablation.code})
    if any(by_code[code].actual is None for code in failed):
        return "blocked"
    if failed & _HISTORY_GATE_CODES:
        return "blocked"
    if failed:
        return "failed"
    if by_code["optional_source_coverage"].state == "warning":
        return "limited"
    return "qualified"


@dataclass(frozen=True, slots=True)
class FactorRecipe:
    name: str
    family: str
    source_dependencies: tuple[FactorSource, ...]
    expression: Mapping[str, object]
    observation_policy: Mapping[str, object]
    expected_direction: int
    primary_horizon: int
    parent_factor_version_id: str | None

    def __post_init__(self) -> None:
        name = _require_nonblank(self.name, field="name").strip()
        family = _require_nonblank(self.family, field="family").strip()
        if not isinstance(self.source_dependencies, (tuple, list)) or not self.source_dependencies:
            raise ValueError("source dependencies must contain known sources")
        sources = tuple(self.source_dependencies)
        if any(not isinstance(source, FactorSource) for source in sources):
            raise ValueError("source dependencies must contain known sources")
        if len(sources) != len(set(sources)):
            raise ValueError("source dependencies must be unique")
        _validate_expression(self.expression)
        frozen_expression = _freeze_json(self.expression, field="expression")
        assert isinstance(frozen_expression, Mapping)
        observation_policy = _validate_observation_policy(self.observation_policy)
        expected_direction = _require_direction(self.expected_direction, field="expected direction")
        primary_horizon = _require_integer(self.primary_horizon, field="primary horizon")
        if primary_horizon not in {1, 5, 20, 60}:
            raise ValueError("primary horizon is invalid")
        parent_factor_version_id = self.parent_factor_version_id
        if parent_factor_version_id is not None:
            parent_factor_version_id = _require_nonblank(
                parent_factor_version_id, field="parent factor version id"
            ).strip()
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "family", family)
        object.__setattr__(self, "source_dependencies", sources)
        object.__setattr__(self, "expression", frozen_expression)
        object.__setattr__(self, "observation_policy", observation_policy)
        object.__setattr__(self, "expected_direction", expected_direction)
        object.__setattr__(self, "primary_horizon", primary_horizon)
        object.__setattr__(self, "parent_factor_version_id", parent_factor_version_id)

    @classmethod
    def create(
        cls,
        *,
        name: str,
        family: str,
        source_dependencies: tuple[FactorSource, ...],
        expression: Mapping[str, object],
        observation_policy: Mapping[str, object],
        expected_direction: int,
        primary_horizon: int,
        parent_factor_version_id: str | None,
    ) -> FactorRecipe:
        return cls(
            name=name,
            family=family,
            source_dependencies=source_dependencies,
            expression=expression,
            observation_policy=observation_policy,
            expected_direction=expected_direction,
            primary_horizon=primary_horizon,
            parent_factor_version_id=parent_factor_version_id,
        )

    def to_json(self) -> dict[str, object]:
        return {
            "name": self.name,
            "family": self.family,
            "source_dependencies": [source.value for source in self.source_dependencies],
            "expression": _thaw_json(self.expression),
            "observation_policy": _thaw_json(self.observation_policy),
            "expected_direction": self.expected_direction,
            "primary_horizon": self.primary_horizon,
            "parent_factor_version_id": self.parent_factor_version_id,
        }

    @classmethod
    def from_json(cls, value: Mapping[str, object]) -> FactorRecipe:
        sources = value.get("source_dependencies")
        if not isinstance(sources, list):
            raise ValueError("source dependencies must be a list")
        return cls.create(
            name=value.get("name"),  # type: ignore[arg-type]
            family=value.get("family"),  # type: ignore[arg-type]
            source_dependencies=tuple(FactorSource(source) for source in sources),
            expression=value.get("expression"),  # type: ignore[arg-type]
            observation_policy=value.get("observation_policy"),  # type: ignore[arg-type]
            expected_direction=value.get("expected_direction"),  # type: ignore[arg-type]
            primary_horizon=value.get("primary_horizon"),  # type: ignore[arg-type]
            parent_factor_version_id=value.get("parent_factor_version_id"),  # type: ignore[arg-type]
        )


def canonical_factor_id(recipe: FactorRecipe) -> str:
    return canonical_checksum(recipe.to_json())


@dataclass(frozen=True, slots=True)
class FactorVersion:
    id: str
    recipe: FactorRecipe
    code_checksum: str
    created_by_run_id: str | None
    created_at: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.recipe, FactorRecipe):
            raise ValueError("factor version recipe must be a factor recipe")
        _require_nonblank(self.id, field="factor version id")
        if self.id != canonical_factor_id(self.recipe):
            raise ValueError("factor version id must be canonical")
        _require_checksum(self.code_checksum, field="code checksum")
        if self.created_by_run_id is not None:
            _require_nonblank(self.created_by_run_id, field="created by run id")
        if not isinstance(self.created_at, datetime):
            raise ValueError("factor version created at must be a datetime")


@dataclass(frozen=True, slots=True)
class FactorGate:
    code: str
    state: str
    actual: float | int | None
    threshold: float | int | None
    hard: bool
    reason: str

    def __post_init__(self) -> None:
        code = _require_nonblank(self.code, field="gate code")
        definition = _FACTOR_GATE_BY_CODE.get(code)
        if definition is None:
            raise ValueError("gate code must be registered by factor-promotion-v1")
        if self.state not in _GATE_STATES:
            raise ValueError("gate state is invalid")
        if self.state == "not_applicable":
            if self.actual is not None or self.threshold is not None:
                raise ValueError("not applicable gate actual and threshold must be null")
            if self.reason != definition.not_applicable_reason:
                raise ValueError("gate reason must be a fixed safe message")
            if self.hard != definition.hard:
                raise ValueError("gate hard flag must match factor-promotion-v1")
            return
        if self.actual is None:
            if not definition.hard:
                if (
                    code != "optional_source_coverage"
                    or self.state != "warning"
                    or self.threshold != definition.threshold
                    or self.hard != definition.hard
                    or self.reason != definition.missing_reason
                ):
                    raise ValueError("only missing optional source coverage may be a warning")
                return
            if self.state != "failed":
                raise ValueError("only a missing hard gate actual may be null")
            if self.threshold != definition.threshold:
                raise ValueError("gate threshold must match factor-promotion-v1")
            if self.hard != definition.hard:
                raise ValueError("gate hard flag must match factor-promotion-v1")
            if self.reason != definition.missing_reason:
                raise ValueError("gate reason must be a fixed safe message")
            return
        actual = _require_finite(self.actual, field="gate actual")
        if code == "optional_source_coverage" and actual == 0:
            raise ValueError("optional source coverage actual must not use zero")
        if type(definition.threshold) is int and type(actual) is not int:
            raise ValueError("count gate actual must be an integer")
        if type(definition.threshold) is float:
            actual = float(actual)
        if (
            type(self.threshold) is not type(definition.threshold)
            or self.threshold != definition.threshold
        ):
            raise ValueError("gate threshold must match factor-promotion-v1")
        if type(self.hard) is not bool or self.hard != definition.hard:
            raise ValueError("gate hard flag must match factor-promotion-v1")
        if self.reason != _safe_gate_reason(code):
            raise ValueError("gate reason must be a fixed safe message")
        if definition.hard:
            expected_state = "passed" if _gate_passes(definition, actual) else "failed"
        else:
            expected_state = "passed" if _gate_passes(definition, actual) else "warning"
        if self.state != expected_state:
            raise ValueError("gate state must be derived from its fixed threshold")
        object.__setattr__(self, "actual", actual)


def _evaluation_payload(
    *,
    id: str,
    factor_version_id: str,
    context_snapshot_id: str,
    data_manifest_checksum: str,
    judge_policy_version: str,
    metrics: Mapping[str, object],
    gates: tuple[FactorGate, ...] | list[FactorGate],
    artifacts: Mapping[str, Mapping[str, object]],
    verdict: str,
    created_at: datetime,
) -> dict[str, object]:
    return {
        "id": id,
        "factor_version_id": factor_version_id,
        "context_snapshot_id": context_snapshot_id,
        "data_manifest_checksum": data_manifest_checksum,
        "judge_policy_version": judge_policy_version,
        "metrics": _thaw_json(metrics),
        "gates": [
            {
                "code": gate.code,
                "state": gate.state,
                "actual": gate.actual,
                "threshold": gate.threshold,
                "hard": gate.hard,
                "reason": gate.reason,
            }
            for gate in gates
        ],
        "artifacts": _thaw_json(artifacts),
        "verdict": verdict,
        "created_at": created_at,
    }


@dataclass(frozen=True, slots=True)
class FactorEvaluation:
    id: str
    factor_version_id: str
    context_snapshot_id: str
    data_manifest_checksum: str
    judge_policy_version: str
    metrics: Mapping[str, object]
    gates: tuple[FactorGate, ...]
    artifacts: Mapping[str, Mapping[str, object]]
    verdict: str
    checksum: str
    created_at: datetime
    recipe: FactorRecipe

    def __post_init__(self) -> None:
        _require_nonblank(self.id, field="evaluation id")
        if not isinstance(self.recipe, FactorRecipe):
            raise ValueError("evaluation recipe must be a factor recipe")
        if self.factor_version_id != canonical_factor_id(self.recipe):
            raise ValueError("evaluation recipe must match factor version id")
        _require_nonblank(self.factor_version_id, field="factor version id")
        _require_nonblank(self.context_snapshot_id, field="context snapshot id")
        _require_checksum(self.data_manifest_checksum, field="data manifest checksum")
        if self.judge_policy_version != FACTOR_PROMOTION_V1.version:
            raise ValueError("judge policy version must be factor-promotion-v1")
        if self.verdict not in _VERDICTS:
            raise ValueError("evaluation verdict is invalid")
        if not isinstance(self.metrics, Mapping):
            raise ValueError("evaluation metrics must be an object")
        base_metric_fields = set(_FACTOR_GATE_FIELDS) | {
            "source_dependencies",
            "optional_source_dependencies",
        }
        if set(self.metrics) != frozenset(base_metric_fields | {"judge_evidence"}):
            raise ValueError(
                "factor-promotion-v1 evaluation metrics require exact complete Judge evidence"
            )
        source_values = self.metrics["source_dependencies"]
        optional_values = self.metrics["optional_source_dependencies"]
        if not isinstance(source_values, (tuple, list)) or not isinstance(
            optional_values, (tuple, list)
        ):
            raise ValueError("evaluation source dependencies must be lists")
        expected_sources = tuple(source.value for source in self.recipe.source_dependencies)
        sources = tuple(source_values)
        if sources != expected_sources:
            raise ValueError("evaluation source dependencies must match factor recipe")
        try:
            optional_sources = tuple(FactorSource(value) for value in optional_values)
        except (TypeError, ValueError) as error:
            raise ValueError("evaluation optional source dependencies are invalid") from error
        if len(optional_sources) != len(set(optional_sources)):
            raise ValueError("evaluation optional source dependencies must be unique")
        if set(optional_sources) & set(self.recipe.source_dependencies):
            raise ValueError("evaluation optional source dependencies must be unused")
        frozen_metrics: dict[str, object] = {
            "source_dependencies": sources,
            "optional_source_dependencies": tuple(source.value for source in optional_sources),
        }
        judge_evidence = _validate_judge_evidence(self.metrics["judge_evidence"])
        frozen_metrics["judge_evidence"] = _freeze_json(
            judge_evidence, field="evaluation Judge evidence"
        )
        for code in _FACTOR_GATE_FIELDS:
            value = self.metrics[code]
            if value is None:
                frozen_metrics[code] = None
                continue
            actual = _require_finite(value, field=f"metric {code}")
            definition = _FACTOR_GATE_BY_CODE[code]
            if type(definition.threshold) is int and type(actual) is not int:
                raise ValueError(f"metric {code} must be an integer")
            frozen_metrics[code] = actual if type(definition.threshold) is int else float(actual)
        if not isinstance(self.gates, (tuple, list)) or any(
            not isinstance(gate, FactorGate) for gate in self.gates
        ):
            raise ValueError("evaluation gates must be factor gates")
        gates = tuple(self.gates)
        gate_codes = tuple(gate.code for gate in gates)
        if len(gate_codes) != len(set(gate_codes)):
            raise ValueError("evaluation gates cannot contain duplicate codes")
        if set(gate_codes) != set(_FACTOR_GATE_FIELDS):
            raise ValueError("evaluation gates must contain every registered gate exactly once")
        gates_by_code = {gate.code: gate for gate in gates}
        gates = tuple(gates_by_code[code] for code in _FACTOR_GATE_FIELDS)
        if any(frozen_metrics[gate.code] != gate.actual for gate in gates):
            raise ValueError("evaluation metrics must match gate actuals")
        source_set = set(self.recipe.source_dependencies)
        correlation = gates_by_code["maximum_rank_correlation"]
        holdout = judge_evidence["holdout"]
        assert isinstance(holdout, Mapping)
        if holdout["primary_quintile_horizon"] != self.recipe.primary_horizon:
            raise ValueError("holdout primary horizon must match factor recipe")
        quintile_gate = gates_by_code["minimum_quintile_fold_ratio"]
        holdout_direction = holdout["primary_quintile_direction_pass"]
        holdout_coverage = float(holdout["primary_quintile_coverage_ratio"])
        if holdout_direction is False:
            if quintile_gate.actual != 0.0:
                raise ValueError("negative holdout direction must fail the quintile gate")
        elif (
            holdout_direction is True
            and holdout_coverage >= FACTOR_PROMOTION_V1.minimum_fold_coverage
        ):
            if quintile_gate.actual is None:
                raise ValueError("passing holdout direction must bind the quintile gate")
        elif quintile_gate.actual is not None and (
            quintile_gate.actual >= FACTOR_PROMOTION_V1.minimum_quintile_fold_ratio
        ):
            raise ValueError("unavailable holdout direction cannot pass the quintile gate")

        ablation_evidence = judge_evidence["ablation"]
        assert isinstance(ablation_evidence, Mapping)
        ablation_gate = gates_by_code["minimum_ablation_sharpe_gain"]
        ablation_applicable = correlation.actual is None or (
            correlation.actual > FACTOR_PROMOTION_V1.maximum_rank_correlation
        )
        evidence_values = tuple(ablation_evidence.values())
        if not ablation_applicable:
            if any(value is not None for value in evidence_values):
                raise ValueError("non-applicable ablation evidence must be null")
        else:
            for prefix in ("baseline", "combined"):
                turnover = ablation_evidence[f"{prefix}_turnover"]
                cost = ablation_evidence[f"{prefix}_cost"]
                if (turnover is None) != (cost is None):
                    raise ValueError("ablation turnover and cost evidence must be paired")
                if turnover is not None and (float(turnover) < 0 or float(cost) < 0):
                    raise ValueError("ablation turnover and cost evidence must be nonnegative")
                if turnover is not None and not math.isclose(
                    float(cost),
                    float(turnover) * FACTOR_PROMOTION_V1.base_cost_bps / 10_000.0,
                    rel_tol=1e-12,
                    abs_tol=1e-15,
                ):
                    raise ValueError("ablation cost evidence must match fixed transaction costs")
            if ablation_gate.actual is not None:
                if any(value is None for value in evidence_values):
                    raise ValueError("ablation evidence must be complete when its gate has a value")
                evidence_gain = float(ablation_evidence["combined_net_sharpe"]) - float(
                    ablation_evidence["baseline_net_sharpe"]
                )
                if not math.isclose(
                    evidence_gain,
                    ablation_gate.actual,
                    rel_tol=1e-12,
                    abs_tol=1e-15,
                ):
                    raise ValueError("ablation evidence must match the ablation gate")
        for gate in gates:
            if gate.code == "minimum_price_market_sessions":
                applicable = bool(source_set & {FactorSource.PRICE_VOLUME, FactorSource.MARKET})
            elif gate.code == "minimum_sec_quarters":
                applicable = FactorSource.SEC in source_set
            elif gate.code in {"minimum_news_sessions", "minimum_news_clusters"}:
                applicable = FactorSource.NEWS_AI in source_set
            elif gate.code == "minimum_ablation_sharpe_gain":
                applicable = ablation_applicable
            elif gate.code == "optional_source_coverage":
                applicable = bool(optional_sources)
            else:
                applicable = True
            if applicable == (gate.state == "not_applicable"):
                raise ValueError(f"gate {gate.code} applicability does not match fixed rules")
        if self.verdict != _derived_factor_verdict(gates):
            raise ValueError("evaluation verdict must be derived from fixed gates")
        if not isinstance(self.artifacts, Mapping):
            raise ValueError("evaluation artifacts must be an object")
        frozen_artifacts: dict[str, Mapping[str, object]] = {}
        for key, value in self.artifacts.items():
            name = _require_nonblank(key, field="artifact key")
            if not isinstance(value, Mapping) or set(value) != {
                "relative_path",
                "row_count",
                "checksum",
            }:
                raise ValueError("artifact entry must match its exact schema")
            relative_path = _require_nonblank(
                value["relative_path"],
                field="artifact relative path",  # type: ignore[arg-type]
            )
            path = PurePosixPath(relative_path)
            if (
                path.is_absolute()
                or ".." in path.parts
                or "." in path.parts
                or "\\" in relative_path
                or relative_path != path.as_posix()
            ):
                raise ValueError("artifact relative path must be a safe POSIX path")
            row_count = _require_integer(value["row_count"], field="artifact row count")
            if row_count < 0:
                raise ValueError("artifact row count must be nonnegative")
            checksum = _require_checksum(value["checksum"], field="artifact checksum")  # type: ignore[arg-type]
            frozen_artifacts[name] = MappingProxyType(
                {"relative_path": relative_path, "row_count": row_count, "checksum": checksum}
            )
        if (
            not isinstance(self.created_at, datetime)
            or self.created_at.tzinfo is None
            or self.created_at.utcoffset() is None
        ):
            raise ValueError("evaluation created at must be an aware datetime")
        evidence_available_at = datetime.fromisoformat(str(judge_evidence["available_at"]))
        if self.created_at < evidence_available_at:
            raise ValueError("evaluation created at cannot predate Judge evidence available_at")
        expected_checksum = canonical_checksum(
            _evaluation_payload(
                id=self.id,
                factor_version_id=self.factor_version_id,
                context_snapshot_id=self.context_snapshot_id,
                data_manifest_checksum=self.data_manifest_checksum,
                judge_policy_version=self.judge_policy_version,
                metrics=frozen_metrics,
                gates=gates,
                artifacts=frozen_artifacts,
                verdict=self.verdict,
                created_at=self.created_at,
            )
        )
        if self.checksum != expected_checksum:
            raise ValueError("evaluation checksum must be canonical")
        object.__setattr__(self, "metrics", MappingProxyType(frozen_metrics))
        object.__setattr__(self, "gates", gates)
        object.__setattr__(self, "artifacts", MappingProxyType(frozen_artifacts))

    @classmethod
    def create(
        cls,
        *,
        recipe: FactorRecipe,
        id: str,
        factor_version_id: str,
        context_snapshot_id: str,
        data_manifest_checksum: str,
        judge_policy_version: str,
        metrics: Mapping[str, object],
        gates: tuple[FactorGate, ...],
        artifacts: Mapping[str, Mapping[str, object]],
        verdict: str,
        created_at: datetime,
    ) -> FactorEvaluation:
        payload = _evaluation_payload(
            id=id,
            factor_version_id=factor_version_id,
            context_snapshot_id=context_snapshot_id,
            data_manifest_checksum=data_manifest_checksum,
            judge_policy_version=judge_policy_version,
            metrics=metrics,
            gates=gates,
            artifacts=artifacts,
            verdict=verdict,
            created_at=created_at,
        )
        return cls(
            id=id,
            factor_version_id=factor_version_id,
            context_snapshot_id=context_snapshot_id,
            data_manifest_checksum=data_manifest_checksum,
            judge_policy_version=judge_policy_version,
            metrics=metrics,
            gates=gates,
            artifacts=artifacts,
            verdict=verdict,
            checksum=canonical_checksum(payload),
            created_at=created_at,
            recipe=recipe,
        )


@dataclass(frozen=True, slots=True)
class StrategyFactor:
    factor_version_id: str
    weight: float
    direction: int

    def __post_init__(self) -> None:
        _require_nonblank(self.factor_version_id, field="factor version id")
        _require_finite(self.weight, field="strategy factor weight")
        if self.weight <= 0:
            raise ValueError("strategy factor weight must be positive")
        _require_direction(self.direction, field="strategy factor direction")

    def to_json(self) -> dict[str, object]:
        return {
            "factor_version_id": self.factor_version_id,
            "weight": self.weight,
            "direction": self.direction,
        }


@dataclass(frozen=True, slots=True)
class StrategyRecipe:
    factors: tuple[StrategyFactor, ...]
    target_size: int
    rebalance_rule: str
    hard_risk_policy_id: str

    def __post_init__(self) -> None:
        if (
            not isinstance(self.factors, (tuple, list))
            or not self.factors
            or any(not isinstance(factor, StrategyFactor) for factor in self.factors)
        ):
            raise ValueError("strategy factors are required")
        factors = tuple(sorted(self.factors, key=lambda factor: factor.factor_version_id))
        ids = tuple(factor.factor_version_id for factor in factors)
        if len(ids) != len(set(ids)):
            raise ValueError("strategy factors must be unique")
        if not math.isclose(
            sum(factor.weight for factor in factors), 1.0, rel_tol=0.0, abs_tol=1e-9
        ):
            raise ValueError("strategy factor weights must normalize to one")
        target_size = _require_integer(self.target_size, field="target size")
        if not 5 <= target_size <= 40:
            raise ValueError("target size must be between 5 and 40")
        if self.rebalance_rule not in _REBALANCE_RULES:
            raise ValueError("rebalance rule is invalid")
        if self.hard_risk_policy_id != _HARD_RISK_POLICY_ID:
            raise ValueError("hard risk policy id is immutable")
        object.__setattr__(self, "factors", factors)
        object.__setattr__(self, "target_size", target_size)

    @classmethod
    def create(
        cls,
        *,
        factors: tuple[StrategyFactor, ...],
        target_size: int,
        rebalance_rule: str,
        hard_risk_policy_id: str,
    ) -> StrategyRecipe:
        return cls(factors, target_size, rebalance_rule, hard_risk_policy_id)

    def to_json(self) -> dict[str, object]:
        return {
            "factors": [factor.to_json() for factor in self.factors],
            "target_size": self.target_size,
            "rebalance_rule": self.rebalance_rule,
            "hard_risk_policy_id": self.hard_risk_policy_id,
        }

    @classmethod
    def from_json(cls, value: Mapping[str, object]) -> StrategyRecipe:
        raw_factors = value.get("factors")
        if not isinstance(raw_factors, list):
            raise ValueError("strategy factors must be a list")
        factors: list[StrategyFactor] = []
        for raw_factor in raw_factors:
            if not isinstance(raw_factor, Mapping):
                raise ValueError("strategy factor is invalid")
            factors.append(
                StrategyFactor(
                    raw_factor.get("factor_version_id"),  # type: ignore[arg-type]
                    raw_factor.get("weight"),  # type: ignore[arg-type]
                    raw_factor.get("direction"),  # type: ignore[arg-type]
                )
            )
        return cls.create(
            factors=tuple(factors),
            target_size=value.get("target_size"),  # type: ignore[arg-type]
            rebalance_rule=value.get("rebalance_rule"),  # type: ignore[arg-type]
            hard_risk_policy_id=value.get("hard_risk_policy_id"),  # type: ignore[arg-type]
        )


def canonical_strategy_id(parent_id: str | None, recipe: StrategyRecipe) -> str:
    if parent_id is not None:
        _require_nonblank(parent_id, field="parent version id")
    return canonical_checksum({"parent_version_id": parent_id, "recipe": recipe.to_json()})


def canonical_strategy_content_checksum(recipe: StrategyRecipe) -> str:
    if not isinstance(recipe, StrategyRecipe):
        raise ValueError("strategy content must use a strategy recipe")
    return canonical_checksum(recipe.to_json())


@dataclass(frozen=True, slots=True)
class StrategyVersion:
    id: str
    parent_version_id: str | None
    recipe: StrategyRecipe
    created_by_run_id: str | None
    content_checksum: str
    created_at: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.recipe, StrategyRecipe):
            raise ValueError("strategy version recipe must be a strategy recipe")
        if self.parent_version_id is not None:
            _require_nonblank(self.parent_version_id, field="parent version id")
        _require_nonblank(self.id, field="strategy version id")
        if self.id != canonical_strategy_id(self.parent_version_id, self.recipe):
            raise ValueError("strategy version id must be canonical")
        if self.content_checksum != canonical_strategy_content_checksum(self.recipe):
            raise ValueError("strategy version content checksum must be canonical recipe content")
        if self.created_by_run_id is not None:
            _require_nonblank(self.created_by_run_id, field="created by run id")
        if not isinstance(self.created_at, datetime):
            raise ValueError("strategy version created at must be a datetime")


@dataclass(frozen=True, slots=True)
class ResearchFailure:
    code: str
    retryable: bool
    message: str

    def __post_init__(self) -> None:
        if self.code not in _APPROVED_FAILURE_CODES:
            raise ValueError("research failure code is not approved")
        if type(self.retryable) is not bool:
            raise ValueError("research failure retryable must be a boolean")
        if self.message != _FAILURE_SAFE_MESSAGES[self.code]:
            raise ValueError("research failure message must be a fixed safe message")
