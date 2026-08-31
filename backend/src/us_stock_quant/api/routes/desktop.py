from fastapi import APIRouter, Depends

from us_stock_quant.api.errors import ApiError
from us_stock_quant.api.routes.dependencies import get_container
from us_stock_quant.api.schemas import DesktopOnboardingRead, DesktopOnboardingUpdateRequest
from us_stock_quant.application.container import Container

router = APIRouter(prefix="/api/v1/desktop", tags=["desktop"])


@router.get("/onboarding", response_model=DesktopOnboardingRead)
def onboarding(container: Container = Depends(get_container)) -> dict[str, object]:
    return container.desktop_onboarding.read()


@router.put("/onboarding", response_model=DesktopOnboardingRead)
def update_onboarding(
    request: DesktopOnboardingUpdateRequest,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    try:
        return container.desktop_onboarding.visit(request.requested_step)
    except LookupError:
        raise ApiError(
            409,
            "onboarding_incomplete",
            "Complete every verified setup step before opening Northstar.",
        ) from None
    except ValueError:
        raise ApiError(422, "validation_error", "The onboarding step is invalid.") from None
