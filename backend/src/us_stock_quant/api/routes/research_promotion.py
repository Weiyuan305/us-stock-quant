from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query

from us_stock_quant.api.errors import (
    RESEARCH_ERROR_MESSAGES,
    ApiError,
    ResearchOperationError,
    research_api_error,
)
from us_stock_quant.api.routes.dependencies import get_container
from us_stock_quant.api.schemas import (
    FactorEvaluationListResponse,
    FactorEvaluationRead,
    FactorEvidenceRead,
    FactorMetricsRead,
    FactorVersionDetailRead,
    FactorVersionListResponse,
    FactorVersionSummaryRead,
    ResearchOverviewResponse,
    RunAccepted,
    StrategyActivationRead,
    StrategyActivationRequest,
    StrategyRollbackRequest,
    StrategyVersionDetailRead,
    StrategyVersionDiffRead,
    StrategyVersionListResponse,
    StrategyVersionSummaryRead,
)
from us_stock_quant.application.container import Container
from us_stock_quant.application.strategy_promotion import PromotionError

router = APIRouter(prefix="/api/v1/research", tags=["research-promotion"])

Limit = Annotated[int, Query(ge=1, le=50)]
Cursor = Annotated[str | None, Query(min_length=1, max_length=512)]
LiveMode = Annotated[Literal["live"], Query()]
ResearchId = Annotated[
    str,
    Path(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$"),
]

_FACTOR_METRIC_FIELDS = tuple(FactorMetricsRead.model_fields)


def _plain(value: object) -> object:
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_plain(item) for item in value]
    return value


def _fixed_failure(value: object) -> dict[str, object] | None:
    if value is None:
        return None
    if isinstance(value, Mapping):
        code = value.get("code")
    else:
        code = getattr(value, "code", None)
    if type(code) is not str:
        raise ValueError("public research failure is invalid")
    try:
        _status, message, fixed_retryable = RESEARCH_ERROR_MESSAGES[code]
    except KeyError:
        raise ValueError("public research failure code is invalid") from None
    return {"code": code, "retryable": fixed_retryable, "message": message}


def _evaluation_payload(value: object) -> dict[str, object]:
    if isinstance(value, Mapping):
        return dict(value)
    metrics = value.metrics_json
    gates = value.gates_json
    if not isinstance(metrics, Mapping) or not isinstance(gates, tuple):
        raise ValueError("factor evaluation record is invalid")
    return {
        "id": value.id,
        "factor_version_id": value.factor_version_id,
        "context_snapshot_id": value.context_snapshot_id,
        "data_manifest_checksum": value.data_manifest_checksum,
        "judge_policy_version": value.judge_policy_version,
        "metrics": {field: metrics[field] for field in _FACTOR_METRIC_FIELDS},
        "gates": [_plain(gate) for gate in gates],
        "verdict": value.verdict,
        "checksum": value.checksum,
        "created_at": value.created_at,
    }


def _evaluation_read(value: object) -> FactorEvaluationRead:
    return FactorEvaluationRead.model_validate(_evaluation_payload(value))


def _factor_summary_payload(value: object) -> dict[str, object]:
    if isinstance(value, Mapping):
        if "version" in value:
            return dict(value["version"])  # type: ignore[arg-type]
        return dict(value)
    if hasattr(value, "version") and hasattr(value, "evaluations"):
        latest = value.evaluations[-1] if value.evaluations else None
        return _factor_summary_payload_from_record(value.version, latest)
    return _factor_summary_payload_from_record(value, None)


def _factor_summary_payload_from_record(record: object, latest: object | None) -> dict[str, object]:
    return {
        "id": record.id,
        "name": record.name,
        "family": record.family,
        "source_dependencies": list(record.source_dependencies_json),
        "expected_direction": record.expected_direction,
        "primary_horizon": record.primary_horizon,
        "code_checksum": record.code_checksum,
        "parent_factor_version_id": record.parent_factor_version_id,
        "created_by_run_id": record.created_by_run_id,
        "created_at": record.created_at,
        "latest_evaluation": None if latest is None else _evaluation_payload(latest),
    }


def _factor_summary_read(value: object) -> FactorVersionSummaryRead:
    return FactorVersionSummaryRead.model_validate(_factor_summary_payload(value))


