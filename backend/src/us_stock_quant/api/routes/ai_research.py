from typing import Annotated

from fastapi import APIRouter, Depends, Query

from us_stock_quant.api.errors import ApiError
from us_stock_quant.api.routes.dependencies import get_container
from us_stock_quant.api.schemas import AiResearchRunRequest, RunAccepted
from us_stock_quant.application.ai_research import AiResearchResultError
from us_stock_quant.application.container import Container

router = APIRouter(prefix="/api/v1/ai-research", tags=["ai-research"])

AI_ANALYSTS = {"market", "social", "news", "fundamentals"}


def _safe_run_error(value: object) -> dict[str, object] | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        return {
            "code": "run_failed",
            "message": "The background operation failed.",
            "details": {},
            "retryable": False,
        }
    code = value.get("code")
    message = value.get("message")
    retryable = value.get("retryable")
    details = value.get("details")
    if (
        code == "ai_research_failed"
        and isinstance(details, dict)
        and details.get("returncode") in {-2, -15}
    ):
        return {
            "code": "ai_research_interrupted",
            "message": "AI 投研任务因本机服务停止或进程中断而终止，请重新运行。",
            "details": {},
            "retryable": True,
        }
    if type(code) is not str or not code or type(message) is not str or not message:
        return {
            "code": "run_failed",
            "message": "The background operation failed.",
            "details": {},
            "retryable": False,
        }
    return {
        "code": code,
        "message": message,
        "details": {},
        "retryable": retryable if type(retryable) is bool else False,
    }


def _result_summary(container: Container, result_id: object) -> dict[str, object] | None:
    if type(result_id) is not str:
        return None
    try:
        payload = container.ai_research.result(result_id)
    except (AiResearchResultError, OSError, TypeError, ValueError):
        return None
    ticker = payload.get("ticker")
    analysis_date = payload.get("analysis_date")
    depth = payload.get("depth")
    analysts = payload.get("analysts")
    signal = payload.get("signal")
    if (
        type(ticker) is not str
        or not ticker
        or type(analysis_date) is not str
        or not analysis_date
        or type(depth) is not int
        or not 1 <= depth <= 3
        or not isinstance(analysts, list)
        or not analysts
        or len(analysts) > len(AI_ANALYSTS)
        or any(type(item) is not str or item not in AI_ANALYSTS for item in analysts)
        or len(set(analysts)) != len(analysts)
        or type(signal) is not str
        or not signal
    ):
        return None
    return {
        "ticker": ticker,
        "analysis_date": analysis_date,
        "depth": depth,
        "analysts": analysts,
        "signal": signal,
    }


def _safe_request(value: object) -> dict[str, object] | None:
    try:
        request = AiResearchRunRequest.model_validate(value)
    except (TypeError, ValueError):
        return None
    return {
        "ticker": request.ticker,
        "analysis_date": request.analysis_date.isoformat(),
        "depth": request.depth,
        "analysts": list(request.analysts),
    }


@router.get("/status")
def status(container: Container = Depends(get_container)) -> dict[str, bool | str | None]:
    return container.ai_research.status()


@router.get("/runs")
def recent_runs(
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    try:
        runs, next_cursor = container.runs.list(
            kind="ai_single_stock",
            limit=limit,
            cursor=cursor,
        )
    except ValueError:
        raise ApiError(
            422,
            "invalid_ai_research_cursor",
            "AI research history cursor is invalid.",
        ) from None
    return {
        "items": [
            {
                "id": run["id"],
                "kind": run["kind"],
                "state": run["state"],
                "progress": run["progress"],
                "result_id": run["result_id"],
                "error": _safe_run_error(run["error"]),
                "created_at": run["created_at"],
                "updated_at": run["updated_at"],
                "request": _safe_request(run.get("request")),
                "summary": (
                    _result_summary(container, run["result_id"])
                    if run["state"] == "succeeded"
                    else None
                ),
            }
            for run in runs
        ],
        "next_cursor": next_cursor,
    }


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
        request={
            "ticker": request.ticker,
            "analysis_date": request.analysis_date.isoformat(),
            "depth": request.depth,
            "analysts": list(analysts),
        },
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
