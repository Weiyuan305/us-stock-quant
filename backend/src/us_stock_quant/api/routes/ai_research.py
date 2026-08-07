from fastapi import APIRouter, Depends

from us_stock_quant.api.errors import ApiError
from us_stock_quant.api.routes.dependencies import get_container
from us_stock_quant.api.schemas import AiResearchRunRequest, RunAccepted
from us_stock_quant.application.ai_research import AiResearchResultError
from us_stock_quant.application.container import Container

router = APIRouter(prefix="/api/v1/ai-research", tags=["ai-research"])


@router.get("/status")
def status(container: Container = Depends(get_container)) -> dict[str, bool | str]:
    return container.ai_research.status()


@router.post("/runs", status_code=202, response_model=RunAccepted)
def create_run(
    request: AiResearchRunRequest,
    container: Container = Depends(get_container),
) -> RunAccepted:
    engine_status = container.ai_research.status()
    if not engine_status["environment_ready"]:
        raise ApiError(
            409,
            "ai_research_unavailable",
            str(engine_status["message"]),
        )
    analysts = tuple(request.analysts)
    run_id = container.runs.submit(
        "ai_single_stock",
        lambda: container.ai_research.analyze(
            request.ticker,
            request.analysis_date.isoformat(),
            depth=request.depth,
            analysts=analysts,
        ),
    )
    return RunAccepted(run_id=run_id)


@router.get("/results/{result_id}")
def result(
    result_id: str,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    try:
        return container.ai_research.result(result_id)
    except AiResearchResultError as error:
        raise ApiError(404, "not_found", error.message, details=error.details) from error
