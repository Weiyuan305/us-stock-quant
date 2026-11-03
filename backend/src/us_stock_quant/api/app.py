from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import SecretStr

from us_stock_quant.api.errors import install_error_handlers
from us_stock_quant.api.routes import ROUTERS
from us_stock_quant.api.static_frontend import mount_static_frontend, validate_frontend_dist
from us_stock_quant.application.ai_research import TradingAgentsService
from us_stock_quant.application.container import Container
from us_stock_quant.application.desktop_agent_launcher import DesktopAgentLauncher
from us_stock_quant.desktop.scheduler import DesktopScheduler
from us_stock_quant.desktop.session_auth import DesktopSessionAuthMiddleware
from us_stock_quant.domain.models import DataMode
from us_stock_quant.infrastructure.ffiec_token_store import FfiecTokenStore, MacFfiecTokenStore
from us_stock_quant.infrastructure.settings import ProviderSettings


def create_app(
    *,
    runtime_path: Path | None = None,
    auto_seed: bool = False,
    inline_runs: bool = False,
    ai_research_service: TradingAgentsService | None = None,
    desktop_agent_launcher: DesktopAgentLauncher | None = None,
    provider_settings: ProviderSettings | None = None,
    ffiec_token_store: FfiecTokenStore | None = None,
    frontend_dist: Path | None = None,
    desktop_session_token: str | SecretStr | None = None,
    allowed_origins: tuple[str, ...] | None = None,
    project_root: Path | None = None,
) -> FastAPI:
    resolved_project_root = project_root or Path(
        getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[4])
    )
    validated_frontend = None if frontend_dist is None else validate_frontend_dist(frontend_dist)
    container = Container.for_demo(
        runtime_path or resolved_project_root / "runtime",
        project_root=resolved_project_root,
        inline_runs=inline_runs,
        ai_research_service=ai_research_service,
        desktop_agent_launcher=desktop_agent_launcher,
        provider_settings=provider_settings,
        ffiec_token_store=ffiec_token_store,
    )
    container.desktop_scheduler = DesktopScheduler(
        bootstrap=container.data_bootstrap,
        operations=container.operations,
        lifecycle=container.factor_lifecycle,
        settings=container.desktop_onboarding.repository,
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
            if desktop_session_token is not None:
                container.desktop_scheduler.start()
            yield
        finally:
            try:
                await container.desktop_scheduler.stop()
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
    app.state.allowed_origins = tuple(
        allowed_origins
        if allowed_origins is not None
        else ("http://127.0.0.1:5173", "http://localhost:5173")
    )
    app.state.auto_seed_demo = auto_seed
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(
            allowed_origins
            if allowed_origins is not None
            else ("http://127.0.0.1:5173", "http://localhost:5173")
        ),
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Content-Type", "X-Northstar-Session"],
    )
    if desktop_session_token is not None:
        token = (
            desktop_session_token
            if isinstance(desktop_session_token, SecretStr)
            else SecretStr(desktop_session_token)
        )
        app.add_middleware(DesktopSessionAuthMiddleware, token=token)
    for router in ROUTERS:
        app.include_router(router)
    install_error_handlers(app)
    if validated_frontend is not None:
        mount_static_frontend(app, validated_frontend)

    return app


def run() -> None:
    uvicorn.run(
        "us_stock_quant.api.app:create_default_app",
        host="127.0.0.1",
        port=8000,
        reload=False,
        factory=True,
    )


def create_default_app() -> FastAPI:
    return create_app(auto_seed=False, ffiec_token_store=MacFfiecTokenStore())
