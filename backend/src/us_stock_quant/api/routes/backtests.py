from fastapi import APIRouter, Depends

from us_stock_quant.api.errors import RESEARCH_ERROR_MESSAGES, ApiError, ResearchOperationError
from us_stock_quant.api.routes.dependencies import get_container
from us_stock_quant.api.schemas import (
    BacktestCreateRequest,
    RunAccepted,
    VersionedBacktestRequest,
)
from us_stock_quant.application.container import Container
from us_stock_quant.domain.errors import DomainError
from us_stock_quant.domain.models import DataMode

router = APIRouter(prefix="/api/v1/backtests", tags=["backtests"])


@router.post("", status_code=202, response_model=RunAccepted)
def create(
    request: BacktestCreateRequest,
    container: Container = Depends(get_container),
) -> RunAccepted:
    run_id = container.runs.submit(
        "backtest",
        lambda: container.backtests.create(
            request.mode,
            {"cost_bps": request.cost_bps, "target_size": request.target_size},
        ),
    )
    return RunAccepted(run_id=run_id)


@router.post("/versioned", status_code=202, response_model=RunAccepted)
def create_versioned(
    request: VersionedBacktestRequest,
    container: Container = Depends(get_container),
) -> RunAccepted:
    def operation() -> str:
        try:
            result = container.backtests.create_versioned(
                request.strategy_version_id,
                request.context_snapshot_id,
                protocol=request.protocol,
            )
        except DomainError as error:
            code = {
                "insufficient_data": "insufficient_history",
                "mode_mismatch": "point_in_time_invalid",
                "stale_data": "stale_evidence",
            }.get(error.code, error.code)
            if code not in RESEARCH_ERROR_MESSAGES:
                code = "backtest_execution_failed"
            raise ResearchOperationError(code) from None
        result_id = result.get("id") if isinstance(result, dict) else getattr(result, "id", None)
        if type(result_id) is not str or not result_id:
            raise RuntimeError("versioned backtest returned an invalid identity")
        return result_id

    run_id = container.runs.submit(
        "versioned_backtest",
        operation,
        request={
            "strategy_version_id": request.strategy_version_id,
            "context_snapshot_id": request.context_snapshot_id,
            "protocol": request.protocol,
        },
    )
    return RunAccepted(run_id=run_id)


@router.get("")
def list_backtests(
    mode: DataMode = DataMode.LIVE,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    return {"items": container.backtests.list(mode)}


@router.get("/{backtest_id}")
def get(backtest_id: str, container: Container = Depends(get_container)) -> dict[str, object]:
    result = container.backtests.get(backtest_id)
    if result is None:
        raise ApiError(404, "not_found", f"Backtest {backtest_id} was not found.")
    return result


@router.get("/{backtest_id}/equity")
def equity(backtest_id: str, container: Container = Depends(get_container)) -> dict[str, object]:
    points = container.backtests.equity(backtest_id)
    if points is None:
        raise ApiError(404, "not_found", f"Backtest {backtest_id} was not found.")
    return {"backtest_id": backtest_id, "points": points}


@router.get("/{backtest_id}/trades")
def trades(backtest_id: str, container: Container = Depends(get_container)) -> dict[str, object]:
    items = container.backtests.trades(backtest_id)
    if items is None:
        raise ApiError(404, "not_found", f"Backtest {backtest_id} was not found.")
    return {"backtest_id": backtest_id, "trades": items}
