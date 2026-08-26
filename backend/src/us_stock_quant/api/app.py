from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from us_stock_quant.api.errors import install_error_handlers
from us_stock_quant.api.routes import ROUTERS
from us_stock_quant.api.static_frontend import mount_static_frontend, validate_frontend_dist
from us_stock_quant.application.ai_research import TradingAgentsService
from us_stock_quant.application.container import Container
from us_stock_quant.domain.models import DataMode
from us_stock_quant.infrastructure.settings import ProviderSettings


def create_app(
    *,
    runtime_path: Path | None = None,
    auto_seed: bool = False,
    inline_runs: bool = False,
    ai_research_service: TradingAgentsService | None = None,
    provider_settings: ProviderSettings | None = None,
    frontend_dist: Path | None = None,
) -> FastAPI:
    project_root = Path(__file__).resolve().parents[4]
    validated_frontend = None if frontend_dist is None else validate_frontend_dist(frontend_dist)
    container = Container.for_demo(
        runtime_path or project_root / "runtime",
        project_root=project_root,
        inline_runs=inline_runs,
        ai_research_service=ai_research_service,
        provider_settings=provider_settings,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            container.recover_startup()
            if auto_seed:
                container.data.ensure_demo()
                container.screenings.create(DataMode.DEMO)
                container.news.refresh(mode=DataMode.DEMO, providers=("demo",))
            container.monitoring.refresh()
            if container.realtime_enabled:
                await container.quote_hub.start()
            await container.news_scheduler.start()
            yield
        finally:
            try:
                await container.news_scheduler.stop()
            finally:
                try:
                    await container.quote_hub.stop()
                finally:
                    container.close()

    app = FastAPI(
        title="US Stock Quant API",
        version="1.0.0",
        description="Local-first stock screening and portfolio research API.",
        lifespan=lifespan,
    )
    app.state.container = container
    app.state.auto_seed_demo = auto_seed
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT"],
        allow_headers=["Content-Type"],
    )
    for router in ROUTERS:
        app.include_router(router)
    install_error_handlers(app)
    if validated_frontend is not None:
        mount_static_frontend(app, validated_frontend)

    return app


app = create_app(auto_seed=False)


def run() -> None:
    uvicorn.run("us_stock_quant.api.app:app", host="127.0.0.1", port=8000, reload=False)
