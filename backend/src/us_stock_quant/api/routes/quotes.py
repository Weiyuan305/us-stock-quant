from __future__ import annotations

import asyncio
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect

from us_stock_quant.api.routes.dependencies import get_container
from us_stock_quant.api.schemas import MarketAlertsResponse, QuotesResponse
from us_stock_quant.application.container import Container
from us_stock_quant.application.quote_hub import quote_payload

router = APIRouter(prefix="/api/v1", tags=["market-monitoring"])


@router.get("/quotes", response_model=QuotesResponse)
def quotes(
    symbols: str | None = None,
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    tickers = (
        list(
            dict.fromkeys(
                item.strip().upper().replace(".", "-")
                for item in symbols.split(",")
                if item.strip()
            )
        )
        if symbols
        else None
    )
    return {
        "quotes": [quote_payload(item) for item in container.quote_hub.latest(tickers)],
        "generated_at": datetime.now(UTC),
    }


@router.get("/alerts", response_model=MarketAlertsResponse)
def alerts(
    active_only: bool = True,
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    return {
        "alerts": [
            {
                "id": item.id,
                "ticker": item.ticker,
                "kind": item.kind,
                "severity": item.severity,
                "message": item.message,
                "threshold": item.threshold,
                "quote": item.quote,
                "provider": item.provider,
                "market_timestamp": item.market_timestamp,
                "created_at": item.created_at,
                "resolved_at": item.resolved_at,
            }
            for item in container.alert_repository.list(active_only=active_only)
        ]
    }


@router.websocket("/quotes/stream")
async def quote_stream(websocket: WebSocket) -> None:
    await websocket.accept()
    container: Container = websocket.app.state.container
    subscription = container.quote_hub.subscribe()
    next_event = asyncio.create_task(anext(subscription))
    try:
        while True:
            completed, _ = await asyncio.wait({next_event}, timeout=20)
            if not completed:
                await websocket.send_json(
                    {"type": "heartbeat", "generated_at": datetime.now(UTC).isoformat()}
                )
                continue
            event = next_event.result()
            await websocket.send_json(event)
            next_event = asyncio.create_task(anext(subscription))
    except (WebSocketDisconnect, StopAsyncIteration):
        pass
    finally:
        next_event.cancel()
        with suppress(asyncio.CancelledError, StopAsyncIteration):
            await next_event
        await subscription.aclose()
