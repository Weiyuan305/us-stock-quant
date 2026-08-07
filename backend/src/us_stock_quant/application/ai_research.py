from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any
from uuid import uuid4

from us_stock_quant.domain.errors import DomainError

UPSTREAM_VERSION = "0.3.1"
UPSTREAM_COMMIT = "a33fd4c0f134485a43553a2c23a63cb14adbd88f"
RESULT_ID_PATTERN = re.compile(r"^ai-[0-9a-f]{32}$")


class AiResearchUnavailableError(DomainError):
    code = "ai_research_unavailable"


class AiResearchExecutionError(DomainError):
    code = "ai_research_failed"


class AiResearchResultError(DomainError):
    code = "ai_research_result_error"


Runner = Callable[..., subprocess.CompletedProcess[str]]


class TradingAgentsService:
    """Run the vendored TradingAgents package without importing it into Northstar."""

    def __init__(
        self,
        project_root: Path,
        *,
        runtime_root: Path | None = None,
        python_executable: Path | None = None,
        runner: Runner = subprocess.run,
        timeout_seconds: int = 1800,
    ) -> None:
        self.project_root = project_root.resolve()
        self.vendor_root = self.project_root / "third_party" / "tradingagents"
        self.runtime_root = (
            runtime_root.resolve()
            if runtime_root is not None
            else self.project_root / "runtime" / "tradingagents"
        )
        configured_python = os.environ.get("TRADINGAGENTS_PYTHON")
        selected_python = (
            python_executable
            or (Path(configured_python).expanduser() if configured_python else None)
            or self.vendor_root / ".venv" / "bin" / "python"
        )
        self.python_executable = (
            selected_python
            if selected_python.is_absolute()
            else self.project_root / selected_python
        )
        self.bridge_script = self.project_root / "backend" / "scripts" / "tradingagents_bridge.py"
        self.runner = runner
        self.timeout_seconds = timeout_seconds

    def status(self) -> dict[str, bool | str]:
        source_installed = all(
            path.is_file()
            for path in (
                self.vendor_root / "LICENSE",
                self.vendor_root / "pyproject.toml",
                self.vendor_root / "tradingagents" / "__init__.py",
                self.bridge_script,
            )
        )
        environment_ready = False
        if source_installed and self.python_executable.is_file():
            try:
                probe = self.runner(
                    [str(self.python_executable), "-c", "import tradingagents"],
                    cwd=str(self.project_root),
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                    shell=False,
                )
                environment_ready = probe.returncode == 0
            except (OSError, subprocess.SubprocessError):
                environment_ready = False

        if not source_installed:
            message = "TradingAgents 固定源码不完整，无法启动 AI 投研。"
        elif environment_ready:
            message = "TradingAgents 独立环境已就绪；模型与密钥由其原生环境配置管理。"
        else:
            message = (
                "TradingAgents 源码已接入，但独立环境尚未安装或不可导入。"
                f"请创建环境并安装依赖：{self.python_executable}"
            )
        return {
            "source_installed": source_installed,
            "environment_ready": environment_ready,
            "upstream_version": UPSTREAM_VERSION,
            "upstream_commit": UPSTREAM_COMMIT,
            "message": message,
        }

    def analyze(
        self,
        ticker: str,
        analysis_date: str,
        *,
        depth: int,
        analysts: Sequence[str],
    ) -> str:
        status = self.status()
        if not status["environment_ready"]:
            raise AiResearchUnavailableError(str(status["message"]), details=status)

        result_id = f"ai-{uuid4().hex}"
        result_dir = self.runtime_root / "runs" / result_id
        result_file = result_dir / "result.json"
        result_dir.mkdir(parents=True, exist_ok=False)
        command = [
            str(self.python_executable),
            str(self.bridge_script),
            "--vendor-root",
            str(self.vendor_root),
            "--run-dir",
            str(result_dir),
            "--output",
            str(result_file),
            "--result-id",
            result_id,
            "--ticker",
            ticker,
            "--date",
            analysis_date,
            "--depth",
            str(depth),
            "--analysts",
            ",".join(analysts),
        ]
        try:
            process = self.runner(
                command,
                cwd=str(self.project_root),
                capture_output=True,
                text=True,
                timeout=self.timeout_seconds,
                check=False,
                shell=False,
            )
        except subprocess.TimeoutExpired as error:
            raise AiResearchExecutionError(
                f"TradingAgents 分析超过 {self.timeout_seconds} 秒，任务已停止。",
                details={"timeout_seconds": self.timeout_seconds},
            ) from error
        except OSError as error:
            raise AiResearchExecutionError("TradingAgents 进程无法启动。") from error

        if process.returncode != 0:
            raise AiResearchExecutionError(
                "TradingAgents 分析失败；请在本机检查模型、数据源与网络配置。",
                details={"returncode": process.returncode},
            )
        self.result(result_id)
        return result_id

    def result(self, result_id: str) -> dict[str, Any]:
        if RESULT_ID_PATTERN.fullmatch(result_id) is None:
            raise AiResearchResultError("AI 投研结果编号无效。")
        result_file = self.runtime_root / "runs" / result_id / "result.json"
        if not result_file.is_file():
            raise AiResearchResultError("AI 投研结果不存在。", details={"result_id": result_id})
        try:
            payload = json.loads(result_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise AiResearchResultError("AI 投研结果无法读取。") from error
        required = {
            "result_id",
            "ticker",
            "analysis_date",
            "signal",
            "final_decision",
            "sections",
            "complete_report",
        }
        invalid_payload = (
            not isinstance(payload, dict)
            or payload.get("result_id") != result_id
            or not required <= payload.keys()
        )
        if invalid_payload:
            raise AiResearchResultError("AI 投研结果格式无效。")
        if not isinstance(payload["sections"], dict):
            raise AiResearchResultError("AI 投研结果格式无效。")
        return payload
