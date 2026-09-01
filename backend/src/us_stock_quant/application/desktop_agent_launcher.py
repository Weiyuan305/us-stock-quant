from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import SecretStr

AgentOperation = Literal["ai_single_stock", "autoquant_campaign", "self_test"]
_REQUEST_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")
_MAX_EVENT_BYTES = 256 * 1024


class DesktopAgentError(RuntimeError):
    def __init__(self, code: str, *, retryable: bool = False) -> None:
        super().__init__(code)
        self.code = code
        self.retryable = retryable


@dataclass(frozen=True)
class AgentRequest:
    request_id: str
    operation: AgentOperation
    artifact_request_path: Path
    result_path: Path


class DesktopAgentLauncher:
    """Launch one bounded Agent process without placing secrets in argv or env."""

    def __init__(
        self,
        executable: Path,
        runtime_root: Path,
        *,
        secrets: Mapping[str, SecretStr] | None = None,
        model_configuration: Mapping[str, str] | None = None,
        timeout_seconds: int = 1900,
    ) -> None:
        self.executable = executable.absolute()
        self.runtime_root = runtime_root.resolve()
        self.secrets = dict(secrets or {})
        self.model_configuration = dict(model_configuration or {})
        self.timeout_seconds = timeout_seconds

    def available(self) -> bool:
        return self.executable.is_file() and os.access(self.executable, os.X_OK)

    def submit(self, request: AgentRequest) -> dict[str, object]:
        self._validate_request(request)
        envelope = {
            "request": {
                "request_id": request.request_id,
                "operation": request.operation,
                "artifact_request_path": str(request.artifact_request_path.resolve()),
                "result_path": str(request.result_path.resolve()),
            },
            "secrets": {name: value.get_secret_value() for name, value in self.secrets.items()},
            "model_configuration": self.model_configuration,
            "runtime_root": str(self.runtime_root),
        }
        raw = json.dumps(envelope, ensure_ascii=False, separators=(",", ":")) + "\n"
        try:
            process = subprocess.run(
                [str(self.executable), "agent-serve", "--launch-stdin"],
                input=raw,
                text=True,
                capture_output=True,
                timeout=self.timeout_seconds,
                check=False,
                shell=False,
                env={},
            )
        except subprocess.TimeoutExpired as error:
            raise DesktopAgentError("agent_timeout", retryable=True) from error
        except OSError as error:
            raise DesktopAgentError("agent_unavailable", retryable=True) from error
        finally:
            envelope.clear()

        events = self._parse_events(process.stdout)
        final = events[-1] if events else None
        if process.returncode != 0 or final is None or final.get("event") != "completed":
            code = final.get("error_code") if isinstance(final, dict) else None
            retryable = bool(final.get("retryable")) if isinstance(final, dict) else False
            raise DesktopAgentError(
                code if isinstance(code, str) else "agent_failed",
                retryable=retryable,
            )
        if not request.result_path.is_file():
            raise DesktopAgentError("agent_result_missing")
        return final

    def self_test(self) -> bool:
        if not self.available():
            return False
        try:
            process = subprocess.run(
                [str(self.executable), "agent-self-test"],
                text=True,
                capture_output=True,
                timeout=20,
                check=False,
                shell=False,
                env={},
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return process.returncode == 0 and process.stdout.strip() == '{"event":"self_test_ok"}'

    def _validate_request(self, request: AgentRequest) -> None:
        if _REQUEST_ID.fullmatch(request.request_id) is None:
            raise DesktopAgentError("invalid_agent_request")
        for path in (request.artifact_request_path, request.result_path):
            resolved = path.resolve()
            if not resolved.is_relative_to(self.runtime_root) or resolved == self.runtime_root:
                raise DesktopAgentError("invalid_agent_request")
        if not request.artifact_request_path.is_file():
            raise DesktopAgentError("invalid_agent_request")

    @staticmethod
    def _parse_events(stdout: str) -> list[dict[str, object]]:
        if len(stdout.encode()) > _MAX_EVENT_BYTES:
            raise DesktopAgentError("agent_output_invalid")
        events: list[dict[str, object]] = []
        for line in stdout.splitlines():
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                raise DesktopAgentError("agent_output_invalid") from None
            if not isinstance(item, dict) or item.get("event") not in {
                "accepted",
                "progress",
                "completed",
                "failed",
            }:
                raise DesktopAgentError("agent_output_invalid")
            events.append(item)
        return events
