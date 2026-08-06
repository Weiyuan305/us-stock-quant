from __future__ import annotations

import uvicorn
from fastapi import FastAPI


def create_app() -> FastAPI:
    app = FastAPI(
        title="US Stock Quant API",
        version="1.0.0",
        description="Local-first stock screening and portfolio research API.",
    )

    @app.get("/api/v1/health", tags=["system"])
    def health() -> dict[str, str]:
        return {
            "status": "ok",
            "service": "us-stock-quant",
            "api_version": "v1",
        }

    return app


app = create_app()


def run() -> None:
    uvicorn.run("us_stock_quant.api.app:app", host="127.0.0.1", port=8000, reload=False)
