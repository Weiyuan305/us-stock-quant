from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from us_stock_quant.api.errors import ApiError
from us_stock_quant.api.routes.dependencies import get_container
from us_stock_quant.api.routes.research_promotion import factor_version_list
from us_stock_quant.api.schemas import (
    ExperimentCreateRequest,
    FactorStudyCreateRequest,
    FactorVersionListResponse,
    LegacyFactorStudyListResponse,
    ResearchNoteCreateRequest,
    RunAccepted,
    SignalBatchesResponse,
    SignalCreateRequest,
    StrategyEvidenceRead,
)
from us_stock_quant.application.container import Container
from us_stock_quant.domain.models import DataMode

router = APIRouter(prefix="/api/v1/research", tags=["research"])


@router.get("/sizing-challengers")
def sizing_challengers(
    container: Container = Depends(get_container),
) -> dict[str, object]:
    if container.risk_budget_research is None:
        raise ApiError(503, "service_unavailable", "Sizing research is not configured.")
    try:
        return container.risk_budget_research.latest()
    except (KeyError, ValueError) as error:
        raise ApiError(
            409,
            "data_unavailable",
            "LIVE point-in-time evidence is insufficient for the sizing challenger.",
            details={"reason": str(error)},
        ) from error


@router.get("/strategy-evidence", response_model=StrategyEvidenceRead)
def strategy_evidence(
    mode: DataMode = DataMode.LIVE,
    container: Container = Depends(get_container),
) -> dict[str, object] | FactorVersionListResponse:
    try:
        return container.research.strategy_evidence(mode)
    except KeyError:
        raise ApiError(
            409,
            "data_unavailable",
            f"No {mode.value} snapshot is available for strategy evidence.",
        ) from None


@router.get(
    "/factors",
    response_model=FactorVersionListResponse | LegacyFactorStudyListResponse,
)
def factors(
    request: Request,
    mode: DataMode | None = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    cursor: Annotated[str | None, Query(min_length=1, max_length=512)] = None,
    container: Container = Depends(get_container),
) -> FactorVersionListResponse | LegacyFactorStudyListResponse:
    if "mode" in request.query_params:
        assert mode is not None
        return LegacyFactorStudyListResponse(items=container.research.factor_studies(mode))
    return factor_version_list(container, limit=limit, cursor=cursor)


@router.post("/factors", status_code=202, response_model=RunAccepted)
def create_factor(
    request: FactorStudyCreateRequest,
    container: Container = Depends(get_container),
) -> RunAccepted:
    return RunAccepted(
        run_id=container.runs.submit(
            "factor_study",
            lambda: container.research.create_factor_study(request.factor, mode=request.mode),
        )
    )


@router.get("/experiments")
def experiments(
    mode: DataMode = DataMode.LIVE,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    return {"items": container.research.experiments(mode)}


@router.post("/experiments", status_code=202, response_model=RunAccepted)
def create_experiment(
    request: ExperimentCreateRequest,
    container: Container = Depends(get_container),
) -> RunAccepted:
    return RunAccepted(
        run_id=container.runs.submit(
            "experiment",
            lambda: container.research.create_experiment(request.name, mode=request.mode),
        )
    )


@router.get("/experiments/{experiment_id}/notes")
def experiment_notes(
    experiment_id: str,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    items = container.research.notes(experiment_id)
    if items is None:
        raise ApiError(404, "not_found", f"Experiment {experiment_id} was not found.")
    return {"items": items}


@router.post("/experiments/{experiment_id}/notes", status_code=201)
def add_experiment_note(
    experiment_id: str,
    request: ResearchNoteCreateRequest,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    note = container.research.add_note(experiment_id, request.content)
    if note is None:
        raise ApiError(404, "not_found", f"Experiment {experiment_id} was not found.")
    return note


@router.get("/signals", response_model=SignalBatchesResponse)
def signals(
    mode: DataMode = DataMode.LIVE,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    return {"batches": container.research.signals(mode)}


@router.post("/signals", status_code=202, response_model=RunAccepted)
def create_signals(
    request: SignalCreateRequest,
    container: Container = Depends(get_container),
) -> RunAccepted:
    def operation() -> str | None:
        if request.strategy == "price-baseline-v2":
            return container.signal_observations.generate(request.mode)
        return container.research.create_signals(request.mode)

    return RunAccepted(run_id=container.runs.submit("signals", operation))
