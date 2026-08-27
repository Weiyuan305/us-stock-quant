from fastapi import APIRouter, Depends

from us_stock_quant.api.routes.dependencies import get_container
from us_stock_quant.api.schemas import ActiveDataAuthorityResponse, ProviderStatusResponse
from us_stock_quant.application.container import Container

router = APIRouter(prefix="/api/v1/providers", tags=["providers"])


@router.get("/status", response_model=ProviderStatusResponse)
def status(container: Container = Depends(get_container)) -> dict:
    return container.provider_health.status()


@router.get("/data-authority/active", response_model=ActiveDataAuthorityResponse)
def active_data_authority(container: Container = Depends(get_container)) -> dict:
    return container.data_authorities.active_status()