def _factor_detail_read(value: object) -> FactorVersionDetailRead:
    if isinstance(value, Mapping):
        return FactorVersionDetailRead.model_validate(value)
    return FactorVersionDetailRead.model_validate(
        {
            "version": _factor_summary_payload(value),
            "expression": _plain(value.version.expression_json),
            "observation_policy": _plain(value.version.observation_policy_json),
            "evaluations": [_evaluation_payload(item) for item in value.evaluations],
        }
    )


def _gate_payload(value: object) -> dict[str, object]:
    if isinstance(value, Mapping):
        return dict(value)
    return {
        "code": value.code,
        "state": value.state,
        "actual": value.actual,
        "threshold": value.threshold,
        "reason": value.reason,
    }


def _scenario_payload(value: object) -> dict[str, object]:
    if isinstance(value, Mapping):
        return dict(value)
    return {
        "code": value.code,
        "status": value.status,
        "reason_code": value.reason_code,
        "full_checksum": value.full_checksum,
        "fold_checksums": list(value.fold_checksums),
        "holdout_checksum": value.holdout_checksum,
        "formal_full_checksum": value.formal_full_checksum,
        "formal_fold_checksums": list(value.formal_fold_checksums),
        "formal_holdout_checksum": value.formal_holdout_checksum,
    }


def _strategy_summary_payload(value: object) -> dict[str, object]:
    if isinstance(value, Mapping):
        if "version" in value:
            return dict(value["version"])  # type: ignore[arg-type]
        return dict(value)
    version = value.detail.version
    return {
        "id": version.id,
        "parent_version_id": version.parent_version_id,
        "target_size": version.target_size,
        "rebalance_rule": version.rebalance_rule,
        "hard_risk_policy_id": version.hard_risk_policy_id,
        "created_by_run_id": version.created_by_run_id,
        "content_checksum": version.content_checksum,
        "created_at": version.created_at,
        "status": value.status,
        "backtest_id": value.backtest_id,
        "gates": [_gate_payload(item) for item in value.gates],
        "required_warnings": list(value.required_warnings),
        "activation_eligible": value.activation_eligible,
        "failure": _fixed_failure(value.failure),
    }


def _strategy_summary_read(value: object) -> StrategyVersionSummaryRead:
    return StrategyVersionSummaryRead.model_validate(_strategy_summary_payload(value))


def _strategy_detail_read(value: object) -> StrategyVersionDetailRead:
    if isinstance(value, Mapping):
        return StrategyVersionDetailRead.model_validate(value)
    return StrategyVersionDetailRead.model_validate(
        {
            "version": _strategy_summary_payload(value),
            "factors": [
                {
                    "factor_version_id": factor.factor_version_id,
                    "weight": factor.weight,
                    "direction": factor.direction,
                    "transform": _plain(factor.transform_json),
                    "missing_policy": _plain(factor.missing_policy_json),
                }
                for factor in value.detail.factors
            ],
            "events": [
                {
                    "id": event.id,
                    "strategy_version_id": event.strategy_version_id,
                    "event_type": event.event_type,
                    "actor_type": event.actor_type,
                    "actor_id": event.actor_id,
                    "created_at": event.created_at,
                }
                for event in value.events
            ],
            "scenarios": [_scenario_payload(item) for item in value.scenarios],
            "metrics": None if value.metrics is None else value.metrics.to_json(),
        }
    )


def _activation_read(value: object) -> StrategyActivationRead:
    if isinstance(value, Mapping):
        return StrategyActivationRead.model_validate(value)
    return StrategyActivationRead.model_validate(
        {
            "id": value.id,
            "mode": value.mode.value,
            "strategy_version_id": value.strategy_version_id,
            "replaced_strategy_version_id": value.replaced_strategy_version_id,
            "request_event_id": value.request_event_id,
            "approved_by": value.approved_by,
            "approved_at": value.approved_at,
            "evidence_checksum": value.evidence_checksum,
            "effective_snapshot_id": value.effective_snapshot_id,
            "effective_signal_batch_id": value.effective_signal_batch_id,
            "rollback_of_activation_id": value.rollback_of_activation_id,
            "state": value.state,
            "warnings": list(value.warnings_json),
            "note": value.note,
            "idempotency_key": value.idempotency_key,
            "safe_error": _fixed_failure(value.safe_error_json),
            "created_at": value.created_at,
            "activated_at": value.activated_at,
        }
    )


