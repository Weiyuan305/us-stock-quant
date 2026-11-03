from __future__ import annotations

import base64
import binascii
import json
import math
import re
import threading
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from types import MappingProxyType, TracebackType

from sqlalchemy import func, or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from us_stock_quant.application.research_execution import assert_execution_authority
from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.research_protocol import (
    FACTOR_PROMOTION_V1,
    FactorEvaluation,
    FactorGate,
    FactorRecipe,
    FactorVersion,
    ResearchFailure,
    StrategyFactor,
    StrategyRecipe,
    canonical_factor_id,
    canonical_strategy_content_checksum,
    canonical_strategy_id,
)
from us_stock_quant.domain.signals import canonical_checksum, canonical_json
from us_stock_quant.domain.strategy_trials import StrategyDsrEvidence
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
    AgentTrialAttemptCompletionORM,
    AgentTrialAttemptORM,
    AgentTrialProposalORM,
    BacktestORM,
    BacktestRejectionORM,
    BacktestScenarioORM,
    FactorEvaluationORM,
    FactorJudgeAttemptCompletionORM,
    FactorJudgeAttemptFailureORM,
    FactorJudgeAttemptORM,
    FactorVersionORM,
    QuantResearchRunORM,
    ResearchContextSnapshotORM,
    StrategyActivationORM,
    StrategyBacktestTrialCompletionORM,
    StrategyBacktestTrialORM,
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
_MAX_CURSOR_LENGTH = 512
_CURSOR_KINDS = frozenset({"evaluation", "factor", "strategy"})
_PROMOTION_SCENARIOS = MappingProxyType(
    {
        "base_open": ("next_open", 15.0, 0),
        "cost_30": ("next_open", 30.0, 0),
        "cost_50": ("next_open", 50.0, 0),
        "next_vwap": ("next_vwap", 15.0, 0),
        "delay_one_session": ("delayed_open", 15.0, 1),
    }
)
_PROMOTION_METRICS = frozenset(
    {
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
        "portfolio_valid",
        "deflated_sharpe_probability",
    }
)
_PROMOTION_METRIC_BOUNDS = MappingProxyType(
    {
        "holdout_sharpe": (-20.0, 20.0),
        "holdout_sharpe_gain": (-20.0, 20.0),
        "holdout_net_return_gain": (-1.0, 10.0),
        "drawdown_degradation": (-1.0, 1.0),
        "better_fold_ratio": (0.0, 1.0),
        "cost_30bps_ir": (-20.0, 20.0),
        "stress_holdout_return": (-1.0, 10.0),
        "delayed_excess_return": (-1.0, 10.0),
        "breakeven_cost_multiple": (0.0, 100.0),
        "maximum_adv_participation": (0.0, 1.0),
        "portfolio_valid": (0.0, 1.0),
        "deflated_sharpe_probability": (0.0, 1.0),
    }
)
_ACTION_TYPES = frozenset({"review", "hold", "initiate", "increase", "reduce", "exit", "cash"})
_V2_ACTION_TYPES = frozenset({"review", "hold", "initiate", "increase", "reduce", "exit"})
_V2_ACTION_SIDES = frozenset({"buy", "sell", "hold"})
_EVIDENCE_STATES = frozenset({"available", "partial", "unavailable"})
_OVERLAY_STATES = frozenset({"base", "holding_overlay", "syncing", "unavailable"})
_FACTOR_GROUPS = ("momentum", "quality", "value", "risk")
_HOLDING_FACTOR_REASONS = frozenset(
    {
        "price_below_minimum",
        "liquidity_below_minimum",
        "insufficient_history",
        "low_coverage",
        "blocked_price_data",
        "low_factor_coverage",
    }
)
_TICKER = re.compile(r"[A-Z][A-Z0-9-]{0,15}\Z")
_ACTOR_TYPES = frozenset({"system", "user", "agent"})
_ACTION_REASONS = frozenset(
    {"candidate_rank", "holding_review", "target_rebalance", "cash_reserve"}
)
_REJECTION_SCHEMAS = MappingProxyType(
    {
        "adv_participation_exceeded": frozenset(
            {"maximum_adv_participation", "requested_adv_participation"}
        ),
        "insufficient_cash": frozenset({"available_cash", "required_cash"}),
        "insufficient_adv_history": frozenset({"requested_shares"}),
        "missing_execution_price": frozenset({"price_field"}),
        "unknown_symbol": frozenset({"requested_shares"}),
        "invalid_order": frozenset({"validation_code"}),
        "whole_share_zero": frozenset({"requested_shares"}),
    }
)


class ImmutableRecordConflictError(RuntimeError):
    """A caller reused an immutable identity for different content."""


class ResearchUnitOfWorkLifecycleError(RuntimeError):
    """A repository handle was used outside its owning active unit of work."""


class StrategyBacktestTrialReservationConflictError(ValueError):
    """A completion was built against a changed durable trial reservation."""


@dataclass(slots=True)
class _UnitOfWorkToken:
    generation: int
    owner_thread_id: int
    active: bool = True

    def assert_active(self) -> None:
        if not self.active:
            raise ResearchUnitOfWorkLifecycleError("research unit of work is not active")
        if threading.get_ident() != self.owner_thread_id:
            raise ResearchUnitOfWorkLifecycleError(
                "research unit of work cannot be reused across threads"
            )


@dataclass(frozen=True, slots=True)
class _JudgeAttemptAuthority:
    snapshot_checksum: str
    initial_registry_checksum: str
    context_registry_checksum: str


@dataclass(frozen=True, slots=True)
class _AgentTrialEvidence:
    id: str
    sequence: int
    evaluation_checksum: str
    completion_checksum: str


@dataclass(frozen=True, slots=True)
class JudgeAttemptFailureRecord:
    attempt_id: str
    sequence: int
    terminal_state: str
    safe_error_code: str
    failure_checksum: str
    penalty_floor: float
    dispersion_floor: float
    completed_at: datetime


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


def _bounded_ratio(value: object, field: str) -> float:
    result = _finite(value, field)  # type: ignore[arg-type]
    if not 0.0 <= result <= 1.0:
        raise ValueError(f"{field} must be between zero and one")
    return result


def _scenario_payload(record: BacktestScenarioRecord) -> dict[str, object]:
    return {
        "backtest_id": record.backtest_id,
        "strategy_version_id": record.strategy_version_id,
        "protocol": record.protocol,
        "scenario": record.scenario,
        "execution_protocol_json": _thaw_json(record.execution_protocol_json),
        "start_session": record.start_session,
        "end_session": record.end_session,
        "folds_json": _thaw_json(record.folds_json),
        "costs_json": _thaw_json(record.costs_json),
        "delay_sessions": record.delay_sessions,
        "capacity_json": _thaw_json(record.capacity_json),
        "metrics_json": _thaw_json(record.metrics_json),
    }


def _validate_promotion_scenario(record: BacktestScenarioRecord) -> None:
    fixed = _PROMOTION_SCENARIOS.get(record.scenario)
    if fixed is None:
        raise ValueError("promotion scenario must use the fixed scenario registry")
    execution_name, cost_bps, delay_sessions = fixed
    if record.execution_protocol_json != {
        "execution": execution_name,
        "whole_shares": True,
    }:
        raise ValueError("promotion execution protocol does not match its fixed scenario")
    if record.costs_json["cost_bps"] != cost_bps:
        raise ValueError("promotion cost does not match its fixed scenario")
    if record.delay_sessions != delay_sessions:
        raise ValueError("promotion delay does not match its fixed scenario")


def _validate_backtest_schema(record: BacktestScenarioRecord) -> None:
    _validate_exact_keys(
        record.execution_protocol_json,
        frozenset({"execution", "whole_shares"}),
        "execution protocol schema",
    )
    execution = record.execution_protocol_json["execution"]
    if execution not in {"next_open", "next_vwap", "delayed_open"}:
        raise ValueError("backtest execution is invalid")
    if record.execution_protocol_json["whole_shares"] is not True:
        raise ValueError("backtest execution must use whole shares")
    _validate_exact_keys(record.costs_json, frozenset({"cost_bps"}), "backtest cost schema")
    cost = _finite(record.costs_json["cost_bps"], "backtest cost")  # type: ignore[arg-type]
    if not 0.0 <= cost <= 100.0:
        raise ValueError("backtest cost is out of bounds")
    _validate_exact_keys(
        record.capacity_json,
        frozenset({"maximum_adv_participation"}),
        "backtest capacity schema",
    )
    if record.capacity_json["maximum_adv_participation"] != 0.05:
        raise ValueError("backtest capacity must use the fixed five percent ADV limit")
    if record.delay_sessions not in {0, 1}:
        raise ValueError("backtest delay is out of bounds")
    expected_delay = 1 if execution == "delayed_open" else 0
    if record.delay_sessions != expected_delay:
        raise ValueError("backtest delay does not match execution")


def _validate_folds(folds: tuple[Mapping[str, object], ...], start: date, end: date) -> None:
    if not folds or len(folds) > 512:
        raise ValueError("backtest folds must contain between one and 512 entries")
    seen: set[str] = set()
    for fold in folds:
        _validate_exact_keys(
            fold,
            frozenset({"id", "kind", "start_session", "end_session", "coverage"}),
            "backtest fold schema",
        )
        fold_id = _nonblank(fold["id"], "fold id", 64)  # type: ignore[arg-type]
        if fold_id in seen:
            raise ValueError("backtest fold ids must be unique")
        seen.add(fold_id)
        if fold["kind"] not in {"full", "walk_forward", "final_holdout"}:
            raise ValueError("backtest fold kind is invalid")
        try:
            fold_start = date.fromisoformat(fold["start_session"])  # type: ignore[arg-type]
            fold_end = date.fromisoformat(fold["end_session"])  # type: ignore[arg-type]
        except (TypeError, ValueError) as error:
            raise ValueError("backtest fold sessions are invalid") from error
        if not start <= fold_start <= fold_end <= end:
            raise ValueError("backtest fold sessions are out of bounds")
        _bounded_ratio(fold["coverage"], "backtest fold coverage")


