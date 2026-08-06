from fastapi import APIRouter, Depends

from us_stock_quant.api.errors import ApiError
from us_stock_quant.api.routes.dependencies import get_container
from us_stock_quant.api.schemas import RefreshRequest, RunAccepted
from us_stock_quant.application.container import Container

router = APIRouter(prefix="/api/v1", tags=["system"])


@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "us-stock-quant", "api_version": "v1"}


@router.get("/data/status")
def data_status(container: Container = Depends(get_container)) -> dict[str, object]:
    return container.data.status()


@router.post("/data/refresh", status_code=202, response_model=RunAccepted)
def refresh_data(
    request: RefreshRequest,
    container: Container = Depends(get_container),
) -> RunAccepted:
    if request.mode.value == "live":
        raise ApiError(
            503,
            "live_refresh_unavailable",
            "Live refresh requires network access and is not available in this offline run.",
            retryable=True,
        )
    run_id = container.runs.submit("data_refresh", lambda: container.data.ensure_demo().id)
    return RunAccepted(run_id=run_id)


@router.get("/runs/{run_id}")
def get_run(run_id: str, container: Container = Depends(get_container)) -> dict[str, object]:
    run = container.runs.get(run_id)
    if run is None:
        raise ApiError(404, "not_found", f"Run {run_id} was not found.", details={"run_id": run_id})
    return run
