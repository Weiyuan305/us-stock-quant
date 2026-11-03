from collections.abc import Callable

from fastapi import APIRouter, Depends

from us_stock_quant.api.errors import ApiError, research_api_error
from us_stock_quant.api.routes.dependencies import get_container
from us_stock_quant.api.schemas import RefreshRequest, RunAccepted
from us_stock_quant.application.container import Container
from us_stock_quant.domain.models import DataMode

router = APIRouter(prefix="/api/v1", tags=["system"])


@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "us-stock-quant", "api_version": "v1"}


@router.get("/data/status")
def data_status(
    mode: DataMode = DataMode.LIVE,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    if mode is DataMode.LIVE and not container.check_live_consistency():
        raise research_api_error("live_refresh_failed")
    return container.data.status(mode)


@router.post("/data/refresh", status_code=202, response_model=RunAccepted)
def refresh_data(
    request: RefreshRequest,
    container: Container = Depends(get_container),
) -> RunAccepted:
    def operation(report: Callable[[float], None]) -> str:
        if request.mode is DataMode.LIVE:
            snapshot = container.live_publication.run(progress=lambda _stage, value: report(value))
        else:
            snapshot = container.data.ensure_demo()
            report(0.7)
            container.screenings.create(request.mode)
            report(0.99)
        return snapshot.id

    run_id = container.runs.submit_progressive(
        "data_refresh",
        operation,
        request={"mode": request.mode.value},
        reuse_active=True,
    )
    return RunAccepted(run_id=run_id)


@router.get("/runs/{run_id}")
def get_run(run_id: str, container: Container = Depends(get_container)) -> dict[str, object]:
    run = container.runs.get(run_id)
    if run is None:
        raise ApiError(404, "not_found", f"Run {run_id} was not found.", details={"run_id": run_id})
    return run
