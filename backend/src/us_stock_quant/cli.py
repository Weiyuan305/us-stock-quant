from __future__ import annotations

import argparse
import json
import os
import runpy
import subprocess
import sys
from datetime import date
from pathlib import Path
from typing import Any

import uvicorn
from alembic.config import Config
from sqlalchemy import inspect, text

from alembic import command
from us_stock_quant.api.app import create_app
from us_stock_quant.application.container import Container
from us_stock_quant.application.news_universe import NewsUniverseUnavailableError
from us_stock_quant.domain.errors import DomainError
from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.news import NewsRunPhase
from us_stock_quant.infrastructure.alpaca_sip_provider import EvidenceProviderError
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.ffiec_token_store import MacFfiecTokenStore
from us_stock_quant.infrastructure.provider_errors import ProviderError
from us_stock_quant.infrastructure.schema_revision import CURRENT_SCHEMA_REVISION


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
    commands.add_parser("schema-audit", help="audit the current local SQLite schema")
    commands.add_parser("seed-demo", help="install the deterministic offline data snapshot")
    refresh = commands.add_parser("refresh-live", help="refresh the formal licensed LIVE snapshot")
    refresh.add_argument("--years", type=int, default=10)
    for name in ("screen", "backtest"):
        action = commands.add_parser(name)
        action.add_argument("--mode", choices=[item.value for item in DataMode], default="live")
    serve = commands.add_parser("serve", help="run the API server")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    desktop = commands.add_parser("desktop-serve", help="serve a private desktop session")
    desktop.add_argument("--launch-stdin", action="store_true", required=True)
    agent = commands.add_parser("agent-serve", help="run one isolated research Agent request")
    agent.add_argument("--launch-stdin", action="store_true", required=True)
    commands.add_parser("agent-self-test", help="validate the isolated Agent executable")
    researcher = commands.add_parser(
        "autoquant-researcher", help="run the isolated AutoQuant model worker"
    )
    researcher.add_argument("researcher_args", nargs=argparse.REMAINDER)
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
    operations = commands.add_parser("operations", help="run and inspect local operations")
    operation_commands = operations.add_subparsers(dest="operation_command", required=True)
    operation_commands.add_parser("run-due", help="run each due XNYS operation once")
    operation_commands.add_parser("status", help="show the safe local operations status")
    evidence = operation_commands.add_parser(
        "evidence-refresh", help="capture public-symbol formal evidence"
    )
    evidence.add_argument("--symbols", required=True)
    evidence.add_argument("--start", type=date.fromisoformat, required=True)
    evidence.add_argument("--end", type=date.fromisoformat, required=True)
    backup = commands.add_parser("backup", help="create and verify local runtime backups")
    backup_commands = backup.add_subparsers(dest="backup_command", required=True)
    backup_create = backup_commands.add_parser("create")
    backup_create.add_argument("--kind", choices=("daily", "weekly", "monthly"), required=True)
    backup_verify = backup_commands.add_parser("verify")
    backup_verify.add_argument("backup_id")
    backup_restore = backup_commands.add_parser("restore")
    backup_restore.add_argument("backup_id")
    backup_restore.add_argument("--target", type=Path, required=True)
    backup_list = backup_commands.add_parser("list")
    backup_list.add_argument("--kind", choices=("daily", "weekly", "monthly"))
    local_services = commands.add_parser("local-services", help="render and inspect launchd jobs")
    local_commands = local_services.add_subparsers(dest="local_command", required=True)
    render = local_commands.add_parser("render")
    render.add_argument("--project", type=Path, default=_project_root())
    render.add_argument("--python", type=Path, default=_project_root() / "backend/.venv/bin/python")
    render.add_argument("--target", type=Path, default=Path.home() / "Library/LaunchAgents")
    local_commands.add_parser("status")
    return parser


def _upgrade(runtime: Path) -> None:
    runtime.mkdir(parents=True, exist_ok=True)
    database_path = runtime / "quant.sqlite3"
    backend_root = _project_root() / "backend"
    config = Config(str(backend_root / "alembic.ini"))
    config.cmd_opts = argparse.Namespace(x=[f"db_url=sqlite:///{database_path.resolve()}"])
    database = Database.from_path(database_path)
    try:
        tables = set(inspect(database.engine).get_table_names())
        unmanaged_runtime = bool(tables) and "alembic_version" not in tables
        if unmanaged_runtime:
            database.initialize()
    finally:
        database.engine.dispose()
    if unmanaged_runtime:
        command.stamp(config, CURRENT_SCHEMA_REVISION)
    command.upgrade(config, "head")


