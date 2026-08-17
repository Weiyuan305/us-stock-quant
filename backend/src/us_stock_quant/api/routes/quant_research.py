from fastapi import APIRouter, Depends, Query

from us_stock_quant.api.errors import ApiError
from us_stock_quant.api.routes.dependencies import get_container
from us_stock_quant.api.schemas import (
    QuantResearchAccepted,
    QuantResearchApprovalRequest,
    QuantResearchCreateRequest,
    QuantResearchRunRead,
    QuantResearchRunsResponse,
    QuantResearchTimelineResponse,
)
from us_stock_quant.application.container import Container

router = APIRouter(prefix="/api/v1/quant-research", tags=["quant-research"])


@router.post("/runs", status_code=202, response_model=QuantResearchAccepted)
def create_run(
    request: QuantResearchCreateRequest,
    container: Container = Depends(get_container),
) -> QuantResearchAccepted:
    run_id = container.quant_research.create(
        question=request.question,
        max_rounds=request.max_rounds,
        include_trading_reports=request.include_trading_reports,
    )
    run = container.quant_research.get(run_id)
    state = run["state"] if run is not None else "queued"
    return QuantResearchAccepted(run_id=run_id, state=state)


@router.get("/runs", response_model=QuantResearchRunsResponse)
def list_runs(
    limit: int = Query(default=20, ge=1, le=50),
    cursor: str | None = None,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    try:
        items, next_cursor = container.quant_research.list(limit=limit, cursor=cursor)
    except ValueError:
        raise ApiError(422, "invalid_cursor", "The research history cursor is invalid.") from None
    return {"items": items, "next_cursor": next_cursor}


@router.get("/runs/{run_id}", response_model=QuantResearchRunRead)
def get_run(
    run_id: str,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    run = container.quant_research.get(run_id)
    if run is None:
        raise ApiError(404, "not_found", "The quantitative research run was not found.")
    return run


@router.get("/runs/{run_id}/timeline", response_model=QuantResearchTimelineResponse)
def timeline(
    run_id: str,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    try:
        items = container.quant_research.timeline(run_id)
    except KeyError:
        raise ApiError(404, "not_found", "The quantitative research run was not found.") from None
    return {"items": items}


@router.post("/runs/{run_id}/approve", status_code=202, response_model=QuantResearchAccepted)
def approve(
    run_id: str,
    request: QuantResearchApprovalRequest,
    container: Container = Depends(get_container),
) -> QuantResearchAccepted:
    try:
        container.quant_research.approve(
            run_id,
            approved=request.approved,
            note=request.note,
        )
    except KeyError:
        raise ApiError(404, "not_found", "The quantitative research run was not found.") from None
    except ValueError:
        raise ApiError(409, "invalid_run_state", "The run is not awaiting approval.") from None
    run = container.quant_research.get(run_id)
    state = run["state"] if run is not None else "running"
    return QuantResearchAccepted(run_id=run_id, state=state)


@router.post("/runs/{run_id}/resume", status_code=202, response_model=QuantResearchAccepted)
def resume(
    run_id: str,
    container: Container = Depends(get_container),
) -> QuantResearchAccepted:
    try:
        container.quant_research.resume(run_id)
    except KeyError:
        raise ApiError(404, "not_found", "The quantitative research run was not found.") from None
    except ValueError:
        raise ApiError(409, "invalid_run_state", "The run is not paused.") from None
    return QuantResearchAccepted(run_id=run_id, state="queued")


@router.post("/runs/{run_id}/cancel", status_code=202, response_model=QuantResearchAccepted)
def cancel(
    run_id: str,
    container: Container = Depends(get_container),
) -> QuantResearchAccepted:
    try:
        container.quant_research.cancel(run_id)
    except KeyError:
        raise ApiError(404, "not_found", "The quantitative research run was not found.") from None
    return QuantResearchAccepted(run_id=run_id, state="cancelled")


@router.get("/runs/{run_id}/report")
def report(
    run_id: str,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    try:
        value = container.quant_research.report(run_id)
    except KeyError:
        raise ApiError(404, "not_found", "The quantitative research run was not found.") from None
    if value is None:
        raise ApiError(409, "report_unavailable", "The research report is not available yet.")
    return value
