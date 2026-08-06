from fastapi import APIRouter, Depends

from us_stock_quant.api.routes.dependencies import get_container
from us_stock_quant.application.container import Container

router = APIRouter(prefix="/api/v1/market", tags=["market"])


@router.get("/overview")
def overview(container: Container = Depends(get_container)) -> dict[str, object]:
    return container.market.overview()
