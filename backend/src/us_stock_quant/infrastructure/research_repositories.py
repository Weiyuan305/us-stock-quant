from __future__ import annotations

import base64
import binascii
import json
import math
import re
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from types import MappingProxyType, TracebackType

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.research_protocol import (
    FactorEvaluation,
    FactorGate,
    FactorRecipe,
    FactorVersion,
    ResearchFailure,
    StrategyFactor,
    StrategyRecipe,
    canonical_strategy_content_checksum,
    canonical_strategy_id,
)
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.factor_research_schema_v0011 import (
    BASELINE_CONTENT_CHECKSUM,
    BASELINE_ID,
    MOMENTUM_FACTOR_ID,
    MOMENTUM_RECIPE,
    PRICE_STRATEGY_CODE_CHECKSUM,
    RISK_FACTOR_ID,
    RISK_RECIPE,
)
from us_stock_quant.infrastructure.orm import (
    ActiveStrategyORM,
    BacktestORM,
    BacktestRejectionORM,
    BacktestScenarioORM,
    FactorEvaluationORM,
    FactorVersionORM,
    StrategyActivationORM,
    StrategyVersionEventORM,
    StrategyVersionFactorORM,
    StrategyVersionORM,
    TodayDecisionORM,
)

_EVENT_TYPES = frozenset(
    {
        "created",
        "validation_started",
        "validation_failed",
        "shadow_started",
        "paper_ready",
        "activation_requested",
        "activated",
        "superseded",
        "rejected",
        "rollback_requested",
        "reactivated",
    }
)
_ACTIVATION_STATES = frozenset({"pending", "activated", "failed", "cancelled", "superseded"})
_PROTOCOLS = frozenset({"exploration", "promotion"})
_ACTIONS = frozenset({"buy", "sell"})
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_CREDENTIAL_TEXT = re.compile(
    r"(?:\bbearer\s+|(?:api[_ -]?key|access[_ -]?token|password|passwd|secret)\s*[:=])",
    re.IGNORECASE,
)
_BUILTIN_FACTORS = {
    MOMENTUM_FACTOR_ID: (MOMENTUM_RECIPE, PRICE_STRATEGY_CODE_CHECKSUM),
    RISK_FACTOR_ID: (RISK_RECIPE, PRICE_STRATEGY_CODE_CHECKSUM),
}
_BUILTIN_STRATEGY_FACTORS = (
    (MOMENTUM_FACTOR_ID, 0.65, 1),
    (RISK_FACTOR_ID, 0.35, 1),
)
_CURSOR_VERSION = 1
_MAX_PAGE_SIZE = 100


class ImmutableRecordConflictError(RuntimeError):
    """A caller reused an immutable identity for different content."""


def _nonblank(value: str, field: str, maximum: int | None = None) -> str:
    if type(value) is not str:
        raise ValueError(f"{field} must be a string")
    result = value.strip()
    if not result or (maximum is not None and len(result) > maximum):
        raise ValueError(f"{field} is invalid")
    return result


def _checksum(value: str, field: str) -> str:
    if type(value) is not str or _SHA256.fullmatch(value) is None:
        raise ValueError(f"{field} must be a canonical SHA-256 checksum")
    return value


