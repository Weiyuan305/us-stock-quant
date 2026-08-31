from dataclasses import asdict, is_dataclass

from fastapi import APIRouter, Depends

from us_stock_quant.api.errors import ApiError
from us_stock_quant.api.routes.dependencies import get_container
from us_stock_quant.api.schemas import (
    ProviderConfigurationRead,
    ProviderConfigurationResponse,
    ProviderConfigurationUpdateRequest,
    ProviderConnectionResponse,
)
from us_stock_quant.application.container import Container

router = APIRouter(prefix="/api/v1/provider-configurations", tags=["provider-configurations"])


@router.get("", response_model=ProviderConfigurationResponse)
def list_provider_configurations(
    container: Container = Depends(get_container),
) -> dict[str, object]:
    return {"items": list(container.provider_configuration.list())}


@router.get("/{provider_id}", response_model=ProviderConfigurationRead)
def get_provider_configuration(
    provider_id: str,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    try:
        return container.provider_configuration.get(provider_id)
    except LookupError:
        raise ApiError(404, "provider_not_found", "The provider is not supported.") from None


@router.put("/{provider_id}", response_model=ProviderConfigurationRead)
def update_provider_configuration(
    provider_id: str,
    request: ProviderConfigurationUpdateRequest,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    try:
        return container.provider_configuration.update(
            provider_id,
            enabled=request.enabled,
            non_secret=request.non_secret,
            secret_suffix=request.secret_suffix,
        )
    except LookupError:
        raise ApiError(404, "provider_not_found", "The provider is not supported.") from None
    except ValueError:
        raise ApiError(
            422,
            "validation_error",
            "The provider configuration is invalid.",
        ) from None


@router.post("/{provider_id}/test", response_model=ProviderConnectionResponse)
def test_provider_configuration(
    provider_id: str,
    container: Container = Depends(get_container),
) -> object:
    try:
        result = container.provider_configuration.test(provider_id)
    except LookupError:
        raise ApiError(404, "provider_not_found", "The provider is not supported.") from None
    return asdict(result) if is_dataclass(result) else result
