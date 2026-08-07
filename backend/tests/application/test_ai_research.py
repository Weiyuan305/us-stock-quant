from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from us_stock_quant.application.ai_research import (
    AiResearchExecutionError,
    AiResearchResultError,
    TradingAgentsService,
)


def make_project(tmp_path: Path) -> tuple[Path, Path]:
    project_root = tmp_path / "project"
    vendor_root = project_root / "third_party" / "tradingagents"
    (vendor_root / "tradingagents").mkdir(parents=True)
    (vendor_root / "tradingagents" / "__init__.py").write_text("", encoding="utf-8")
    (vendor_root / "pyproject.toml").write_text(
        '[project]\nname = "tradingagents"\nversion = "0.3.1"\n', encoding="utf-8"
    )
    (vendor_root / "LICENSE").write_text("Apache License", encoding="utf-8")
    bridge = project_root / "backend" / "scripts" / "tradingagents_bridge.py"
    bridge.parent.mkdir(parents=True)
    bridge.write_text("# bridge", encoding="utf-8")
    interpreter = vendor_root / ".venv" / "bin" / "python"
    interpreter.parent.mkdir(parents=True)
    interpreter.write_text("", encoding="utf-8")
    interpreter.chmod(0o755)
    return project_root, interpreter


def completed(
    command: list[str], returncode: int = 0, stderr: str = ""
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(command, returncode, stdout="", stderr=stderr)


def test_status_reports_source_and_interpreter_truthfully(tmp_path: Path) -> None:
    project_root, interpreter = make_project(tmp_path)
    calls: list[list[str]] = []

    def runner(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        return completed(command)

    service = TradingAgentsService(project_root, runner=runner)

    assert service.status() == {
        "source_installed": True,
        "environment_ready": True,
        "upstream_version": "0.3.1",
        "upstream_commit": "a33fd4c0f134485a43553a2c23a63cb14adbd88f",
        "message": "TradingAgents 独立环境已就绪；模型与密钥由其原生环境配置管理。",
    }
    assert calls == [[str(interpreter), "-c", "import tradingagents"]]


def test_status_honors_interpreter_override_and_explains_missing_environment(
    tmp_path: Path,
) -> None:
    project_root, _ = make_project(tmp_path)
    override = tmp_path / "custom-python"
    service = TradingAgentsService(project_root, python_executable=override)

    status = service.status()

    assert status["source_installed"] is True
    assert status["environment_ready"] is False
    assert str(override) in str(status["message"])
    assert "尚未安装" in str(status["message"])


def test_default_interpreter_keeps_the_virtualenv_symlink_path(tmp_path: Path) -> None:
    project_root, interpreter = make_project(tmp_path)
    base_python = tmp_path / "base-python"
    base_python.write_text("", encoding="utf-8")
    interpreter.unlink()
    interpreter.symlink_to(base_python)

    service = TradingAgentsService(project_root)

    assert service.python_executable == interpreter


def test_analyze_uses_safe_argv_and_loads_the_persisted_result(tmp_path: Path) -> None:
    project_root, interpreter = make_project(tmp_path)
    calls: list[list[str]] = []

    def runner(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        assert kwargs["shell"] is False
        if command[1] == "-c":
            return completed(command)
        output = Path(command[command.index("--output") + 1])
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            json.dumps(
                {
                    "result_id": output.parent.name,
                    "ticker": "NVDA",
                    "analysis_date": "2026-08-06",
                    "signal": "Overweight",
                    "final_decision": "**Rating**: Overweight",
                    "sections": {"market_report": "Market evidence"},
                    "complete_report": "# Trading Analysis Report: NVDA",
                }
            ),
            encoding="utf-8",
        )
        return completed(command)

    service = TradingAgentsService(project_root, runner=runner)
    result_id = service.analyze(
        "NVDA",
        "2026-08-06",
        depth=2,
        analysts=("market", "news"),
    )

    command = calls[1]
    assert command[:2] == [
        str(interpreter),
        str(project_root / "backend/scripts/tradingagents_bridge.py"),
    ]
    assert command[command.index("--ticker") + 1] == "NVDA"
    assert command[command.index("--depth") + 1] == "2"
    assert command[command.index("--analysts") + 1] == "market,news"
    assert service.result(result_id)["signal"] == "Overweight"


def test_result_rejects_invalid_json_and_unknown_ids(tmp_path: Path) -> None:
    project_root, _ = make_project(tmp_path)
    service = TradingAgentsService(project_root)
    result_id = "ai-" + "a" * 32
    result_file = project_root / "runtime" / "tradingagents" / "runs" / result_id / "result.json"
    result_file.parent.mkdir(parents=True)
    result_file.write_text("not-json", encoding="utf-8")

    with pytest.raises(AiResearchResultError, match="无法读取"):
        service.result(result_id)
    with pytest.raises(AiResearchResultError, match="不存在"):
        service.result("ai-" + "b" * 32)
    with pytest.raises(AiResearchResultError, match="无效"):
        service.result("../../.env")


def test_analyze_records_process_failure_without_exposing_stderr(tmp_path: Path) -> None:
    project_root, _ = make_project(tmp_path)

    def runner(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        if command[1] == "-c":
            return completed(command)
        return completed(command, returncode=2, stderr="OPENAI_API_KEY=secret-value request failed")

    service = TradingAgentsService(project_root, runner=runner)

    with pytest.raises(AiResearchExecutionError) as captured:
        service.analyze("AAPL", "2026-08-06", depth=1, analysts=("market",))

    assert "secret-value" not in captured.value.message
    assert captured.value.details == {"returncode": 2}


def test_analyze_converts_subprocess_timeout_to_safe_domain_error(tmp_path: Path) -> None:
    project_root, _ = make_project(tmp_path)

    def runner(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        if command[1] == "-c":
            return completed(command)
        raise subprocess.TimeoutExpired(command, timeout=15)

    service = TradingAgentsService(project_root, runner=runner, timeout_seconds=15)

    with pytest.raises(AiResearchExecutionError, match="15 秒") as captured:
        service.analyze("AAPL", "2026-08-06", depth=1, analysts=("market",))

    assert captured.value.details == {"timeout_seconds": 15}
