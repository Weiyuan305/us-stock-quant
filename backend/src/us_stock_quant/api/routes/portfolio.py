from fastapi import APIRouter, Depends

from us_stock_quant.api.errors import ApiError
from us_stock_quant.api.routes.dependencies import get_container
from us_stock_quant.api.schemas import PortfolioImportRequest
from us_stock_quant.application.container import Container

router = APIRouter(prefix="/api/v1/portfolio", tags=["portfolio"])


@router.get("/default")
def default(container: Container = Depends(get_container)) -> dict[str, object]:
    return {"portfolio": container.portfolios.default()}


@router.post("/import", status_code=201)
def import_portfolio(
    request: PortfolioImportRequest,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    try:
        return container.portfolios.import_portfolio(
            request.name,
            [position.model_dump() for position in request.positions],
        )
    except ValueError as error:
        raise ApiError(422, "validation_error", str(error)) from error


@router.get("/{portfolio_id}/analysis")
def analysis(portfolio_id: str, container: Container = Depends(get_container)) -> dict[str, object]:
    result = container.portfolios.analysis(portfolio_id)
    if result is None:
        raise ApiError(
            404,
            "not_found",
            f"Portfolio {portfolio_id} was not found.",
            details={"portfolio_id": portfolio_id},
        )
    return result
