from fastapi import APIRouter, Depends

from us_stock_quant.api.routes.dependencies import get_container
from us_stock_quant.application.container import Container
from us_stock_quant.domain.models import DataMode

router = APIRouter(prefix="/api/v1/market", tags=["market"])


@router.get("/overview")
def overview(
    mode: DataMode = DataMode.LIVE,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    return container.market.overview(mode)
