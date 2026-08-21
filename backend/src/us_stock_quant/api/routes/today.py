from fastapi import APIRouter, Depends

from us_stock_quant.api.routes.dependencies import get_container
from us_stock_quant.api.schemas import CompanyDecisionResponse
from us_stock_quant.application.container import Container
from us_stock_quant.domain.models import DataMode

router = APIRouter(prefix="/api/v1/today", tags=["today"])


@router.get("/decision")
def decision(
    mode: DataMode = DataMode.LIVE,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    return container.today.get(mode)


@router.get(
    "/decisions/{decision_id}/companies/{ticker}",
    response_model=CompanyDecisionResponse,
)
def company_decision(
    decision_id: str,
    ticker: str,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    try:
        return container.company_decisions.get(decision_id, ticker)
    except KeyError as error:
        from us_stock_quant.api.routes.stocks import not_found

        raise not_found(ticker) from error
