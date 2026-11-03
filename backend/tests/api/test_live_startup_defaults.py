from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from us_stock_quant import cli
from us_stock_quant.api.app import create_default_app
from us_stock_quant.api.errors import ApiError
from us_stock_quant.api.routes.system import data_status
from us_stock_quant.domain.models import DataMode
from us_stock_quant.infrastructure.ffiec_token_store import MacFfiecTokenStore


def test_default_app_factory_never_auto_seeds_demo(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    captured: dict[str, object] = {}
    sentinel = SimpleNamespace()

    def create_app(**kwargs: object) -> object:
        captured.update(kwargs)
        return sentinel

    monkeypatch.setattr("us_stock_quant.api.app.create_app", create_app)

    assert create_default_app() is sentinel
    assert captured["auto_seed"] is False
    assert isinstance(captured["ffiec_token_store"], MacFfiecTokenStore)


def test_live_status_reports_fixed_refresh_failure_for_inconsistent_startup() -> None:
    container = SimpleNamespace(check_live_consistency=lambda: False)

    with pytest.raises(ApiError) as captured:
        data_status(DataMode.LIVE, container)  # type: ignore[arg-type]

    assert captured.value.code == "live_refresh_failed"
    assert captured.value.retryable is True


def test_cli_serve_never_auto_seeds_demo(
    tmp_path: Path,
    monkeypatch,
) -> None:  # type: ignore[no-untyped-def]
    captured: dict[str, object] = {}
    sentinel = SimpleNamespace()

    def create_app(**kwargs: object) -> object:
        captured.update(kwargs)
        return sentinel

    def run(server_app: object, **kwargs: object) -> None:
        captured["app"] = server_app
        captured.update(kwargs)

    monkeypatch.setattr(cli, "create_app", create_app)
    monkeypatch.setattr(cli.uvicorn, "run", run)

    assert cli.main(["--runtime", str(tmp_path), "serve"]) == 0
    assert captured["auto_seed"] is False
    assert isinstance(captured["ffiec_token_store"], MacFfiecTokenStore)
    assert captured["app"] is sentinel


def test_cli_research_commands_default_to_live() -> None:
    parser = cli._parser()

    assert parser.parse_args(["screen"]).mode == "live"
    assert parser.parse_args(["backtest"]).mode == "live"
