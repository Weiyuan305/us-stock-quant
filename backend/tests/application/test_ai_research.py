from __future__ import annotations

import json
import os
import subprocess
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from us_stock_quant.application.ai_research import (
    AiResearchAuthenticationError,
    AiResearchConfigurationError,
    AiResearchDataError,
    AiResearchExecutionError,
    AiResearchInterruptedError,
    AiResearchModelError,
    AiResearchProviderUnavailableError,
    AiResearchRateLimitError,
    AiResearchResultError,
    TradingAgentsService,
)
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import RunORM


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
    preflight = project_root / "backend" / "scripts" / "tradingagents_preflight.py"
    preflight.write_text("# preflight", encoding="utf-8")
    interpreter = vendor_root / ".venv" / "bin" / "python"
    interpreter.parent.mkdir(parents=True)
    interpreter.write_text("", encoding="utf-8")
    interpreter.chmod(0o755)
    return project_root, interpreter


def completed(
    command: list[str], returncode: int = 0, stderr: str = "", stdout: str = ""
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(command, returncode, stdout=stdout, stderr=stderr)


def ready_probe(command: list[str]) -> subprocess.CompletedProcess[str]:
    return completed(
        command,
        stdout=(
            "NORTHSTAR_TRADINGAGENTS_PREFLIGHT="
            '{"provider":"openai_compatible","quick_model":"quick/model",'
            '"deep_model":"deep/model"}\n'
        ),
    )


def test_status_reports_source_and_interpreter_truthfully(tmp_path: Path) -> None:
    project_root, interpreter = make_project(tmp_path)
    calls: list[list[str]] = []

    def runner(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        return ready_probe(command)

    service = TradingAgentsService(project_root, runner=runner)

    assert service.status() == {
        "source_installed": True,
        "environment_ready": True,
        "upstream_version": "0.3.1",
        "upstream_commit": "a33fd4c0f134485a43553a2c23a63cb14adbd88f",
        "message": "TradingAgents 配置预检通过；实际模型连接将在任务启动时验证。",
        "provider": "openai_compatible",
        "quick_model": "quick/model",
        "deep_model": "deep/model",
        "error_code": None,
    }
    assert calls == [
        [
            str(interpreter),
            str(project_root / "backend/scripts/tradingagents_preflight.py"),
            "--vendor-root",
            str(project_root / "third_party/tradingagents"),
        ]
    ]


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


def test_status_fails_closed_when_model_configuration_is_invalid(tmp_path: Path) -> None:
    project_root, _ = make_project(tmp_path)

    def runner(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        return completed(
            command,
            returncode=2,
            stderr="Provider 'openai_compatible' requires a base_url",
        )

    status = TradingAgentsService(project_root, runner=runner).status()

    assert status["environment_ready"] is False
    assert status["error_code"] == "ai_research_configuration_error"
    assert status["message"] == (
        "TradingAgents 模型配置不完整，请检查模型供应商、模型名称、接口地址和密钥。"
    )
    assert status["provider"] is None


def test_service_loads_only_allowlisted_project_env_for_every_child_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_root, _ = make_project(tmp_path)
    (project_root / ".env").write_text(
        "\n".join(
            (
                "TRADINGAGENTS_LLM_PROVIDER=openai_compatible",
                "TRADINGAGENTS_QUICK_THINK_LLM=quick/model",
                "TRADINGAGENTS_DEEP_THINK_LLM=deep/model",
                "TRADINGAGENTS_LLM_BACKEND_URL=https://llm.example/v1",
                "OPENAI_COMPATIBLE_API_KEY=test-placeholder-key",
                "ALPACA_SECRET_KEY=must-not-forward",
                "UNRELATED_SECRET=must-not-forward",
            )
        ),
        encoding="utf-8",
    )
    monkeypatch.delenv("TRADINGAGENTS_LLM_PROVIDER", raising=False)
    monkeypatch.delenv("OPENAI_COMPATIBLE_API_KEY", raising=False)
    monkeypatch.setenv("ALPACA_SECRET_KEY", "parent-must-not-forward")
    monkeypatch.setenv("UNRELATED_SECRET", "parent-must-not-forward")
    child_environments: list[dict[str, str]] = []

    def runner(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        environment = kwargs["env"]
        assert isinstance(environment, dict)
        child_environments.append(environment)
        if command[1].endswith("tradingagents_preflight.py"):
            return ready_probe(command)
        output = Path(command[command.index("--output") + 1])
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            json.dumps(
                {
                    "result_id": output.parent.name,
                    "ticker": "AAPL",
                    "analysis_date": "2026-08-11",
                    "signal": "Hold",
                    "final_decision": "Hold",
                    "sections": {},
                    "complete_report": "# AAPL",
                }
            ),
            encoding="utf-8",
        )
        return completed(command)

    service = TradingAgentsService(project_root, runner=runner)
    service.analyze("AAPL", "2026-08-11", depth=1, analysts=("market",))

    assert len(child_environments) == 2
    for environment in child_environments:
        assert environment["TRADINGAGENTS_LLM_PROVIDER"] == "openai_compatible"
        assert environment["TRADINGAGENTS_LLM_BACKEND_URL"] == "https://llm.example/v1"
        assert environment["OPENAI_COMPATIBLE_API_KEY"] == "test-placeholder-key"
        assert "ALPACA_SECRET_KEY" not in environment
        assert "UNRELATED_SECRET" not in environment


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
        if command[1].endswith("tradingagents_preflight.py"):
            return ready_probe(command)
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


def test_saved_reports_are_bounded_sanitized_and_newest_first(tmp_path: Path) -> None:
    project_root, _ = make_project(tmp_path)
    runtime_root = project_root / "runtime" / "tradingagents"
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    service = TradingAgentsService(project_root, runtime_root=runtime_root, database=database)
    older_id = "ai-" + "1" * 32
    newer_id = "ai-" + "2" * 32
    for index, result_id in enumerate((older_id, newer_id), start=1):
        result_file = runtime_root / "runs" / result_id / "result.json"
        result_file.parent.mkdir(parents=True)
        result_file.write_text(
            json.dumps(
                {
                    "result_id": result_id,
                    "ticker": "AAPL" if index == 1 else "NVDA",
                    "analysis_date": f"2026-08-0{index}",
                    "signal": "Overweight",
                    "final_decision": f"Decision {index}",
                    "sections": {"market_report": "must-not-be-copied-as-raw-sections"},
                    "complete_report": ("A" if index == 1 else "B") * 30_000,
                    "raw_response": "must-not-survive",
                }
            ),
            encoding="utf-8",
        )
        timestamp = 1_700_000_000 + index
        os.utime(result_file, (timestamp, timestamp))
        completed_at = datetime(2026, 8, index + 1, 12, tzinfo=UTC)
        with database.session_factory.begin() as session:
            session.add(
                RunORM(
                    id=f"run-{index}",
                    kind="ai_single_stock",
                    state="succeeded",
                    progress=1.0,
                    result_id=result_id,
                    error_json=None,
                    completed_at=completed_at,
                    created_at=completed_at,
                    updated_at=completed_at,
                )
            )

    malformed_id = "ai-" + "3" * 32
    malformed = runtime_root / "runs" / malformed_id / "result.json"
    malformed.parent.mkdir(parents=True)
    malformed.write_text("not-json", encoding="utf-8")
    os.utime(malformed, (1_700_000_003, 1_700_000_003))

    reports = service.research_context_reports(cutoff=date(2026, 8, 3))

    assert [item["result_id"] for item in reports] == [newer_id, older_id]
    assert reports[0] == {
        "result_id": newer_id,
        "ticker": "NVDA",
        "analysis_date": "2026-08-02",
        "signal": "Overweight",
    }
    assert "raw_response" not in json.dumps(reports)
    assert "must-not-be-copied-as-raw-sections" not in json.dumps(reports)
    database.engine.dispose()


def test_saved_reports_exclude_database_completions_after_required_cutoff(tmp_path: Path) -> None:
    project_root, _ = make_project(tmp_path)
    runtime_root = project_root / "runtime" / "tradingagents"
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    service = TradingAgentsService(project_root, runtime_root=runtime_root, database=database)
    result_ids = ("ai-" + "4" * 32, "ai-" + "5" * 32)
    try:
        for index, result_id in enumerate(result_ids):
            result_file = runtime_root / "runs" / result_id / "result.json"
            result_file.parent.mkdir(parents=True)
            result_file.write_text(
                json.dumps(
                    {
                        "result_id": result_id,
                        "ticker": "AAPL" if index == 0 else "MSFT",
                        "analysis_date": "2026-08-01",
                        "signal": "Hold",
                        "final_decision": "Bounded decision",
                        "sections": {},
                        "complete_report": "Safe report",
                    }
                )
            )
            completed_at = datetime(2026, 8, 4 + index * 4, 12, tzinfo=UTC)
            with database.session_factory.begin() as session:
                session.add(
                    RunORM(
                        id=f"run-cutoff-{index}",
                        kind="ai_single_stock",
                        state="succeeded",
                        progress=1.0,
                        result_id=result_id,
                        error_json=None,
                        completed_at=completed_at,
                        created_at=completed_at,
                        updated_at=completed_at,
                    )
                )

        reports = service.research_context_reports(cutoff=date(2026, 8, 5))

        assert reports == [
            {
                "result_id": result_ids[0],
                "ticker": "AAPL",
                "analysis_date": "2026-08-01",
                "signal": "Hold",
            }
        ]
    finally:
        database.engine.dispose()


def test_analyze_records_process_failure_without_exposing_stderr(tmp_path: Path) -> None:
    project_root, _ = make_project(tmp_path)

    def runner(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        if command[1].endswith("tradingagents_preflight.py"):
            return ready_probe(command)
        return completed(command, returncode=2, stderr="OPENAI_API_KEY=secret-value request failed")

    service = TradingAgentsService(project_root, runner=runner)

    with pytest.raises(AiResearchExecutionError) as captured:
        service.analyze("AAPL", "2026-08-06", depth=1, analysts=("market",))

    assert "secret-value" not in captured.value.message
    assert captured.value.details == {"category": "execution", "returncode": 2}


def test_analyze_converts_subprocess_timeout_to_safe_domain_error(tmp_path: Path) -> None:
    project_root, _ = make_project(tmp_path)

    def runner(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        if command[1].endswith("tradingagents_preflight.py"):
            return ready_probe(command)
        raise subprocess.TimeoutExpired(command, timeout=15)

    service = TradingAgentsService(project_root, runner=runner, timeout_seconds=15)

    with pytest.raises(AiResearchExecutionError, match="15 秒") as captured:
        service.analyze("AAPL", "2026-08-06", depth=1, analysts=("market",))

    assert captured.value.details == {"timeout_seconds": 15}


@pytest.mark.parametrize(
    ("stderr", "error_type", "code", "category", "retryable", "message"),
    (
        (
            "HTTP 401 invalid api key sk-test-must-not-survive",
            AiResearchAuthenticationError,
            "ai_research_authentication_error",
            "authentication",
            False,
            "模型服务拒绝了认证，请检查 TradingAgents 使用的 API 密钥。",
        ),
        (
            "HTTP 429 rate limit exceeded",
            AiResearchRateLimitError,
            "ai_research_rate_limited",
            "rate_limit",
            True,
            "模型服务触发限流或额度保护，请稍后重试。",
        ),
        (
            "httpx.ConnectError: connection refused",
            AiResearchProviderUnavailableError,
            "ai_research_provider_unavailable",
            "network",
            True,
            "暂时无法连接模型服务，请检查网络或模型接口状态后重试。",
        ),
        (
            "yfinance: no price data found for symbol",
            AiResearchDataError,
            "ai_research_data_error",
            "data_source",
            True,
            "TradingAgents 未能取得分析所需的行情或新闻数据，请检查股票代码和数据源。",
        ),
        (
            "BadRequestError: invalid tool_calls payload",
            AiResearchModelError,
            "ai_research_model_error",
            "model_protocol",
            False,
            "当前模型返回格式与 TradingAgents 不兼容，请检查模型或工具调用能力。",
        ),
        (
            "API key for provider openai is not set",
            AiResearchConfigurationError,
            "ai_research_configuration_error",
            "configuration",
            False,
            "TradingAgents 模型配置不完整，请检查模型供应商、模型名称、接口地址和密钥。",
        ),
    ),
)
def test_analyze_classifies_child_failures_without_persisting_raw_stderr(
    tmp_path: Path,
    stderr: str,
    error_type: type[AiResearchExecutionError],
    code: str,
    category: str,
    retryable: bool,
    message: str,
) -> None:
    project_root, _ = make_project(tmp_path)

    def runner(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        if command[1].endswith("tradingagents_preflight.py"):
            return ready_probe(command)
        return completed(command, returncode=1, stderr=stderr)

    service = TradingAgentsService(project_root, runner=runner)
    with pytest.raises(error_type) as captured:
        service.analyze("AAPL", "2026-08-11", depth=1, analysts=("market",))

    assert captured.value.code == code
    assert captured.value.retryable is retryable
    assert captured.value.message == message
    assert captured.value.details == {"category": category, "returncode": 1}
    assert "must-not-survive" not in str(captured.value.__dict__)


@pytest.mark.parametrize("returncode", (-2, -15))
def test_analyze_reports_service_or_process_interruption_explicitly(
    tmp_path: Path,
    returncode: int,
) -> None:
    project_root, _ = make_project(tmp_path)

    def runner(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        if command[1].endswith("tradingagents_preflight.py"):
            return ready_probe(command)
        return completed(
            command,
            returncode=returncode,
            stderr="KeyboardInterrupt OPENAI_API_KEY=must-not-survive",
        )

    service = TradingAgentsService(project_root, runner=runner)
    with pytest.raises(AiResearchInterruptedError) as captured:
        service.analyze("NVDA", "2026-08-11", depth=1, analysts=("market",))

    assert captured.value.code == "ai_research_interrupted"
    assert captured.value.retryable is True
    assert captured.value.message == "AI 投研任务因本机服务停止或进程中断而终止，请重新运行。"
    assert captured.value.details == {
        "category": "interrupted",
        "returncode": returncode,
    }
    assert "must-not-survive" not in str(captured.value.__dict__)
