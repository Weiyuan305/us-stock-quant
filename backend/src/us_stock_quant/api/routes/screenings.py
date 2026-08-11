from fastapi import APIRouter, Depends

from us_stock_quant.api.errors import ApiError
from us_stock_quant.api.routes.dependencies import get_container
from us_stock_quant.api.schemas import RunAccepted, ScreeningCreateRequest
from us_stock_quant.application.container import Container
from us_stock_quant.domain.models import DataMode

router = APIRouter(prefix="/api/v1/screenings", tags=["screenings"])


@router.get("/latest")
def latest(
    mode: DataMode = DataMode.LIVE,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    return container.screenings.latest(mode)


@router.post("", status_code=202, response_model=RunAccepted)
def create(
    request: ScreeningCreateRequest,
    container: Container = Depends(get_container),
) -> RunAccepted:
    run_id = container.runs.submit(
        "screening",
        lambda: str(container.screenings.create(request.mode)["id"]),
    )
    return RunAccepted(run_id=run_id)


@router.get("/{screening_id}")
def get(screening_id: str, container: Container = Depends(get_container)) -> dict[str, object]:
    result = container.screenings.get(screening_id)
    if result is None:
        raise ApiError(
            404,
            "not_found",
            f"Screening {screening_id} was not found.",
            details={"screening_id": screening_id},
        )
    return result
