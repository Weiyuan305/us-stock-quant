from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from us_stock_quant import cli
from us_stock_quant.api.app import app


def test_module_app_never_auto_seeds_demo() -> None:
    assert app.state.auto_seed_demo is False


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
    assert captured["app"] is sentinel


def test_cli_research_commands_default_to_live() -> None:
    parser = cli._parser()

    assert parser.parse_args(["screen"]).mode == "live"
    assert parser.parse_args(["backtest"]).mode == "live"