def factor_version_list(
    container: Container,
    *,
    limit: int,
    cursor: str | None,
) -> FactorVersionListResponse:
    try:
        details, next_cursor = container.promotion.list_factors(limit, cursor)
    except ValueError:
        raise ApiError(
            422,
            "validation_error",
            "The research cursor is invalid.",
            details={},
        ) from None
    return FactorVersionListResponse(
        items=[_factor_summary_read(item) for item in details],
        next_cursor=next_cursor,
    )


@router.get("/overview", response_model=ResearchOverviewResponse)
def overview(
    mode: LiveMode = "live",
    container: Container = Depends(get_container),
) -> ResearchOverviewResponse:
    del mode
    try:
        value = container.promotion.overview()
    except PromotionError as error:
        raise research_api_error(error.failure.code) from None
    if isinstance(value, Mapping):
        return ResearchOverviewResponse.model_validate(value)
    return ResearchOverviewResponse(
        active_strategy={
            "mode": value.active_strategy.mode.value,
            "strategy_version_id": value.active_strategy.strategy_version_id,
            "activation_event_id": value.active_strategy.activation_event_id,
            "activation_id": value.active_activation_id,
            "rollback_eligible": value.rollback_eligible,
            "lock_version": value.active_strategy.lock_version,
            "updated_at": value.active_strategy.updated_at,
        },
        pending_activation=(
            None if value.pending_activation is None else _activation_read(value.pending_activation)
        ),
        factors=[_factor_summary_read(item) for item in value.factors],
        strategies=[_strategy_summary_read(item) for item in value.strategies],
    )


@router.get("/factors/{factor_version_id}", response_model=FactorVersionDetailRead)
def factor_detail(
    factor_version_id: ResearchId,
    mode: LiveMode = "live",
    container: Container = Depends(get_container),
) -> FactorVersionDetailRead:
    del mode
    value = container.promotion.factor_detail(factor_version_id)
    if value is None:
        raise ApiError(404, "not_found", "The factor version was not found.")
    return _factor_detail_read(value)


@router.get(
    "/factors/{factor_version_id}/evaluations",
    response_model=FactorEvaluationListResponse,
)
def factor_evaluations(
    factor_version_id: ResearchId,
    limit: Limit = 20,
    cursor: Cursor = None,
    mode: LiveMode = "live",
    container: Container = Depends(get_container),
) -> FactorEvaluationListResponse:
    del mode
    try:
        result = container.promotion.list_factor_evaluations(factor_version_id, limit, cursor)
    except ValueError:
        raise ApiError(
            422,
            "validation_error",
            "The research cursor is invalid.",
            details={},
        ) from None
    if result is None:
        raise ApiError(404, "not_found", "The factor version was not found.")
    evaluations, next_cursor = result
    return FactorEvaluationListResponse(
        items=[_evaluation_read(item) for item in evaluations],
        next_cursor=next_cursor,
    )


@router.get("/factors/{factor_version_id}/evidence", response_model=FactorEvidenceRead)
def factor_evidence(
    factor_version_id: ResearchId,
    mode: LiveMode = "live",
    container: Container = Depends(get_container),
) -> FactorEvidenceRead:
    del mode
    value = container.factor_evidence.read(factor_version_id)
    if value is None:
        raise ApiError(404, "not_found", "The factor version was not found.")
    return FactorEvidenceRead.model_validate(value)


@router.get("/strategy-versions", response_model=StrategyVersionListResponse)
def strategy_versions(
    limit: Limit = 20,
    cursor: Cursor = None,
    mode: LiveMode = "live",
    container: Container = Depends(get_container),
) -> StrategyVersionListResponse:
    del mode
    try:
        details, next_cursor = container.promotion.list_strategies(limit, cursor)
    except ValueError:
        raise ApiError(
            422,
            "validation_error",
            "The research cursor is invalid.",
            details={},
        ) from None
    return StrategyVersionListResponse(
        items=[_strategy_summary_read(item) for item in details],
        next_cursor=next_cursor,
    )


def _load_strategy_detail(container: Container, strategy_version_id: str) -> object:
    try:
        return container.promotion.strategy_detail(strategy_version_id)
    except KeyError:
        raise ApiError(404, "not_found", "The strategy version was not found.") from None


@router.get("/strategy-versions/{strategy_version_id}", response_model=StrategyVersionDetailRead)
def strategy_detail(
    strategy_version_id: ResearchId,
    mode: LiveMode = "live",
    container: Container = Depends(get_container),
) -> StrategyVersionDetailRead:
    del mode
    return _strategy_detail_read(_load_strategy_detail(container, strategy_version_id))


