from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from pydantic import SecretStr

from us_stock_quant.application.desktop_agent_launcher import (
    AgentRequest,
    DesktopAgentError,
    DesktopAgentLauncher,
)


def test_launcher_delivers_secrets_only_through_stdin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable = tmp_path / "northstar-agent"
    executable.write_text("agent", encoding="utf-8")
    executable.chmod(0o700)
    request_path = tmp_path / "request.json"
    result_path = tmp_path / "result.json"
    request_path.write_text("{}", encoding="utf-8")
    captured: dict[str, object] = {}

    def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        captured.update({"command": command, **kwargs})
        result_path.write_text('{"ok":true}', encoding="utf-8")
        return subprocess.CompletedProcess(
            command,
            0,
            stdout=(
                '{"request_id":"run-1","event":"accepted"}\n'
                '{"request_id":"run-1","event":"completed",'
                '"artifact_path":"result.json"}\n'
            ),
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    launcher = DesktopAgentLauncher(
        executable,
        tmp_path,
        secrets={"OPENAI_API_KEY": SecretStr("never-print")},
    )
    launcher.submit(AgentRequest("run-1", "ai_single_stock", request_path, result_path))

    assert "never-print" not in json.dumps(captured["command"])
    assert captured["env"] == {}
    assert "never-print" in str(captured["input"])


def test_launcher_rejects_artifacts_outside_runtime(tmp_path: Path) -> None:
    request_path = tmp_path / "request.json"
    request_path.write_text("{}", encoding="utf-8")
    launcher = DesktopAgentLauncher(tmp_path / "agent", tmp_path / "runtime")

    with pytest.raises(DesktopAgentError, match="invalid_agent_request"):
        launcher.submit(
            AgentRequest("run-1", "ai_single_stock", request_path, tmp_path / "result.json")
        )


def test_launcher_maps_forced_agent_termination_without_importing_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable = tmp_path / "agent"
    executable.write_text("agent", encoding="utf-8")
    executable.chmod(0o700)
    request = tmp_path / "request.json"
    request.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args[0], -15, "", "stopped"),
    )

    with pytest.raises(DesktopAgentError, match="agent_failed"):
        DesktopAgentLauncher(executable, tmp_path).submit(
            AgentRequest("run-2", "autoquant_campaign", request, tmp_path / "result.json")
        )
    assert not (tmp_path / "result.json").exists()
