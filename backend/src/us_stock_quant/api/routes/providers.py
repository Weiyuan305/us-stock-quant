from fastapi import APIRouter, Depends

from us_stock_quant.api.errors import ApiError
from us_stock_quant.api.routes.dependencies import get_container
from us_stock_quant.api.schemas import (
    ActiveDataAuthorityResponse,
    DataUsageGrantRead,
    DataUsageGrantRequest,
    ProviderStatusResponse,
)
from us_stock_quant.application.container import Container

router = APIRouter(prefix="/api/v1/providers", tags=["providers"])


@router.get("/status", response_model=ProviderStatusResponse)
def status(container: Container = Depends(get_container)) -> dict:
    return container.provider_health.status()


@router.get("/data-authority/active", response_model=ActiveDataAuthorityResponse)
def active_data_authority(container: Container = Depends(get_container)) -> dict:
    return container.data_authorities.active_status()


@router.post("/data-authority/grants", status_code=201, response_model=DataUsageGrantRead)
def create_data_usage_grant(
    request: DataUsageGrantRequest,
    container: Container = Depends(get_container),
) -> dict:
    try:
        grant = container.usage_authority.register(
            provider=request.provider,
            dataset=request.dataset,
            license_attestation_id=request.license_attestation_id,
            permissions=tuple(sorted(set(request.permissions))),
        )
    except LookupError:
        raise ApiError(
            409,
            "license_attestation_required",
            "An active user-attested private-research license is required.",
        ) from None
    except ValueError:
        raise ApiError(422, "validation_error", "The data usage grant is invalid.") from None
    return {
        "provider": grant.provider,
        "dataset": grant.dataset,
        "license_attestation_id": grant.license_attestation_id,
        "permissions": list(grant.permissions),
        "expires_at": grant.expires_at,
        "checksum": grant.checksum,
    }