@router.get("/strategy-versions/{strategy_version_id}/diff", response_model=StrategyVersionDiffRead)
def strategy_diff(
    strategy_version_id: ResearchId,
    mode: LiveMode = "live",
    container: Container = Depends(get_container),
) -> StrategyVersionDiffRead:
    del mode
    try:
        value = container.promotion.diff(strategy_version_id)
    except KeyError:
        raise ApiError(404, "not_found", "The strategy version was not found.") from None
    except PromotionError as error:
        raise research_api_error(error.failure.code) from None
    if isinstance(value, Mapping):
        return StrategyVersionDiffRead.model_validate(value)
    return StrategyVersionDiffRead.model_validate(
        {
            "formal_strategy_version_id": value.formal_strategy_version_id,
            "candidate_strategy_version_id": value.candidate_strategy_version_id,
            "factor_changes": [
                {
                    "factor_version_id": item.factor_version_id,
                    "formal_weight": item.formal_weight,
                    "candidate_weight": item.candidate_weight,
                    "formal_direction": item.formal_direction,
                    "candidate_direction": item.candidate_direction,
                }
                for item in value.factor_changes
            ],
            "target_size": {"formal": value.target_size[0], "candidate": value.target_size[1]},
            "rebalance_rule": {
                "formal": value.rebalance_rule[0],
                "candidate": value.rebalance_rule[1],
            },
            "holdings": {
                "formal": [
                    {"ticker": ticker, "weight": weight} for ticker, weight in value.holdings.formal
                ],
                "candidate": [
                    {"ticker": ticker, "weight": weight}
                    for ticker, weight in value.holdings.candidate
                ],
            },
            "cash": {"formal": value.cash.formal, "candidate": value.cash.candidate},
            "turnover": {
                "formal": value.formal_turnover,
                "candidate": value.candidate_turnover,
            },
            "evidence_checksum": value.evidence_checksum,
        }
    )


def _operation_result_id(operation) -> str:  # type: ignore[no-untyped-def]
    try:
        result = operation()
    except PromotionError as error:
        raise ResearchOperationError(error.failure.code) from None
    result_id = result.get("id") if isinstance(result, Mapping) else getattr(result, "id", None)
    if type(result_id) is not str or not result_id:
        raise RuntimeError("promotion operation returned an invalid identity")
    return result_id


@router.post(
    "/strategy-versions/{strategy_version_id}/activation-requests",
    status_code=202,
    response_model=RunAccepted,
)
def request_activation(
    strategy_version_id: ResearchId,
    request: StrategyActivationRequest,
    container: Container = Depends(get_container),
) -> RunAccepted:
    detail = _strategy_detail_read(_load_strategy_detail(container, strategy_version_id))
    if not detail.version.activation_eligible:
        if detail.version.failure is not None:
            raise research_api_error(detail.version.failure.code)
        if any(gate.state == "failed" for gate in detail.version.gates):
            raise research_api_error("judge_gate_failed")
        raise research_api_error("activation_conflict")
    run_id = container.runs.submit(
        "strategy_activation_request",
        lambda: _operation_result_id(
            lambda: container.promotion.request_activation(
                strategy_version_id,
                warnings=request.warnings,
                note=request.note,
                idempotency_key=request.idempotency_key,
            )
        ),
    )
    return RunAccepted(run_id=run_id)


@router.post(
    "/strategy-activations/{activation_id}/rollback-requests",
    status_code=202,
    response_model=RunAccepted,
)
def request_rollback(
    activation_id: ResearchId,
    request: StrategyRollbackRequest,
    container: Container = Depends(get_container),
) -> RunAccepted:
    activation = container.promotion.get_activation(activation_id)
    if activation is None:
        raise ApiError(404, "not_found", "The strategy activation was not found.")
    state = activation.get("state") if isinstance(activation, Mapping) else activation.state
    if state != "activated":
        raise research_api_error("activation_conflict")
    run_id = container.runs.submit(
        "strategy_rollback_request",
        lambda: _operation_result_id(
            lambda: container.promotion.request_rollback(
                activation_id,
                note=request.note,
                idempotency_key=request.idempotency_key,
            )
        ),
    )
    return RunAccepted(run_id=run_id)


__all__ = ["factor_version_list", "router"]
