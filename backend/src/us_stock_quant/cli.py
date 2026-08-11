from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import uvicorn
from alembic.config import Config

from alembic import command
from us_stock_quant.api.app import create_app
from us_stock_quant.application.container import Container
from us_stock_quant.application.news_universe import NewsUniverseUnavailableError
from us_stock_quant.domain.errors import DomainError
from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.news import NewsRunPhase


class _CliValidationError(ValueError):
    pass


class _SafeParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        del message
        raise _CliValidationError("cli arguments are invalid")


def _project_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _print(value: dict[str, Any]) -> None:
    print(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str))


def _parser() -> argparse.ArgumentParser:
    parser = _SafeParser(prog="us-stock-quant", description="Northstar local quant research CLI")
    parser.add_argument("--runtime", type=Path, default=_project_root() / "runtime")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("db-upgrade", help="upgrade the local SQLite schema")
    commands.add_parser("seed-demo", help="install the deterministic offline data snapshot")
    refresh = commands.add_parser("refresh-live", help="refresh the optional free Yahoo snapshot")
    refresh.add_argument("--years", type=int, default=10)
    for name in ("screen", "backtest"):
        action = commands.add_parser(name)
        action.add_argument("--mode", choices=[item.value for item in DataMode], default="live")
    serve = commands.add_parser("serve", help="run the API server")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    refresh_news = commands.add_parser("refresh-news", help="refresh the news event center")
    refresh_news.add_argument("--mode", choices=[item.value for item in DataMode], required=True)
    refresh_news.add_argument(
        "--phase", choices=[item.value for item in NewsRunPhase], required=True
    )
    refresh_news.add_argument("--slot")
    refresh_news.add_argument("--providers")
    refresh_news.add_argument("--bootstrap-live-universe", action="store_true")
    export_news = commands.add_parser("export-news-state", help="export portable news state")
    export_news.add_argument("--output", type=Path, required=True)
    export_news.add_argument("--public", action="store_true")
    import_news = commands.add_parser("import-news-state", help="import portable news state")
    import_news.add_argument("--input", type=Path, required=True)
    return parser


def _upgrade(runtime: Path) -> None:
    runtime.mkdir(parents=True, exist_ok=True)
    backend_root = _project_root() / "backend"
    config = Config(str(backend_root / "alembic.ini"))
    config.cmd_opts = argparse.Namespace(
        x=[f"db_url=sqlite:///{(runtime / 'quant.sqlite3').resolve()}"]
    )
    command.upgrade(config, "head")


def main(argv: list[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
    except _CliValidationError:
        _print(
            {
                "error": {
                    "code": "invalid_cli_arguments",
                    "message": "The command arguments are invalid.",
                    "details": {},
                    "retryable": False,
                }
            }
        )
        return 2
    runtime = args.runtime.resolve()
    if args.command == "db-upgrade":
        _upgrade(runtime)
        _print({"database": str(runtime / "quant.sqlite3"), "revision": "head"})
        return 0
    if args.command == "serve":
        uvicorn.run(
            create_app(runtime_path=runtime, auto_seed=False), host=args.host, port=args.port
        )
        return 0

    try:
        container = Container.for_demo(runtime)
    except Exception:
        _print(
            {
                "error": {
                    "code": "cli_initialization_failed",
                    "message": "The local service could not be initialized.",
                    "details": {},
                    "retryable": False,
                }
            }
        )
        return 2
    output: dict[str, Any]
    exit_code = 0
    try:
        if args.command == "seed-demo":
            snapshot = container.data.ensure_demo()
            output = {
                "snapshot_id": snapshot.id,
                "mode": snapshot.mode.value,
                "session": snapshot.latest_session,
            }
        elif args.command == "refresh-live":
            snapshot = container.data.refresh_live(years=args.years)
            container.screenings.create(DataMode.LIVE)
            output = {
                "snapshot_id": snapshot.id,
                "mode": snapshot.mode.value,
                "session": snapshot.latest_session,
            }
        elif args.command == "screen":
            mode = DataMode(args.mode)
            if mode is DataMode.DEMO:
                container.data.ensure_demo()
            screening = container.screenings.create(mode)
            output = {
                "screening_id": screening["id"],
                "session": screening["session"],
                "eligible": screening["eligible_count"],
            }
        elif args.command == "backtest":
            mode = DataMode(args.mode)
            if mode is DataMode.DEMO:
                container.data.ensure_demo()
            backtest_id = container.backtests.create(mode)
            output = {"backtest_id": backtest_id}
        elif args.command == "refresh-news":
            mode = DataMode(args.mode)
            phase = NewsRunPhase(args.phase)
            if (phase is NewsRunPhase.FIXED and args.slot is None) or (
                phase is NewsRunPhase.INCREMENTAL and args.slot is not None
            ):
                raise _CliValidationError("news phase and slot do not match")
            if args.bootstrap_live_universe and mode is not DataMode.LIVE:
                raise _CliValidationError("bootstrap is only valid for live mode")
            providers = None
            if args.providers is not None:
                providers = tuple(item.strip() for item in args.providers.split(","))

            def collect():  # type: ignore[no-untyped-def]
                if phase is NewsRunPhase.FIXED:
                    return container.news.refresh_fixed_slot(
                        mode=mode,
                        slot=args.slot,
                        providers=providers,
                    )
                return container.news.refresh(
                    mode=mode,
                    phase=NewsRunPhase.INCREMENTAL,
                    providers=providers,
                    slot="incremental-manual",
                )

            try:
                result = collect()
            except NewsUniverseUnavailableError:
                if not args.bootstrap_live_universe:
                    raise
                container.data.refresh_live(years=2)
                container.screenings.create(DataMode.LIVE)
                result = collect()
            output = {"run_id": result.run_id, "status": result.status.value}
        elif args.command == "export-news-state":
            output = container.news.export_state(args.output, public=args.public)
        elif args.command == "import-news-state":
            output = container.news.import_state(args.input)
    except Exception as error:
        code = error.code if isinstance(error, DomainError) else "cli_validation_failed"
        output = {
            "error": {
                "code": code,
                "message": "The command could not be completed.",
                "details": {},
                "retryable": False,
            }
        }
        exit_code = 2
    finally:
        try:
            container.close()
        except BaseException:
            if exit_code == 0:
                output = {
                    "error": {
                        "code": "cli_shutdown_failed",
                        "message": "The local service could not be closed cleanly.",
                        "details": {},
                        "retryable": False,
                    }
                }
                exit_code = 2
    _print(output)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