def _ordered_sessions(
    value: object,
    field: str,
    *,
    exact_length: int | None = None,
) -> tuple[date, ...]:
    if not isinstance(value, (list, tuple)) or not value:
        raise ValueError(f"{field} must be a non-empty session list")
    if exact_length is not None and len(value) != exact_length:
        raise ValueError(f"{field} must contain exactly {exact_length} sessions")
    if len(value) > 10_000:
        raise ValueError(f"{field} session list is out of bounds")
    try:
        sessions = tuple(date.fromisoformat(item) for item in value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{field} contains an invalid session") from error
    if any(
        type(item) is not str or item != session.isoformat()
        for item, session in zip(value, sessions, strict=True)
    ):
        raise ValueError(f"{field} sessions must use canonical ISO dates")
    if any(left >= right for left, right in zip(sessions, sessions[1:], strict=False)):
        raise ValueError(f"{field} sessions must be strictly ordered and unique")
    return sessions


def _validate_promotion_protocol(
    value: Mapping[str, object], start: date, end: date
) -> Mapping[str, object]:
    _validate_exact_keys(
        value,
        frozenset(
            {
                "policy_version",
                "purge_sessions",
                "embargo_sessions",
                "development_folds",
                "final_holdout_sessions",
            }
        ),
        "promotion protocol",
    )
    if value["policy_version"] != "factor-promotion-v1":
        raise ValueError("promotion policy version must be factor-promotion-v1")
    if type(value["purge_sessions"]) is not int or value["purge_sessions"] != 60:
        raise ValueError("promotion purge must be exactly 60 sessions")
    if type(value["embargo_sessions"]) is not int or value["embargo_sessions"] != 20:
        raise ValueError("promotion embargo must be exactly 20 sessions")
    raw_folds = value["development_folds"]
    if not isinstance(raw_folds, (list, tuple)) or not 1 <= len(raw_folds) <= 64:
        raise ValueError("promotion development folds are out of bounds")
    normalized_folds: list[Mapping[str, object]] = []
    validation_sessions_seen: set[date] = set()
    development_sessions: set[date] = set()
    fold_ids: set[str] = set()
    prior_validation_end: date | None = None
    first_train: date | None = None
    for raw_fold in raw_folds:
        fold = _freeze_mapping(raw_fold, "promotion fold")
        _validate_exact_keys(
            fold,
            frozenset(
                {
                    "id",
                    "train_sessions",
                    "purged_sessions",
                    "validation_sessions",
                    "embargoed_sessions",
                    "coverage",
                }
            ),
            "promotion fold",
        )
        fold_id = _nonblank(fold["id"], "promotion fold id", 64)  # type: ignore[arg-type]
        if fold_id in fold_ids:
            raise ValueError("promotion fold ids must be unique")
        fold_ids.add(fold_id)
        train = _ordered_sessions(fold["train_sessions"], "promotion train")
        purged = _ordered_sessions(fold["purged_sessions"], "promotion purged", exact_length=60)
        validation = _ordered_sessions(fold["validation_sessions"], "promotion validation")
        embargoed = _ordered_sessions(
            fold["embargoed_sessions"], "promotion embargo", exact_length=20
        )
        groups = (train, purged, validation, embargoed)
        if not (
            max(train) < min(purged)
            and max(purged) < min(validation)
            and max(validation) < min(embargoed)
        ):
            raise ValueError("promotion fold session groups are not strictly ordered")
        flattened = tuple(session for group in groups for session in group)
        if len(flattened) != len(set(flattened)):
            raise ValueError("promotion fold session groups must not overlap")
        if validation_sessions_seen & set(validation):
            raise ValueError("promotion validation sessions must not overlap")
        if prior_validation_end is not None and min(validation) <= prior_validation_end:
            raise ValueError("promotion folds must be ordered")
        prior_validation_end = max(validation)
        validation_sessions_seen.update(validation)
        development_sessions.update(flattened)
        if first_train is None:
            first_train = train[0]
        normalized_folds.append(
            MappingProxyType(
                {
                    "id": fold_id,
                    "train_sessions": tuple(item.isoformat() for item in train),
                    "purged_sessions": tuple(item.isoformat() for item in purged),
                    "validation_sessions": tuple(item.isoformat() for item in validation),
                    "embargoed_sessions": tuple(item.isoformat() for item in embargoed),
                    "coverage": float(_bounded_ratio(fold["coverage"], "promotion fold coverage")),
                }
            )
        )
    holdout = _ordered_sessions(
        value["final_holdout_sessions"], "promotion final holdout", exact_length=252
    )
    if set(holdout) & development_sessions or min(holdout) <= max(development_sessions):
        raise ValueError("promotion final holdout must follow and not overlap development folds")
    if first_train != start or holdout[-1] != end:
        raise ValueError("promotion record bounds must match its exact session lists")
    return MappingProxyType(
        {
            "policy_version": "factor-promotion-v1",
            "purge_sessions": 60,
            "embargo_sessions": 20,
            "development_folds": tuple(normalized_folds),
            "final_holdout_sessions": tuple(item.isoformat() for item in holdout),
        }
    )


def _validate_backtest_metrics(metrics: Mapping[str, object]) -> None:
    if set(metrics) != _PROMOTION_METRICS:
        raise ValueError("backtest metrics must match the exact promotion schema")
    for key, value in metrics.items():
        actual = _finite(value, f"backtest metric {key}")  # type: ignore[arg-type]
        lower, upper = _PROMOTION_METRIC_BOUNDS[key]
        if not lower <= actual <= upper:
            raise ValueError(f"backtest metric {key} is out of bounds")
    if metrics["portfolio_valid"] not in {0, 1} or isinstance(metrics["portfolio_valid"], bool):
        raise ValueError("portfolio_valid must be zero or one")


def _decision_payload(record: TodayDecisionRecord) -> dict[str, object]:
    payload: dict[str, object] = {
        "snapshot_id": record.snapshot_id,
        "strategy_version_id": record.strategy_version_id,
        "session": record.session,
        "decision_json": _thaw_json(record.decision_json),
    }
    if record.schema_version == 2:
        payload = {
            "schema_version": 2,
            "snapshot_id": record.snapshot_id,
            "strategy_version_id": record.strategy_version_id,
            "portfolio_id": record.portfolio_id,
            "portfolio_checksum": record.portfolio_checksum,
            "capital_evidence_checksum": record.capital_evidence_checksum,
            "session": record.session,
            "decision_json": _thaw_json(record.decision_json),
        }
    return payload


def _validate_today_action(value: object) -> Mapping[str, object]:
    action = _freeze_mapping(value, "today decision action")
    _validate_exact_keys(
        action,
        frozenset(
            {"ticker", "action", "rank", "score", "current_holding", "target_weight", "reason_code"}
        ),
        "today decision action",
    )
    ticker = _ticker(action["ticker"])
    if action["action"] not in _ACTION_TYPES:
        raise ValueError("today decision action is invalid")
    rank = _integer(action["rank"], "action rank", minimum=0)  # type: ignore[arg-type]
    if rank > 10_000:
        raise ValueError("today decision action rank is out of bounds")
    score = _finite(action["score"], "action score")  # type: ignore[arg-type]
    if not -1_000_000.0 <= score <= 1_000_000.0:
        raise ValueError("today decision action score is out of bounds")
    if type(action["current_holding"]) is not bool:
        raise ValueError("today decision action current_holding must be boolean")
    target_weight = _bounded_ratio(action["target_weight"], "action target weight")
    if action["reason_code"] not in _ACTION_REASONS:
        raise ValueError("today decision action reason is invalid")
    return MappingProxyType(
        {
            "ticker": ticker,
            "action": action["action"],
            "rank": rank,
            "score": score,
            "current_holding": action["current_holding"],
            "target_weight": target_weight,
            "reason_code": action["reason_code"],
        }
    )


def _nullable_safe_text(value: object, field: str, maximum: int) -> str | None:
    return None if value is None else _safe_text(value, field, maximum)  # type: ignore[arg-type]


def _nullable_finite(
    value: object,
    field: str,
    *,
    minimum: float | None = None,
    maximum: float | None = None,
) -> float | None:
    if value is None:
        return None
    result = _finite(value, field)  # type: ignore[arg-type]
    if minimum is not None and result < minimum:
        raise ValueError(f"{field} is out of bounds")
    if maximum is not None and result > maximum:
        raise ValueError(f"{field} is out of bounds")
    return result


def _ticker(value: object) -> str:
    ticker = _nonblank(value, "ticker", 16).upper().replace(".", "-")  # type: ignore[arg-type]
    if _TICKER.fullmatch(ticker) is None:
        raise ValueError("ticker is invalid")
    return ticker


def _validate_v2_portfolio_summary(value: object, *, portfolio_id: str) -> Mapping[str, object]:
    summary = _freeze_mapping(value, "today decision portfolio summary")
    keys = frozenset(
        {
            "portfolio_id",
            "position_count",
            "cash_balance_usd",
            "holdings_value",
            "account_value",
            "cash_weight",
            "volatility",
            "beta",
            "maximum_drawdown",
            "position_concentration",
            "turnover",
        }
    )
    _validate_exact_keys(summary, keys, "today decision portfolio summary")
    if summary["portfolio_id"] != portfolio_id:
        raise ValueError("today decision portfolio summary identity changed")
    position_count = _integer(summary["position_count"], "portfolio position count", minimum=0)  # type: ignore[arg-type]
    if position_count > 10_000:
        raise ValueError("portfolio position count is out of bounds")
    normalized = {
        "portfolio_id": portfolio_id,
        "position_count": position_count,
        "cash_balance_usd": _nullable_finite(
            summary["cash_balance_usd"], "portfolio cash balance", minimum=0
        ),
        "holdings_value": _nullable_finite(
            summary["holdings_value"], "portfolio holdings value", minimum=0
        ),
        "account_value": _nullable_finite(
            summary["account_value"], "portfolio account value", minimum=0
        ),
        "cash_weight": _nullable_finite(
            summary["cash_weight"], "portfolio cash weight", minimum=0, maximum=1
        ),
        "volatility": _nullable_finite(
            summary["volatility"], "portfolio volatility", minimum=0, maximum=100
        ),
        "beta": _nullable_finite(summary["beta"], "portfolio beta", minimum=-100, maximum=100),
        "maximum_drawdown": _nullable_finite(
            summary["maximum_drawdown"],
            "portfolio maximum drawdown",
            minimum=0,
            maximum=1,
        ),
        "position_concentration": _nullable_finite(
            summary["position_concentration"],
            "portfolio position concentration",
            minimum=0,
            maximum=1,
        ),
        "turnover": _nullable_finite(
            summary["turnover"], "portfolio turnover", minimum=0, maximum=100
        ),
    }
    holdings_value = normalized["holdings_value"]
    cash_balance = normalized["cash_balance_usd"]
    account_value = normalized["account_value"]
    if holdings_value is not None and cash_balance is not None and account_value is not None:
        if not math.isclose(
            holdings_value + cash_balance, account_value, rel_tol=1e-9, abs_tol=0.01
        ):
            raise ValueError("portfolio account value is inconsistent")
    return MappingProxyType(normalized)


def _validate_v2_rebalance(value: object, *, session: date) -> Mapping[str, object]:
    rebalance = _freeze_mapping(value, "today decision rebalance")
    keys = frozenset(
        {
            "price_session",
            "price_basis",
            "fractional_shares",
            "weight_tolerance",
            "target_position_count",
            "target_position_weight",
            "sector_position_limit",
            "recommended_buy_value",
            "recommended_sell_value",
            "target_cash_value",
            "projected_cash_after",
            "balance_basis",
        }
    )
    _validate_exact_keys(rebalance, keys, "today decision rebalance")
    if rebalance["price_session"] != session.isoformat():
        raise ValueError("today decision price session changed")
    if rebalance["price_basis"] != "latest_adjusted_close":
        raise ValueError("today decision price basis is invalid")
    if type(rebalance["fractional_shares"]) is not bool:
        raise ValueError("today decision fractional shares must be boolean")
    if rebalance["balance_basis"] not in {"holdings_only", "provided_cash"}:
        raise ValueError("today decision balance basis is invalid")
    target_count = _integer(
        rebalance["target_position_count"],
        "target position count",
        minimum=5,  # type: ignore[arg-type]
    )
    sector_limit = _integer(
        rebalance["sector_position_limit"],
        "sector position limit",
        minimum=1,  # type: ignore[arg-type]
    )
    if target_count > 40 or sector_limit > target_count:
        raise ValueError("today decision target limits are invalid")
    return MappingProxyType(
        {
            "price_session": session.isoformat(),
            "price_basis": "latest_adjusted_close",
            "fractional_shares": rebalance["fractional_shares"],
            "weight_tolerance": _bounded_ratio(rebalance["weight_tolerance"], "weight tolerance"),
            "target_position_count": target_count,
            "target_position_weight": _bounded_ratio(
                rebalance["target_position_weight"], "target position weight"
            ),
            "sector_position_limit": sector_limit,
            "recommended_buy_value": _nullable_finite(
                rebalance["recommended_buy_value"], "recommended buy value", minimum=0
            ),
            "recommended_sell_value": _nullable_finite(
                rebalance["recommended_sell_value"], "recommended sell value", minimum=0
            ),
            "target_cash_value": _nullable_finite(
                rebalance["target_cash_value"], "target cash value", minimum=0
            ),
            "projected_cash_after": _nullable_finite(
                rebalance["projected_cash_after"], "projected cash after", minimum=0
            ),
            "balance_basis": rebalance["balance_basis"],
        }
    )


def _validate_v2_evidence(
    value: object,
    *,
    snapshot_id: str,
    strategy_version_id: str,
    capital_evidence_checksum: str,
) -> Mapping[str, object]:
    evidence = _freeze_mapping(value, "today decision action evidence")
    _validate_exact_keys(
        evidence,
        frozenset(
            {
                "snapshot_id",
                "strategy_version_id",
                "capital_evidence_checksum",
                "news_state",
                "ai_state",
            }
        ),
        "today decision action evidence",
    )
    if (
        evidence["snapshot_id"] != snapshot_id
        or evidence["strategy_version_id"] != strategy_version_id
        or evidence["capital_evidence_checksum"] != capital_evidence_checksum
    ):
        raise ValueError("today decision action evidence identity changed")
    if evidence["news_state"] not in _EVIDENCE_STATES or evidence["ai_state"] not in (
        _EVIDENCE_STATES
    ):
        raise ValueError("today decision action evidence state is invalid")
    return MappingProxyType(dict(evidence))


def _validate_factor_details(value: object) -> Mapping[str, object]:
    details = _freeze_mapping(value, "today decision factor details")
    _validate_exact_keys(
        details,
        frozenset({"group_scores", "reason_codes"}),
        "today decision factor details",
    )
    groups = _freeze_mapping(details["group_scores"], "today decision factor groups")
    _validate_exact_keys(
        groups,
        frozenset(_FACTOR_GROUPS),
        "today decision factor groups",
    )
    reasons = details["reason_codes"]
    if (
        not isinstance(reasons, tuple)
        or len(reasons) > len(_HOLDING_FACTOR_REASONS)
        or len(reasons) != len(set(reasons))
        or any(reason not in _HOLDING_FACTOR_REASONS for reason in reasons)
    ):
        raise ValueError("today decision factor reason codes are invalid")
    return MappingProxyType(
        {
            "group_scores": MappingProxyType(
                {
                    group: _nullable_finite(
                        groups[group],
                        f"today decision {group} factor score",
                        minimum=0,
                        maximum=100,
                    )
                    for group in _FACTOR_GROUPS
                }
            ),
            "reason_codes": reasons,
        }
    )


def _validate_v2_action(
    value: object,
    *,
    snapshot_id: str,
    strategy_version_id: str,
    capital_evidence_checksum: str,
    session: date,
) -> Mapping[str, object]:
    action = _freeze_mapping(value, "today decision v2 action")
    keys = frozenset(
        {
            "ticker",
            "company_name",
            "action",
            "side",
            "reason_code",
            "reason",
            "rank",
            "score",
            "coverage",
            "current_holding",
            "sector",
            "current_shares",
            "target_shares",
            "share_delta",
            "current_price",
            "current_value",
            "target_value",
            "dollar_delta",
            "current_weight",
            "target_weight",
            "weight_delta",
            "cost_basis",
            "unrealized_return",
            "risk_share",
            "price_session",
            "price_source",
            "positive_drivers",
            "risk_driver",
            "overlay_state",
            "evidence",
        }
    )
    has_factor_details = "factor_details" in action
    has_factor_contributions = "factor_contributions" in action
    has_risk_exit = "risk_exit" in action
    _validate_exact_keys(
        action,
        keys
        | ({"factor_details"} if has_factor_details else set())
        | ({"factor_contributions"} if has_factor_contributions else set())
        | ({"risk_exit"} if has_risk_exit else set()),
        "today decision v2 action",
    )
    action_type = action["action"]
    side = action["side"]
    if action_type not in _V2_ACTION_TYPES or side not in _V2_ACTION_SIDES:
        raise ValueError("today decision v2 action is invalid")
    expected_side = (
        "buy"
        if action_type in {"initiate", "increase"}
        else "sell"
        if action_type in {"reduce", "exit"}
        else "hold"
    )
    if side != expected_side or action["reason_code"] not in _ACTION_REASONS:
        raise ValueError("today decision v2 action direction is invalid")
    if type(action["current_holding"]) is not bool:
        raise ValueError("today decision current holding must be boolean")
    rank = None
    if action["rank"] is not None:
        rank = _integer(action["rank"], "today decision action rank", minimum=0)  # type: ignore[arg-type]
        if rank > 10_000:
            raise ValueError("today decision action rank is out of bounds")
    drivers = action["positive_drivers"]
    if not isinstance(drivers, tuple) or len(drivers) > 8:
        raise ValueError("today decision positive drivers are invalid")
    normalized_drivers = tuple(
        _safe_text(item, "today decision positive driver", 160)  # type: ignore[arg-type]
        for item in drivers
    )
    target_fields = (
        "target_shares",
        "share_delta",
        "target_value",
        "dollar_delta",
        "target_weight",
        "weight_delta",
    )
    if action_type == "review" and any(action[field] is not None for field in target_fields):
        raise ValueError("review action cannot contain executable amounts")
    if action["price_session"] != session.isoformat() or action["price_source"] != (
        "latest_adjusted_close"
    ):
        raise ValueError("today decision action price authority is invalid")
    if action["overlay_state"] not in _OVERLAY_STATES:
        raise ValueError("today decision overlay state is invalid")
    normalized = {
        "ticker": _ticker(action["ticker"]),
        "company_name": _safe_text(action["company_name"], "company name", 200),  # type: ignore[arg-type]
        "action": action_type,
        "side": side,
        "reason_code": action["reason_code"],
        "reason": _safe_text(action["reason"], "today decision reason", 500),  # type: ignore[arg-type]
        "rank": rank,
        "score": _nullable_finite(
            action["score"], "today decision score", minimum=-1_000_000, maximum=1_000_000
        ),
        "coverage": _nullable_finite(
            action["coverage"], "today decision coverage", minimum=0, maximum=1
        ),
        "current_holding": action["current_holding"],
        "sector": _nullable_safe_text(action["sector"], "today decision sector", 120),
        "current_shares": _nullable_finite(
            action["current_shares"], "today decision current shares", minimum=0
        ),
        "target_shares": _nullable_finite(
            action["target_shares"], "today decision target shares", minimum=0
        ),
        "share_delta": _nullable_finite(action["share_delta"], "today decision share delta"),
        "current_price": _nullable_finite(
            action["current_price"], "today decision current price", minimum=0
        ),
        "current_value": _nullable_finite(
            action["current_value"], "today decision current value", minimum=0
        ),
        "target_value": _nullable_finite(
            action["target_value"], "today decision target value", minimum=0
        ),
        "dollar_delta": _nullable_finite(action["dollar_delta"], "today decision dollar delta"),
        "current_weight": _nullable_finite(
            action["current_weight"], "today decision current weight", minimum=0, maximum=1
        ),
        "target_weight": _nullable_finite(
            action["target_weight"], "today decision target weight", minimum=0, maximum=1
        ),
        "weight_delta": _nullable_finite(
            action["weight_delta"], "today decision weight delta", minimum=-1, maximum=1
        ),
        "cost_basis": _nullable_finite(
            action["cost_basis"], "today decision cost basis", minimum=0
        ),
        "unrealized_return": _nullable_finite(
            action["unrealized_return"],
            "today decision unrealized return",
            minimum=-1,
            maximum=1000,
        ),
        "risk_share": _nullable_finite(
            action["risk_share"], "today decision risk share", minimum=-100, maximum=100
        ),
        "price_session": session.isoformat(),
        "price_source": "latest_adjusted_close",
        "positive_drivers": normalized_drivers,
        "risk_driver": _nullable_safe_text(
            action["risk_driver"], "today decision risk driver", 240
        ),
        **(
            {
                "risk_exit": _nullable_finite(
                    action["risk_exit"],
                    "today decision risk exit",
                    minimum=0,
                )
            }
            if has_risk_exit
            else {}
        ),
        **(
            {"factor_contributions": _validate_factor_contributions(action["factor_contributions"])}
            if has_factor_contributions
            else {}
        ),
        **(
            {"factor_details": _validate_factor_details(action["factor_details"])}
            if has_factor_details
            else {}
        ),
        "overlay_state": action["overlay_state"],
        "evidence": _validate_v2_evidence(
            action["evidence"],
            snapshot_id=snapshot_id,
            strategy_version_id=strategy_version_id,
            capital_evidence_checksum=capital_evidence_checksum,
        ),
    }
    if action_type != "review" and any(normalized[field] is None for field in target_fields):
        raise ValueError("official action amounts are incomplete")
    current_price = normalized["current_price"]
    current_shares = normalized["current_shares"]
    target_shares = normalized["target_shares"]
    current_value = normalized["current_value"]
    target_value = normalized["target_value"]
    share_delta = normalized["share_delta"]
    dollar_delta = normalized["dollar_delta"]
    current_weight = normalized["current_weight"]
    target_weight = normalized["target_weight"]
    weight_delta = normalized["weight_delta"]
    if action_type != "review":
        if current_price is None or current_price <= 0:
            raise ValueError("official action price is unavailable")
        if None in (
            current_shares,
            target_shares,
            current_value,
            target_value,
            share_delta,
            dollar_delta,
            current_weight,
            target_weight,
            weight_delta,
        ):
            raise ValueError("official action amounts are incomplete")
        assert current_shares is not None
        assert target_shares is not None
        assert current_value is not None
        assert target_value is not None
        assert share_delta is not None
        assert dollar_delta is not None
        assert current_weight is not None
        assert target_weight is not None
        assert weight_delta is not None
        if not math.isclose(current_value, current_shares * current_price, abs_tol=0.01):
            raise ValueError("official action current value is inconsistent")
        if not math.isclose(target_value, target_shares * current_price, abs_tol=0.01):
            raise ValueError("official action target value is inconsistent")
        if not math.isclose(share_delta, target_shares - current_shares, abs_tol=1e-9):
            raise ValueError("official action share amount is inconsistent")
        if not math.isclose(dollar_delta, target_value - current_value, abs_tol=0.01):
            raise ValueError("official action dollar amount is inconsistent")
        if not math.isclose(weight_delta, target_weight - current_weight, abs_tol=1e-9):
            raise ValueError("official action weight amount is inconsistent")
        if action_type in {"initiate", "increase"} and (
            share_delta <= 0 or dollar_delta <= 0 or weight_delta <= 0
        ):
            raise ValueError("official action direction is inconsistent")
        if action_type in {"reduce", "exit"} and (
            share_delta >= 0 or dollar_delta >= 0 or weight_delta >= 0
        ):
            raise ValueError("official action direction is inconsistent")
    return MappingProxyType(normalized)


def _validate_factor_contributions(value: object) -> tuple[Mapping[str, object], ...]:
    if not isinstance(value, tuple) or len(value) > 64:
        raise ValueError("today decision factor contributions are invalid")
    result: list[Mapping[str, object]] = []
    identities: set[str] = set()
    for item in value:
        contribution = _freeze_mapping(item, "today decision factor contribution")
        _validate_exact_keys(
            contribution,
            frozenset(
                {
                    "factor_version_id",
                    "family",
                    "standardized_value",
                    "weight",
                    "direction",
                    "contribution",
                    "state",
                }
            ),
            "today decision factor contribution",
        )
        factor_id = _safe_text(
            contribution["factor_version_id"],  # type: ignore[arg-type]
            "factor contribution identity",
            64,
        )
        if factor_id in identities:
            raise ValueError("today decision factor contributions are duplicated")
        identities.add(factor_id)
        family = _safe_text(
            contribution["family"],  # type: ignore[arg-type]
            "factor contribution family",
            80,
        )
        weight = _bounded_ratio(
            contribution["weight"],
            "factor contribution weight",
        )
        direction = contribution["direction"]
        state = contribution["state"]
        if direction not in {-1, 1} or state not in {"available", "missing"}:
            raise ValueError("today decision factor contribution state is invalid")
        standardized = _nullable_finite(
            contribution["standardized_value"],
            "factor standardized value",
            minimum=-1_000_000,
            maximum=1_000_000,
        )
        amount = _nullable_finite(
            contribution["contribution"],
            "factor contribution",
            minimum=-1_000_000,
            maximum=1_000_000,
        )
        if (state == "missing") != (standardized is None and amount is None):
            raise ValueError("today decision factor contribution availability is invalid")
        if standardized is not None and not math.isclose(
            amount or 0.0,
            standardized * weight * direction,
            abs_tol=1e-7,
        ):
            raise ValueError("today decision factor contribution calculation is invalid")
        result.append(
            MappingProxyType(
                {
                    "factor_version_id": factor_id,
                    "family": family,
                    "standardized_value": standardized,
                    "weight": weight,
                    "direction": direction,
                    "contribution": amount,
                    "state": state,
                }
            )
        )
    return tuple(result)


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
    artifacts_manifest_json: Mapping[str, Mapping[str, object]]
    verdict: str
    checksum: str
    created_at: datetime
    recipe: FactorRecipe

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
            recipe=self.recipe,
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
            recipe=value.recipe,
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
            recipe=self.recipe,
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
    folds_json: Mapping[str, object] | tuple[Mapping[str, object], ...]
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
        folds: Mapping[str, object] | tuple[Mapping[str, object], ...]
        if self.protocol == "promotion":
            folds = _freeze_mapping(self.folds_json, "promotion protocol")
        else:
            folds = _freeze_object_tuple(self.folds_json, "backtest folds")
        costs = _freeze_mapping(self.costs_json, "backtest costs")
        capacity = _freeze_mapping(self.capacity_json, "backtest capacity")
        metrics = _freeze_mapping(self.metrics_json, "backtest metrics")
        object.__setattr__(self, "execution_protocol_json", execution)
        object.__setattr__(self, "folds_json", folds)
        object.__setattr__(self, "costs_json", costs)
        object.__setattr__(self, "capacity_json", capacity)
        object.__setattr__(self, "metrics_json", metrics)
        _validate_backtest_schema(self)
        _validate_backtest_metrics(metrics)
        if self.protocol == "promotion":
            folds = _validate_promotion_protocol(folds, start, end)  # type: ignore[arg-type]
            _validate_promotion_scenario(self)
        else:
            _validate_folds(folds, start, end)  # type: ignore[arg-type]
        execution = MappingProxyType(
            {"execution": self.execution_protocol_json["execution"], "whole_shares": True}
        )
        costs = MappingProxyType(
            {"cost_bps": float(self.costs_json["cost_bps"])}  # type: ignore[arg-type]
        )
        capacity = MappingProxyType({"maximum_adv_participation": 0.05})
        if self.protocol != "promotion":
            folds = tuple(
                MappingProxyType(
                    {
                        "id": _nonblank(fold["id"], "fold id", 64),  # type: ignore[arg-type]
                        "kind": fold["kind"],
                        "start_session": date.fromisoformat(
                            fold["start_session"]  # type: ignore[arg-type]
                        ).isoformat(),
                        "end_session": date.fromisoformat(
                            fold["end_session"]  # type: ignore[arg-type]
                        ).isoformat(),
                        "coverage": float(fold["coverage"]),  # type: ignore[arg-type]
                    }
                )
                for fold in folds
            )
        metrics = MappingProxyType(
            {
                key: (
                    int(value) if key == "portfolio_valid" else float(value)  # type: ignore[arg-type]
                )
                for key, value in metrics.items()
            }
        )
        object.__setattr__(self, "execution_protocol_json", execution)
        object.__setattr__(self, "folds_json", folds)
        object.__setattr__(self, "costs_json", costs)
        object.__setattr__(self, "capacity_json", capacity)
        object.__setattr__(self, "metrics_json", metrics)
        checksum = _checksum(self.checksum, "scenario checksum")
        if checksum != canonical_checksum(_scenario_payload(self)):
            raise ValueError("scenario checksum must be canonical")
        object.__setattr__(self, "checksum", checksum)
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
        detail_schema = _REJECTION_SCHEMAS.get(self.reason_code)
        if detail_schema is None:
            raise ValueError("rejection reason code is invalid")
        _validate_exact_keys(details, detail_schema, "rejection details")
        if self.reason_code == "adv_participation_exceeded":
            maximum = _bounded_ratio(details["maximum_adv_participation"], "maximum ADV")
            requested = _finite(
                details["requested_adv_participation"],
                "requested ADV",  # type: ignore[arg-type]
            )
            if requested <= maximum:
                raise ValueError("rejection details do not exceed the ADV limit")
        elif self.reason_code == "insufficient_cash":
            available = _finite(details["available_cash"], "available cash")  # type: ignore[arg-type]
            required = _finite(details["required_cash"], "required cash")  # type: ignore[arg-type]
            if available < 0 or required <= available:
                raise ValueError("rejection details do not show insufficient cash")
        elif self.reason_code == "missing_execution_price":
            if details["price_field"] not in {"open", "vwap"}:
                raise ValueError("rejection details price field is invalid")
        elif self.reason_code == "invalid_order":
            _nonblank(details["validation_code"], "validation code", 64)  # type: ignore[arg-type]
        else:
            _finite(details["requested_shares"], "requested shares")  # type: ignore[arg-type]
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
class StrategyBacktestTrialRecord:
    sequence: int
    id: str
    run_id: str | None
    strategy_version_id: str
    formal_strategy_version_id: str
    active_strategy_event_id: str
    active_strategy_lock_version: int
    context_snapshot_id: str
    protocol: str
    semantic_checksum: str
    strategy_content_checksum: str
    formal_strategy_content_checksum: str
    context_checksum: str
    input_checksum: str
    evidence_checksum: str
    formal_evidence_checksum: str
    reservation_checksum: str
    created_at: datetime

    def __post_init__(self) -> None:
        _integer(self.sequence, "strategy trial sequence", minimum=1)
        for field in (
            "id",
            "strategy_version_id",
            "formal_strategy_version_id",
            "active_strategy_event_id",
            "context_snapshot_id",
        ):
            _nonblank(getattr(self, field), field.replace("_", " "), 64)
        if self.run_id is not None:
            _nonblank(self.run_id, "strategy trial run id", 64)
        _integer(
            self.active_strategy_lock_version,
            "active strategy lock version",
            minimum=1,
        )
        if self.protocol != "promotion":
            raise ValueError("strategy trial protocol must be promotion")
        for field in (
            "semantic_checksum",
            "strategy_content_checksum",
            "formal_strategy_content_checksum",
            "context_checksum",
            "input_checksum",
            "evidence_checksum",
            "formal_evidence_checksum",
            "reservation_checksum",
        ):
            _checksum(getattr(self, field), field.replace("_", " "))
        object.__setattr__(self, "created_at", _aware(self.created_at, "created_at"))


@dataclass(frozen=True, slots=True)
class StrategyBacktestTrialCompletionRecord:
    trial_id: str
    status: str
    reason_code: str | None
    scenario_results_checksum: str
    gates_checksum: str
    strategy_content_checksum: str
    context_checksum: str
    input_checksum: str
    evidence_checksum: str
    formal_evidence_checksum: str
    dsr_evidence: StrategyDsrEvidence
    completion_checksum: str
    completed_at: datetime

    def __post_init__(self) -> None:
        _nonblank(self.trial_id, "strategy trial id", 64)
        if self.status not in {"completed", "failed", "unavailable", "abandoned"}:
            raise ValueError("strategy trial completion status is invalid")
        if self.reason_code not in {
            None,
            "mandatory_scenario_unavailable",
            "mandatory_metric_unavailable",
            "final_authority_changed",
            "execution_failed",
            "abandoned",
        }:
            raise ValueError("strategy trial completion reason is invalid")
        if (self.status == "completed") != (self.reason_code is None):
            raise ValueError("strategy trial completion reason disagrees with status")
        for field in (
            "scenario_results_checksum",
            "gates_checksum",
            "strategy_content_checksum",
            "context_checksum",
            "input_checksum",
            "evidence_checksum",
            "formal_evidence_checksum",
            "completion_checksum",
        ):
            _checksum(getattr(self, field), field.replace("_", " "))
        if not isinstance(self.dsr_evidence, StrategyDsrEvidence):
            raise ValueError("strategy DSR evidence is invalid")
        self.dsr_evidence.__post_init__()
        object.__setattr__(self, "completed_at", _aware(self.completed_at, "completed_at"))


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
        if actor_type not in _ACTOR_TYPES:
            raise ValueError("strategy event actor type is invalid")
        actor_id = None if self.actor_id is None else _safe_text(self.actor_id, "actor id", 128)
        payload = _freeze_mapping(self.payload_json, "event payload")
        payload_schemas = {
            "created": frozenset(),
            "validation_started": frozenset({"evaluation_id"}),
            "validation_failed": frozenset({"failure"}),
            "shadow_started": frozenset({"snapshot_id"}),
            "paper_ready": frozenset({"evidence_checksum"}),
            "activation_requested": frozenset(),
            "activated": frozenset(
                {"activation_id", "effective_snapshot_id", "effective_signal_batch_id"}
            ),
            "superseded": frozenset({"activation_id"}),
            "rejected": frozenset({"failure"}),
            "rollback_requested": frozenset({"rollback_of_activation_id"}),
            "reactivated": frozenset(
                {"activation_id", "effective_snapshot_id", "effective_signal_batch_id"}
            ),
        }
        _validate_exact_keys(payload, payload_schemas[self.event_type], "strategy event payload")
        for key in (
            "evaluation_id",
            "snapshot_id",
            "activation_id",
            "rollback_of_activation_id",
        ):
            if key in payload:
                _nonblank(payload[key], key.replace("_", " "), 64)  # type: ignore[arg-type]
        for key in ("effective_snapshot_id", "effective_signal_batch_id"):
            if payload.get(key) is not None:
                _nonblank(payload[key], key.replace("_", " "), 64)  # type: ignore[arg-type]
        if "evidence_checksum" in payload:
            _checksum(payload["evidence_checksum"], "evidence checksum")  # type: ignore[arg-type]
        if "failure" in payload and _safe_failure(payload["failure"]) is None:
            raise ValueError("strategy event failure payload is invalid")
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
    schema_version: int = 1
    portfolio_id: str | None = None
    portfolio_checksum: str | None = None
    capital_evidence_checksum: str | None = None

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
        schema_version = _integer(self.schema_version, "decision schema version", minimum=1)
        if schema_version not in {1, 2}:
            raise ValueError("decision schema version is invalid")
        object.__setattr__(self, "schema_version", schema_version)
        decision = _freeze_mapping(self.decision_json, "today decision")
        if schema_version == 1:
            if any(
                value is not None
                for value in (
                    self.portfolio_id,
                    self.portfolio_checksum,
                    self.capital_evidence_checksum,
                )
            ):
                raise ValueError("v1 today decision cannot contain v2 identity")
            _validate_exact_keys(
                decision, frozenset({"actions", "manual_execution"}), "today decision"
            )
            if decision["manual_execution"] is not True:
                raise ValueError("today decision manual_execution must be true")
            actions = decision["actions"]
            if not isinstance(actions, tuple) or len(actions) > 1000:
                raise ValueError("today decision actions must be a list")
            normalized = MappingProxyType(
                {
                    "actions": tuple(_validate_today_action(item) for item in actions),
                    "manual_execution": True,
                }
            )
        else:
            portfolio_id = _nonblank(self.portfolio_id, "portfolio id", 64)  # type: ignore[arg-type]
            portfolio_checksum = _checksum(
                self.portfolio_checksum,
                "portfolio checksum",  # type: ignore[arg-type]
            )
            capital_checksum = _checksum(
                self.capital_evidence_checksum,
                "capital evidence checksum",  # type: ignore[arg-type]
            )
            object.__setattr__(self, "portfolio_id", portfolio_id)
            object.__setattr__(self, "portfolio_checksum", portfolio_checksum)
            object.__setattr__(self, "capital_evidence_checksum", capital_checksum)
            _validate_exact_keys(
                decision,
                frozenset(
                    {
                        "schema_version",
                        "portfolio_summary",
                        "rebalance",
                        "actions",
                        "manual_execution",
                    }
                ),
                "today decision v2",
            )
            if decision["schema_version"] != 2 or isinstance(decision["schema_version"], bool):
                raise ValueError("today decision v2 schema marker is invalid")
            if decision["manual_execution"] is not True:
                raise ValueError("today decision manual_execution must be true")
            actions = decision["actions"]
            if not isinstance(actions, tuple) or len(actions) > 1000:
                raise ValueError("today decision actions must be a list")
            normalized_actions = tuple(
                _validate_v2_action(
                    item,
                    snapshot_id=self.snapshot_id,
                    strategy_version_id=self.strategy_version_id,
                    capital_evidence_checksum=capital_checksum,
                    session=self.session,
                )
                for item in actions
            )
            tickers = [str(action["ticker"]) for action in normalized_actions]
            if len(tickers) != len(set(tickers)):
                raise ValueError("today decision action tickers must be unique")
            normalized = MappingProxyType(
                {
                    "schema_version": 2,
                    "portfolio_summary": _validate_v2_portfolio_summary(
                        decision["portfolio_summary"], portfolio_id=portfolio_id
                    ),
                    "rebalance": _validate_v2_rebalance(
                        decision["rebalance"], session=self.session
                    ),
                    "actions": normalized_actions,
                    "manual_execution": True,
                }
            )
        object.__setattr__(self, "decision_json", normalized)
        checksum = _checksum(self.checksum, "decision checksum")
        if checksum != canonical_checksum(_decision_payload(self)):
            raise ValueError("decision checksum must be canonical")
        object.__setattr__(self, "checksum", checksum)
        object.__setattr__(self, "created_at", _aware(self.created_at, "created_at"))


def _encode_cursor(kind: str, created_at: datetime, record_id: str) -> str:
    if kind not in _CURSOR_KINDS:
        raise ValueError("cursor kind is invalid")
    payload = {
        "v": _CURSOR_VERSION,
        "kind": kind,
        "created_at": _aware(created_at, "cursor created_at").isoformat().replace("+00:00", "Z"),
        "id": _nonblank(record_id, "cursor id", 64),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(cursor: str | None, kind: str) -> tuple[datetime, str] | None:
    if cursor is None:
        return None
    if kind not in _CURSOR_KINDS:
        raise ValueError("cursor kind is invalid")
    if type(cursor) is not str or not cursor or len(cursor) > _MAX_CURSOR_LENGTH or "=" in cursor:
        raise ValueError("cursor is malformed")
    try:
        raw = base64.b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True)
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError
        _validate_exact_keys(value, frozenset({"v", "kind", "created_at", "id"}), "cursor")
        if value["v"] != _CURSOR_VERSION or isinstance(value["v"], bool):
            raise ValueError
        if value["kind"] != kind:
            raise ValueError
        created_raw = value["created_at"]
        record_id = value["id"]
        if type(created_raw) is not str or not created_raw.endswith("Z"):
            raise ValueError
        created_at = datetime.fromisoformat(created_raw[:-1] + "+00:00")
        record_id = _nonblank(record_id, "cursor id", 64)
        if _encode_cursor(kind, created_at, record_id) != cursor:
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


def _factor_content(record: FactorVersionRecord) -> tuple[object, ...]:
    return (
        record.id,
        record.name,
        record.family,
        record.source_dependencies_json,
        record.expression_json,
        record.observation_policy_json,
        record.expected_direction,
        record.primary_horizon,
        record.code_checksum,
        record.parent_factor_version_id,
    )


def _strategy_content(record: StrategyVersionRecord) -> tuple[object, ...]:
    return (
        record.id,
        record.parent_version_id,
        record.target_size,
        record.rebalance_rule,
        record.hard_risk_policy_id,
        record.content_checksum,
    )


def _event_semantics(record: StrategyVersionEventRecord) -> tuple[object, ...]:
    return (
        record.strategy_version_id,
        record.mode,
        record.event_type,
        record.actor_type,
        record.actor_id,
        record.payload_json,
    )


def _activation_semantics(record: StrategyActivationRecord) -> tuple[object, ...]:
    return (
        record.mode,
        record.strategy_version_id,
        record.replaced_strategy_version_id,
        record.request_event_id,
        record.approved_by,
        record.approved_at,
        record.evidence_checksum,
        record.effective_snapshot_id,
        record.effective_signal_batch_id,
        record.rollback_of_activation_id,
        record.state,
        record.warnings_json,
        record.note,
        record.safe_error_json,
        record.activated_at,
    )


def _rejection_semantics(record: BacktestRejectionRecord) -> tuple[object, ...]:
    return (
        record.signal_session,
        record.execution_session,
        record.ticker,
        record.action,
        record.requested_shares,
        record.reason_code,
        canonical_json(_thaw_json(record.details_json)),
    )


def _ordered_rejection_semantics(
    rejections: Sequence[BacktestRejectionRecord],
) -> tuple[tuple[object, ...], ...]:
    return tuple(sorted(_rejection_semantics(record) for record in rejections))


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


def _evaluation_from_row(row: FactorEvaluationORM, recipe: FactorRecipe) -> FactorEvaluationRecord:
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
        recipe=recipe,
    )