def _schema_audit(runtime: Path) -> dict[str, str]:
    database_path = runtime / "quant.sqlite3"
    if not database_path.is_file():
        raise RuntimeError("runtime database is missing")
    database = Database.from_path(database_path)
    try:
        database.initialize()
        with database.engine.connect() as connection:
            revision = connection.scalar(text("SELECT version_num FROM alembic_version"))
            integrity = connection.exec_driver_sql("PRAGMA integrity_check").scalar_one()
            foreign_keys = connection.exec_driver_sql("PRAGMA foreign_key_check").all()
        if revision != CURRENT_SCHEMA_REVISION or integrity != "ok" or foreign_keys:
            raise RuntimeError("runtime schema audit failed")
        return {
            "database": str(database_path),
            "revision": CURRENT_SCHEMA_REVISION,
            "integrity": "ok",
            "foreign_keys": "ok",
        }
    finally:
        database.engine.dispose()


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
    if args.command == "desktop-serve":
        from us_stock_quant.desktop.launch import (
            desktop_launch_error_code,
            serve_desktop_from_stdin,
        )

        try:
            return serve_desktop_from_stdin()
        except Exception as error:
            code = desktop_launch_error_code(error)
            _print(
                {
                    "error": {
                        "code": code,
                        "message": "The desktop core could not be started.",
                        "details": {},
                        "retryable": False,
                    }
                }
            )
            return 2
    if args.command == "agent-serve":
        from us_stock_quant.desktop.agent_entrypoint import serve_agent_from_stdin

        return serve_agent_from_stdin()
    if args.command == "agent-self-test":
        from us_stock_quant.desktop.agent_entrypoint import self_test

        return self_test()
    if args.command == "autoquant-researcher":
        bundled_root = Path(getattr(sys, "_MEIPASS", _project_root()))
        script = bundled_root / "backend" / "scripts" / "autoquant_model_researcher.py"
        if not script.is_file():
            _print(
                {
                    "error": {
                        "code": "agent_worker_unavailable",
                        "message": "The isolated AutoQuant worker is unavailable.",
                        "details": {},
                        "retryable": False,
                    }
                }
            )
            return 2
        previous = sys.argv
        try:
            sys.argv = [str(script), *args.researcher_args]
            runpy.run_path(str(script), run_name="__main__")
        except SystemExit as error:
            return int(error.code or 0)
        finally:
            sys.argv = previous
        return 0
    if args.command == "db-upgrade":
        _upgrade(runtime)
        _print({"database": str(runtime / "quant.sqlite3"), "revision": "head"})
        return 0
    if args.command == "schema-audit":
        try:
            output = _schema_audit(runtime)
        except Exception:
            _print(
                {
                    "error": {
                        "code": "schema_audit_failed",
                        "message": "The local runtime schema audit failed.",
                        "details": {},
                        "retryable": False,
                    }
                }
            )
            return 2
        _print(output)
        return 0
    if args.command == "serve":
        frontend_dist = _project_root() / "frontend" / "dist"
        uvicorn.run(
            create_app(
                runtime_path=runtime,
                auto_seed=False,
                ffiec_token_store=MacFfiecTokenStore(),
                frontend_dist=frontend_dist if frontend_dist.is_dir() else None,
            ),
            host=args.host,
            port=args.port,
        )
        return 0
    if args.command == "local-services":
        if args.local_command == "render":
            result = subprocess.run(
                [
                    str(_project_root() / "scripts/install-local-services.py"),
                    "--project",
                    str(args.project.resolve()),
                    "--runtime",
                    str(runtime),
                    "--python",
                    str(args.python.resolve()),
                    "--target",
                    str(args.target.resolve()),
                    "--render-only",
                ],
                check=False,
                capture_output=True,
                text=True,
                shell=False,
            )
            if result.returncode != 0:
                _print(
                    {
                        "error": {
                            "code": "local_services_failed",
                            "details": {},
                            "retryable": False,
                        }
                    }
                )
                return 2
            _print({"status": "rendered"})
            return 0
        domain = f"gui/{os.getuid()}"
        services = []
        for label in ("com.northstar.api", "com.northstar.operations"):
            result = subprocess.run(
                ["/bin/launchctl", "print", f"{domain}/{label}"],
                check=False,
                capture_output=True,
                text=True,
                shell=False,
            )
            services.append({"label": label, "loaded": result.returncode == 0})
        _print({"services": services})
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
            snapshot = container.live_publication.run(years=args.years)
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
                container.live_publication.run(years=2)
                result = collect()
            output = {"run_id": result.run_id, "status": result.status.value}
        elif args.command == "export-news-state":
            output = container.news.export_state(args.output, public=args.public)
        elif args.command == "import-news-state":
            output = container.news.import_state(args.input)
        elif args.command == "operations":
            operations_service = container.operations
            if operations_service is None:
                raise RuntimeError("operations service is unavailable")
            if args.operation_command == "run-due":
                result = operations_service.run_due()
                output = {
                    "run_id": result.id,
                    "status": result.status,
                    "target_session": result.target_session,
                    "output_checksum": result.output_checksum,
                }
                exit_code = 0 if result.status in {"succeeded", "partial", "skipped"} else 2
            elif args.operation_command == "status":
                status = operations_service.status()
                current = status.current_run
                output = {
                    "runner": status.runner,
                    "last_completed_session": status.last_completed_session,
                    "current_run": (
                        None
                        if current is None
                        else {
                            "id": current.id,
                            "target_session": current.target_session,
                            "status": current.status,
                            "phases": list(current.phases),
                        }
                    ),
                    "next_due_at": status.next_due_at,
                    "generated_at": status.generated_at,
                }
            else:
                symbols = tuple(sorted({item.strip().upper() for item in args.symbols.split(",")}))
                result = operations_service.evidence_refresh(symbols, args.start, args.end)
                output = {
                    "status": result.status,
                    "output_checksum": result.output_checksum,
                    "error": (
                        None
                        if result.failure is None
                        else {
                            "code": result.failure.code,
                            "retryable": result.failure.retryable,
                            "details": {},
                        }
                    ),
                }
                exit_code = 0 if result.status in {"succeeded", "partial", "skipped"} else 2
        elif args.command == "backup":
            backups = container.backups
            if backups is None:
                raise RuntimeError("backup service is unavailable")
            if args.backup_command == "create":
                result = backups.create(args.kind)
                output = {
                    "backup_id": result.backup_id,
                    "manifest_checksum": result.checksum,
                }
            elif args.backup_command == "verify":
                result = backups.verify(args.backup_id)
                output = {
                    "backup_id": result.backup_id,
                    "manifest_checksum": result.checksum,
                    "status": "verified",
                }
            elif args.backup_command == "restore":
                result = backups.restore(args.backup_id, args.target.resolve())
                output = {
                    "target": result.path,
                    "database_integrity": result.database_integrity,
                    "foreign_keys": result.foreign_keys,
                    "schema_revision": result.schema_revision,
                }
            else:
                output = {
                    "backups": [
                        {"backup_id": item.backup_id, "kind": item.kind}
                        for item in backups.list(args.kind)
                    ]
                }
    except Exception as error:
        details: dict[str, Any] = {}
        retryable = False
        if isinstance(error, EvidenceProviderError):
            code = error.code
            retryable = error.retryable
            if error.provider is not None and error.dataset is not None:
                details = {
                    "provider": error.provider,
                    "dataset": error.dataset,
                }
        elif isinstance(error, ProviderError):
            code = {
                "configuration": "formal_provider_configuration_missing",
                "network": "formal_provider_network_unavailable",
                "rate_limited": "formal_provider_rate_limited",
                "schema_changed": "formal_provider_schema_changed",
                "unavailable": "formal_provider_unavailable",
            }.get(error.category, "formal_provider_unavailable")
            retryable = error.retryable
            details = {"category": error.category}
            if error.provider is not None and error.dataset is not None:
                details.update(
                    {
                        "provider": error.provider,
                        "dataset": error.dataset,
                    }
                )
        elif args.command == "refresh-live" and isinstance(error, LookupError):
            code = "data_usage_authority_missing"
        elif isinstance(error, DomainError):
            code = error.code
            details = error.details
        else:
            code = "cli_validation_failed"
        output = {
            "error": {
                "code": code,
                "message": "The command could not be completed.",
                "details": details,
                "retryable": retryable,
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