def _finite(value: float | int, field: str, *, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        raise ValueError(f"{field} must be finite")
    result = float(value)
    if not math.isfinite(result) or (positive and result <= 0):
        raise ValueError(f"{field} must be finite and positive")
    return result


def _integer(value: int, field: str, *, minimum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field} must be an integer")
    if minimum is not None and value < minimum:
        raise ValueError(f"{field} is invalid")
    return value


def _aware(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware")
    return value.astimezone(UTC)


def _from_db_time(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _date_only(value: date, field: str) -> date:
    if not isinstance(value, date) or isinstance(value, datetime):
        raise ValueError(f"{field} must be a date")
    return value


def _live(value: DataMode | str) -> DataMode:
    try:
        mode = DataMode(value)
    except (TypeError, ValueError) as error:
        raise ValueError("formal research mode must be LIVE") from error
    if mode is not DataMode.LIVE:
        raise ValueError("formal research mode must be LIVE")
    return mode


def _safe_text(value: str, field: str, maximum: int) -> str:
    result = _nonblank(value, field, maximum)
    if _CREDENTIAL_TEXT.search(result):
        raise ValueError(f"{field} cannot contain credential-like text")
    return result


def _freeze_json(value: object, field: str) -> object:
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, (float, int)):
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError(f"{field} must contain finite JSON values")
        return value
    if isinstance(value, Mapping):
        frozen: dict[str, object] = {}
        for key, item in value.items():
            if type(key) is not str or not key.strip():
                raise ValueError(f"{field} keys must be nonblank strings")
            frozen[key] = _freeze_json(item, field)
        return MappingProxyType(frozen)
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_json(item, field) for item in value)
    raise ValueError(f"{field} must contain JSON-compatible values")


def _freeze_mapping(value: object, field: str) -> Mapping[str, object]:
    frozen = _freeze_json(value, field)
    if not isinstance(frozen, Mapping):
        raise ValueError(f"{field} must be an object")
    return frozen


def _freeze_object_tuple(value: object, field: str) -> tuple[Mapping[str, object], ...]:
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{field} must be a list")
    return tuple(_freeze_mapping(item, field) for item in value)


def _thaw_json(value: object) -> object:
    if isinstance(value, Mapping):
        return {key: _thaw_json(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw_json(item) for item in value]
    return value


def _validate_exact_keys(value: Mapping[str, object], keys: frozenset[str], field: str) -> None:
    if set(value) != keys:
        raise ValueError(f"{field} does not match its strict schema")


def _factor_recipe_from_record(record: FactorVersionRecord) -> FactorRecipe:
    return FactorRecipe.from_json(
        {
            "name": record.name,
            "family": record.family,
            "source_dependencies": list(record.source_dependencies_json),
            "expression": _thaw_json(record.expression_json),
            "observation_policy": _thaw_json(record.observation_policy_json),
            "expected_direction": record.expected_direction,
            "primary_horizon": record.primary_horizon,
            "parent_factor_version_id": record.parent_factor_version_id,
        }
    )


@dataclass(frozen=True, slots=True)
class FactorVersionRecord:
    id: str
    name: str
    family: str
    source_dependencies_json: tuple[str, ...]
    expression_json: Mapping[str, object]
    observation_policy_json: Mapping[str, object]
    expected_direction: int
    primary_horizon: int
    code_checksum: str
    parent_factor_version_id: str | None
    created_by_run_id: str | None
    created_at: datetime

    def __post_init__(self) -> None:
        sources = tuple(self.source_dependencies_json)
        expression = _freeze_mapping(self.expression_json, "factor expression")
        observation = _freeze_mapping(self.observation_policy_json, "observation policy")
        object.__setattr__(self, "source_dependencies_json", sources)
        object.__setattr__(self, "expression_json", expression)
        object.__setattr__(self, "observation_policy_json", observation)
        object.__setattr__(self, "created_at", _aware(self.created_at, "created_at"))
        object.__setattr__(self, "code_checksum", _checksum(self.code_checksum, "code checksum"))
        recipe = _factor_recipe_from_record(self)
        FactorVersion(
            id=self.id,
            recipe=recipe,
            code_checksum=self.code_checksum,
            created_by_run_id=self.created_by_run_id,
            created_at=self.created_at,
        )
        builtin = _BUILTIN_FACTORS.get(self.id)
        if builtin is not None:
            expected_recipe, expected_code_checksum = builtin
            if recipe.to_json() != expected_recipe or self.code_checksum != expected_code_checksum:
                raise ValueError("built-in factor identity must match its exact canonical payload")

    def to_domain(self) -> FactorVersion:
        return FactorVersion(
            id=self.id,
            recipe=_factor_recipe_from_record(self),
            code_checksum=self.code_checksum,
            created_by_run_id=self.created_by_run_id,
            created_at=self.created_at,
        )


def _gate_from_json(value: Mapping[str, object]) -> FactorGate:
    _validate_exact_keys(
        value,
        frozenset({"code", "state", "actual", "threshold", "hard", "reason"}),
        "factor gate",
    )
    return FactorGate(
        code=value["code"],  # type: ignore[arg-type]
        state=value["state"],  # type: ignore[arg-type]
        actual=value["actual"],  # type: ignore[arg-type]
        threshold=value["threshold"],  # type: ignore[arg-type]
        hard=value["hard"],  # type: ignore[arg-type]
        reason=value["reason"],  # type: ignore[arg-type]
    )


@dataclass(frozen=True, slots=True)
class FactorEvaluationRecord:
    id: str
    factor_version_id: str
    context_snapshot_id: str
    data_manifest_checksum: str
    judge_policy_version: str
    metrics_json: Mapping[str, float | int | None]
    gates_json: tuple[Mapping[str, object], ...]
    artifacts_manifest_json: Mapping[str, str]
    verdict: str
    checksum: str
    created_at: datetime

    def __post_init__(self) -> None:
        metrics = _freeze_mapping(self.metrics_json, "evaluation metrics")
        gates_json = _freeze_object_tuple(self.gates_json, "evaluation gates")
        artifacts = _freeze_mapping(self.artifacts_manifest_json, "artifact manifest")
        created_at = _aware(self.created_at, "created_at")
        gates = tuple(_gate_from_json(value) for value in gates_json)
        domain = FactorEvaluation(
            id=self.id,
            factor_version_id=self.factor_version_id,
            context_snapshot_id=self.context_snapshot_id,
            data_manifest_checksum=self.data_manifest_checksum,
            judge_policy_version=self.judge_policy_version,
            metrics=metrics,  # type: ignore[arg-type]
            gates=gates,
            artifacts=artifacts,  # type: ignore[arg-type]
            verdict=self.verdict,
            checksum=self.checksum,
            created_at=created_at,
        )
        object.__setattr__(self, "metrics_json", domain.metrics)
        object.__setattr__(self, "gates_json", gates_json)
        object.__setattr__(self, "artifacts_manifest_json", domain.artifacts)
        object.__setattr__(self, "created_at", created_at)

    @classmethod
    def from_domain(cls, value: FactorEvaluation) -> FactorEvaluationRecord:
        return cls(
            id=value.id,
            factor_version_id=value.factor_version_id,
            context_snapshot_id=value.context_snapshot_id,
            data_manifest_checksum=value.data_manifest_checksum,
            judge_policy_version=value.judge_policy_version,
            metrics_json=value.metrics,
            gates_json=tuple(
                {
                    "code": gate.code,
                    "state": gate.state,
                    "actual": gate.actual,
                    "threshold": gate.threshold,
                    "hard": gate.hard,
                    "reason": gate.reason,
                }
                for gate in value.gates
            ),
            artifacts_manifest_json=value.artifacts,
            verdict=value.verdict,
            checksum=value.checksum,
            created_at=value.created_at,
        )

    def to_domain(self) -> FactorEvaluation:
        return FactorEvaluation(
            id=self.id,
            factor_version_id=self.factor_version_id,
            context_snapshot_id=self.context_snapshot_id,
            data_manifest_checksum=self.data_manifest_checksum,
            judge_policy_version=self.judge_policy_version,
            metrics=self.metrics_json,
            gates=tuple(_gate_from_json(item) for item in self.gates_json),
            artifacts=self.artifacts_manifest_json,
            verdict=self.verdict,
            checksum=self.checksum,
            created_at=self.created_at,
        )


@dataclass(frozen=True, slots=True)
class FactorVersionDetail:
    version: FactorVersionRecord
    evaluations: tuple[FactorEvaluationRecord, ...]
    domain: FactorVersion


@dataclass(frozen=True, slots=True)
class StrategyVersionRecord:
    id: str
    parent_version_id: str | None
    target_size: int
    rebalance_rule: str
    hard_risk_policy_id: str
    created_by_run_id: str | None
    content_checksum: str
    created_at: datetime

    def __post_init__(self) -> None:
        _nonblank(self.id, "strategy version id", 64)
        if self.parent_version_id is not None:
            _nonblank(self.parent_version_id, "parent version id", 64)
        if self.created_by_run_id is not None:
            _nonblank(self.created_by_run_id, "created by run id", 64)
        target_size = _integer(self.target_size, "target size")
        if not 5 <= target_size <= 40:
            raise ValueError("target size must be between 5 and 40")
        if self.rebalance_rule not in {"weekly", "biweekly", "monthly"}:
            raise ValueError("rebalance rule is invalid")
        if self.hard_risk_policy_id != "northstar-hard-risk-v1":
            raise ValueError("hard risk policy id is immutable")
        _checksum(self.content_checksum, "content checksum")
        object.__setattr__(self, "created_at", _aware(self.created_at, "created_at"))


@dataclass(frozen=True, slots=True)
class StrategyVersionFactorRecord:
    id: int | None
    strategy_version_id: str
    factor_version_id: str
    weight: float
    direction: int
    transform_json: Mapping[str, object]
    missing_policy_json: Mapping[str, object]

    def __post_init__(self) -> None:
        if self.id is not None:
            _integer(self.id, "strategy factor id", minimum=1)
        _nonblank(self.strategy_version_id, "strategy version id", 64)
        factor = StrategyFactor(
            _nonblank(self.factor_version_id, "factor version id", 64),
            _finite(self.weight, "strategy factor weight", positive=True),
            self.direction,
        )
        transform = _freeze_mapping(self.transform_json, "strategy factor transform")
        missing = _freeze_mapping(self.missing_policy_json, "strategy factor missing policy")
        if dict(transform) != {"operator": "identity"}:
            raise ValueError("strategy factor transform must use the fixed identity schema")
        if dict(missing) != {"missing": None}:
            raise ValueError("strategy factor missing policy must use the fixed null schema")
        object.__setattr__(self, "weight", factor.weight)
        object.__setattr__(self, "direction", factor.direction)
        object.__setattr__(self, "transform_json", transform)
        object.__setattr__(self, "missing_policy_json", missing)


@dataclass(frozen=True, slots=True)
class StrategyVersionDetail:
    version: StrategyVersionRecord
    factors: tuple[StrategyVersionFactorRecord, ...]
    domain: StrategyRecipe


@dataclass(frozen=True, slots=True)
class BacktestScenarioRecord:
    id: str
    backtest_id: str
    strategy_version_id: str
    protocol: str
    scenario: str
    execution_protocol_json: Mapping[str, object]
    start_session: date
    end_session: date
    folds_json: tuple[Mapping[str, object], ...]
    costs_json: Mapping[str, object]
    delay_sessions: int
    capacity_json: Mapping[str, object]
    metrics_json: Mapping[str, float | int | None]
    checksum: str
    created_at: datetime

    def __post_init__(self) -> None:
        _nonblank(self.id, "scenario id", 64)
        _nonblank(self.backtest_id, "backtest id", 64)
        _nonblank(self.strategy_version_id, "strategy version id", 64)
        if self.protocol not in _PROTOCOLS:
            raise ValueError("backtest protocol is invalid")
        _nonblank(self.scenario, "scenario", 64)
        start = _date_only(self.start_session, "start session")
        end = _date_only(self.end_session, "end session")
        if start > end:
            raise ValueError("backtest sessions are invalid")
        _integer(self.delay_sessions, "delay sessions", minimum=0)
        execution = _freeze_mapping(self.execution_protocol_json, "execution protocol")
        folds = _freeze_object_tuple(self.folds_json, "backtest folds")
        costs = _freeze_mapping(self.costs_json, "backtest costs")
        capacity = _freeze_mapping(self.capacity_json, "backtest capacity")
        metrics = _freeze_mapping(self.metrics_json, "backtest metrics")
        for key, value in metrics.items():
            if value is not None:
                _finite(value, f"backtest metric {key}")  # type: ignore[arg-type]
        object.__setattr__(self, "execution_protocol_json", execution)
        object.__setattr__(self, "folds_json", folds)
        object.__setattr__(self, "costs_json", costs)
        object.__setattr__(self, "capacity_json", capacity)
        object.__setattr__(self, "metrics_json", metrics)
        object.__setattr__(self, "checksum", _checksum(self.checksum, "scenario checksum"))
        object.__setattr__(self, "created_at", _aware(self.created_at, "created_at"))


@dataclass(frozen=True, slots=True)
class BacktestRejectionRecord:
    id: str
    scenario_id: str
    signal_session: date
    execution_session: date
    ticker: str
    action: str
    requested_shares: float
    reason_code: str
    details_json: Mapping[str, object]
    created_at: datetime

    def __post_init__(self) -> None:
        _nonblank(self.id, "rejection id", 64)
        _nonblank(self.scenario_id, "scenario id", 64)
        signal_session = _date_only(self.signal_session, "signal session")
        execution_session = _date_only(self.execution_session, "execution session")
        if signal_session > execution_session:
            raise ValueError("rejection sessions are invalid")
        ticker = _nonblank(self.ticker, "ticker", 16).upper().replace(".", "-")
        if self.action not in _ACTIONS:
            raise ValueError("rejection action is invalid")
        shares = _finite(self.requested_shares, "requested shares", positive=True)
        details = _freeze_mapping(self.details_json, "rejection details")
        object.__setattr__(self, "ticker", ticker)
        object.__setattr__(self, "requested_shares", shares)
        object.__setattr__(self, "reason_code", _nonblank(self.reason_code, "reason code", 64))
        object.__setattr__(self, "details_json", details)
        object.__setattr__(self, "created_at", _aware(self.created_at, "created_at"))


@dataclass(frozen=True, slots=True)
class BacktestScenarioDetail:
    scenario: BacktestScenarioRecord
    rejections: tuple[BacktestRejectionRecord, ...]


@dataclass(frozen=True, slots=True)
class StrategyVersionEventRecord:
    id: str
    strategy_version_id: str
    mode: DataMode
    event_type: str
    actor_type: str
    actor_id: str | None
    payload_json: Mapping[str, object]
    idempotency_key: str
    created_at: datetime

    def __post_init__(self) -> None:
        _nonblank(self.id, "event id", 64)
        _nonblank(self.strategy_version_id, "strategy version id", 64)
        if self.event_type not in _EVENT_TYPES:
            raise ValueError("strategy event type is invalid")
        actor_type = _nonblank(self.actor_type, "actor type", 16)
        actor_id = None if self.actor_id is None else _nonblank(self.actor_id, "actor id", 128)
        payload = _freeze_mapping(self.payload_json, "event payload")
        if self.event_type in {"activated", "reactivated"}:
            _validate_exact_keys(payload, frozenset({"activation_id"}), "activation event payload")
            _nonblank(payload["activation_id"], "activation id", 64)  # type: ignore[arg-type]
        object.__setattr__(self, "mode", _live(self.mode))
        object.__setattr__(self, "actor_type", actor_type)
        object.__setattr__(self, "actor_id", actor_id)
        object.__setattr__(self, "payload_json", payload)
        object.__setattr__(
            self, "idempotency_key", _nonblank(self.idempotency_key, "idempotency key", 128)
        )
        object.__setattr__(self, "created_at", _aware(self.created_at, "created_at"))


def _safe_failure(value: object) -> Mapping[str, object] | None:
    if value is None:
        return None
    try:
        frozen = _freeze_mapping(value, "safe error")
        _validate_exact_keys(frozen, frozenset({"code", "retryable", "message"}), "safe error")
        failure = ResearchFailure(
            code=frozen["code"],  # type: ignore[arg-type]
            retryable=frozen["retryable"],  # type: ignore[arg-type]
            message=frozen["message"],  # type: ignore[arg-type]
        )
        if _CREDENTIAL_TEXT.search(failure.message):
            raise ValueError
    except (TypeError, ValueError) as error:
        raise ValueError("safe error is invalid") from error
    return MappingProxyType(
        {"code": failure.code, "retryable": failure.retryable, "message": failure.message}
    )


@dataclass(frozen=True, slots=True)
class StrategyActivationRecord:
    id: str
    mode: DataMode
    strategy_version_id: str
    replaced_strategy_version_id: str | None
    request_event_id: str | None
    approved_by: str
    approved_at: datetime
    evidence_checksum: str
    effective_snapshot_id: str | None
    effective_signal_batch_id: str | None
    rollback_of_activation_id: str | None
    state: str
    warnings_json: tuple[str, ...]
    note: str
    idempotency_key: str
    safe_error_json: Mapping[str, object] | None
    created_at: datetime
    activated_at: datetime | None

    def __post_init__(self) -> None:
        if self.state not in _ACTIVATION_STATES:
            raise ValueError("activation state is invalid")
        if not isinstance(self.warnings_json, (list, tuple)):
            raise ValueError("activation warnings must be a list")
        warnings = tuple(_safe_text(item, "activation warning", 500) for item in self.warnings_json)
        safe_error = _safe_failure(self.safe_error_json)
        activated_at = (
            None if self.activated_at is None else _aware(self.activated_at, "activated_at")
        )
        if self.state == "pending" and (activated_at is not None or safe_error is not None):
            raise ValueError("pending activation outcome is invalid")
        if self.state == "activated" and (activated_at is None or safe_error is not None):
            raise ValueError("activated activation outcome is invalid")
        if self.state == "failed" and (activated_at is not None or safe_error is None):
            raise ValueError("failed activation outcome is invalid")
        if self.state in {"cancelled", "superseded"} and (
            activated_at is not None or safe_error is not None
        ):
            raise ValueError("terminal activation outcome is invalid")
        object.__setattr__(self, "id", _nonblank(self.id, "activation id", 64))
        object.__setattr__(self, "mode", _live(self.mode))
        object.__setattr__(
            self,
            "strategy_version_id",
            _nonblank(self.strategy_version_id, "strategy version id", 64),
        )
        for field in (
            "replaced_strategy_version_id",
            "request_event_id",
            "effective_snapshot_id",
            "effective_signal_batch_id",
            "rollback_of_activation_id",
        ):
            value = getattr(self, field)
            if value is not None:
                _nonblank(value, field.replace("_", " "), 64)
        if self.state == "pending" and self.request_event_id is None:
            raise ValueError("pending activation requires a request event")
        object.__setattr__(self, "approved_by", _safe_text(self.approved_by, "approved by", 128))
        object.__setattr__(self, "approved_at", _aware(self.approved_at, "approved_at"))
        object.__setattr__(
            self, "evidence_checksum", _checksum(self.evidence_checksum, "evidence checksum")
        )
        object.__setattr__(self, "warnings_json", warnings)
        object.__setattr__(self, "note", _safe_text(self.note, "activation note", 2000))
        object.__setattr__(
            self, "idempotency_key", _nonblank(self.idempotency_key, "idempotency key", 128)
        )
        object.__setattr__(self, "safe_error_json", safe_error)
        object.__setattr__(self, "created_at", _aware(self.created_at, "created_at"))
        object.__setattr__(self, "activated_at", activated_at)


@dataclass(frozen=True, slots=True)
class ActiveStrategyRecord:
    mode: DataMode
    strategy_version_id: str
    activation_event_id: str
    lock_version: int
    updated_at: datetime

    def __post_init__(self) -> None:
        object.__setattr__(self, "mode", _live(self.mode))
        _nonblank(self.strategy_version_id, "strategy version id", 64)
        _nonblank(self.activation_event_id, "activation event id", 64)
        _integer(self.lock_version, "lock version", minimum=1)
        object.__setattr__(self, "updated_at", _aware(self.updated_at, "updated_at"))


@dataclass(frozen=True, slots=True)
class TodayDecisionRecord:
    id: str
    snapshot_id: str
    strategy_version_id: str
    mode: DataMode
    session: date
    decision_json: Mapping[str, object]
    checksum: str
    created_at: datetime

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", _nonblank(self.id, "decision id", 64))
        object.__setattr__(self, "snapshot_id", _nonblank(self.snapshot_id, "snapshot id", 64))
        object.__setattr__(
            self,
            "strategy_version_id",
            _nonblank(self.strategy_version_id, "strategy version id", 64),
        )
        object.__setattr__(self, "mode", _live(self.mode))
        _date_only(self.session, "decision session")
        object.__setattr__(
            self, "decision_json", _freeze_mapping(self.decision_json, "today decision")
        )
        object.__setattr__(self, "checksum", _checksum(self.checksum, "decision checksum"))
        object.__setattr__(self, "created_at", _aware(self.created_at, "created_at"))


def _encode_cursor(created_at: datetime, record_id: str) -> str:
    payload = {
        "v": _CURSOR_VERSION,
        "created_at": _aware(created_at, "cursor created_at").isoformat().replace("+00:00", "Z"),
        "id": _nonblank(record_id, "cursor id"),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(cursor: str | None) -> tuple[datetime, str] | None:
    if cursor is None:
        return None
    if type(cursor) is not str or not cursor or "=" in cursor:
        raise ValueError("cursor is malformed")
    try:
        raw = base64.b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True)
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError
        _validate_exact_keys(value, frozenset({"v", "created_at", "id"}), "cursor")
        if value["v"] != _CURSOR_VERSION or isinstance(value["v"], bool):
            raise ValueError
        created_raw = value["created_at"]
        record_id = value["id"]
        if type(created_raw) is not str or not created_raw.endswith("Z"):
            raise ValueError
        created_at = datetime.fromisoformat(created_raw[:-1] + "+00:00")
        record_id = _nonblank(record_id, "cursor id")
        if _encode_cursor(created_at, record_id) != cursor:
            raise ValueError
        return created_at, record_id
    except (
        binascii.Error,
        json.JSONDecodeError,
        TypeError,
        ValueError,
        UnicodeDecodeError,
    ) as error:
        raise ValueError("cursor is malformed") from error


def _limit(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= _MAX_PAGE_SIZE:
        raise ValueError("limit must be between 1 and 100")
    return value


def _conflict(kind: str, record_id: str) -> ImmutableRecordConflictError:
    return ImmutableRecordConflictError(f"immutable record conflict for {kind} {record_id}")


def _factor_version_from_row(row: FactorVersionORM) -> FactorVersionRecord:
    return FactorVersionRecord(
        id=row.id,
        name=row.name,
        family=row.family,
        source_dependencies_json=tuple(row.source_dependencies_json),
        expression_json=row.expression_json,
        observation_policy_json=row.observation_policy_json,
        expected_direction=row.expected_direction,
        primary_horizon=row.primary_horizon,
        code_checksum=row.code_checksum,
        parent_factor_version_id=row.parent_factor_version_id,
        created_by_run_id=row.created_by_run_id,
        created_at=_from_db_time(row.created_at),
    )


def _evaluation_from_row(row: FactorEvaluationORM) -> FactorEvaluationRecord:
    return FactorEvaluationRecord(
        id=row.id,
        factor_version_id=row.factor_version_id,
        context_snapshot_id=row.context_snapshot_id,
        data_manifest_checksum=row.data_manifest_checksum,
        judge_policy_version=row.judge_policy_version,
        metrics_json=row.metrics_json,
        gates_json=tuple(row.gates_json),
        artifacts_manifest_json=row.artifacts_manifest_json,
        verdict=row.verdict,
        checksum=row.checksum,
        created_at=_from_db_time(row.created_at),
    )


def _strategy_version_from_row(row: StrategyVersionORM) -> StrategyVersionRecord:
    return StrategyVersionRecord(
        id=row.id,
        parent_version_id=row.parent_version_id,
        target_size=row.target_size,
        rebalance_rule=row.rebalance_rule,
        hard_risk_policy_id=row.hard_risk_policy_id,
        created_by_run_id=row.created_by_run_id,
        content_checksum=row.content_checksum,
        created_at=_from_db_time(row.created_at),
    )


def _strategy_factor_from_row(row: StrategyVersionFactorORM) -> StrategyVersionFactorRecord:
    return StrategyVersionFactorRecord(
        id=row.id,
        strategy_version_id=row.strategy_version_id,
        factor_version_id=row.factor_version_id,
        weight=row.weight,
        direction=row.direction,
        transform_json=row.transform_json,
        missing_policy_json=row.missing_policy_json,
    )


def _strategy_recipe(
    version: StrategyVersionRecord, factors: Sequence[StrategyVersionFactorRecord]
) -> StrategyRecipe:
    if not factors or any(item.strategy_version_id != version.id for item in factors):
        raise ValueError("strategy factors do not match the strategy version")
    recipe = StrategyRecipe.create(
        factors=tuple(
            StrategyFactor(item.factor_version_id, item.weight, item.direction) for item in factors
        ),
        target_size=version.target_size,
        rebalance_rule=version.rebalance_rule,
        hard_risk_policy_id=version.hard_risk_policy_id,
    )
    if canonical_strategy_content_checksum(recipe) != version.content_checksum:
        raise ValueError("strategy content checksum must be canonical")
    if version.id == BASELINE_ID:
        actual = tuple((item.factor_version_id, item.weight, item.direction) for item in factors)
        if (
            version.parent_version_id is not None
            or version.target_size != 20
            or version.rebalance_rule != "monthly"
            or version.hard_risk_policy_id != "northstar-hard-risk-v1"
            or version.content_checksum != BASELINE_CONTENT_CHECKSUM
            or actual != _BUILTIN_STRATEGY_FACTORS
        ):
            raise ValueError("built-in strategy alias must match its exact canonical payload")
    elif canonical_strategy_id(version.parent_version_id, recipe) != version.id:
        raise ValueError("strategy version id must be canonical")
    return recipe


def _strategy_detail(
    version: StrategyVersionRecord, factors: Sequence[StrategyVersionFactorRecord]
) -> StrategyVersionDetail:
    factor_tuple = tuple(factors)
    return StrategyVersionDetail(version, factor_tuple, _strategy_recipe(version, factor_tuple))


class FactorRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def add_version(self, record: FactorVersionRecord) -> None:
        record.to_domain()
        existing = self.session.get(FactorVersionORM, record.id)
        if existing is not None:
            if _factor_version_from_row(existing) != record:
                raise _conflict("factor version", record.id)
            return
        self.session.add(
            FactorVersionORM(
                id=record.id,
                name=record.name,
                family=record.family,
                source_dependencies_json=_thaw_json(record.source_dependencies_json),
                expression_json=_thaw_json(record.expression_json),
                observation_policy_json=_thaw_json(record.observation_policy_json),
                expected_direction=record.expected_direction,
                primary_horizon=record.primary_horizon,
                code_checksum=record.code_checksum,
                parent_factor_version_id=record.parent_factor_version_id,
                created_by_run_id=record.created_by_run_id,
                created_at=record.created_at,
            )
        )

    def add_evaluation(self, record: FactorEvaluationRecord) -> None:
        record.to_domain()
        existing = self.session.get(FactorEvaluationORM, record.id)
        if existing is not None:
            if _evaluation_from_row(existing) != record:
                raise _conflict("factor evaluation", record.id)
            return
        self.session.add(
            FactorEvaluationORM(
                id=record.id,
                factor_version_id=record.factor_version_id,
                context_snapshot_id=record.context_snapshot_id,
                data_manifest_checksum=record.data_manifest_checksum,
                judge_policy_version=record.judge_policy_version,
                metrics_json=_thaw_json(record.metrics_json),
                gates_json=_thaw_json(record.gates_json),
                artifacts_manifest_json=_thaw_json(record.artifacts_manifest_json),
                verdict=record.verdict,
                checksum=record.checksum,
                created_at=record.created_at,
            )
        )

    def get_version(self, version_id: str) -> FactorVersionRecord | None:
        row = self.session.get(FactorVersionORM, version_id)
        return None if row is None else _factor_version_from_row(row)

    def get_evaluation(self, evaluation_id: str) -> FactorEvaluationRecord | None:
        row = self.session.get(FactorEvaluationORM, evaluation_id)
        return None if row is None else _evaluation_from_row(row)

    def get_detail(self, version_id: str) -> FactorVersionDetail | None:
        row = self.session.get(FactorVersionORM, version_id)
        if row is None:
            return None
        version = _factor_version_from_row(row)
        evaluations = tuple(
            _evaluation_from_row(item)
            for item in self.session.scalars(
                select(FactorEvaluationORM)
                .where(FactorEvaluationORM.factor_version_id == version_id)
                .order_by(FactorEvaluationORM.created_at, FactorEvaluationORM.id)
            ).all()
        )
        return FactorVersionDetail(version, evaluations, version.to_domain())

    def list_factor_versions(
        self, limit: int, cursor: str | None
    ) -> tuple[tuple[FactorVersionRecord, ...], str | None]:
        page_size = _limit(limit)
        boundary = _decode_cursor(cursor)
        statement = select(FactorVersionORM)
        if boundary is not None:
            created_at, record_id = boundary
            statement = statement.where(
                or_(
                    FactorVersionORM.created_at < created_at,
                    (FactorVersionORM.created_at == created_at) & (FactorVersionORM.id < record_id),
                )
            )
        rows = self.session.scalars(
            statement.order_by(
                FactorVersionORM.created_at.desc(), FactorVersionORM.id.desc()
            ).limit(page_size + 1)
        ).all()
        records = tuple(_factor_version_from_row(row) for row in rows[:page_size])
        next_cursor = (
            _encode_cursor(records[-1].created_at, records[-1].id)
            if len(rows) > page_size and records
            else None
        )
        return records, next_cursor


class StrategyRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def add_version(
        self,
        record: StrategyVersionRecord,
        factors: Sequence[StrategyVersionFactorRecord],
    ) -> None:
        provided = tuple(factors)
        ordered = (
            provided
            if record.id == BASELINE_ID
            else tuple(sorted(provided, key=lambda item: item.factor_version_id))
        )
        existing = self.session.get(StrategyVersionORM, record.id)
        if existing is not None:
            stored = _strategy_version_from_row(existing)
            stored_factors = tuple(
                _strategy_factor_from_row(item)
                for item in self.session.scalars(
                    select(StrategyVersionFactorORM)
                    .where(StrategyVersionFactorORM.strategy_version_id == record.id)
                    .order_by(StrategyVersionFactorORM.id)
                ).all()
            )
            incoming_content = tuple(
                (
                    item.strategy_version_id,
                    item.factor_version_id,
                    item.weight,
                    item.direction,
                    item.transform_json,
                    item.missing_policy_json,
                )
                for item in ordered
            )
            stored_content = tuple(
                (
                    item.strategy_version_id,
                    item.factor_version_id,
                    item.weight,
                    item.direction,
                    item.transform_json,
                    item.missing_policy_json,
                )
                for item in stored_factors
            )
            if stored != record or stored_content != incoming_content:
                raise _conflict("strategy version", record.id)
            _strategy_recipe(record, ordered)
            return
        _strategy_recipe(record, ordered)
        self.session.add(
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
        self.session.flush()
        for item in ordered:
            if item.strategy_version_id != record.id:
                raise ValueError("strategy factor does not match its version")
            self.session.add(
                StrategyVersionFactorORM(
                    strategy_version_id=item.strategy_version_id,
                    factor_version_id=item.factor_version_id,
                    weight=item.weight,
                    direction=item.direction,
                    transform_json=_thaw_json(item.transform_json),
                    missing_policy_json=_thaw_json(item.missing_policy_json),
                )
            )

    def get_version(self, version_id: str) -> StrategyVersionRecord | None:
        detail = self.get_detail(version_id)
        return None if detail is None else detail.version

    def get_detail(self, version_id: str) -> StrategyVersionDetail | None:
        row = self.session.get(StrategyVersionORM, version_id)
        if row is None:
            return None
        factors = tuple(
            _strategy_factor_from_row(item)
            for item in self.session.scalars(
                select(StrategyVersionFactorORM)
                .where(StrategyVersionFactorORM.strategy_version_id == version_id)
                .order_by(StrategyVersionFactorORM.id)
            ).all()
        )
        return _strategy_detail(_strategy_version_from_row(row), factors)

    def list_strategy_versions(
        self, limit: int, cursor: str | None
    ) -> tuple[tuple[StrategyVersionRecord, ...], str | None]:
        page_size = _limit(limit)
        boundary = _decode_cursor(cursor)
        statement = select(StrategyVersionORM)
        if boundary is not None:
            created_at, record_id = boundary
            statement = statement.where(
                or_(
                    StrategyVersionORM.created_at < created_at,
                    (StrategyVersionORM.created_at == created_at)
                    & (StrategyVersionORM.id < record_id),
                )
            )
        rows = self.session.scalars(
            statement.order_by(
                StrategyVersionORM.created_at.desc(), StrategyVersionORM.id.desc()
            ).limit(page_size + 1)
        ).all()
        selected = rows[:page_size]
        ids = tuple(row.id for row in selected)
        grouped: defaultdict[str, list[StrategyVersionFactorRecord]] = defaultdict(list)
        if ids:
            factor_rows = self.session.scalars(
                select(StrategyVersionFactorORM)
                .where(StrategyVersionFactorORM.strategy_version_id.in_(ids))
                .order_by(StrategyVersionFactorORM.strategy_version_id, StrategyVersionFactorORM.id)
            ).all()
            for row in factor_rows:
                grouped[row.strategy_version_id].append(_strategy_factor_from_row(row))
        details = tuple(
            _strategy_detail(_strategy_version_from_row(row), grouped[row.id]) for row in selected
        )
        records = tuple(detail.version for detail in details)
        next_cursor = (
            _encode_cursor(records[-1].created_at, records[-1].id)
            if len(rows) > page_size and records
            else None
        )
        return records, next_cursor


def _scenario_from_row(row: BacktestScenarioORM) -> BacktestScenarioRecord:
    return BacktestScenarioRecord(
        id=row.id,
        backtest_id=row.backtest_id,
        strategy_version_id=row.strategy_version_id,
        protocol=row.protocol,
        scenario=row.scenario,
        execution_protocol_json=row.execution_protocol_json,
        start_session=row.start_session,
        end_session=row.end_session,
        folds_json=tuple(row.folds_json),
        costs_json=row.costs_json,
        delay_sessions=row.delay_sessions,
        capacity_json=row.capacity_json,
        metrics_json=row.metrics_json,
        checksum=row.checksum,
        created_at=_from_db_time(row.created_at),
    )


def _rejection_from_row(row: BacktestRejectionORM) -> BacktestRejectionRecord:
    return BacktestRejectionRecord(
        id=row.id,
        scenario_id=row.scenario_id,
        signal_session=row.signal_session,
        execution_session=row.execution_session,
        ticker=row.ticker,
        action=row.action,
        requested_shares=row.requested_shares,
        reason_code=row.reason_code,
        details_json=row.details_json,
        created_at=_from_db_time(row.created_at),
    )


class BacktestRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def add_scenario(
        self,
        record: BacktestScenarioRecord,
        rejections: Sequence[BacktestRejectionRecord] = (),
    ) -> None:
        parent = self.session.get(BacktestORM, record.backtest_id)
        if (
            parent is None
            or parent.mode != DataMode.LIVE.value
            or parent.strategy_version_id != record.strategy_version_id
        ):
            raise ValueError("formal backtest scenario requires a matching LIVE backtest")
        ordered = tuple(sorted(rejections, key=lambda item: (item.created_at, item.id)))
        if any(item.scenario_id != record.id for item in ordered):
            raise ValueError("backtest rejection does not match its scenario")
        existing = self.session.get(BacktestScenarioORM, record.id)
        if existing is not None:
            stored = _scenario_from_row(existing)
            stored_rejections = tuple(
                _rejection_from_row(item)
                for item in self.session.scalars(
                    select(BacktestRejectionORM)
                    .where(BacktestRejectionORM.scenario_id == record.id)
                    .order_by(BacktestRejectionORM.created_at, BacktestRejectionORM.id)
                ).all()
            )
            if stored != record or stored_rejections != ordered:
                raise _conflict("backtest scenario", record.id)
            return
        self.session.add(
            BacktestScenarioORM(
                id=record.id,
                backtest_id=record.backtest_id,
                strategy_version_id=record.strategy_version_id,
                protocol=record.protocol,
                scenario=record.scenario,
                execution_protocol_json=_thaw_json(record.execution_protocol_json),
                start_session=record.start_session,
                end_session=record.end_session,
                folds_json=_thaw_json(record.folds_json),
                costs_json=_thaw_json(record.costs_json),
                delay_sessions=record.delay_sessions,
                capacity_json=_thaw_json(record.capacity_json),
                metrics_json=_thaw_json(record.metrics_json),
                checksum=record.checksum,
                created_at=record.created_at,
            )
        )
        self.session.flush()
        for item in ordered:
            self.session.add(
                BacktestRejectionORM(
                    id=item.id,
                    scenario_id=item.scenario_id,
                    signal_session=item.signal_session,
                    execution_session=item.execution_session,
                    ticker=item.ticker,
                    action=item.action,
                    requested_shares=item.requested_shares,
                    reason_code=item.reason_code,
                    details_json=_thaw_json(item.details_json),
                    created_at=item.created_at,
                )
            )

    def get_scenario(self, scenario_id: str) -> BacktestScenarioRecord | None:
        row = self.session.get(BacktestScenarioORM, scenario_id)
        return None if row is None else _scenario_from_row(row)

    def get_detail(self, scenario_id: str) -> BacktestScenarioDetail | None:
        row = self.session.get(BacktestScenarioORM, scenario_id)
        if row is None:
            return None
        rejections = tuple(
            _rejection_from_row(item)
            for item in self.session.scalars(
                select(BacktestRejectionORM)
                .where(BacktestRejectionORM.scenario_id == scenario_id)
                .order_by(BacktestRejectionORM.created_at, BacktestRejectionORM.id)
            ).all()
        )
        return BacktestScenarioDetail(_scenario_from_row(row), rejections)


def _event_from_row(row: StrategyVersionEventORM) -> StrategyVersionEventRecord:
    return StrategyVersionEventRecord(
        id=row.id,
        strategy_version_id=row.strategy_version_id,
        mode=DataMode(row.mode),
        event_type=row.event_type,
        actor_type=row.actor_type,
        actor_id=row.actor_id,
        payload_json=row.payload_json,
        idempotency_key=row.idempotency_key,
        created_at=_from_db_time(row.created_at),
    )


def _activation_from_row(row: StrategyActivationORM) -> StrategyActivationRecord:
    return StrategyActivationRecord(
        id=row.id,
        mode=DataMode(row.mode),
        strategy_version_id=row.strategy_version_id,
        replaced_strategy_version_id=row.replaced_strategy_version_id,
        request_event_id=row.request_event_id,
        approved_by=row.approved_by,
        approved_at=_from_db_time(row.approved_at),
        evidence_checksum=row.evidence_checksum,
        effective_snapshot_id=row.effective_snapshot_id,
        effective_signal_batch_id=row.effective_signal_batch_id,
        rollback_of_activation_id=row.rollback_of_activation_id,
        state=row.state,
        warnings_json=tuple(row.warnings_json),
        note=row.note,
        idempotency_key=row.idempotency_key,
        safe_error_json=row.safe_error_json,
        created_at=_from_db_time(row.created_at),
        activated_at=(None if row.activated_at is None else _from_db_time(row.activated_at)),
    )


class ActivationRepository:
    def __init__(self, session: Session, clock: Callable[[], datetime]) -> None:
        self.session = session
        self.clock = clock

    def add_event(self, record: StrategyVersionEventRecord) -> None:
        existing = self.session.get(StrategyVersionEventORM, record.id)
        if existing is not None:
            if _event_from_row(existing) != record:
                raise _conflict("strategy event", record.id)
            return
        self.session.add(
            StrategyVersionEventORM(
                id=record.id,
                strategy_version_id=record.strategy_version_id,
                mode=record.mode.value,
                event_type=record.event_type,
                actor_type=record.actor_type,
                actor_id=record.actor_id,
                payload_json=_thaw_json(record.payload_json),
                idempotency_key=record.idempotency_key,
                created_at=record.created_at,
            )
        )

    def get_event(self, event_id: str) -> StrategyVersionEventRecord | None:
        row = self.session.get(StrategyVersionEventORM, event_id)
        return None if row is None else _event_from_row(row)

    def add_activation(self, record: StrategyActivationRecord) -> None:
        existing = self.session.get(StrategyActivationORM, record.id)
        if existing is not None:
            if _activation_from_row(existing) != record:
                raise _conflict("strategy activation", record.id)
            return
        if record.state != "pending":
            raise ValueError("new strategy activation must be pending")
        self.session.add(
            StrategyActivationORM(
                id=record.id,
                mode=record.mode.value,
                strategy_version_id=record.strategy_version_id,
                replaced_strategy_version_id=record.replaced_strategy_version_id,
                request_event_id=record.request_event_id,
                approved_by=record.approved_by,
                approved_at=record.approved_at,
                evidence_checksum=record.evidence_checksum,
                effective_snapshot_id=record.effective_snapshot_id,
                effective_signal_batch_id=record.effective_signal_batch_id,
                rollback_of_activation_id=record.rollback_of_activation_id,
                state=record.state,
                warnings_json=list(record.warnings_json),
                note=record.note,
                idempotency_key=record.idempotency_key,
                safe_error_json=(
                    None if record.safe_error_json is None else _thaw_json(record.safe_error_json)
                ),
                created_at=record.created_at,
                activated_at=record.activated_at,
            )
        )

    def get_activation(self, activation_id: str) -> StrategyActivationRecord | None:
        row = self.session.get(StrategyActivationORM, activation_id)
        return None if row is None else _activation_from_row(row)

    def get_active(self, mode: DataMode) -> ActiveStrategyRecord | None:
        live_mode = _live(mode)
        row = self.session.get(ActiveStrategyORM, live_mode.value)
        if row is None:
            return None
        return ActiveStrategyRecord(
            mode=DataMode(row.mode),
            strategy_version_id=row.strategy_version_id,
            activation_event_id=row.activation_event_id,
            lock_version=row.lock_version,
            updated_at=_from_db_time(row.updated_at),
        )

    def compare_and_set_active(
        self,
        mode: DataMode,
        *,
        expected_version: int,
        strategy_version_id: str,
        event_id: str,
    ) -> bool:
        live_mode = _live(mode)
        expected = _integer(expected_version, "expected version", minimum=1)
        statement = (
            update(ActiveStrategyORM)
            .where(
                ActiveStrategyORM.mode == live_mode.value,
                ActiveStrategyORM.lock_version == expected,
            )
            .values(
                strategy_version_id=_nonblank(
                    strategy_version_id, "strategy version id", maximum=64
                ),
                activation_event_id=_nonblank(event_id, "activation event id", maximum=64),
                lock_version=expected + 1,
                updated_at=_aware(self.clock(), "clock"),
            )
        )
        return self.session.execute(statement).rowcount == 1


def _decision_from_row(row: TodayDecisionORM) -> TodayDecisionRecord:
    return TodayDecisionRecord(
        id=row.id,
        snapshot_id=row.snapshot_id,
        strategy_version_id=row.strategy_version_id,
        mode=DataMode(row.mode),
        session=row.session,
        decision_json=row.decision_json,
        checksum=row.checksum,
        created_at=_from_db_time(row.created_at),
    )


class TodayDecisionRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def add(self, record: TodayDecisionRecord) -> None:
        existing = self.session.get(TodayDecisionORM, record.id)
        if existing is not None:
            if _decision_from_row(existing) != record:
                raise _conflict("today decision", record.id)
            return
        self.session.add(
            TodayDecisionORM(
                id=record.id,
                snapshot_id=record.snapshot_id,
                strategy_version_id=record.strategy_version_id,
                mode=record.mode.value,
                session=record.session,
                decision_json=_thaw_json(record.decision_json),
                checksum=record.checksum,
                created_at=record.created_at,
            )
        )

    def get(self, decision_id: str) -> TodayDecisionRecord | None:
        row = self.session.get(TodayDecisionORM, decision_id)
        return None if row is None else _decision_from_row(row)

    def list(self, *, limit: int) -> tuple[TodayDecisionRecord, ...]:
        page_size = _limit(limit)
        return tuple(
            _decision_from_row(row)
            for row in self.session.scalars(
                select(TodayDecisionORM)
                .order_by(TodayDecisionORM.created_at.desc(), TodayDecisionORM.id.desc())
                .limit(page_size)
            ).all()
        )


class ResearchUnitOfWork:
    def __init__(
        self,
        database: Database,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.database = database
        self.clock = clock or (lambda: datetime.now(UTC))
        self.session: Session | None = None

    def __enter__(self) -> ResearchUnitOfWork:
        if self.session is not None:
            raise RuntimeError("research unit of work is already active")
        self.session = self.database.session_factory()
        self.factors = FactorRepository(self.session)
        self.strategies = StrategyRepository(self.session)
        self.backtests = BacktestRepository(self.session)
        self.activations = ActivationRepository(self.session, self.clock)
        self.today_decisions = TodayDecisionRepository(self.session)
        return self

    def commit(self) -> None:
        if self.session is None:
            raise RuntimeError("research unit of work is not active")
        self.session.commit()

    def rollback(self) -> None:
        if self.session is not None:
            self.session.rollback()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self.session is None:
            return
        try:
            if exc_type is not None:
                self.session.rollback()
        finally:
            self.session.close()
            self.session = None


__all__ = [
    "ActiveStrategyRecord",
    "ActivationRepository",
    "BacktestRejectionRecord",
    "BacktestRepository",
    "BacktestScenarioDetail",
    "BacktestScenarioRecord",
    "FactorEvaluationRecord",
    "FactorRepository",
    "FactorVersionDetail",
    "FactorVersionRecord",
    "ImmutableRecordConflictError",
    "ResearchUnitOfWork",
    "StrategyActivationRecord",
    "StrategyRepository",
    "StrategyVersionDetail",
    "StrategyVersionEventRecord",
    "StrategyVersionFactorRecord",
    "StrategyVersionRecord",
    "TodayDecisionRecord",
    "TodayDecisionRepository",
]
