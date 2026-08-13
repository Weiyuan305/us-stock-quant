from fastapi import APIRouter, Depends

from us_stock_quant.api.errors import ApiError
from us_stock_quant.api.routes.dependencies import get_container
from us_stock_quant.api.schemas import PortfolioImportRequest
from us_stock_quant.application.container import Container
from us_stock_quant.domain.models import DataMode

router = APIRouter(prefix="/api/v1/portfolio", tags=["portfolio"])


@router.get("/default")
def default(
    mode: DataMode = DataMode.LIVE,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    return {"portfolio": container.portfolios.default(mode)}


@router.post("/import", status_code=201)
def import_portfolio(
    request: PortfolioImportRequest,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    try:
        return container.portfolios.import_portfolio(
            request.name,
            [position.model_dump() for position in request.positions],
            mode=request.mode,
            cash_balance_usd=request.cash_balance_usd,
        )
    except ValueError as error:
        raise ApiError(422, "validation_error", str(error)) from error


@router.get("/{portfolio_id}/analysis")
def analysis(
    portfolio_id: str,
    mode: DataMode = DataMode.LIVE,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    result = container.portfolios.analysis(portfolio_id, mode=mode)
    if result is None:
        raise ApiError(
            404,
            "not_found",
            f"Portfolio {portfolio_id} was not found.",
            details={"portfolio_id": portfolio_id},
        )
    return result
