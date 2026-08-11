from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query

from us_stock_quant.api.errors import ApiError
from us_stock_quant.api.routes.dependencies import get_container
from us_stock_quant.api.schemas import (
    NewsEventDetail,
    NewsEventListResponse,
    NewsRefreshRequest,
    NewsRunListResponse,
    NewsStatusResponse,
    RunAccepted,
)
from us_stock_quant.application.container import Container
from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.news import NewsEventType, NewsImportance, NewsRunPhase, NewsScope

router = APIRouter(prefix="/api/v1/news", tags=["news"])


@router.get("/events", response_model=NewsEventListResponse)
def list_events(
    mode: DataMode = DataMode.LIVE,
    symbol: str | None = None,
    importance: Annotated[list[NewsImportance] | None, Query()] = None,
    event_type: Annotated[list[NewsEventType] | None, Query()] = None,
    official_only: bool | None = None,
    scope: NewsScope = NewsScope.ALL,
    ai_state: Literal["succeeded", "failed"] | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    cursor: str | None = None,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    return container.news.list_events(
        mode=mode,
        symbol=symbol,
        importances=tuple(importance or ()),
        event_types=tuple(event_type or ()),
        official_only=official_only,
        scope=scope,
        ai_state=ai_state,
        limit=limit,
        cursor=cursor,
    )


@router.get("/events/{event_id}", response_model=NewsEventDetail)
def event_detail(
    event_id: str,
    mode: DataMode = DataMode.LIVE,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    result = container.news.event_detail(event_id, mode=mode)
    if result is None:
        raise ApiError(404, "not_found", "The news event was not found.")
    return result


@router.get("/tickers/{symbol}", response_model=NewsEventListResponse)
def ticker_timeline(
    symbol: str,
    mode: DataMode = DataMode.LIVE,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    cursor: str | None = None,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    return container.news.ticker_timeline(mode=mode, symbol=symbol, limit=limit, cursor=cursor)


@router.get("/status", response_model=NewsStatusResponse)
def status(
    mode: DataMode = DataMode.LIVE,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    return container.news.status(mode)


@router.get("/runs", response_model=NewsRunListResponse)
def runs(
    mode: DataMode = DataMode.LIVE,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    container: Container = Depends(get_container),
) -> dict[str, object]:
    return container.news.runs(mode=mode, limit=limit)


@router.post("/refresh", status_code=202, response_model=RunAccepted)
def refresh(
    request: NewsRefreshRequest,
    container: Container = Depends(get_container),
) -> RunAccepted:
    providers = container.news.validate_providers(
        request.mode, NewsRunPhase.FIXED, request.providers
    )

    def operation() -> str:
        result = container.news.refresh(
            mode=request.mode,
            providers=providers,
            phase=NewsRunPhase.FIXED,
            slot="manual",
        )
        return result.run_id

    return RunAccepted(run_id=container.runs.submit("news_refresh", operation))
