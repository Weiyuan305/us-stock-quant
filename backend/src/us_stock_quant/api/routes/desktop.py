from fastapi import APIRouter, Depends

from us_stock_quant.api.errors import ApiError
from us_stock_quant.api.routes.dependencies import get_container
from us_stock_quant.api.schemas import (
    DesktopOnboardingRead,
    DesktopOnboardingUpdateRequest,
    DesktopTaskPauseRequest,
    DesktopTaskSummary,
)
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


@router.get("/tasks", response_model=DesktopTaskSummary)
def tasks(container: Container = Depends(get_container)) -> dict[str, object]:
    return container.desktop_scheduler.summary()


@router.post("/tasks/refresh", response_model=DesktopTaskSummary)
async def refresh_tasks(container: Container = Depends(get_container)) -> dict[str, object]:
    return await container.desktop_scheduler.tick()


@router.put("/tasks/pause", response_model=DesktopTaskSummary)
def pause_tasks(
    request: DesktopTaskPauseRequest,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    container.desktop_scheduler.set_paused(request.paused)
    return container.desktop_scheduler.summary()
