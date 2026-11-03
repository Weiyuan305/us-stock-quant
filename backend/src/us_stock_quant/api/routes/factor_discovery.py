import logging

from fastapi import APIRouter, Depends, Query

from us_stock_quant.api.errors import ApiError
from us_stock_quant.api.routes.dependencies import get_container
from us_stock_quant.api.schemas import (
    FactorDiscoveryBatchListRead,
    FactorDiscoveryBatchRead,
    FactorDiscoveryCreateRequest,
)
from us_stock_quant.application.container import Container
from us_stock_quant.application.factor_discovery import (
    FactorDiscoveryContextUnavailableError,
)

router = APIRouter(
    prefix="/api/v1/research/factor-discovery-batches",
    tags=["factor-discovery"],
)

logger = logging.getLogger(__name__)


def _service(container: Container):  # type: ignore[no-untyped-def]
    if container.factor_discovery is None:
        raise ApiError(
            503,
            "factor_discovery_unavailable",
            "Factor discovery is not configured for this local runtime.",
        )
    return container.factor_discovery


def _read(batch: object) -> dict[str, object]:
    candidate_fields = (
        "id",
        "sequence",
        "name",
        "family",
        "factor_version_id",
        "trial_attempt_id",
        "recipe_checksum",
        "state",
        "development_evaluation_id",
        "evaluation_id",
        "safe_failure_code",
        "checksum",
    )
    return {
        "id": batch.id,  # type: ignore[attr-defined]
        "template_id": batch.template_id,  # type: ignore[attr-defined]
        "template_checksum": batch.template_checksum,  # type: ignore[attr-defined]
        "context_snapshot_id": batch.context_snapshot_id,  # type: ignore[attr-defined]
        "state": batch.state,  # type: ignore[attr-defined]
        "counts": dict(batch.counts),  # type: ignore[attr-defined]
        "candidates": [
            {field: getattr(candidate, field) for field in candidate_fields}
            for candidate in batch.candidates  # type: ignore[attr-defined]
        ],
        "blend": None if batch.blend is None else dict(batch.blend),  # type: ignore[attr-defined]
        "challenger_strategy_version_id": batch.challenger_strategy_version_id,  # type: ignore[attr-defined]
        "strategy_lifecycle_state": batch.strategy_lifecycle_state,  # type: ignore[attr-defined]
        "backtest_id": batch.backtest_id,  # type: ignore[attr-defined]
        "strategy_failure_code": batch.strategy_failure_code,  # type: ignore[attr-defined]
        "checksum": batch.checksum,  # type: ignore[attr-defined]
        "created_at": batch.created_at,  # type: ignore[attr-defined]
    }


@router.post("", status_code=202, response_model=FactorDiscoveryBatchRead)
def create_batch(
    request: FactorDiscoveryCreateRequest,
    container: Container = Depends(get_container),
):  # type: ignore[no-untyped-def]
    service = _service(container)
    try:
        batch = service.create(
            request.template_id,
            idempotency_key=request.idempotency_key,
        )

        def execute() -> str:
            service.run(batch.id)
            return batch.id

        container.runs.submit("factor_discovery", execute)
        return _read(service.get(batch.id))
    except FactorDiscoveryContextUnavailableError:
        logger.exception("factor discovery LIVE context freeze failed")
        raise ApiError(
            503,
            "factor_discovery_data_not_ready",
            "A complete LIVE point-in-time history is required before factor discovery can run.",
            retryable=True,
        ) from None
    except ValueError:
        raise ApiError(
            409,
            "factor_discovery_conflict",
            "The immutable factor-discovery request conflicts with existing evidence.",
        ) from None
    except Exception:
        raise ApiError(
            503,
            "factor_discovery_execution_unavailable",
            "Factor discovery could not be scheduled on this local runtime.",
        ) from None


@router.get("", response_model=FactorDiscoveryBatchListRead)
def list_batches(
    limit: int = Query(default=20, ge=1, le=50),
    cursor: str | None = None,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    service = _service(container)
    try:
        items, next_cursor = service.list(limit=limit, cursor=cursor)
    except ValueError:
        raise ApiError(
            422,
            "invalid_cursor",
            "The factor-discovery history cursor is invalid.",
        ) from None
    return {"items": [_read(item) for item in items], "next_cursor": next_cursor}


@router.get("/{batch_id}", response_model=FactorDiscoveryBatchRead)
def get_batch(
    batch_id: str,
    container: Container = Depends(get_container),
):  # type: ignore[no-untyped-def]
    try:
        return _read(_service(container).get(batch_id))
    except KeyError:
        raise ApiError(404, "not_found", "The factor-discovery batch was not found.") from None
    except ValueError:
        raise ApiError(
            409,
            "factor_discovery_authority_invalid",
            "The factor-discovery evidence chain could not be verified.",
        ) from None


@router.post("/{batch_id}/resume", status_code=202, response_model=FactorDiscoveryBatchRead)
def resume_batch(
    batch_id: str,
    container: Container = Depends(get_container),
):  # type: ignore[no-untyped-def]
    service = _service(container)
    try:

        def execute() -> str:
            service.resume(batch_id)
            return batch_id

        container.runs.submit(
            "factor_discovery_resume",
            execute,
            request={"batch_id": batch_id},
            reuse_active=True,
        )
        return _read(service.get(batch_id))
    except KeyError:
        raise ApiError(404, "not_found", "The factor-discovery batch was not found.") from None
    except (ValueError, NotImplementedError):
        raise ApiError(
            409,
            "factor_discovery_not_retryable",
            "Only a retryable execution failure can be resumed.",
        ) from None
    except Exception:
        raise ApiError(
            503,
            "factor_discovery_execution_unavailable",
            "Factor discovery could not be scheduled on this local runtime.",
        ) from None


__all__ = ["router"]
