from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from us_stock_quant.api.errors import ApiError
from us_stock_quant.api.routes.dependencies import get_container
from us_stock_quant.api.schemas import (
    CapitalAuthorityRequest,
    CapitalReadinessLatestResponse,
    CapitalReadinessRead,
    DataLicenseAttestationRead,
    DataLicenseAttestationRequest,
    ExecutionObservationRead,
    ExecutionObservationRequest,
    QlibValidationStatusRead,
    RunAccepted,
)
from us_stock_quant.application.container import Container

router = APIRouter(prefix="/api/v1/research/capital-readiness", tags=["capital-readiness"])


def _assessment_read(value: dict[str, object]) -> CapitalReadinessRead:
    raw_inputs = value["inputs"]
    if not isinstance(raw_inputs, dict):
        raise ValueError("persisted capital inputs are invalid")
    policy = raw_inputs.get("policy_inputs")
    qlib = raw_inputs.get("qlib")
    execution = raw_inputs.get("execution_calibration")
    stress = raw_inputs.get("regime_stress")
    shadow = raw_inputs.get("shadow")
    dsr = raw_inputs.get("deflated_sharpe")
    pbo = raw_inputs.get("backtest_overfitting")
    licenses = raw_inputs.get("data_licenses")
    if not all(
        isinstance(item, dict) for item in (policy, execution, stress, shadow, dsr, pbo, licenses)
    ):
        raise ValueError("persisted capital evidence is invalid")
    qlib_payload = qlib if isinstance(qlib, dict) else None
    return CapitalReadinessRead.model_validate(
        {
            "id": value["id"],
            "strategy_version_id": value["strategy_version_id"],
            "context_snapshot_id": value["context_snapshot_id"],
            "qlib_run_id": value["qlib_run_id"],
            "policy_version": value["policy_version"],
            "state": value["state"],
            "ready": value["ready"],
            "metrics": {
                "qlib_status": "not_run" if qlib_payload is None else qlib_payload["status"],
                "qlib_reason": None if qlib_payload is None else qlib_payload["reason_code"],
                "qlib_incremental_rank_ic": policy["qlib_incremental_rank_ic"],
                "qlib_seed_runs": policy["qlib_seed_runs"],
                "dsr_probability": dsr["probability"],
                "pbo_probability": pbo["probability"],
                "execution_status": execution["status"],
                "execution_observations": execution["sample_count"],
                "execution_rmse": execution["rmse"],
                "regime_status": stress["status"],
                "shadow_observations": shadow["observations"],
                "shadow_sessions": shadow["sessions"],
                "shadow_tracking_error": shadow["tracking_error"],
                "warnings": policy["unresolved_warnings"],
                "required_license_providers": licenses["required_providers"],
                "missing_license_providers": licenses["missing_providers"],
            },
            "gates": value["gates"],
            "checksum": value["checksum"],
            "created_at": value["created_at"],
        }
    )


def _qlib_status(value: dict[str, object]) -> QlibValidationStatusRead:
    latest = value["latest"]
    if latest is not None:
        if not isinstance(latest, dict):
            raise ValueError("persisted Qlib summary is invalid")
        result = latest["result"]
        if not isinstance(result, dict):
            raise ValueError("persisted Qlib result is invalid")
        latest = {
            **{key: item for key, item in latest.items() if key != "result"},
            "incremental_rank_ic": result["incremental_rank_ic"],
            "median_lightgbm_rank_ic": result["median_lightgbm_rank_ic"],
            "linear_rank_ic": result["linear_rank_ic"],
        }
    return QlibValidationStatusRead.model_validate({**value, "latest": latest})


@router.get("", response_model=CapitalReadinessLatestResponse)
def latest(
    strategy_version_id: str | None = Query(default=None, min_length=1, max_length=64),
    container: Container = Depends(get_container),
) -> CapitalReadinessLatestResponse:
    value = container.capital_reference.latest(strategy_version_id)
    try:
        assessment = None if value is None else _assessment_read(value)
    except (KeyError, TypeError, ValueError):
        raise ApiError(409, "evidence_corrupt", "Capital evidence failed verification.") from None
    return CapitalReadinessLatestResponse(assessment=assessment)


@router.get("/qlib", response_model=QlibValidationStatusRead)
def qlib_status(
    strategy_version_id: str | None = Query(default=None, min_length=1, max_length=64),
    container: Container = Depends(get_container),
) -> QlibValidationStatusRead:
    try:
        return _qlib_status(container.capital_reference.qlib_status(strategy_version_id))
    except (KeyError, TypeError, ValueError):
        raise ApiError(409, "evidence_corrupt", "Qlib evidence failed verification.") from None


def _validate_authority(request: CapitalAuthorityRequest, container: Container) -> None:
    try:
        container.capital_reference.validate_authority(
            request.strategy_version_id, request.context_snapshot_id
        )
    except KeyError:
        raise ApiError(404, "not_found", "The capital evidence authority was not found.") from None
    except ValueError:
        raise ApiError(
            409,
            "invalid_authority",
            "Capital reference requires a completed, bound LIVE research strategy.",
        ) from None


@router.post("/qlib", status_code=202, response_model=RunAccepted)
def run_qlib(
    request: CapitalAuthorityRequest,
    container: Container = Depends(get_container),
) -> RunAccepted:
    _validate_authority(request, container)
    return RunAccepted(
        run_id=container.runs.submit(
            "qlib_validation",
            lambda: container.capital_reference.run_qlib(
                request.strategy_version_id, request.context_snapshot_id
            )["id"],
        )
    )


@router.post("/assess", status_code=202, response_model=RunAccepted)
def assess(
    request: CapitalAuthorityRequest,
    container: Container = Depends(get_container),
) -> RunAccepted:
    _validate_authority(request, container)
    return RunAccepted(
        run_id=container.runs.submit(
            "capital_readiness",
            lambda: container.capital_reference.assess(
                request.strategy_version_id, request.context_snapshot_id
            )["id"],
        )
    )


@router.post("/execution-observations", status_code=201, response_model=ExecutionObservationRead)
def execution_observation(
    request: ExecutionObservationRequest,
    container: Container = Depends(get_container),
) -> ExecutionObservationRead:
    try:
        value = container.capital_reference.record_execution_observation(
            strategy_version_id=request.strategy_version_id,
            signal_id=request.signal_id,
            executed_at=request.executed_at,
            shares=request.shares,
            fill_price=request.fill_price,
            fees=request.fees,
        )
    except KeyError:
        raise ApiError(404, "not_found", "The LIVE signal was not found.") from None
    except ValueError:
        raise ApiError(422, "validation_error", "The execution observation is invalid.") from None
    return ExecutionObservationRead.model_validate(value)


@router.post(
    "/data-license-attestations", status_code=201, response_model=DataLicenseAttestationRead
)
def data_license_attestation(
    request: DataLicenseAttestationRequest,
    container: Container = Depends(get_container),
) -> DataLicenseAttestationRead:
    try:
        value = container.capital_reference.record_data_license_attestation(
            provider=request.provider,
            terms_url=request.terms_url,
            document_checksum=request.document_checksum,
            expires_at=request.expires_at,
            private_research_permitted=request.private_research_permitted,
        )
    except ValueError:
        raise ApiError(
            422,
            "validation_error",
            "The private-research data license attestation is invalid.",
        ) from None
    return DataLicenseAttestationRead.model_validate(value)
