from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

from us_stock_quant.desktop import agent_entrypoint


def _run_line(monkeypatch: pytest.MonkeyPatch, line: str) -> tuple[int, str]:
    stdin = io.TextIOWrapper(io.BytesIO((line + "\n").encode()), encoding="utf-8")
    stdout = io.StringIO()
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setattr(sys, "stdout", stdout)
    return agent_entrypoint.serve_agent_from_stdin(), stdout.getvalue()


def test_agent_entrypoint_rejects_unknown_operations_without_echoing_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    code, output = _run_line(
        monkeypatch,
        '{"operation":"shell","api_key":"never-print"}',
    )

    assert code == 2
    assert json.loads(output) == {
        "event": "failed",
        "error_code": "invalid_agent_request",
        "retryable": False,
    }
    assert "never-print" not in output


def test_agent_entrypoint_completes_from_bounded_local_artifacts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    request_path = tmp_path / "request.json"
    result_path = tmp_path / "result.json"
    request_path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        agent_entrypoint,
        "_run_ai",
        lambda payload, path: agent_entrypoint._atomic_json(path, {"ok": True}),
    )
    line = json.dumps(
        {
            "request": {
                "request_id": "ai-1",
                "operation": "ai_single_stock",
                "artifact_request_path": str(request_path),
                "result_path": str(result_path),
            },
            "secrets": {"OPENAI_COMPATIBLE_API_KEY": "never-print"},
            "model_configuration": {"TRADINGAGENTS_LLM_PROVIDER": "openai-compatible"},
            "runtime_root": str(tmp_path),
        }
    )

    code, output = _run_line(monkeypatch, line)

    assert code == 0
    assert json.loads(result_path.read_text()) == {"ok": True}
    assert [json.loads(item)["event"] for item in output.splitlines()] == [
        "accepted",
        "progress",
        "completed",
    ]
    assert "never-print" not in output
