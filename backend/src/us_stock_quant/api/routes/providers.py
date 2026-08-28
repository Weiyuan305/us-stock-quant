from fastapi import APIRouter, Depends

from us_stock_quant.api.errors import ApiError
from us_stock_quant.api.routes.dependencies import get_container
from us_stock_quant.api.schemas import (
    ActiveDataAuthorityResponse,
    DataAuthorityConfirmationRequest,
    DataAuthorityRequirementsResponse,
    DataAuthorityStatusResponse,
    DataAuthorityTermsRefreshRequest,
    DataUsageGrantRead,
    DataUsageGrantRequest,
    ProviderStatusResponse,
)
from us_stock_quant.application.container import Container
from us_stock_quant.application.data_authority_onboarding import (
    AuthorityRequirementError,
    TermsCaptureRequiredError,
    TermsDocumentChangedError,
)

router = APIRouter(prefix="/api/v1/providers", tags=["providers"])


@router.get("/status", response_model=ProviderStatusResponse)
def status(container: Container = Depends(get_container)) -> dict:
    return container.provider_health.status()


@router.get("/data-authority/active", response_model=ActiveDataAuthorityResponse)
def active_data_authority(container: Container = Depends(get_container)) -> dict:
    return container.data_authorities.active_status()


@router.get("/data-authority/status", response_model=DataAuthorityStatusResponse)
def data_authority_status(container: Container = Depends(get_container)) -> dict:
    return container.data_authorities.status()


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


@router.get(
    "/data-authority/requirements",
    response_model=DataAuthorityRequirementsResponse,
)
def data_authority_requirements(container: Container = Depends(get_container)) -> dict:
    return {"items": list(container.data_authority_onboarding.status())}


@router.post(
    "/data-authority/requirements/refresh",
    response_model=DataAuthorityRequirementsResponse,
)
def refresh_data_authority_requirements(
    request: DataAuthorityTermsRefreshRequest,
    container: Container = Depends(get_container),
) -> dict:
    try:
        items = container.data_authority_onboarding.refresh_terms(
            tuple(request.requirement_ids)
        )
    except AuthorityRequirementError:
        raise ApiError(
            422,
            "validation_error",
            "The data authority requirement is invalid.",
        ) from None
    except ValueError:
        raise ApiError(
            503,
            "provider_unavailable",
            "The official terms document could not be captured.",
            retryable=True,
        ) from None
    return {"items": list(items)}


@router.post(
    "/data-authority/confirmations",
    status_code=201,
    response_model=DataUsageGrantRead,
)
def confirm_data_authority(
    request: DataAuthorityConfirmationRequest,
    container: Container = Depends(get_container),
) -> dict:
    try:
        grant = container.data_authority_onboarding.confirm(
            requirement_id=request.requirement_id,
            document_checksum=request.document_checksum,
            expires_at=request.expires_at,
            confirmed=request.confirmed,
        )
    except TermsCaptureRequiredError:
        raise ApiError(
            409,
            "terms_capture_required",
            "Capture the current official terms before confirming this dataset.",
        ) from None
    except TermsDocumentChangedError:
        raise ApiError(
            409,
            "terms_document_changed",
            "The official terms changed; review the new document before confirming.",
        ) from None
    except (AuthorityRequirementError, ValueError):
        raise ApiError(
            422,
            "validation_error",
            "The data authority confirmation is invalid.",
        ) from None
    return {
        "provider": grant.provider,
        "dataset": grant.dataset,
        "license_attestation_id": grant.license_attestation_id,
        "permissions": list(grant.permissions),
        "expires_at": grant.expires_at,
        "checksum": grant.checksum,
    }
