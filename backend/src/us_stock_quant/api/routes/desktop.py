from pathlib import Path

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
from us_stock_quant.desktop.diagnostics import DiagnosticExporter
from us_stock_quant.infrastructure.schema_revision import CURRENT_SCHEMA_REVISION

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


@router.get("/backups")
def backups(container: Container = Depends(get_container)) -> dict[str, object]:
    if container.backups is None:
        return {"items": []}
    try:
        items = container.backups.list()
    except (OSError, ValueError):
        raise ApiError(503, "backup_unavailable", "Local backups could not be verified.") from None
    return {
        "items": [
            {
                "backup_id": item.backup_id,
                "kind": item.kind,
                "created_at": item.created_at,
                "schema_revision": item.schema_revision,
                "verified": True,
            }
            for item in reversed(items[-20:])
        ]
    }


@router.post("/backups", status_code=201)
def create_backup(container: Container = Depends(get_container)) -> dict[str, object]:
    if container.backups is None:
        raise ApiError(503, "backup_unavailable", "Local backup service is unavailable.")
    try:
        item = container.backups.create("daily")
        container.backups.verify(item.backup_id)
        container.backups.prune()
    except (OSError, ValueError):
        raise ApiError(
            503, "backup_failed", "A verified local backup could not be created."
        ) from None
    return {
        "backup_id": item.backup_id,
        "kind": item.kind,
        "created_at": item.created_at,
        "schema_revision": item.schema_revision,
        "verified": True,
    }


@router.post("/diagnostics", status_code=201)
def export_diagnostics(container: Container = Depends(get_container)) -> dict[str, str]:
    database_path = Path(str(container.database.engine.url.database)).resolve()
    provider_states = {
        str(item["provider_id"]): (
            "configured"
            if any(bool(value) for value in item["secret_present"].values())
            or not item["credential_fields"]
            else "unconfigured"
        )
        for item in container.provider_configuration.list()
    }
    summary = container.desktop_scheduler.summary()
    counts = summary.get("counts")
    safe_counts = (
        {str(key): int(value) for key, value in counts.items()} if isinstance(counts, dict) else {}
    )
    try:
        archive = DiagnosticExporter(database_path.parent / "diagnostics").export_safe(
            build={"version": "0.2.0", "target": "aarch64-apple-darwin"},
            schema_revision=CURRENT_SCHEMA_REVISION,
            provider_states=provider_states,
            task_counts=safe_counts,
        )
    except (OSError, ValueError):
        raise ApiError(
            503, "diagnostic_export_failed", "Safe diagnostics could not be exported."
        ) from None
    return {"diagnostic_id": archive.stem, "path": str(archive)}
