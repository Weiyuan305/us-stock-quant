from fastapi import APIRouter, Depends

from us_stock_quant.api.errors import ApiError
from us_stock_quant.api.routes.dependencies import get_container
from us_stock_quant.api.schemas import (
    PortfolioHoldingSyncRead,
    PortfolioImportRequest,
    PortfolioImportResponse,
    RunAccepted,
)
from us_stock_quant.application.container import Container
from us_stock_quant.domain.models import DataMode

router = APIRouter(prefix="/api/v1/portfolio", tags=["portfolio"])


@router.get("/default")
def default(
    mode: DataMode = DataMode.LIVE,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    return {"portfolio": container.portfolios.default(mode)}


@router.post("/import", response_model=PortfolioImportResponse, status_code=201)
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


@router.get("/{portfolio_id}/sync", response_model=PortfolioHoldingSyncRead)
def sync_status(
    portfolio_id: str,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    result = container.holding_sync.status(portfolio_id)
    if result is None:
        raise ApiError(
            404,
            "not_found",
            "Portfolio holding synchronization was not found.",
            details={"portfolio_id": portfolio_id},
        )
    return result


@router.post("/{portfolio_id}/sync", response_model=RunAccepted, status_code=202)
def retry_sync(
    portfolio_id: str,
    container: Container = Depends(get_container),
) -> RunAccepted:
    try:
        return RunAccepted(run_id=container.holding_sync.retry(portfolio_id))
    except ValueError as error:
        raise ApiError(
            404,
            "not_found",
            "Portfolio holding synchronization was not found.",
            details={"portfolio_id": portfolio_id},
        ) from error
