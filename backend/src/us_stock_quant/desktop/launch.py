from __future__ import annotations

import json
import os
import socket
import sys
from pathlib import Path
from typing import Literal

import uvicorn
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from us_stock_quant.infrastructure.settings import ProviderSettings

DesktopSecretName = Literal[
    "alpaca_api_key",
    "alpaca_secret_key",
    "twelve_data_api_key",
    "finnhub_api_key",
    "massive_api_key",
    "marketaux_api_token",
    "alpha_vantage_api_key",
    "sec_user_agent",
    "news_ai_api_key",
    "agent_model_api_key",
]

_NON_SECRET_NAMES = frozenset(
    {
        "usage_tier",
        "news_ai_base_url",
        "news_ai_model",
        "news_background_enabled",
    }
)
_MAX_ENVELOPE_BYTES = 65_536
_SAFE_LAUNCH_ERROR_CODES = frozenset(
    {
        "desktop_launch_envelope_invalid",
        "desktop_runtime_unavailable",
        "desktop_diagnostics_unavailable",
        "desktop_migration_failed",
        "desktop_listener_unavailable",
        "desktop_readiness_unavailable",
        "desktop_core_initialization_failed",
        "desktop_server_failed",
    }
)


class DesktopLaunchFailure(RuntimeError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def desktop_launch_error_code(error: BaseException) -> str:
    code = getattr(error, "code", None)
    return (
        code
        if isinstance(code, str) and code in _SAFE_LAUNCH_ERROR_CODES
        else "desktop_launch_failed"
    )


class DesktopLaunchEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    session_token: SecretStr = Field(min_length=43, max_length=256)
    runtime: Path = Field(strict=False)
    secrets: dict[DesktopSecretName, SecretStr]
    non_secret: dict[str, str | bool | int | float | None] = Field(default_factory=dict)

    @field_validator("runtime")
    @classmethod
    def runtime_must_be_absolute_and_scoped(cls, value: Path) -> Path:
        if not value.is_absolute() or value == Path(value.anchor):
            raise ValueError("runtime path is invalid")
        return value.resolve()

    @field_validator("secrets")
    @classmethod
    def secrets_must_be_non_blank(
        cls,
        value: dict[DesktopSecretName, SecretStr],
    ) -> dict[DesktopSecretName, SecretStr]:
        if any(
            not item.get_secret_value().strip() or len(item.get_secret_value().encode()) > 16_384
            for item in value.values()
        ):
            raise ValueError("secret value is invalid")
        return value

    @field_validator("non_secret")
    @classmethod
    def non_secret_names_are_allowlisted(
        cls,
        value: dict[str, str | bool | int | float | None],
    ) -> dict[str, str | bool | int | float | None]:
        if set(value) - _NON_SECRET_NAMES:
            raise ValueError("non-secret field is invalid")
        return value

    @classmethod
    def from_json_line(cls, line: str) -> DesktopLaunchEnvelope:
        try:
            if not line or len(line.encode()) > _MAX_ENVELOPE_BYTES or "\n" in line.rstrip("\n"):
                raise ValueError
            parsed = json.loads(line)
            if not isinstance(parsed, dict):
                raise ValueError
            return cls.model_validate(parsed)
        except Exception:
            raise ValueError("desktop launch envelope is invalid") from None

    def __repr__(self) -> str:
        return (
            "DesktopLaunchEnvelope(session_token=SecretStr('**********'), "
            f"runtime={self.runtime!r}, secrets=<redacted:{len(self.secrets)}>, "
            f"non_secret={sorted(self.non_secret)})"
        )

    def provider_settings(self) -> ProviderSettings:
        values: dict[str, object] = dict(self.non_secret)
        for name, value in self.secrets.items():
            if name != "agent_model_api_key":
                values[name] = value
        return ProviderSettings(**values)


def create_desktop_app(envelope: DesktopLaunchEnvelope):  # type: ignore[no-untyped-def]
    from us_stock_quant.api.app import create_app
    from us_stock_quant.application.desktop_agent_launcher import DesktopAgentLauncher

    frozen_root = getattr(sys, "_MEIPASS", None)
    bundled_root = (
        Path(frozen_root) if isinstance(frozen_root, str) else Path(__file__).resolve().parents[4]
    )
    frontend_dist = (
        bundled_root / "frontend"
        if isinstance(frozen_root, str)
        else bundled_root / "frontend" / "dist"
    )
    agent_executable = (
        Path(sys.executable).resolve().parent.parent / "northstar-agent" / "northstar-agent"
        if isinstance(frozen_root, str)
        else bundled_root / "build" / "desktop" / "agent" / "northstar-agent" / "northstar-agent"
    )
    agent_key = envelope.secrets.get("agent_model_api_key") or envelope.secrets.get(
        "news_ai_api_key"
    )
    non_secret = envelope.non_secret
    model_configuration = {
        "TRADINGAGENTS_LLM_PROVIDER": "openai-compatible",
        "TRADINGAGENTS_OUTPUT_LANGUAGE": "zh-CN",
    }
    if isinstance(non_secret.get("news_ai_model"), str):
        model_configuration["TRADINGAGENTS_QUICK_THINK_LLM"] = str(non_secret["news_ai_model"])
        model_configuration["TRADINGAGENTS_DEEP_THINK_LLM"] = str(non_secret["news_ai_model"])
    if isinstance(non_secret.get("news_ai_base_url"), str):
        model_configuration["TRADINGAGENTS_LLM_BACKEND_URL"] = str(non_secret["news_ai_base_url"])
    agent_launcher = DesktopAgentLauncher(
        agent_executable,
        envelope.runtime,
        secrets=({"OPENAI_COMPATIBLE_API_KEY": agent_key} if agent_key is not None else {}),
        model_configuration=model_configuration,
    )
    return create_app(
        runtime_path=envelope.runtime,
        auto_seed=False,
        provider_settings=envelope.provider_settings(),
        desktop_agent_launcher=agent_launcher,
        frontend_dist=frontend_dist if frontend_dist.is_dir() else None,
        desktop_session_token=envelope.session_token,
        allowed_origins=(),
        project_root=bundled_root,
    )


def serve_desktop_from_stdin() -> int:
    try:
        raw = sys.stdin.buffer.readline(_MAX_ENVELOPE_BYTES + 1)
        if len(raw) > _MAX_ENVELOPE_BYTES:
            raise ValueError("desktop launch envelope is invalid")
        line = raw.decode("utf-8")
        envelope = DesktopLaunchEnvelope.from_json_line(line)
    except Exception as error:
        raise DesktopLaunchFailure("desktop_launch_envelope_invalid") from error
    try:
        envelope.runtime.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(envelope.runtime, 0o700)
    except Exception as error:
        raise DesktopLaunchFailure("desktop_runtime_unavailable") from error
    try:
        from us_stock_quant.desktop.backup import BackupService, migrate_desktop_database
        from us_stock_quant.desktop.diagnostics import configure_desktop_logging
    except Exception as error:
        raise DesktopLaunchFailure("desktop_diagnostics_unavailable") from error
    try:
        logger = configure_desktop_logging(Path.home() / "Library" / "Logs" / "Northstar")
    except Exception:
        try:
            logger = configure_desktop_logging(envelope.runtime / "logs")
        except Exception as error:
            raise DesktopLaunchFailure("desktop_diagnostics_unavailable") from error

    project_root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[4]))
    try:
        backup = BackupService(envelope.runtime)
        created = backup.migrate_or_restore(
            lambda database: migrate_desktop_database(database, project_root)
        )
        logger.info(
            json.dumps(
                {
                    "event": "desktop_schema_ready",
                    "revision": backup.current_revision(),
                    "backup_created": created is not None,
                },
                separators=(",", ":"),
            )
        )
    except Exception as error:
        raise DesktopLaunchFailure("desktop_migration_failed") from error

    try:
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen(128)
        port = int(listener.getsockname()[1])
    except Exception as error:
        raise DesktopLaunchFailure("desktop_listener_unavailable") from error
    readiness = {"event": "ready", "pid": os.getpid(), "port": port}
    try:
        print(json.dumps(readiness, separators=(",", ":")), flush=True)
    except Exception as error:
        listener.close()
        raise DesktopLaunchFailure("desktop_readiness_unavailable") from error

    try:
        desktop_app = create_desktop_app(envelope)
    except Exception as error:
        raise DesktopLaunchFailure("desktop_core_initialization_failed") from error
    config = uvicorn.Config(
        desktop_app,
        host="127.0.0.1",
        port=port,
        access_log=False,
        log_config=None,
    )
    try:
        uvicorn.Server(config).run(sockets=[listener])
    except Exception as error:
        raise DesktopLaunchFailure("desktop_server_failed") from error
    return 0
