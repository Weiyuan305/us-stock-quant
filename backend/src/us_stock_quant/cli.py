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
from us_stock_quant.domain.models import DataMode


def _project_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _print(value: dict[str, Any]) -> None:
    print(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="us-stock-quant", description="Northstar local quant research CLI"
    )
    parser.add_argument("--runtime", type=Path, default=_project_root() / "runtime")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("db-upgrade", help="upgrade the local SQLite schema")
    commands.add_parser("seed-demo", help="install the deterministic offline data snapshot")
    refresh = commands.add_parser("refresh-live", help="refresh the optional free Yahoo snapshot")
    refresh.add_argument("--years", type=int, default=10)
    for name in ("screen", "backtest"):
        action = commands.add_parser(name)
        action.add_argument("--mode", choices=[item.value for item in DataMode], default="demo")
    serve = commands.add_parser("serve", help="run the API server")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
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
    args = _parser().parse_args(argv)
    runtime = args.runtime.resolve()
    if args.command == "db-upgrade":
        _upgrade(runtime)
        _print({"database": str(runtime / "quant.sqlite3"), "revision": "head"})
        return 0
    if args.command == "serve":
        uvicorn.run(
            create_app(runtime_path=runtime, auto_seed=True), host=args.host, port=args.port
        )
        return 0

    container = Container.for_demo(runtime)
    try:
        if args.command == "seed-demo":
            snapshot = container.data.ensure_demo()
            _print(
                {
                    "snapshot_id": snapshot.id,
                    "mode": snapshot.mode.value,
                    "session": snapshot.latest_session,
                }
            )
        elif args.command == "refresh-live":
            snapshot = container.data.refresh_live(years=args.years)
            container.screenings.create(DataMode.LIVE)
            _print(
                {
                    "snapshot_id": snapshot.id,
                    "mode": snapshot.mode.value,
                    "session": snapshot.latest_session,
                }
            )
        elif args.command == "screen":
            mode = DataMode(args.mode)
            if mode is DataMode.DEMO:
                container.data.ensure_demo()
            screening = container.screenings.create(mode)
            _print(
                {
                    "screening_id": screening["id"],
                    "session": screening["session"],
                    "eligible": screening["eligible_count"],
                }
            )
        elif args.command == "backtest":
            mode = DataMode(args.mode)
            if mode is DataMode.DEMO:
                container.data.ensure_demo()
            backtest_id = container.backtests.create(mode)
            _print({"backtest_id": backtest_id})
    finally:
        container.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