def _judge_output_with_artifacts(
    expected: FactorEvaluation,
    artifacts: Mapping[str, Mapping[str, object]],
) -> FactorEvaluation:
    """Bind storage-only artifacts without allowing changes to Judge evidence."""

    return FactorEvaluation.create(
        recipe=expected.recipe,
        id=expected.id,
        factor_version_id=expected.factor_version_id,
        context_snapshot_id=expected.context_snapshot_id,
        data_manifest_checksum=expected.data_manifest_checksum,
        judge_policy_version=expected.judge_policy_version,
        metrics=expected.metrics,
        gates=expected.gates,
        artifacts=artifacts,
        verdict=expected.verdict,
        created_at=expected.created_at,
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
    def __init__(self, session: Session, token: _UnitOfWorkToken) -> None:
        self.session = session
        self.token = token

    def judge_evidence_provider(self) -> object:
        self.token.assert_active()
        from us_stock_quant.infrastructure.judge_evidence import RepositoryJudgeEvidenceProvider

        return RepositoryJudgeEvidenceProvider(self)

    @classmethod
    def complete_issued_judge_failure_in_session(
        cls,
        session: Session,
        attempt_id: str,
        *,
        terminal_state: str,
        safe_error_code: str,
        completed_at: datetime,
    ) -> JudgeAttemptFailureRecord:
        if terminal_state not in {"cancelled", "failed"}:
            raise ValueError("Judge failure terminal state is invalid")
        if safe_error_code not in {
            "run_cancelled",
            "judge_panel_failed",
            "judge_execution_failed",
            "judge_artifact_failed",
            "judge_serialization_failed",
        }:
            raise ValueError("Judge failure safe error code is invalid")
        attempt = session.get(FactorJudgeAttemptORM, attempt_id)
        if attempt is None:
            raise ValueError("Judge failure requires a repository-issued attempt")
        repository = cls.__new__(cls)
        repository.session = session
        repository._validate_attempt_row(session, attempt)
        if session.get(FactorJudgeAttemptCompletionORM, attempt_id) is not None:
            raise ValueError("completed Judge attempt cannot also fail")
        payload = {
            "authority": "northstar-factor-judge-failure-v1",
            "attempt_id": attempt.id,
            "reservation_checksum": attempt.reservation_checksum,
            "terminal_state": terminal_state,
            "safe_error_code": safe_error_code,
        }
        checksum = canonical_checksum(payload)
        existing = session.get(FactorJudgeAttemptFailureORM, attempt_id)
        if existing is None:
            existing = FactorJudgeAttemptFailureORM(
                attempt_id=attempt.id,
                terminal_state=terminal_state,
                safe_error_code=safe_error_code,
                failure_checksum=checksum,
                completed_at=_aware(completed_at, "Judge failure completed_at"),
            )
            session.add(existing)
            session.flush()
        elif (
            existing.terminal_state != terminal_state
            or existing.safe_error_code != safe_error_code
            or existing.failure_checksum != checksum
        ):
            raise ValueError("immutable Judge failure conflict")
        return JudgeAttemptFailureRecord(
            attempt.id,
            attempt.sequence,
            existing.terminal_state,
            existing.safe_error_code,
            existing.failure_checksum,
            attempt.penalty_floor,
            attempt.dispersion_floor,
            _from_db_time(existing.completed_at),
        )

    def get_judge_failure(self, attempt_id: str) -> JudgeAttemptFailureRecord | None:
        self.token.assert_active()
        failure = self.session.get(FactorJudgeAttemptFailureORM, attempt_id)
        if failure is None:
            return None
        return self.complete_issued_judge_failure_in_session(
            self.session,
            attempt_id,
            terminal_state=failure.terminal_state,
            safe_error_code=failure.safe_error_code,
            completed_at=failure.completed_at,
        )

    @staticmethod
    def _agent_trial_id(run_id: str, context_snapshot_id: str, sequence: int) -> str:
        return canonical_checksum(
            {
                "authority": "northstar-agent-trial-v1",
                "run_id": run_id,
                "context_snapshot_id": context_snapshot_id,
                "sequence": sequence,
            }
        )

    @classmethod
    def _agent_trials(
        cls, session: Session, context_snapshot_id: str
    ) -> tuple[_AgentTrialEvidence, ...]:
        attempts = session.scalars(
            select(AgentTrialAttemptORM)
            .where(AgentTrialAttemptORM.context_snapshot_id == context_snapshot_id)
            .order_by(AgentTrialAttemptORM.sequence)
        ).all()
        result: list[_AgentTrialEvidence] = []
        for expected_sequence, attempt in enumerate(attempts, start=1):
            proposal = session.get(AgentTrialProposalORM, attempt.id)
            completion = session.get(AgentTrialAttemptCompletionORM, attempt.id)
            reservation_payload = {
                "authority": "northstar-agent-trial-v1",
                "attempt_id": attempt.id,
                "run_id": attempt.run_id,
                "context_snapshot_id": attempt.context_snapshot_id,
                "sequence": attempt.sequence,
            }
            if (
                attempt.sequence != expected_sequence
                or attempt.id
                != cls._agent_trial_id(
                    attempt.run_id, attempt.context_snapshot_id, attempt.sequence
                )
                or attempt.reservation_checksum != canonical_checksum(reservation_payload)
                or completion is None
            ):
                raise ValueError("persisted Agent trial authority is incomplete")
            proposal_checksum = None
            if proposal is not None:
                proposal_checksum = canonical_checksum(proposal.proposal_json)
                if proposal.proposal_checksum != proposal_checksum:
                    raise ValueError("persisted Agent trial proposal is invalid")
            if (
                completion.verdict not in {"KEEP", "REVERT", "CRASH", "FAILED", "INVALID"}
                or (completion.verdict in {"KEEP", "REVERT", "CRASH"})
                != (completion.safe_error_code is None)
                or (completion.verdict in {"KEEP", "REVERT", "CRASH"} and proposal is None)
            ):
                raise ValueError("persisted Agent trial completion is invalid")
            evaluation_checksum = canonical_checksum(
                {
                    "attempt_id": attempt.id,
                    "proposal_checksum": proposal_checksum,
                    "verdict": completion.verdict,
                    "safe_error_code": completion.safe_error_code,
                }
            )
            completion_checksum = canonical_checksum(
                {
                    "authority": "northstar-agent-trial-completion-v1",
                    "attempt_id": attempt.id,
                    "reservation_checksum": attempt.reservation_checksum,
                    "sequence": attempt.sequence,
                    "proposal_checksum": proposal_checksum,
                    "verdict": completion.verdict,
                    "safe_error_code": completion.safe_error_code,
                    "evaluation_checksum": evaluation_checksum,
                }
            )
            if (
                completion.evaluation_checksum != evaluation_checksum
                or completion.completion_checksum != completion_checksum
            ):
                raise ValueError("persisted Agent trial completion checksum is invalid")
            result.append(
                _AgentTrialEvidence(
                    attempt.id,
                    attempt.sequence,
                    evaluation_checksum,
                    completion_checksum,
                )
            )
        return tuple(result)

    @classmethod
    def _initial_factor_attempt_parent(
        cls,
        session: Session,
        context_snapshot_id: str,
        context_checksum: str,
    ) -> str:
        agent_trials = cls._agent_trials(session, context_snapshot_id)
        if not agent_trials:
            return cls._initial_authority_lineage(context_snapshot_id, context_checksum)
        return canonical_checksum(
            {
                "authority": "factor-judge-agent-trial-lineage-v1",
                "context_snapshot_id": context_snapshot_id,
                "context_checksum": context_checksum,
                "agent_trial_completions": [item.completion_checksum for item in agent_trials],
            }
        )

    @staticmethod
    def _walk_judge_attempt_lineage(
        attempts: Sequence[object],
        validate: Callable[[object | None, object], object],
        *,
        first_sequence: int = 1,
    ) -> dict[str, object]:
        """Validate an ordered lineage once, from its root to its target."""

        result: dict[str, object] = {}
        previous: object | None = None
        for expected_sequence, attempt in enumerate(attempts, start=first_sequence):
            if getattr(attempt, "sequence", None) != expected_sequence:
                raise ValueError("persisted Judge attempt lineage is not contiguous")
            attempt_id = getattr(attempt, "id", None)
            if not isinstance(attempt_id, str) or not attempt_id:
                raise ValueError("persisted Judge attempt lineage identity is invalid")
            result[attempt_id] = validate(previous, attempt)
            previous = attempt
        return result

    @staticmethod
    def _judge_attempt_id(idempotency_key: str, sequence: int) -> str:
        return canonical_checksum(
            {
                "authority": "factor-repository-judge-attempt-v2",
                "idempotency_key": idempotency_key,
                "sequence": sequence,
            }
        )

    @staticmethod
    def _initial_authority_lineage(context_snapshot_id: str, context_checksum: str) -> str:
        return canonical_checksum(
            {
                "authority": "factor-judge-attempt-lineage-v2",
                "context_snapshot_id": context_snapshot_id,
                "context_checksum": context_checksum,
            }
        )

    @staticmethod
    def _panel_frame_json(frame: object) -> dict[str, object]:
        import numpy as np
        import pandas as pd

        def scalar(value: object) -> object:
            missing = pd.isna(value)
            if isinstance(missing, (bool, np.bool_)) and missing:
                return None
            if isinstance(value, pd.Timestamp):
                value = value.to_pydatetime()
            if isinstance(value, datetime):
                return {"type": "datetime", "value": value.isoformat()}
            if isinstance(value, date):
                return {"type": "date", "value": value.isoformat()}
            if isinstance(value, np.generic):
                return scalar(value.item())
            return value

        return {
            "columns": list(frame.columns),  # type: ignore[attr-defined]
            "dtypes": [str(dtype) for dtype in frame.dtypes],  # type: ignore[attr-defined]
            "rows": [
                [scalar(value) for value in row]
                for row in frame.itertuples(index=False, name=None)  # type: ignore[attr-defined]
            ],
        }

    @staticmethod
    def _panel_frame_from_json(value: object) -> object:
        import pandas as pd

        if not isinstance(value, Mapping) or set(value) != {"columns", "dtypes", "rows"}:
            raise ValueError("persisted Judge panel frame is invalid")
        columns = value["columns"]
        dtypes = value["dtypes"]
        rows = value["rows"]
        if (
            not isinstance(columns, list)
            or not all(type(column) is str and column for column in columns)
            or len(set(columns)) != len(columns)
            or not isinstance(dtypes, list)
            or not all(type(dtype) is str and dtype for dtype in dtypes)
            or len(dtypes) != len(columns)
            or not isinstance(rows, list)
            or any(not isinstance(row, list) or len(row) != len(columns) for row in rows)
        ):
            raise ValueError("persisted Judge panel frame is invalid")

        def scalar(item: object) -> object:
            if isinstance(item, Mapping):
                if set(item) != {"type", "value"} or item["type"] not in {
                    "date",
                    "datetime",
                }:
                    raise ValueError("persisted Judge panel scalar is invalid")
                if type(item["value"]) is not str:
                    raise ValueError("persisted Judge panel scalar is invalid")
                return (
                    date.fromisoformat(item["value"])
                    if item["type"] == "date"
                    else datetime.fromisoformat(item["value"])
                )
            if item is not None and type(item) not in {str, int, float, bool}:
                raise ValueError("persisted Judge panel scalar is invalid")
            return item

        decoded = [[scalar(item) for item in row] for row in rows]
        frame = pd.DataFrame(decoded, columns=columns)
        try:
            for column, dtype in zip(columns, dtypes, strict=True):
                frame[column] = pd.Series(frame[column].tolist(), dtype=dtype)
        except (TypeError, ValueError) as error:
            raise ValueError("persisted Judge panel dtype is invalid") from error
        return frame

    @classmethod
    def _panel_evidence(cls, panel: object) -> dict[str, object]:
        coverage = panel.coverage  # type: ignore[attr-defined]
        return {
            "factor_version_id": panel.factor_version_id,  # type: ignore[attr-defined]
            "context_snapshot_id": panel.context_snapshot_id,  # type: ignore[attr-defined]
            "features": cls._panel_frame_json(panel.features),  # type: ignore[attr-defined]
            "forward_returns": cls._panel_frame_json(panel.forward_returns),  # type: ignore[attr-defined]
            "universe": cls._panel_frame_json(panel.universe),  # type: ignore[attr-defined]
            "coverage": {
                "applicable_sources": list(coverage.applicable_sources),
                "price_market_sessions": coverage.price_market_sessions,
                "sec_quarters": coverage.sec_quarters,
                "news_sessions": coverage.news_sessions,
                "news_clusters": coverage.news_clusters,
                "median_coverage": coverage.median_coverage,
                "fold_coverages": list(coverage.fold_coverages),
                "minimum_fold_coverage": coverage.minimum_fold_coverage,
                "source_qualified": dict(coverage.source_qualified),
                "missing_by_feature": dict(coverage.missing_by_feature),
                "qualified": coverage.qualified,
            },
            "manifest_checksum": panel.manifest_checksum,  # type: ignore[attr-defined]
            "development_sessions": [
                value.isoformat()
                for value in panel.development_sessions  # type: ignore[attr-defined]
            ],
            "holdout_sessions": [
                value.isoformat()
                for value in panel.holdout_sessions  # type: ignore[attr-defined]
            ],
            "factor_to_strategy_embargo_sessions": [
                value.isoformat()
                for value in panel.factor_to_strategy_embargo_sessions  # type: ignore[attr-defined]
            ],
            "strategy_holdout_sessions": [
                value.isoformat()
                for value in panel.strategy_holdout_sessions  # type: ignore[attr-defined]
            ],
            "manifest": _thaw_json(panel.manifest),  # type: ignore[attr-defined]
        }

    @classmethod
    def _panel_from_evidence(cls, value: object, checksum: str) -> object:
        from us_stock_quant.application.point_in_time import CoverageReport, ResearchPanel

        legacy_keys = {
            "factor_version_id",
            "context_snapshot_id",
            "features",
            "forward_returns",
            "universe",
            "coverage",
            "manifest_checksum",
            "development_sessions",
            "holdout_sessions",
            "manifest",
        }
        three_layer_keys = legacy_keys | {
            "factor_to_strategy_embargo_sessions",
            "strategy_holdout_sessions",
        }
        if (
            not isinstance(value, Mapping)
            or frozenset(value) not in {frozenset(legacy_keys), frozenset(three_layer_keys)}
            or canonical_checksum(value) != checksum
        ):
            raise ValueError("persisted Judge panel evidence is invalid")
        coverage = value["coverage"]
        coverage_keys = {
            "applicable_sources",
            "price_market_sessions",
            "sec_quarters",
            "news_sessions",
            "news_clusters",
            "median_coverage",
            "fold_coverages",
            "minimum_fold_coverage",
            "source_qualified",
            "missing_by_feature",
            "qualified",
        }
        if not isinstance(coverage, Mapping) or set(coverage) != coverage_keys:
            raise ValueError("persisted Judge panel coverage is invalid")
        try:
            report = CoverageReport(
                applicable_sources=tuple(coverage["applicable_sources"]),
                price_market_sessions=coverage["price_market_sessions"],
                sec_quarters=coverage["sec_quarters"],
                news_sessions=coverage["news_sessions"],
                news_clusters=coverage["news_clusters"],
                median_coverage=coverage["median_coverage"],
                fold_coverages=tuple(coverage["fold_coverages"]),
                minimum_fold_coverage=coverage["minimum_fold_coverage"],
                source_qualified=coverage["source_qualified"],
                missing_by_feature=coverage["missing_by_feature"],
                qualified=coverage["qualified"],
            )
            development = tuple(date.fromisoformat(item) for item in value["development_sessions"])
            holdout = tuple(date.fromisoformat(item) for item in value["holdout_sessions"])
            embargo = tuple(
                date.fromisoformat(item)
                for item in value.get("factor_to_strategy_embargo_sessions", ())
            )
            strategy_holdout = tuple(
                date.fromisoformat(item) for item in value.get("strategy_holdout_sessions", ())
            )
            panel = ResearchPanel(
                factor_version_id=value["factor_version_id"],
                context_snapshot_id=value["context_snapshot_id"],
                features=cls._panel_frame_from_json(value["features"]),
                forward_returns=cls._panel_frame_from_json(value["forward_returns"]),
                universe=cls._panel_frame_from_json(value["universe"]),
                coverage=report,
                manifest_checksum=value["manifest_checksum"],
                development_sessions=development,
                holdout_sessions=holdout,
                factor_to_strategy_embargo_sessions=embargo,
                strategy_holdout_sessions=strategy_holdout,
                manifest=value["manifest"],
            )
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError("persisted Judge panel evidence is invalid") from error
        return panel

    @staticmethod
    def _existing_registry_json(registry: object) -> dict[str, object]:
        return {
            "full_key_grid": [
                [session.isoformat(), ticker]
                for session, ticker in registry.full_key_grid  # type: ignore[attr-defined]
            ],
            "factors": [
                {
                    "factor_version_id": factor.factor_version_id,
                    "direction": factor.direction,
                    "weight": factor.weight,
                    "aligned_values": [
                        [session.isoformat(), ticker, value]
                        for session, ticker, value in factor.aligned_values
                    ],
                    "aligned_series_checksum": factor.aligned_series_checksum,
                }
                for factor in registry.factors  # type: ignore[attr-defined]
            ],
        }

    @staticmethod
    def _existing_registry_from_json(value: object, checksum: str) -> object:
        from us_stock_quant.domain.factor_judge import (
            ExistingFactorEvidence,
            ExistingFactorRegistryEvidence,
        )

        if not isinstance(value, Mapping) or set(value) != {"full_key_grid", "factors"}:
            raise ValueError("persisted existing factor registry is invalid")
        raw_keys = value["full_key_grid"]
        raw_factors = value["factors"]
        if not isinstance(raw_keys, list) or not isinstance(raw_factors, list):
            raise ValueError("persisted existing factor registry is invalid")
        keys = tuple((date.fromisoformat(item[0]), item[1]) for item in raw_keys)
        factors = tuple(
            ExistingFactorEvidence(
                factor_version_id=item["factor_version_id"],
                direction=item["direction"],
                weight=item["weight"],
                aligned_values=tuple(
                    (date.fromisoformat(row[0]), row[1], row[2]) for row in item["aligned_values"]
                ),
                aligned_series_checksum=item["aligned_series_checksum"],
            )
            for item in raw_factors
        )
        return ExistingFactorRegistryEvidence(keys, factors, checksum)

    @staticmethod
    def _trial_registry_json(registry: object) -> list[dict[str, object]]:
        return [
            {
                "trial_id": trial.trial_id,
                "sequence": trial.sequence,
                "state": trial.state,
                "oos_sharpe": trial.oos_sharpe,
                "evaluation_checksum": trial.evaluation_checksum,
            }
            for trial in registry.trials  # type: ignore[attr-defined]
        ]

    @staticmethod
    def _trial_registry_from_json(value: object, checksum: str) -> object:
        from us_stock_quant.domain.factor_judge import TrialEvidence, TrialRegistryEvidence

        if not isinstance(value, list):
            raise ValueError("persisted completed trial registry is invalid")
        trials = tuple(
            TrialEvidence(
                trial_id=item["trial_id"],
                sequence=item["sequence"],
                state=item["state"],
                oos_sharpe=item["oos_sharpe"],
                evaluation_checksum=item["evaluation_checksum"],
            )
            for item in value
        )
        return TrialRegistryEvidence(trials, checksum)

    def _validate_attempt_envelope(
        self,
        session: Session,
        previous: FactorJudgeAttemptORM | None,
        row: FactorJudgeAttemptORM,
        *,
        materialize_snapshot: bool,
    ) -> object:
        from us_stock_quant.domain.factor_judge import (
            _initial_registry_checksum,
            _make_judge_registry_snapshot,
        )

        factor_row = session.get(FactorVersionORM, row.factor_version_id)
        context_row = session.get(ResearchContextSnapshotORM, row.context_snapshot_id)
        if factor_row is None or context_row is None:
            raise ValueError("persisted Judge attempt lost its factor or context authority")
        recipe = _factor_version_from_row(factor_row).to_domain().recipe
        panel_manifest = row.panel_manifest_json
        panel = self._panel_from_evidence(row.panel_evidence_json, row.panel_evidence_checksum)
        policy_checksum = canonical_checksum(asdict(FACTOR_PROMOTION_V1))
        context_manifest_checksum = canonical_checksum(context_row.manifest_json)
        idempotency_key = canonical_checksum(
            {
                "context_snapshot_id": row.context_snapshot_id,
                "factor_version_id": row.factor_version_id,
                "panel_manifest_checksum": row.panel_manifest_checksum,
                "panel_evidence_checksum": row.panel_evidence_checksum,
                "factor_recipe_checksum": canonical_factor_id(recipe),
                "factor_code_checksum": factor_row.code_checksum,
                "judge_policy_version": FACTOR_PROMOTION_V1.version,
                "judge_policy_checksum": policy_checksum,
                "context_checksum": context_row.checksum,
                "context_manifest_checksum": context_manifest_checksum,
            }
        )
        parent_checksum = (
            self._initial_factor_attempt_parent(
                session, row.context_snapshot_id, context_row.checksum
            )
            if previous is None
            else previous.reservation_checksum
        )
        if (
            parent_checksum is None
            or row.idempotency_key != idempotency_key
            or row.id != self._judge_attempt_id(idempotency_key, row.sequence)
            or canonical_checksum(panel_manifest) != row.panel_manifest_checksum
            or panel.manifest != panel_manifest  # type: ignore[attr-defined]
            or panel.manifest_checksum != row.panel_manifest_checksum  # type: ignore[attr-defined]
            or panel.factor_version_id != row.factor_version_id  # type: ignore[attr-defined]
            or panel.context_snapshot_id != row.context_snapshot_id  # type: ignore[attr-defined]
            or panel_manifest.get("context_snapshot_id") != row.context_snapshot_id
            or panel_manifest.get("factor_version_id") != row.factor_version_id
            or panel_manifest.get("context_checksum") != context_row.checksum
            or row.factor_recipe_checksum != canonical_factor_id(recipe)
            or row.factor_code_checksum != factor_row.code_checksum
            or row.judge_policy_version != FACTOR_PROMOTION_V1.version
            or row.judge_policy_checksum != policy_checksum
            or row.context_checksum != context_row.checksum
            or row.context_manifest_checksum != context_manifest_checksum
            or row.authority_parent_checksum != parent_checksum
            or not math.isfinite(row.penalty_floor)
            or not math.isfinite(row.dispersion_floor)
            or row.penalty_floor < 0
            or (
                row.sequence > 1
                and row.penalty_floor < FACTOR_PROMOTION_V1.dsr_annualized_sharpe_penalty_floor
            )
            or row.dispersion_floor < FACTOR_PROMOTION_V1.dsr_annualized_sharpe_dispersion_floor
            or (
                previous is not None
                and (
                    row.penalty_floor < previous.penalty_floor
                    or row.dispersion_floor < previous.dispersion_floor
                )
            )
        ):
            raise ValueError("persisted Judge attempt authority is invalid")
        if not materialize_snapshot:
            raw_existing = row.existing_factors_json
            if not isinstance(raw_existing, Mapping) or set(raw_existing) != {
                "full_key_grid",
                "factors",
            }:
                raise ValueError("persisted existing factor registry is invalid")
            raw_keys = raw_existing["full_key_grid"]
            if not isinstance(raw_keys, list):
                raise ValueError("persisted existing factor registry is invalid")
            try:
                full_key_grid = tuple(
                    (date.fromisoformat(item[0]), item[1])
                    for item in raw_keys
                    if isinstance(item, list) and len(item) == 2
                )
            except (TypeError, ValueError) as error:
                raise ValueError("persisted existing factor registry is invalid") from error
            if len(full_key_grid) != len(raw_keys):
                raise ValueError("persisted existing factor registry is invalid")
            initial = _initial_registry_checksum(full_key_grid)
            context_registry = canonical_checksum(
                {
                    "initial_registry_checksum": initial,
                    "existing_factor_registry_checksum": row.existing_factor_registry_checksum,
                    "completed_trial_registry_checksum": row.completed_trial_registry_checksum,
                    "current_attempt_id": row.id,
                    "current_attempt_sequence": row.sequence,
                    "data_manifest_checksum": row.panel_manifest_checksum,
                    "panel_evidence_checksum": row.panel_evidence_checksum,
                    "factor_recipe_checksum": row.factor_recipe_checksum,
                    "judge_policy_version": row.judge_policy_version,
                    "judge_policy_checksum": row.judge_policy_checksum,
                    "context_checksum": row.context_checksum,
                    "context_manifest_checksum": row.context_manifest_checksum,
                    "authority_lineage_checksum": row.authority_parent_checksum,
                }
            )
            snapshot_checksum = canonical_checksum(
                {
                    "context_snapshot_id": row.context_snapshot_id,
                    "factor_version_id": row.factor_version_id,
                    "context_registry_checksum": context_registry,
                    "penalty_floor": float(row.penalty_floor),
                    "dispersion_floor": float(row.dispersion_floor),
                    "data_manifest_checksum": row.panel_manifest_checksum,
                    "panel_evidence_checksum": row.panel_evidence_checksum,
                    "factor_recipe_checksum": row.factor_recipe_checksum,
                    "judge_policy_version": row.judge_policy_version,
                    "judge_policy_checksum": row.judge_policy_checksum,
                    "context_checksum": row.context_checksum,
                    "context_manifest_checksum": row.context_manifest_checksum,
                    "authority_lineage_checksum": row.authority_parent_checksum,
                }
            )
            if snapshot_checksum != row.reservation_checksum:
                raise ValueError("persisted Judge attempt checksum is invalid")
            return _JudgeAttemptAuthority(snapshot_checksum, initial, context_registry)
        existing = self._existing_registry_from_json(
            row.existing_factors_json, row.existing_factor_registry_checksum
        )
        trials = self._trial_registry_from_json(
            row.completed_trials_json, row.completed_trial_registry_checksum
        )
        snapshot = _make_judge_registry_snapshot(
            context_snapshot_id=row.context_snapshot_id,
            factor_version_id=row.factor_version_id,
            existing_factors=existing,
            completed_trials=trials,
            current_attempt_id=row.id,
            current_attempt_sequence=row.sequence,
            penalty_floor=row.penalty_floor,
            dispersion_floor=row.dispersion_floor,
            data_manifest_checksum=row.panel_manifest_checksum,
            panel_evidence_checksum=row.panel_evidence_checksum,
            factor_recipe_checksum=row.factor_recipe_checksum,
            judge_policy_version=row.judge_policy_version,
            judge_policy_checksum=row.judge_policy_checksum,
            context_checksum=row.context_checksum,
            context_manifest_checksum=row.context_manifest_checksum,
            authority_lineage_checksum=row.authority_parent_checksum,
        )
        if snapshot.snapshot_checksum != row.reservation_checksum:
            raise ValueError("persisted Judge attempt checksum is invalid")
        return snapshot

    def _validate_attempt_row(self, session: Session, row: FactorJudgeAttemptORM) -> object:
        from us_stock_quant.domain.factor_judge import (
            ExistingFactorEvidence,
            ExistingFactorRegistryEvidence,
            TrialEvidence,
            TrialRegistryEvidence,
        )

        agent_trials = self._agent_trials(session, row.context_snapshot_id)
        attempts = session.scalars(
            select(FactorJudgeAttemptORM)
            .where(
                FactorJudgeAttemptORM.context_snapshot_id == row.context_snapshot_id,
                FactorJudgeAttemptORM.sequence <= row.sequence,
            )
            .order_by(FactorJudgeAttemptORM.sequence)
        ).all()
        if not attempts or attempts[-1].id != row.id:
            raise ValueError("persisted Judge attempt lineage target is invalid")
        snapshots = self._walk_judge_attempt_lineage(
            attempts,
            lambda previous, current: self._validate_attempt_envelope(
                session,
                previous,  # type: ignore[arg-type]
                current,  # type: ignore[arg-type]
                materialize_snapshot=current is row,
            ),
            first_sequence=len(agent_trials) + 1,
        )
        snapshot = snapshots[row.id]
        existing = snapshot.existing_factors  # type: ignore[attr-defined]
        trials = snapshot.completed_trials  # type: ignore[attr-defined]
        completed: list[
            tuple[
                FactorJudgeAttemptORM,
                FactorJudgeAttemptCompletionORM,
                FactorEvaluationRecord,
            ]
        ] = []
        for prior in attempts[:-1]:
            completion = session.get(FactorJudgeAttemptCompletionORM, prior.id)
            if completion is None:
                raise ValueError("persisted Judge attempt lineage contains an open prior attempt")
            completed.append(
                (
                    prior,
                    completion,
                    self._validate_completion_binding(
                        session,
                        prior,
                        completion,
                        snapshots[prior.id],
                        verify_output=False,
                    ),
                )
            )
        expected_trials = TrialRegistryEvidence.create(
            (
                *(
                    TrialEvidence.create(
                        trial_id=trial.id,
                        sequence=trial.sequence,
                        oos_sharpe=None,
                        evaluation_checksum=trial.evaluation_checksum,
                    )
                    for trial in agent_trials
                ),
                *(
                    TrialEvidence.create(
                        trial_id=prior.id,
                        sequence=prior.sequence,
                        oos_sharpe=completion.observed_oos_sharpe,
                        evaluation_checksum=record.checksum,
                    )
                    for prior, completion, record in completed
                ),
            )
        )
        expected_factors = []
        for _, completion, record in completed:
            if record.verdict != "qualified":
                continue
            values = tuple(
                (date.fromisoformat(item[0]), item[1], item[2])
                for item in completion.factor_values_json
            )
            if any(value is None for _, _, value in values):
                raise ValueError("qualified existing factor values are incomplete")
            if tuple((session_, ticker) for session_, ticker, _ in values) != (
                existing.full_key_grid
            ):
                raise ValueError("qualified existing factor values lack the exact common OOS grid")
            expected_factors.append(
                ExistingFactorEvidence.create(
                    factor_version_id=record.factor_version_id,
                    direction=record.recipe.expected_direction,
                    aligned_values=tuple(
                        (session_, ticker, float(value)) for session_, ticker, value in values
                    ),
                )
            )
        expected_factors.sort(key=lambda item: item.factor_version_id)
        expected_existing = ExistingFactorRegistryEvidence.create(
            existing.full_key_grid, tuple(expected_factors)
        )
        if trials != expected_trials or existing != expected_existing:
            raise ValueError("persisted Judge registries do not match prior durable evidence")
        return snapshot

    @staticmethod
    def _completion_factor_values(recipe: FactorRecipe, panel: object) -> list[list[object]]:
        from us_stock_quant.domain.factor_judge import (
            evaluate_expression,
            purged_walk_forward,
        )

        split = purged_walk_forward(
            panel.development_sessions,  # type: ignore[attr-defined]
            horizon=60,
            folds=5,
            purge=FACTOR_PROMOTION_V1.purge_sessions,
            embargo=FACTOR_PROMOTION_V1.embargo_sessions,
        )
        sessions = {session for fold in split for session in fold.validation}
        features = panel.features  # type: ignore[attr-defined]
        values = evaluate_expression(recipe.expression, features)
        scoped = features.loc[features["session"].isin(sessions), ["session", "ticker"]].copy()
        scoped["value"] = values.loc[scoped.index].to_numpy()
        result: list[list[object]] = []
        for session, ticker, value in scoped.sort_values(
            ["session", "ticker"], kind="stable"
        ).itertuples(index=False, name=None):
            numeric = float(value)
            result.append(
                [session.isoformat(), ticker, numeric if math.isfinite(numeric) else None]
            )
        return result

    def _validate_completion_row(
        self,
        session: Session,
        attempt: FactorJudgeAttemptORM,
        completion: FactorJudgeAttemptCompletionORM,
    ) -> FactorEvaluationRecord:
        snapshot = self._validate_attempt_row(session, attempt)
        return self._validate_completion_binding(
            session, attempt, completion, snapshot, verify_output=True
        )

    def _validate_completion_binding(
        self,
        session: Session,
        attempt: FactorJudgeAttemptORM,
        completion: FactorJudgeAttemptCompletionORM,
        snapshot: object,
        *,
        verify_output: bool,
    ) -> FactorEvaluationRecord:
        evaluation_row = session.get(FactorEvaluationORM, completion.evaluation_id)
        factor_row = session.get(FactorVersionORM, attempt.factor_version_id)
        if evaluation_row is None or factor_row is None:
            raise ValueError("Judge completion lost its persisted evaluation")
        recipe = _factor_version_from_row(factor_row).to_domain().recipe
        record = _evaluation_from_row(evaluation_row, recipe)
        expected_factor_values: list[list[object]] | None = None
        if verify_output:
            panel = self._panel_from_evidence(
                attempt.panel_evidence_json, attempt.panel_evidence_checksum
            )
            from us_stock_quant.domain.factor_judge import _evaluate_with_snapshot

            expected_evaluation = _evaluate_with_snapshot(recipe, panel, snapshot)  # type: ignore[arg-type]
            expected_with_artifacts = _judge_output_with_artifacts(
                expected_evaluation, record.artifacts_manifest_json
            )
            if record.to_domain() != expected_with_artifacts:
                raise ValueError("persisted evaluation conflicts with deterministic Judge output")
            expected_factor_values = self._completion_factor_values(recipe, panel)
        evidence = record.metrics_json["judge_evidence"]
        if not isinstance(evidence, Mapping):
            raise ValueError("persisted Judge completion evidence is invalid")
        holdout = evidence["holdout"]
        if not isinstance(holdout, Mapping):
            raise ValueError("persisted Judge holdout evidence is invalid")
        factor_values_checksum = canonical_checksum(
            {
                "factor_version_id": record.factor_version_id,
                "context_snapshot_id": record.context_snapshot_id,
                "panel_manifest_checksum": record.data_manifest_checksum,
                "values": completion.factor_values_json,
            }
        )
        metrics_checksum = canonical_checksum(_thaw_json(record.metrics_json))
        gates_checksum = canonical_checksum(_thaw_json(record.gates_json))
        completed_at = _from_db_time(completion.completed_at)
        payload = {
            "attempt_id": completion.attempt_id,
            "reservation_checksum": snapshot.snapshot_checksum,  # type: ignore[attr-defined]
            "evaluation_id": completion.evaluation_id,
            "evaluation_checksum": completion.evaluation_checksum,
            "observed_oos_sharpe": completion.observed_oos_sharpe,
            "metrics_checksum": completion.metrics_checksum,
            "gates_checksum": completion.gates_checksum,
            "holdout_checksum": completion.holdout_checksum,
            "factor_values_checksum": completion.factor_values_checksum,
            "completed_at": completed_at,
        }
        expected_authority = {
            "authority_snapshot_checksum": snapshot.snapshot_checksum,  # type: ignore[attr-defined]
            "current_attempt_id": attempt.id,
            "current_attempt_sequence": attempt.sequence,
            "initial_registry_checksum": snapshot.initial_registry_checksum,  # type: ignore[attr-defined]
            "context_registry_checksum": snapshot.context_registry_checksum,  # type: ignore[attr-defined]
            "existing_factor_registry_checksum": attempt.existing_factor_registry_checksum,
            "completed_trial_registry_checksum": attempt.completed_trial_registry_checksum,
        }
        if (
            completion.attempt_id != attempt.id
            or completion.evaluation_id != attempt.id
            or record.id != attempt.id
            or record.factor_version_id != attempt.factor_version_id
            or record.context_snapshot_id != attempt.context_snapshot_id
            or record.data_manifest_checksum != attempt.panel_manifest_checksum
            or record.judge_policy_version != attempt.judge_policy_version
            or completion.evaluation_checksum != record.checksum
            or completion.metrics_checksum != metrics_checksum
            or completion.gates_checksum != gates_checksum
            or completion.holdout_checksum != holdout["evidence_checksum"]
            or (
                expected_factor_values is not None
                and completion.factor_values_json != expected_factor_values
            )
            or completion.factor_values_checksum != factor_values_checksum
            or completion.observed_oos_sharpe != evidence["observed_oos_sharpe"]
            or evidence["available_at"] != record.created_at.isoformat()
            or completed_at != record.created_at
            or any(evidence[key] != value for key, value in expected_authority.items())
            or completion.completion_checksum != canonical_checksum(payload)
        ):
            raise ValueError("persisted Judge completion authority is invalid")
        return record

    def _completed_records(
        self, session: Session, context_snapshot_id: str
    ) -> tuple[
        tuple[FactorJudgeAttemptORM, FactorJudgeAttemptCompletionORM, FactorEvaluationRecord],
        ...,
    ]:
        attempts = session.scalars(
            select(FactorJudgeAttemptORM)
            .where(FactorJudgeAttemptORM.context_snapshot_id == context_snapshot_id)
            .order_by(FactorJudgeAttemptORM.sequence)
        ).all()
        if not attempts:
            return ()
        latest = attempts[-1]
        latest_snapshot = self._validate_attempt_row(session, latest)
        result = []
        for attempt in attempts:
            completion = session.get(FactorJudgeAttemptCompletionORM, attempt.id)
            if completion is not None:
                if attempt is latest:
                    record = self._validate_completion_binding(
                        session,
                        attempt,
                        completion,
                        latest_snapshot,
                        verify_output=True,
                    )
                else:
                    factor_row = session.get(FactorVersionORM, attempt.factor_version_id)
                    evaluation_row = session.get(FactorEvaluationORM, completion.evaluation_id)
                    if factor_row is None or evaluation_row is None:
                        raise ValueError("Judge completion lost its persisted evaluation")
                    recipe = _factor_version_from_row(factor_row).to_domain().recipe
                    record = _evaluation_from_row(evaluation_row, recipe)
                result.append(
                    (
                        attempt,
                        completion,
                        record,
                    )
                )
        return tuple(result)

    def _registries_for_reservation(self, session: Session, panel: object) -> tuple[object, object]:
        from us_stock_quant.domain.factor_judge import (
            ExistingFactorEvidence,
            ExistingFactorRegistryEvidence,
            TrialEvidence,
            TrialRegistryEvidence,
            purged_walk_forward,
        )

        agent_trials = self._agent_trials(session, panel.context_snapshot_id)  # type: ignore[attr-defined]
        completed = self._completed_records(session, panel.context_snapshot_id)  # type: ignore[attr-defined]
        trials = TrialRegistryEvidence.create(
            (
                *(
                    TrialEvidence.create(
                        trial_id=trial.id,
                        sequence=trial.sequence,
                        oos_sharpe=None,
                        evaluation_checksum=trial.evaluation_checksum,
                    )
                    for trial in agent_trials
                ),
                *(
                    TrialEvidence.create(
                        trial_id=attempt.id,
                        sequence=attempt.sequence,
                        oos_sharpe=completion.observed_oos_sharpe,
                        evaluation_checksum=record.checksum,
                    )
                    for attempt, completion, record in completed
                ),
            )
        )
        split = purged_walk_forward(
            panel.development_sessions,  # type: ignore[attr-defined]
            horizon=60,
            folds=5,
            purge=FACTOR_PROMOTION_V1.purge_sessions,
            embargo=FACTOR_PROMOTION_V1.embargo_sessions,
        )
        validation = {session for fold in split for session in fold.validation}
        features = panel.features  # type: ignore[attr-defined]
        keys = tuple(
            features.loc[features["session"].isin(validation), ["session", "ticker"]]
            .sort_values(["session", "ticker"], kind="stable")
            .itertuples(index=False, name=None)
        )
        factors = []
        for _attempt, completion, record in completed:
            if record.verdict != "qualified":
                continue
            rows = tuple(
                (date.fromisoformat(item[0]), item[1], item[2])
                for item in completion.factor_values_json
            )
            if any(value is None for _, _, value in rows):
                raise ValueError("qualified existing factor values are incomplete")
            if tuple((session_, ticker) for session_, ticker, _ in rows) != keys:
                raise ValueError("qualified existing factor values lack the exact common OOS grid")
            factors.append(
                ExistingFactorEvidence.create(
                    factor_version_id=record.factor_version_id,
                    direction=record.recipe.expected_direction,
                    aligned_values=tuple(
                        (session_, ticker, float(value)) for session_, ticker, value in rows
                    ),
                )
            )
        factors.sort(key=lambda item: item.factor_version_id)
        return ExistingFactorRegistryEvidence.create(keys, tuple(factors)), trials

    def _issue_judge_snapshot(self, recipe: FactorRecipe, panel: object) -> object:
        self.token.assert_active()
        from us_stock_quant.domain.factor_judge import (
            _make_judge_registry_snapshot,
            _trial_penalty,
            _validate_panel,
        )

        factor_version_id = canonical_factor_id(recipe)
        if self.session.new or self.session.dirty or self.session.deleted:
            raise ValueError("Judge authority requires committed factor and context evidence")
        factor_row = self.session.get(FactorVersionORM, factor_version_id)
        context_row = self.session.get(ResearchContextSnapshotORM, panel.context_snapshot_id)  # type: ignore[attr-defined]
        if factor_row is None or _factor_version_from_row(factor_row).to_domain().recipe != recipe:
            raise ValueError("Judge authority requires the persisted factor recipe")
        if context_row is None or panel.manifest.get("context_checksum") != context_row.checksum:  # type: ignore[attr-defined]
            raise ValueError("Judge authority requires the persisted research context")
        _validate_panel(recipe, panel)  # type: ignore[arg-type]
        factor_code_checksum = factor_row.code_checksum
        context_checksum = context_row.checksum
        context_manifest_json = _thaw_json(context_row.manifest_json)
        panel_manifest = _thaw_json(panel.manifest)  # type: ignore[attr-defined]
        panel_evidence = self._panel_evidence(panel)
        panel_evidence_checksum = canonical_checksum(panel_evidence)
        policy_checksum = canonical_checksum(asdict(FACTOR_PROMOTION_V1))
        context_manifest_checksum = canonical_checksum(context_manifest_json)
        idempotency_key = canonical_checksum(
            {
                "context_snapshot_id": panel.context_snapshot_id,  # type: ignore[attr-defined]
                "factor_version_id": factor_version_id,
                "panel_manifest_checksum": panel.manifest_checksum,  # type: ignore[attr-defined]
                "panel_evidence_checksum": panel_evidence_checksum,
                "factor_recipe_checksum": factor_version_id,
                "factor_code_checksum": factor_code_checksum,
                "judge_policy_version": FACTOR_PROMOTION_V1.version,
                "judge_policy_checksum": policy_checksum,
                "context_checksum": context_checksum,
                "context_manifest_checksum": context_manifest_checksum,
            }
        )
        self.session.rollback()
        engine = self.session.get_bind()
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            locked = Session(bind=connection, expire_on_commit=False)
            try:
                locked_context = locked.get(
                    ResearchContextSnapshotORM,
                    panel.context_snapshot_id,  # type: ignore[attr-defined]
                )
                locked_run = (
                    None
                    if locked_context is None
                    else locked.get(QuantResearchRunORM, locked_context.run_id)
                )
                if locked_run is None or locked_run.state != "running":
                    raise RuntimeError("quantitative research run is not active")
                assert_execution_authority(locked_run)
                existing_row = locked.scalar(
                    select(FactorJudgeAttemptORM).where(
                        FactorJudgeAttemptORM.idempotency_key == idempotency_key
                    )
                )
                if existing_row is not None:
                    if locked.get(FactorJudgeAttemptFailureORM, existing_row.id) is not None:
                        raise RuntimeError("cancelled Judge attempt cannot be resumed")
                    snapshot = self._validate_attempt_row(locked, existing_row)
                else:
                    agent_trials = self._agent_trials(
                        locked,
                        panel.context_snapshot_id,  # type: ignore[attr-defined]
                    )
                    attempts = locked.scalars(
                        select(FactorJudgeAttemptORM)
                        .where(
                            FactorJudgeAttemptORM.context_snapshot_id == panel.context_snapshot_id  # type: ignore[attr-defined]
                        )
                        .order_by(FactorJudgeAttemptORM.sequence)
                    ).all()
                    open_attempt = next(
                        (
                            attempt
                            for attempt in attempts
                            if locked.get(FactorJudgeAttemptCompletionORM, attempt.id) is None
                            and locked.get(FactorJudgeAttemptFailureORM, attempt.id) is None
                        ),
                        None,
                    )
                    if open_attempt is not None:
                        raise ValueError(
                            "an open Judge attempt must be deterministically recovered and "
                            "completed before reserving a different candidate"
                        )
                    sequence = len(agent_trials) + len(attempts) + 1
                    parent_checksum = (
                        self._initial_factor_attempt_parent(
                            locked,
                            panel.context_snapshot_id,  # type: ignore[attr-defined]
                            context_checksum,
                        )
                        if not attempts
                        else attempts[-1].reservation_checksum
                    )
                    existing, trials = self._registries_for_reservation(locked, panel)
                    prior_penalty = max((item.penalty_floor for item in attempts), default=0.0)
                    prior_dispersion = max(
                        (item.dispersion_floor for item in attempts), default=0.0
                    )
                    attempt_id = self._judge_attempt_id(idempotency_key, sequence)
                    provisional = _make_judge_registry_snapshot(
                        context_snapshot_id=panel.context_snapshot_id,  # type: ignore[attr-defined]
                        factor_version_id=factor_version_id,
                        existing_factors=existing,
                        completed_trials=trials,
                        current_attempt_id=attempt_id,
                        current_attempt_sequence=sequence,
                        penalty_floor=prior_penalty,
                        dispersion_floor=prior_dispersion,
                        data_manifest_checksum=panel.manifest_checksum,  # type: ignore[attr-defined]
                        panel_evidence_checksum=panel_evidence_checksum,
                        factor_recipe_checksum=factor_version_id,
                        judge_policy_checksum=policy_checksum,
                        context_checksum=context_checksum,
                        context_manifest_checksum=context_manifest_checksum,
                        authority_lineage_checksum=parent_checksum,
                    )
                    penalty_floor, dispersion_floor = _trial_penalty(
                        provisional, horizon=recipe.primary_horizon
                    )
                    snapshot = _make_judge_registry_snapshot(
                        context_snapshot_id=panel.context_snapshot_id,  # type: ignore[attr-defined]
                        factor_version_id=factor_version_id,
                        existing_factors=existing,
                        completed_trials=trials,
                        current_attempt_id=attempt_id,
                        current_attempt_sequence=sequence,
                        penalty_floor=penalty_floor,
                        dispersion_floor=dispersion_floor,
                        data_manifest_checksum=panel.manifest_checksum,  # type: ignore[attr-defined]
                        panel_evidence_checksum=panel_evidence_checksum,
                        factor_recipe_checksum=factor_version_id,
                        judge_policy_checksum=policy_checksum,
                        context_checksum=context_checksum,
                        context_manifest_checksum=context_manifest_checksum,
                        authority_lineage_checksum=parent_checksum,
                    )
                    locked.add(
                        FactorJudgeAttemptORM(
                            id=attempt_id,
                            context_snapshot_id=panel.context_snapshot_id,  # type: ignore[attr-defined]
                            factor_version_id=factor_version_id,
                            sequence=sequence,
                            idempotency_key=idempotency_key,
                            panel_manifest_checksum=panel.manifest_checksum,  # type: ignore[attr-defined]
                            panel_manifest_json=panel_manifest,
                            panel_evidence_json=panel_evidence,
                            panel_evidence_checksum=panel_evidence_checksum,
                            factor_recipe_checksum=factor_version_id,
                            factor_code_checksum=factor_code_checksum,
                            judge_policy_version=FACTOR_PROMOTION_V1.version,
                            judge_policy_checksum=policy_checksum,
                            context_checksum=context_checksum,
                            context_manifest_checksum=context_manifest_checksum,
                            existing_factors_json=self._existing_registry_json(existing),
                            existing_factor_registry_checksum=existing.registry_checksum,
                            completed_trials_json=self._trial_registry_json(trials),
                            completed_trial_registry_checksum=trials.registry_checksum,
                            authority_parent_checksum=parent_checksum,
                            penalty_floor=penalty_floor,
                            dispersion_floor=dispersion_floor,
                            reservation_checksum=snapshot.snapshot_checksum,
                            issued_at=datetime.now(UTC),
                        )
                    )
                    locked.flush()
                connection.exec_driver_sql("COMMIT")
            except BaseException:
                if connection.in_transaction():
                    connection.exec_driver_sql("ROLLBACK")
                raise
            finally:
                locked.close()
        return snapshot

    def _verify_issued_judge_snapshot(self, snapshot: object) -> None:
        self.token.assert_active()
        attempt_id = getattr(snapshot, "current_attempt_id", None)
        row = self.session.get(FactorJudgeAttemptORM, attempt_id)
        if row is None or self._validate_attempt_row(self.session, row) != snapshot:
            raise ValueError("Judge authority does not own the supplied snapshot")

    def _consume_evaluation_authority(
        self, record: FactorEvaluationRecord
    ) -> tuple[FactorJudgeAttemptORM, object, object]:
        from us_stock_quant.domain.factor_judge import _evaluate_with_snapshot

        row = self.session.get(FactorJudgeAttemptORM, record.id)
        if row is None:
            raise ValueError("factor evaluation requires a repository-issued Judge authority")
        if self.session.get(FactorJudgeAttemptFailureORM, row.id) is not None:
            raise RuntimeError("cancelled Judge attempt cannot publish an evaluation")
        snapshot = self._validate_attempt_row(self.session, row)
        panel = self._panel_from_evidence(row.panel_evidence_json, row.panel_evidence_checksum)
        expected = _evaluate_with_snapshot(record.recipe, panel, snapshot)  # type: ignore[arg-type]
        expected_with_artifacts = _judge_output_with_artifacts(
            expected, record.artifacts_manifest_json
        )
        if record.to_domain() != expected_with_artifacts:
            raise ValueError("factor evaluation conflicts with deterministic Judge output")
        return row, panel, snapshot

    def add_version(self, record: FactorVersionRecord) -> None:
        self.token.assert_active()
        record.to_domain()
        existing = self.session.get(FactorVersionORM, record.id)
        if existing is not None:
            if _factor_content(_factor_version_from_row(existing)) != _factor_content(record):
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
        self.token.assert_active()
        context = self.session.get(ResearchContextSnapshotORM, record.context_snapshot_id)
        run = None if context is None else self.session.get(QuantResearchRunORM, context.run_id)
        if run is None or run.state != "running":
            raise RuntimeError("quantitative research run is not active")
        assert_execution_authority(run)
        parent_row = self.session.get(FactorVersionORM, record.factor_version_id)
        if parent_row is None:
            raise ValueError("factor evaluation requires its persisted factor recipe")
        recipe = _factor_version_from_row(parent_row).to_domain().recipe
        if record.recipe != recipe:
            raise ValueError("factor evaluation recipe must match its persisted factor")
        record.to_domain()
        existing = self.session.get(FactorEvaluationORM, record.id)
        if existing is not None:
            completion = self.session.get(FactorJudgeAttemptCompletionORM, record.id)
            attempt = self.session.get(FactorJudgeAttemptORM, record.id)
            if completion is None or attempt is None:
                raise ValueError("Judge completion authority is missing")
            existing_record = self._validate_completion_row(
                self.session,
                attempt,
                completion,
            )
            if existing_record != record:
                raise ValueError("Judge completion conflicts with its idempotent retry")
            return
        attempt, panel, snapshot = self._consume_evaluation_authority(record)
        factor_values = self._completion_factor_values(record.recipe, panel)
        factor_values_checksum = canonical_checksum(
            {
                "factor_version_id": record.factor_version_id,
                "context_snapshot_id": record.context_snapshot_id,
                "panel_manifest_checksum": record.data_manifest_checksum,
                "values": factor_values,
            }
        )
        evidence = record.metrics_json["judge_evidence"]
        assert isinstance(evidence, Mapping)
        holdout = evidence["holdout"]
        assert isinstance(holdout, Mapping)
        metrics_checksum = canonical_checksum(_thaw_json(record.metrics_json))
        gates_checksum = canonical_checksum(_thaw_json(record.gates_json))
        completion_payload = {
            "attempt_id": record.id,
            "reservation_checksum": snapshot.snapshot_checksum,  # type: ignore[attr-defined]
            "evaluation_id": record.id,
            "evaluation_checksum": record.checksum,
            "observed_oos_sharpe": evidence["observed_oos_sharpe"],
            "metrics_checksum": metrics_checksum,
            "gates_checksum": gates_checksum,
            "holdout_checksum": holdout["evidence_checksum"],
            "factor_values_checksum": factor_values_checksum,
            "completed_at": record.created_at,
        }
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
        self.session.add(
            FactorJudgeAttemptCompletionORM(
                attempt_id=record.id,
                evaluation_id=record.id,
                evaluation_checksum=record.checksum,
                observed_oos_sharpe=evidence["observed_oos_sharpe"],
                metrics_checksum=metrics_checksum,
                gates_checksum=gates_checksum,
                holdout_checksum=holdout["evidence_checksum"],
                factor_values_json=factor_values,
                factor_values_checksum=factor_values_checksum,
                completion_checksum=canonical_checksum(completion_payload),
                completed_at=record.created_at,
            )
        )

    def get_version(self, version_id: str) -> FactorVersionRecord | None:
        self.token.assert_active()
        row = self.session.get(FactorVersionORM, version_id)
        return None if row is None else _factor_version_from_row(row)

    def get_evaluation(self, evaluation_id: str) -> FactorEvaluationRecord | None:
        self.token.assert_active()
        row = self.session.get(FactorEvaluationORM, evaluation_id)
        if row is None:
            return None
        factor_row = self.session.get(FactorVersionORM, row.factor_version_id)
        if factor_row is None:
            raise ValueError("persisted factor evaluation lost its factor recipe")
        _evaluation_from_row(row, _factor_version_from_row(factor_row).to_domain().recipe)
        attempt = self.session.get(FactorJudgeAttemptORM, evaluation_id)
        completion = self.session.get(FactorJudgeAttemptCompletionORM, evaluation_id)
        if attempt is None or completion is None:
            raise ValueError("persisted Judge evaluation lacks durable authority")
        return self._validate_completion_row(self.session, attempt, completion)

    def get_detail(self, version_id: str) -> FactorVersionDetail | None:
        self.token.assert_active()
        row = self.session.get(FactorVersionORM, version_id)
        if row is None:
            return None
        version = _factor_version_from_row(row)
        recipe = version.to_domain().recipe
        evaluations = tuple(
            _evaluation_from_row(item, recipe)
            for item in self.session.scalars(
                select(FactorEvaluationORM)
                .where(FactorEvaluationORM.factor_version_id == version_id)
                .order_by(FactorEvaluationORM.created_at, FactorEvaluationORM.id)
            ).all()
        )
        for evaluation in evaluations:
            self._validate_completion_summary(evaluation)
        return FactorVersionDetail(version, evaluations, version.to_domain())

    def get_summary_detail(self, version_id: str) -> FactorVersionDetail | None:
        """Load one factor and only its latest bounded evaluation summary.

        Full Judge panels and aligned factor values remain available to the
        explicit evidence verifier, but must never be replayed by list or
        overview requests.
        """

        self.token.assert_active()
        row = self.session.get(FactorVersionORM, version_id)
        if row is None:
            return None
        version = _factor_version_from_row(row)
        recipe = version.to_domain().recipe
        evaluation_row = self.session.scalar(
            select(FactorEvaluationORM)
            .where(FactorEvaluationORM.factor_version_id == version_id)
            .order_by(FactorEvaluationORM.created_at.desc(), FactorEvaluationORM.id.desc())
            .limit(1)
        )
        evaluations: tuple[FactorEvaluationRecord, ...] = ()
        if evaluation_row is not None:
            evaluation = _evaluation_from_row(evaluation_row, recipe)
            self._validate_completion_summary(evaluation)
            evaluations = (evaluation,)
        return FactorVersionDetail(version, evaluations, version.to_domain())

    def _validate_completion_summary(self, record: FactorEvaluationRecord) -> None:
        """Validate the immutable Judge binding without loading multi-megabyte JSON evidence."""

        row = (
            self.session.execute(
                select(
                    FactorJudgeAttemptORM.id.label("attempt_id"),
                    FactorJudgeAttemptORM.factor_version_id.label("attempt_factor_version_id"),
                    FactorJudgeAttemptORM.context_snapshot_id.label("attempt_context_snapshot_id"),
                    FactorJudgeAttemptORM.sequence.label("attempt_sequence"),
                    FactorJudgeAttemptORM.panel_manifest_checksum.label(
                        "attempt_panel_manifest_checksum"
                    ),
                    FactorJudgeAttemptORM.judge_policy_version.label(
                        "attempt_judge_policy_version"
                    ),
                    FactorJudgeAttemptORM.existing_factor_registry_checksum.label(
                        "attempt_existing_factor_registry_checksum"
                    ),
                    FactorJudgeAttemptORM.completed_trial_registry_checksum.label(
                        "attempt_completed_trial_registry_checksum"
                    ),
                    FactorJudgeAttemptORM.reservation_checksum.label(
                        "attempt_reservation_checksum"
                    ),
                    FactorJudgeAttemptCompletionORM.evaluation_id.label("completion_evaluation_id"),
                    FactorJudgeAttemptCompletionORM.evaluation_checksum.label(
                        "completion_evaluation_checksum"
                    ),
                    FactorJudgeAttemptCompletionORM.observed_oos_sharpe.label(
                        "completion_observed_oos_sharpe"
                    ),
                    FactorJudgeAttemptCompletionORM.metrics_checksum.label(
                        "completion_metrics_checksum"
                    ),
                    FactorJudgeAttemptCompletionORM.gates_checksum.label(
                        "completion_gates_checksum"
                    ),
                    FactorJudgeAttemptCompletionORM.holdout_checksum.label(
                        "completion_holdout_checksum"
                    ),
                    FactorJudgeAttemptCompletionORM.factor_values_checksum.label(
                        "completion_factor_values_checksum"
                    ),
                    FactorJudgeAttemptCompletionORM.completion_checksum.label(
                        "completion_checksum"
                    ),
                    FactorJudgeAttemptCompletionORM.completed_at.label("completion_completed_at"),
                )
                .select_from(FactorJudgeAttemptCompletionORM)
                .join(
                    FactorJudgeAttemptORM,
                    FactorJudgeAttemptORM.id == FactorJudgeAttemptCompletionORM.attempt_id,
                )
                .where(FactorJudgeAttemptCompletionORM.evaluation_id == record.id)
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            raise ValueError("persisted Judge evaluation lacks durable authority")
        evidence = record.metrics_json.get("judge_evidence")
        if not isinstance(evidence, Mapping):
            raise ValueError("persisted Judge completion evidence is invalid")
        holdout = evidence.get("holdout")
        if not isinstance(holdout, Mapping):
            raise ValueError("persisted Judge holdout evidence is invalid")
        completed_at = _from_db_time(row["completion_completed_at"])
        payload = {
            "attempt_id": row["attempt_id"],
            "reservation_checksum": row["attempt_reservation_checksum"],
            "evaluation_id": row["completion_evaluation_id"],
            "evaluation_checksum": row["completion_evaluation_checksum"],
            "observed_oos_sharpe": row["completion_observed_oos_sharpe"],
            "metrics_checksum": row["completion_metrics_checksum"],
            "gates_checksum": row["completion_gates_checksum"],
            "holdout_checksum": row["completion_holdout_checksum"],
            "factor_values_checksum": row["completion_factor_values_checksum"],
            "completed_at": completed_at,
        }
        expected_authority = {
            "authority_snapshot_checksum": row["attempt_reservation_checksum"],
            "current_attempt_id": row["attempt_id"],
            "current_attempt_sequence": row["attempt_sequence"],
            "existing_factor_registry_checksum": row["attempt_existing_factor_registry_checksum"],
            "completed_trial_registry_checksum": row["attempt_completed_trial_registry_checksum"],
        }
        if (
            row["attempt_id"] != record.id
            or row["completion_evaluation_id"] != record.id
            or row["attempt_factor_version_id"] != record.factor_version_id
            or row["attempt_context_snapshot_id"] != record.context_snapshot_id
            or row["attempt_panel_manifest_checksum"] != record.data_manifest_checksum
            or row["attempt_judge_policy_version"] != record.judge_policy_version
            or row["completion_evaluation_checksum"] != record.checksum
            or row["completion_metrics_checksum"]
            != canonical_checksum(_thaw_json(record.metrics_json))
            or row["completion_gates_checksum"] != canonical_checksum(_thaw_json(record.gates_json))
            or row["completion_holdout_checksum"] != holdout.get("evidence_checksum")
            or row["completion_observed_oos_sharpe"] != evidence.get("observed_oos_sharpe")
            or evidence.get("available_at") != record.created_at.isoformat()
            or completed_at != record.created_at
            or any(evidence.get(key) != value for key, value in expected_authority.items())
            or row["completion_checksum"] != canonical_checksum(payload)
        ):
            raise ValueError("persisted Judge completion authority is invalid")

    def list_factor_versions(
        self, limit: int, cursor: str | None
    ) -> tuple[tuple[FactorVersionRecord, ...], str | None]:
        self.token.assert_active()
        page_size = _limit(limit)
        boundary = _decode_cursor(cursor, "factor")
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
            _encode_cursor("factor", records[-1].created_at, records[-1].id)
            if len(rows) > page_size and records
            else None
        )
        return records, next_cursor

    def list_evaluations(
        self,
        factor_version_id: str,
        limit: int,
        cursor: str | None,
    ) -> tuple[tuple[FactorEvaluationRecord, ...], str | None] | None:
        self.token.assert_active()
        factor_row = self.session.get(FactorVersionORM, factor_version_id)
        if factor_row is None:
            return None
        page_size = _limit(limit)
        boundary = _decode_cursor(cursor, "evaluation")
        if boundary is not None:
            created_at, record_id = boundary
            cursor_row = self.session.get(FactorEvaluationORM, record_id)
            if (
                cursor_row is None
                or cursor_row.factor_version_id != factor_version_id
                or cursor_row.created_at != created_at
            ):
                raise ValueError("cursor is malformed")
        statement = select(FactorEvaluationORM).where(
            FactorEvaluationORM.factor_version_id == factor_version_id
        )
        if boundary is not None:
            created_at, record_id = boundary
            statement = statement.where(
                or_(
                    FactorEvaluationORM.created_at < created_at,
                    (FactorEvaluationORM.created_at == created_at)
                    & (FactorEvaluationORM.id < record_id),
                )
            )
        rows = self.session.scalars(
            statement.order_by(
                FactorEvaluationORM.created_at.desc(), FactorEvaluationORM.id.desc()
            ).limit(page_size + 1)
        ).all()
        recipe = _factor_version_from_row(factor_row).to_domain().recipe
        selected = rows[:page_size]
        evaluations = tuple(_evaluation_from_row(row, recipe) for row in selected)
        for evaluation in evaluations:
            attempt = self.session.get(FactorJudgeAttemptORM, evaluation.id)
            completion = self.session.get(FactorJudgeAttemptCompletionORM, evaluation.id)
            if attempt is None or completion is None:
                raise ValueError("persisted Judge evaluation lacks durable authority")
            self._validate_completion_row(self.session, attempt, completion)
        next_cursor = (
            _encode_cursor("evaluation", evaluations[-1].created_at, evaluations[-1].id)
            if len(rows) > page_size and evaluations
            else None
        )
        return evaluations, next_cursor


class StrategyRepository:
    def __init__(self, session: Session, token: _UnitOfWorkToken) -> None:
        self.session = session
        self.token = token

    def add_version(
        self,
        record: StrategyVersionRecord,
        factors: Sequence[StrategyVersionFactorRecord],
    ) -> None:
        self.token.assert_active()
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
            if (
                _strategy_content(stored) != _strategy_content(record)
                or stored_content != incoming_content
            ):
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
        self.token.assert_active()
        detail = self.get_detail(version_id)
        return None if detail is None else detail.version

    def get_detail(self, version_id: str) -> StrategyVersionDetail | None:
        self.token.assert_active()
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
        self.token.assert_active()
        page_size = _limit(limit)
        boundary = _decode_cursor(cursor, "strategy")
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
            _encode_cursor("strategy", records[-1].created_at, records[-1].id)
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
        folds_json=(row.folds_json if row.protocol == "promotion" else tuple(row.folds_json)),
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


def _strategy_trial_from_row(row: StrategyBacktestTrialORM) -> StrategyBacktestTrialRecord:
    return StrategyBacktestTrialRecord(
        sequence=row.sequence,
        id=row.id,
        run_id=row.run_id,
        strategy_version_id=row.strategy_version_id,
        formal_strategy_version_id=row.formal_strategy_version_id,
        active_strategy_event_id=row.active_strategy_event_id,
        active_strategy_lock_version=row.active_strategy_lock_version,
        context_snapshot_id=row.context_snapshot_id,
        protocol=row.protocol,
        semantic_checksum=row.semantic_checksum,
        strategy_content_checksum=row.strategy_content_checksum,
        formal_strategy_content_checksum=row.formal_strategy_content_checksum,
        context_checksum=row.context_checksum,
        input_checksum=row.input_checksum,
        evidence_checksum=row.evidence_checksum,
        formal_evidence_checksum=row.formal_evidence_checksum,
        reservation_checksum=row.reservation_checksum,
        created_at=_from_db_time(row.created_at),
    )


def _strategy_trial_reservation_checksum(trial: StrategyBacktestTrialRecord) -> str:
    return canonical_checksum(
        {
            "authority": "northstar-strategy-backtest-trial-v1",
            "run_id": trial.run_id,
            "strategy_version_id": trial.strategy_version_id,
            "formal_strategy_version_id": trial.formal_strategy_version_id,
            "active_strategy_event_id": trial.active_strategy_event_id,
            "active_strategy_lock_version": trial.active_strategy_lock_version,
            "context_snapshot_id": trial.context_snapshot_id,
            "protocol": trial.protocol,
            "strategy_content_checksum": trial.strategy_content_checksum,
            "formal_strategy_content_checksum": trial.formal_strategy_content_checksum,
            "context_checksum": trial.context_checksum,
            "input_checksum": trial.input_checksum,
            "evidence_checksum": trial.evidence_checksum,
            "formal_evidence_checksum": trial.formal_evidence_checksum,
            "id": trial.id,
            "sequence": trial.sequence,
            "semantic_checksum": trial.semantic_checksum,
        }
    )


def _validated_strategy_trial_from_row(
    row: StrategyBacktestTrialORM,
) -> StrategyBacktestTrialRecord:
    trial = _strategy_trial_from_row(row)
    if trial.reservation_checksum != _strategy_trial_reservation_checksum(trial):
        raise StrategyBacktestTrialReservationConflictError(
            "strategy trial reservation authority changed"
        )
    return trial


def _strategy_trial_completion_from_row(
    row: StrategyBacktestTrialCompletionORM,
) -> StrategyBacktestTrialCompletionRecord:
    return StrategyBacktestTrialCompletionRecord(
        trial_id=row.trial_id,
        status=row.status,
        reason_code=row.reason_code,
        scenario_results_checksum=row.scenario_results_checksum,
        gates_checksum=row.gates_checksum,
        strategy_content_checksum=row.strategy_content_checksum,
        context_checksum=row.context_checksum,
        input_checksum=row.input_checksum,
        evidence_checksum=row.evidence_checksum,
        formal_evidence_checksum=row.formal_evidence_checksum,
        dsr_evidence=StrategyDsrEvidence.from_json(row.dsr_evidence_json),
        completion_checksum=row.completion_checksum,
        completed_at=_from_db_time(row.completed_at),
    )


class BacktestRepository:
    def __init__(self, session: Session, token: _UnitOfWorkToken) -> None:
        self.session = session
        self.token = token

    def reserve_strategy_trial(
        self,
        *,
        run_id: str | None,
        strategy_version_id: str,
        formal_strategy_version_id: str,
        active_strategy_event_id: str,
        active_strategy_lock_version: int,
        context_snapshot_id: str,
        strategy_content_checksum: str,
        formal_strategy_content_checksum: str,
        context_checksum: str,
        input_checksum: str,
        evidence_checksum: str,
        formal_evidence_checksum: str,
        created_at: datetime,
    ) -> StrategyBacktestTrialRecord:
        self.token.assert_active()
        semantic_payload = {
            "authority": "northstar-strategy-backtest-trial-v1",
            "run_id": run_id,
            "strategy_version_id": strategy_version_id,
            "formal_strategy_version_id": formal_strategy_version_id,
            "active_strategy_event_id": active_strategy_event_id,
            "active_strategy_lock_version": active_strategy_lock_version,
            "context_snapshot_id": context_snapshot_id,
            "protocol": "promotion",
            "strategy_content_checksum": strategy_content_checksum,
            "formal_strategy_content_checksum": formal_strategy_content_checksum,
            "context_checksum": context_checksum,
            "input_checksum": input_checksum,
            "evidence_checksum": evidence_checksum,
            "formal_evidence_checksum": formal_evidence_checksum,
        }
        base_semantic_checksum = canonical_checksum(semantic_payload)
        existing = self.session.scalar(
            select(StrategyBacktestTrialORM)
            .where(
                StrategyBacktestTrialORM.run_id == run_id,
                StrategyBacktestTrialORM.strategy_version_id == strategy_version_id,
                StrategyBacktestTrialORM.formal_strategy_version_id == formal_strategy_version_id,
                StrategyBacktestTrialORM.active_strategy_event_id == active_strategy_event_id,
                StrategyBacktestTrialORM.active_strategy_lock_version
                == active_strategy_lock_version,
                StrategyBacktestTrialORM.context_snapshot_id == context_snapshot_id,
                StrategyBacktestTrialORM.protocol == "promotion",
                StrategyBacktestTrialORM.strategy_content_checksum == strategy_content_checksum,
                StrategyBacktestTrialORM.formal_strategy_content_checksum
                == formal_strategy_content_checksum,
                StrategyBacktestTrialORM.context_checksum == context_checksum,
                StrategyBacktestTrialORM.input_checksum == input_checksum,
                StrategyBacktestTrialORM.evidence_checksum == evidence_checksum,
                StrategyBacktestTrialORM.formal_evidence_checksum == formal_evidence_checksum,
            )
            .order_by(StrategyBacktestTrialORM.sequence.desc())
        )
        if existing is not None:
            stored = _validated_strategy_trial_from_row(existing)
            completion = self.session.get(StrategyBacktestTrialCompletionORM, existing.id)
            if completion is None or completion.reason_code not in {
                "abandoned",
                "final_authority_changed",
            }:
                return stored
        sequence = int(
            (self.session.scalar(select(func.max(StrategyBacktestTrialORM.sequence))) or 0) + 1
        )
        semantic_checksum = (
            base_semantic_checksum
            if existing is None
            else canonical_checksum(
                {
                    "authority": "northstar-strategy-backtest-trial-attempt-v1",
                    "base_semantic_checksum": base_semantic_checksum,
                    "sequence": sequence,
                }
            )
        )
        trial_id = canonical_checksum({"strategy_backtest_trial": semantic_checksum})
        reservation_checksum = canonical_checksum(
            {
                **semantic_payload,
                "id": trial_id,
                "sequence": sequence,
                "semantic_checksum": semantic_checksum,
            }
        )
        row = StrategyBacktestTrialORM(
            sequence=sequence,
            id=trial_id,
            run_id=run_id,
            strategy_version_id=strategy_version_id,
            formal_strategy_version_id=formal_strategy_version_id,
            active_strategy_event_id=active_strategy_event_id,
            active_strategy_lock_version=active_strategy_lock_version,
            context_snapshot_id=context_snapshot_id,
            protocol="promotion",
            semantic_checksum=semantic_checksum,
            strategy_content_checksum=strategy_content_checksum,
            formal_strategy_content_checksum=formal_strategy_content_checksum,
            context_checksum=context_checksum,
            input_checksum=input_checksum,
            evidence_checksum=evidence_checksum,
            formal_evidence_checksum=formal_evidence_checksum,
            reservation_checksum=reservation_checksum,
            created_at=_aware(created_at, "strategy trial created_at"),
        )
        self.session.add(row)
        self.session.flush()
        return _validated_strategy_trial_from_row(row)

    def get_strategy_trial(self, trial_id: str) -> StrategyBacktestTrialRecord | None:
        self.token.assert_active()
        row = self.session.scalar(
            select(StrategyBacktestTrialORM).where(StrategyBacktestTrialORM.id == trial_id)
        )
        return None if row is None else _validated_strategy_trial_from_row(row)

    def assert_strategy_trial_reservation(
        self,
        expected: StrategyBacktestTrialRecord,
    ) -> StrategyBacktestTrialRecord:
        self.token.assert_active()
        row = self.session.scalar(
            select(StrategyBacktestTrialORM).where(StrategyBacktestTrialORM.id == expected.id)
        )
        if row is None or _validated_strategy_trial_from_row(row) != expected:
            raise StrategyBacktestTrialReservationConflictError(
                "strategy trial reservation authority changed"
            )
        return expected

    def complete_strategy_trial(
        self, record: StrategyBacktestTrialCompletionRecord
    ) -> StrategyBacktestTrialCompletionRecord:
        self.token.assert_active()
        trial_row = self.session.scalar(
            select(StrategyBacktestTrialORM).where(StrategyBacktestTrialORM.id == record.trial_id)
        )
        if trial_row is None:
            raise ValueError("strategy trial completion requires a durable reservation")
        trial = _validated_strategy_trial_from_row(trial_row)
        if record.dsr_evidence.trial_count != trial.sequence:
            raise ValueError("strategy DSR trial count disagrees with durable reservation")
        if (
            record.strategy_content_checksum != trial.strategy_content_checksum
            or record.context_checksum != trial.context_checksum
        ):
            raise ValueError("strategy trial completion authority changed")
        expected_completion_checksum = canonical_checksum(
            {
                "authority": "northstar-strategy-backtest-trial-completion-v1",
                "trial_id": trial.id,
                "reservation_checksum": trial.reservation_checksum,
                "status": record.status,
                "reason_code": record.reason_code,
                "scenario_results_checksum": record.scenario_results_checksum,
                "gates_checksum": record.gates_checksum,
                "strategy_content_checksum": record.strategy_content_checksum,
                "context_checksum": record.context_checksum,
                "input_checksum": record.input_checksum,
                "evidence_checksum": record.evidence_checksum,
                "formal_evidence_checksum": record.formal_evidence_checksum,
                "dsr_evidence": record.dsr_evidence.to_json(),
            }
        )
        if record.completion_checksum != expected_completion_checksum:
            raise StrategyBacktestTrialReservationConflictError(
                "strategy trial completion checksum is invalid"
            )
        existing = self.session.get(StrategyBacktestTrialCompletionORM, record.trial_id)
        if existing is not None:
            stored = _strategy_trial_completion_from_row(existing)
            if stored.completion_checksum != record.completion_checksum:
                raise _conflict("strategy trial completion", record.trial_id)
            return stored
        self.session.add(
            StrategyBacktestTrialCompletionORM(
                trial_id=record.trial_id,
                status=record.status,
                reason_code=record.reason_code,
                scenario_results_checksum=record.scenario_results_checksum,
                gates_checksum=record.gates_checksum,
                strategy_content_checksum=record.strategy_content_checksum,
                context_checksum=record.context_checksum,
                input_checksum=record.input_checksum,
                evidence_checksum=record.evidence_checksum,
                formal_evidence_checksum=record.formal_evidence_checksum,
                dsr_evidence_json=record.dsr_evidence.to_json(),
                completion_checksum=record.completion_checksum,
                completed_at=record.completed_at,
            )
        )
        self.session.flush()
        return record

    def add_scenario(
        self,
        record: BacktestScenarioRecord,
        rejections: Sequence[BacktestRejectionRecord] = (),
    ) -> None:
        self.token.assert_active()
        if record.protocol == "promotion":
            raise ValueError("promotion scenarios require the atomic aggregate API")
        self._add_scenario(record, rejections)

    def add_promotion_scenarios(
        self,
        records: Sequence[BacktestScenarioRecord],
        rejections: Mapping[str, Sequence[BacktestRejectionRecord]] | None = None,
    ) -> tuple[BacktestScenarioRecord, ...]:
        self.token.assert_active()
        ordered = tuple(records)
        expected = frozenset(_PROMOTION_SCENARIOS)
        if (
            len(ordered) != len(expected)
            or {record.scenario for record in ordered} != expected
            or len({record.id for record in ordered}) != len(ordered)
        ):
            raise ValueError("promotion aggregate requires the exact complete scenario set")
        if any(record.protocol != "promotion" for record in ordered):
            raise ValueError("promotion aggregate accepts only promotion records")
        first = ordered[0]
        if any(
            record.backtest_id != first.backtest_id
            or record.strategy_version_id != first.strategy_version_id
            or record.start_session != first.start_session
            or record.end_session != first.end_session
            or record.folds_json != first.folds_json
            for record in ordered[1:]
        ):
            raise ValueError(
                "promotion aggregate records must share backtest, strategy, policy, "
                "and holdout identity"
            )
        rejection_map = {} if rejections is None else dict(rejections)
        if set(rejection_map) - {record.id for record in ordered}:
            raise ValueError("promotion rejection mapping contains an unknown scenario")
        existing = self._resolve_promotion_scenario_set(first.backtest_id, ordered, rejection_map)
        if existing is not None:
            return existing
        try:
            with self.session.begin_nested():
                for record in sorted(ordered, key=lambda item: item.scenario):
                    self._add_scenario(record, rejection_map.get(record.id, ()))
        except IntegrityError as error:
            existing = self._resolve_promotion_scenario_set(
                first.backtest_id, ordered, rejection_map
            )
            if existing is not None:
                return existing
            raise _conflict("promotion scenario set", first.backtest_id) from error
        return ordered

    def _resolve_promotion_scenario_set(
        self,
        backtest_id: str,
        proposed: tuple[BacktestScenarioRecord, ...],
        proposed_rejections: Mapping[str, Sequence[BacktestRejectionRecord]],
    ) -> tuple[BacktestScenarioRecord, ...] | None:
        rows = tuple(
            self.session.scalars(
                select(BacktestScenarioORM)
                .where(
                    BacktestScenarioORM.backtest_id == backtest_id,
                    BacktestScenarioORM.protocol == "promotion",
                )
                .order_by(BacktestScenarioORM.scenario)
            ).all()
        )
        if not rows:
            return None
        stored = {row.scenario: _scenario_from_row(row) for row in rows}
        expected = frozenset(_PROMOTION_SCENARIOS)
        proposed_by_scenario = {record.scenario: record for record in proposed}
        if set(stored) != expected or set(proposed_by_scenario) != expected:
            raise _conflict("promotion scenario set", backtest_id)
        if any(
            stored[scenario].checksum != proposed_by_scenario[scenario].checksum
            for scenario in expected
        ):
            raise _conflict("promotion scenario set", backtest_id)
        stored_rejections: defaultdict[str, list[BacktestRejectionRecord]] = defaultdict(list)
        for row in self.session.scalars(
            select(BacktestRejectionORM).where(
                BacktestRejectionORM.scenario_id.in_(tuple(record.id for record in stored.values()))
            )
        ):
            stored_rejections[row.scenario_id].append(_rejection_from_row(row))
        for scenario in expected:
            proposed_record = proposed_by_scenario[scenario]
            proposed_children = tuple(proposed_rejections.get(proposed_record.id, ()))
            if any(item.scenario_id != proposed_record.id for item in proposed_children):
                raise ValueError("backtest rejection does not match its scenario")
            if _ordered_rejection_semantics(
                stored_rejections[stored[scenario].id]
            ) != _ordered_rejection_semantics(proposed_children):
                raise _conflict("promotion scenario set", backtest_id)
        return tuple(stored[scenario] for scenario in _PROMOTION_SCENARIOS)

    def _add_scenario(
        self,
        record: BacktestScenarioRecord,
        rejections: Sequence[BacktestRejectionRecord],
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
        self.session.flush()

    def get_scenario(self, scenario_id: str) -> BacktestScenarioRecord | None:
        self.token.assert_active()
        row = self.session.get(BacktestScenarioORM, scenario_id)
        return None if row is None else _scenario_from_row(row)

    def get_detail(self, scenario_id: str) -> BacktestScenarioDetail | None:
        self.token.assert_active()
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
    def __init__(
        self, session: Session, clock: Callable[[], datetime], token: _UnitOfWorkToken
    ) -> None:
        self.session = session
        self.clock = clock
        self.token = token

    def add_event(self, record: StrategyVersionEventRecord) -> StrategyVersionEventRecord:
        self.token.assert_active()
        keyed = self.session.scalar(
            select(StrategyVersionEventORM).where(
                StrategyVersionEventORM.idempotency_key == record.idempotency_key
            )
        )
        if keyed is not None:
            if _event_semantics(_event_from_row(keyed)) != _event_semantics(record):
                raise _conflict("strategy event idempotency key", record.idempotency_key)
            return _event_from_row(keyed)
        existing = self.session.get(StrategyVersionEventORM, record.id)
        if existing is not None:
            if _event_from_row(existing) != record:
                raise _conflict("strategy event", record.id)
            return _event_from_row(existing)
        row = StrategyVersionEventORM(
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
        try:
            with self.session.begin_nested():
                self.session.add(row)
                self.session.flush()
            return _event_from_row(row)
        except IntegrityError as error:
            if "UNIQUE constraint failed: strategy_version_events.idempotency_key" not in str(
                error.orig
            ):
                if "UNIQUE constraint failed: strategy_version_events.id" in str(error.orig):
                    existing = self.session.get(StrategyVersionEventORM, record.id)
                    if existing is not None and _event_from_row(existing) == record:
                        return _event_from_row(existing)
                    raise _conflict("strategy event", record.id) from None
                raise
            keyed = self.session.scalar(
                select(StrategyVersionEventORM).where(
                    StrategyVersionEventORM.idempotency_key == record.idempotency_key
                )
            )
            if keyed is None:
                raise
            if _event_semantics(_event_from_row(keyed)) != _event_semantics(record):
                raise _conflict("strategy event idempotency key", record.idempotency_key) from None
            return _event_from_row(keyed)

    def get_event(self, event_id: str) -> StrategyVersionEventRecord | None:
        self.token.assert_active()
        row = self.session.get(StrategyVersionEventORM, event_id)
        return None if row is None else _event_from_row(row)

    def add_activation(self, record: StrategyActivationRecord) -> StrategyActivationRecord:
        self.token.assert_active()
        keyed = self.session.scalar(
            select(StrategyActivationORM).where(
                StrategyActivationORM.idempotency_key == record.idempotency_key
            )
        )
        if keyed is not None:
            if _activation_semantics(_activation_from_row(keyed)) != _activation_semantics(record):
                raise _conflict("strategy activation idempotency key", record.idempotency_key)
            return _activation_from_row(keyed)
        existing = self.session.get(StrategyActivationORM, record.id)
        if existing is not None:
            if _activation_from_row(existing) != record:
                raise _conflict("strategy activation", record.id)
            return _activation_from_row(existing)
        if record.state != "pending":
            raise ValueError("new strategy activation must be pending")
        row = StrategyActivationORM(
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
        try:
            with self.session.begin_nested():
                self.session.add(row)
                self.session.flush()
            return _activation_from_row(row)
        except IntegrityError as error:
            if "UNIQUE constraint failed: strategy_activations.idempotency_key" not in str(
                error.orig
            ):
                if "UNIQUE constraint failed: strategy_activations.id" in str(error.orig):
                    existing = self.session.get(StrategyActivationORM, record.id)
                    if existing is not None and _activation_from_row(existing) == record:
                        return _activation_from_row(existing)
                    raise _conflict("strategy activation", record.id) from None
                raise
            keyed = self.session.scalar(
                select(StrategyActivationORM).where(
                    StrategyActivationORM.idempotency_key == record.idempotency_key
                )
            )
            if keyed is None:
                raise
            if _activation_semantics(_activation_from_row(keyed)) != _activation_semantics(record):
                raise _conflict(
                    "strategy activation idempotency key", record.idempotency_key
                ) from None
            return _activation_from_row(keyed)

    def get_activation(self, activation_id: str) -> StrategyActivationRecord | None:
        self.token.assert_active()
        row = self.session.get(StrategyActivationORM, activation_id)
        return None if row is None else _activation_from_row(row)

    def get_active(self, mode: DataMode) -> ActiveStrategyRecord | None:
        self.token.assert_active()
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
        self.token.assert_active()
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
        schema_version=row.schema_version,
        portfolio_id=row.portfolio_id,
        portfolio_checksum=row.portfolio_checksum,
        capital_evidence_checksum=row.capital_evidence_checksum,
    )


class TodayDecisionRepository:
    def __init__(self, session: Session, token: _UnitOfWorkToken) -> None:
        self.session = session
        self.token = token

    def add(self, record: TodayDecisionRecord) -> None:
        self.token.assert_active()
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
                schema_version=record.schema_version,
                portfolio_id=record.portfolio_id,
                portfolio_checksum=record.portfolio_checksum,
                capital_evidence_checksum=record.capital_evidence_checksum,
            )
        )

    def get(self, decision_id: str) -> TodayDecisionRecord | None:
        self.token.assert_active()
        row = self.session.get(TodayDecisionORM, decision_id)
        return None if row is None else _decision_from_row(row)

    def list(self, *, limit: int) -> tuple[TodayDecisionRecord, ...]:
        self.token.assert_active()
        page_size = _limit(limit)
        return tuple(
            _decision_from_row(row)
            for row in self.session.scalars(
                select(TodayDecisionORM)
                .order_by(TodayDecisionORM.created_at.desc(), TodayDecisionORM.id.desc())
                .limit(page_size)
            ).all()
        )

    def latest_v2(self, *, portfolio_id: str | None = None) -> TodayDecisionRecord | None:
        self.token.assert_active()
        statement = select(TodayDecisionORM).where(TodayDecisionORM.schema_version == 2)
        if portfolio_id is not None:
            statement = statement.where(
                TodayDecisionORM.portfolio_id == _nonblank(portfolio_id, "portfolio id", maximum=64)
            )
        row = self.session.scalar(
            statement.order_by(
                TodayDecisionORM.created_at.desc(), TodayDecisionORM.id.desc()
            ).limit(1)
        )
        return None if row is None else _decision_from_row(row)

    def list_for_ticker(self, ticker: str, *, limit: int) -> tuple[TodayDecisionRecord, ...]:
        self.token.assert_active()
        normalized = _ticker(ticker)
        statement = (
            select(TodayDecisionORM)
            .where(
                text(
                    "EXISTS (SELECT 1 FROM json_each(today_decisions.decision_json, "
                    "'$.actions') AS action "
                    "WHERE upper(replace(json_extract(action.value, '$.ticker'), '.', '-')) "
                    "= :ticker)"
                )
            )
            .params(ticker=normalized)
            .order_by(TodayDecisionORM.created_at.desc(), TodayDecisionORM.id.desc())
            .limit(_limit(limit))
        )
        return tuple(_decision_from_row(row) for row in self.session.scalars(statement).all())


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
        self._generation = 0
        self._token: _UnitOfWorkToken | None = None

    def __enter__(self) -> ResearchUnitOfWork:
        if self.session is not None:
            raise RuntimeError("research unit of work is already active")
        self._generation += 1
        self._token = _UnitOfWorkToken(self._generation, threading.get_ident())
        self.session = self.database.session_factory()
        self.factors = FactorRepository(self.session, self._token)
        self.strategies = StrategyRepository(self.session, self._token)
        self.backtests = BacktestRepository(self.session, self._token)
        self.activations = ActivationRepository(self.session, self.clock, self._token)
        self.today_decisions = TodayDecisionRepository(self.session, self._token)
        return self

    def commit(self) -> None:
        if self.session is None or self._token is None:
            raise ResearchUnitOfWorkLifecycleError("research unit of work is not active")
        self._token.assert_active()
        self.session.commit()

    def rollback(self) -> None:
        if self.session is None or self._token is None:
            raise ResearchUnitOfWorkLifecycleError("research unit of work is not active")
        self._token.assert_active()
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
            if self._token is not None:
                self._token.active = False
            self.session.close()
            self.session = None
            self._token = None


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
    "ResearchUnitOfWorkLifecycleError",
    "StrategyActivationRecord",
    "StrategyBacktestTrialCompletionRecord",
    "StrategyBacktestTrialRecord",
    "StrategyBacktestTrialReservationConflictError",
    "StrategyRepository",
    "StrategyVersionDetail",
    "StrategyVersionEventRecord",
    "StrategyVersionFactorRecord",
    "StrategyVersionRecord",
    "TodayDecisionRecord",
    "TodayDecisionRepository",
]
