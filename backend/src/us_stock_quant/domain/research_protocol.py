from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType

from us_stock_quant.domain.signals import canonical_checksum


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
        "live_refresh_failed",
        "agent_failed",
    }
)
_GATE_STATES = frozenset({"passed", "failed"})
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


def _validate_expression(expression: object) -> Mapping[str, object]:
    if not isinstance(expression, Mapping):
        raise ValueError("expression must be an object")
    operator = expression.get("operator")
    if operator not in _EXPRESSION_OPERATORS:
        raise ValueError("expression operator is invalid")
    if operator == "column":
        _require_nonblank(expression.get("name"), field="expression column name")
    elif operator == "return":
        _validate_expression(expression.get("input"))
        if _require_integer(expression.get("period"), field="expression period") <= 0:
            raise ValueError("expression period must be positive")
    elif operator in {"rolling_mean", "rolling_std"}:
        _validate_expression(expression.get("input"))
        if _require_integer(expression.get("window"), field="expression window") <= 0:
            raise ValueError("expression window must be positive")
    elif operator in {"ratio", "difference"}:
        _validate_expression(expression.get("left"))
        _validate_expression(expression.get("right"))
    elif operator in {"negate", "zscore"}:
        _validate_expression(expression.get("input"))
    elif operator == "winsorize":
        _validate_expression(expression.get("input"))
        lower = _require_finite(expression.get("lower"), field="expression lower")
        upper = _require_finite(expression.get("upper"), field="expression upper")
        if lower >= upper:
            raise ValueError("expression winsorize bounds are invalid")
    else:
        terms = expression.get("terms")
        if not isinstance(terms, (tuple, list)) or not terms:
            raise ValueError("expression weighted_sum terms must be non-empty")
        for term in terms:
            if not isinstance(term, Mapping):
                raise ValueError("expression weighted_sum term is invalid")
            _require_finite(term.get("weight"), field="expression weight")
            _validate_expression(term.get("input"))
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

    def __post_init__(self) -> None:
        _require_nonblank(self.code, field="gate definition code")
        _require_finite(self.threshold, field="gate definition threshold")
        if type(self.hard) is not bool or not self.hard:
            raise ValueError("factor-promotion-v1 gates must be hard")
        if self.direction not in {"minimum", "maximum"}:
            raise ValueError("gate definition direction is invalid")
        _require_nonblank(self.reason, field="gate definition reason")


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
)
FACTOR_GATE_REGISTRY_V1 = tuple(
    FactorGateDefinition(
        code=code,
        threshold=getattr(FACTOR_PROMOTION_V1, code),
        hard=True,
        direction="maximum" if code.startswith("maximum_") else "minimum",
        reason=f"{code.replace('_', ' ').capitalize()} was evaluated.",
    )
    for code in _FACTOR_GATE_FIELDS
)
_FACTOR_GATE_BY_CODE = MappingProxyType(
    {definition.code: definition for definition in FACTOR_GATE_REGISTRY_V1}
)
_HISTORY_GATE_CODES = frozenset(_FACTOR_GATE_FIELDS[:6])


def _gate_passes(definition: FactorGateDefinition, actual: float | int) -> bool:
    if definition.direction == "minimum":
        return actual >= definition.threshold
    return actual <= definition.threshold


def _derived_factor_verdict(gates: tuple[FactorGate, ...]) -> str:
    failed = {gate.code for gate in gates if gate.state == "failed"}
    if not failed:
        return "qualified"
    if failed & _HISTORY_GATE_CODES:
        return "blocked"
    return "failed"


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
        if self.actual is None:
            raise ValueError("gate actual must be finite")
        actual = _require_finite(self.actual, field="gate actual")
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
        expected_state = "passed" if _gate_passes(definition, actual) else "failed"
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
    metrics: Mapping[str, float | int | None],
    gates: tuple[FactorGate, ...] | list[FactorGate],
    artifacts: Mapping[str, str],
    verdict: str,
    created_at: datetime,
) -> dict[str, object]:
    return {
        "id": id,
        "factor_version_id": factor_version_id,
        "context_snapshot_id": context_snapshot_id,
        "data_manifest_checksum": data_manifest_checksum,
        "judge_policy_version": judge_policy_version,
        "metrics": dict(metrics),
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
        "artifacts": dict(artifacts),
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
    metrics: Mapping[str, float | int | None]
    gates: tuple[FactorGate, ...]
    artifacts: Mapping[str, str]
    verdict: str
    checksum: str
    created_at: datetime

    def __post_init__(self) -> None:
        _require_nonblank(self.id, field="evaluation id")
        _require_nonblank(self.factor_version_id, field="factor version id")
        _require_nonblank(self.context_snapshot_id, field="context snapshot id")
        _require_checksum(self.data_manifest_checksum, field="data manifest checksum")
        if self.judge_policy_version != FACTOR_PROMOTION_V1.version:
            raise ValueError("judge policy version must be factor-promotion-v1")
        if self.verdict not in _VERDICTS:
            raise ValueError("evaluation verdict is invalid")
        if not isinstance(self.metrics, Mapping):
            raise ValueError("evaluation metrics must be an object")
        frozen_metrics: dict[str, float | int | None] = {}
        for key, value in self.metrics.items():
            _require_nonblank(key, field="metric key")
            if value is None:
                raise ValueError(f"metric {key} must be finite")
            frozen_metrics[key] = _require_finite(value, field=f"metric {key}")
        if set(frozen_metrics) != set(_FACTOR_GATE_FIELDS):
            raise ValueError("evaluation metrics must match the exact factor gate allowlist")
        frozen_metrics = {
            code: (
                frozen_metrics[code]
                if type(_FACTOR_GATE_BY_CODE[code].threshold) is int
                else float(frozen_metrics[code])  # type: ignore[arg-type]
            )
            for code in _FACTOR_GATE_FIELDS
        }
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
        if self.verdict != _derived_factor_verdict(gates):
            raise ValueError("evaluation verdict must be derived from fixed gates")
        if not isinstance(self.artifacts, Mapping):
            raise ValueError("evaluation artifacts must be an object")
        frozen_artifacts: dict[str, str] = {}
        for key, value in self.artifacts.items():
            frozen_artifacts[_require_nonblank(key, field="artifact key")] = _require_nonblank(
                value, field="artifact value"
            )
        if not isinstance(self.created_at, datetime):
            raise ValueError("evaluation created at must be a datetime")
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
        id: str,
        factor_version_id: str,
        context_snapshot_id: str,
        data_manifest_checksum: str,
        judge_policy_version: str,
        metrics: Mapping[str, float | int | None],
        gates: tuple[FactorGate, ...],
        artifacts: Mapping[str, str],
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
            "factors": [
                {
                    "factor_version_id": factor.factor_version_id,
                    "weight": factor.weight,
                    "direction": factor.direction,
                }
                for factor in self.factors
            ],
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
