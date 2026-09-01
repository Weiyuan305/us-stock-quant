from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Any
from uuid import uuid4

from dotenv import dotenv_values
from sqlalchemy import select

from us_stock_quant.application.desktop_agent_launcher import (
    AgentRequest,
    DesktopAgentError,
    DesktopAgentLauncher,
)
from us_stock_quant.domain.errors import DomainError
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import RunORM

UPSTREAM_VERSION = "0.3.1"
UPSTREAM_COMMIT = "a33fd4c0f134485a43553a2c23a63cb14adbd88f"
RESULT_ID_PATTERN = re.compile(r"^ai-[0-9a-f]{32}$")
PREFLIGHT_PREFIX = "NORTHSTAR_TRADINGAGENTS_PREFLIGHT="
SAFE_CONFIGURATION_LABEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}$")
SAFE_REPORT_TICKER = re.compile(r"^[A-Z][A-Z0-9.-]{0,15}$")
MAX_CONTEXT_REPORTS = 3
MAX_CONTEXT_REPORT_CHARS = 24_000
MAX_CONTEXT_DECISION_CHARS = 8_000
CHILD_PROCESS_ENV_ALLOWLIST = frozenset(
    {
        "ALL_PROXY",
        "CURL_CA_BUNDLE",
        "HOME",
        "HTTPS_PROXY",
        "HTTP_PROXY",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "NO_PROXY",
        "PATH",
        "PYTHONIOENCODING",
        "PYTHONUTF8",
        "REQUESTS_CA_BUNDLE",
        "SSL_CERT_DIR",
        "SSL_CERT_FILE",
        "SYSTEMROOT",
        "TMPDIR",
        "TZ",
        "WINDIR",
        "all_proxy",
        "https_proxy",
        "http_proxy",
        "no_proxy",
    }
)

TRADINGAGENTS_ENV_ALLOWLIST = frozenset(
    {
        "TRADINGAGENTS_LLM_PROVIDER",
        "TRADINGAGENTS_DEEP_THINK_LLM",
        "TRADINGAGENTS_QUICK_THINK_LLM",
        "TRADINGAGENTS_LLM_BACKEND_URL",
        "TRADINGAGENTS_OUTPUT_LANGUAGE",
        "TRADINGAGENTS_MAX_DEBATE_ROUNDS",
        "TRADINGAGENTS_MAX_RISK_ROUNDS",
        "TRADINGAGENTS_CHECKPOINT_ENABLED",
        "TRADINGAGENTS_BENCHMARK_TICKER",
        "TRADINGAGENTS_TEMPERATURE",
        "TRADINGAGENTS_LLM_MAX_RETRIES",
        "TRADINGAGENTS_GOOGLE_THINKING_LEVEL",
        "TRADINGAGENTS_OPENAI_REASONING_EFFORT",
        "TRADINGAGENTS_ANTHROPIC_EFFORT",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GOOGLE_API_KEY",
        "AZURE_OPENAI_API_KEY",
        "AZURE_OPENAI_ENDPOINT",
        "AZURE_OPENAI_DEPLOYMENT_NAME",
        "OPENAI_API_VERSION",
        "OPENAI_ORGANIZATION",
        "OPENAI_PROJECT",
        "XAI_API_KEY",
        "DEEPSEEK_API_KEY",
        "DASHSCOPE_API_KEY",
        "DASHSCOPE_CN_API_KEY",
        "ZHIPU_API_KEY",
        "ZHIPU_CN_API_KEY",
        "MINIMAX_API_KEY",
        "MINIMAX_CN_API_KEY",
        "OPENROUTER_API_KEY",
        "MISTRAL_API_KEY",
        "MOONSHOT_API_KEY",
        "GROQ_API_KEY",
        "NVIDIA_API_KEY",
        "OPENAI_COMPATIBLE_API_KEY",
        "OLLAMA_BASE_URL",
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "AWS_REGION",
        "AWS_DEFAULT_REGION",
        "AWS_BEARER_TOKEN_BEDROCK",
        "AWS_PROFILE",
        "AWS_CONFIG_FILE",
        "AWS_SHARED_CREDENTIALS_FILE",
        "ALPHA_VANTAGE_API_KEY",
        "FRED_API_KEY",
    }
)


class AiResearchUnavailableError(DomainError):
    code = "ai_research_unavailable"


class AiResearchExecutionError(DomainError):
    code = "ai_research_failed"
    retryable = False


class AiResearchConfigurationError(AiResearchExecutionError):
    code = "ai_research_configuration_error"


class AiResearchAuthenticationError(AiResearchExecutionError):
    code = "ai_research_authentication_error"


class AiResearchRateLimitError(AiResearchExecutionError):
    code = "ai_research_rate_limited"
    retryable = True


class AiResearchProviderUnavailableError(AiResearchExecutionError):
    code = "ai_research_provider_unavailable"
    retryable = True


class AiResearchDataError(AiResearchExecutionError):
    code = "ai_research_data_error"
    retryable = True


class AiResearchModelError(AiResearchExecutionError):
    code = "ai_research_model_error"


class AiResearchTimeoutError(AiResearchExecutionError):
    code = "ai_research_timeout"
    retryable = True


class AiResearchInterruptedError(AiResearchExecutionError):
    code = "ai_research_interrupted"
    retryable = True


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
        database: Database | None = None,
        desktop_agent_launcher: DesktopAgentLauncher | None = None,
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
        self.preflight_script = (
            self.project_root / "backend" / "scripts" / "tradingagents_preflight.py"
        )
        self.runner = runner
        self.timeout_seconds = timeout_seconds
        self.database = database
        self.desktop_agent_launcher = desktop_agent_launcher

    def _child_environment(self) -> dict[str, str]:
        environment = {
            key: value
            for key, value in os.environ.items()
            if key in CHILD_PROCESS_ENV_ALLOWLIST or key in TRADINGAGENTS_ENV_ALLOWLIST
        }
        env_file = self.project_root / ".env"
        if not env_file.is_file():
            return environment
        try:
            configured = dotenv_values(env_file, interpolate=False)
        except (OSError, UnicodeError) as error:
            raise AiResearchConfigurationError(
                "TradingAgents 配置文件无法读取，请检查项目 .env 文件。",
                details={"category": "configuration"},
            ) from error
        for key in TRADINGAGENTS_ENV_ALLOWLIST:
            value = configured.get(key)
            if key not in os.environ and isinstance(value, str) and value:
                environment[key] = value
        return environment

    def isolated_model_environment(self) -> dict[str, str]:
        """Return the same explicit model/process allowlist for another isolated researcher."""
        return self._child_environment()

    @staticmethod
    def _preflight_payload(stdout: str) -> dict[str, str] | None:
        candidates = [
            line.removeprefix(PREFLIGHT_PREFIX)
            for line in stdout.splitlines()
            if line.startswith(PREFLIGHT_PREFIX)
        ]
        if len(candidates) != 1:
            return None
        try:
            payload = json.loads(candidates[0])
        except json.JSONDecodeError:
            return None
        if not isinstance(payload, dict) or set(payload) != {
            "provider",
            "quick_model",
            "deep_model",
        }:
            return None
        if any(
            type(payload[key]) is not str
            or SAFE_CONFIGURATION_LABEL.fullmatch(payload[key]) is None
            for key in ("provider", "quick_model", "deep_model")
        ):
            return None
        return payload

    @staticmethod
    def _classify_failure(stderr: str, returncode: int) -> AiResearchExecutionError:
        diagnostic = stderr[-65_536:].lower()
        details = {"returncode": returncode}
        if returncode in {-2, -15}:
            return AiResearchInterruptedError(
                "AI 投研任务因本机服务停止或进程中断而终止，请重新运行。",
                details={"category": "interrupted", **details},
            )
        if any(
            marker in diagnostic
            for marker in (
                "api key for provider",
                "requires a base_url",
                "unsupported llm provider",
                "unsupported provider",
                "invalid value for tradingagents_",
                "environment variable is not set",
            )
        ):
            return AiResearchConfigurationError(
                "TradingAgents 模型配置不完整，请检查模型供应商、模型名称、接口地址和密钥。",
                details={"category": "configuration", **details},
            )
        if any(
            marker in diagnostic
            for marker in (
                "401",
                "unauthorized",
                "authenticationerror",
                "authentication error",
                "invalid api key",
                "incorrect api key",
            )
        ):
            return AiResearchAuthenticationError(
                "模型服务拒绝了认证，请检查 TradingAgents 使用的 API 密钥。",
                details={"category": "authentication", **details},
            )
        if any(
            marker in diagnostic
            for marker in ("429", "rate limit", "ratelimit", "too many requests", "quota exceeded")
        ):
            return AiResearchRateLimitError(
                "模型服务触发限流或额度保护，请稍后重试。",
                details={"category": "rate_limit", **details},
            )
        if any(
            marker in diagnostic
            for marker in (
                "connecterror",
                "connection error",
                "connection refused",
                "name or service not known",
                "temporary failure in name resolution",
                "apitimeouterror",
                "connecttimeout",
                "readtimeout",
                "timed out",
                "service unavailable",
                "bad gateway",
                "gateway timeout",
                "http 502",
                "http 503",
                "http 504",
            )
        ):
            return AiResearchProviderUnavailableError(
                "暂时无法连接模型服务，请检查网络或模型接口状态后重试。",
                details={"category": "network", **details},
            )
        if any(
            marker in diagnostic
            for marker in (
                "yfinance",
                "yahoo",
                "no price data",
                "no data found",
                "failed to fetch stock",
                "alpha vantage",
                "fred_api_key",
            )
        ):
            return AiResearchDataError(
                "TradingAgents 未能取得分析所需的行情或新闻数据，请检查股票代码和数据源。",
                details={"category": "data_source", **details},
            )
        if any(
            marker in diagnostic
            for marker in (
                "tool_call",
                "tool calls",
                "function call",
                "structured output",
                "invalid response format",
                "jsondecodeerror",
                "badrequesterror",
                "unsupported model",
                "model not found",
            )
        ):
            return AiResearchModelError(
                "当前模型返回格式与 TradingAgents 不兼容，请检查模型或工具调用能力。",
                details={"category": "model_protocol", **details},
            )
        return AiResearchExecutionError(
            "TradingAgents 执行失败，但未返回可安全识别的原因；请查看本机服务状态后重试。",
            details={"category": "execution", **details},
        )

    def status(self) -> dict[str, bool | str | None]:
        source_installed = all(
            path.is_file()
            for path in (
                self.vendor_root / "LICENSE",
                self.vendor_root / "pyproject.toml",
                self.vendor_root / "tradingagents" / "__init__.py",
                self.bridge_script,
                self.preflight_script,
            )
        )
        environment_ready = False
        provider: str | None = None
        quick_model: str | None = None
        deep_model: str | None = None
        error_code: str | None = None
        preflight_error: AiResearchExecutionError | None = None
        if (
            source_installed
            and self.desktop_agent_launcher is not None
            and self.desktop_agent_launcher.self_test()
        ):
            configured = self.desktop_agent_launcher.model_configuration
            provider = configured.get("TRADINGAGENTS_LLM_PROVIDER")
            quick_model = configured.get("TRADINGAGENTS_QUICK_THINK_LLM")
            deep_model = configured.get("TRADINGAGENTS_DEEP_THINK_LLM")
            environment_ready = bool(
                provider and quick_model and deep_model and self.desktop_agent_launcher.secrets
            )
            if not environment_ready:
                preflight_error = AiResearchConfigurationError(
                    "Agent 模型配置不完整，请在数据源设置中补齐接口、模型与密钥。",
                    details={"category": "configuration"},
                )
        elif source_installed and self.python_executable.is_file():
            try:
                probe = self.runner(
                    [
                        str(self.python_executable),
                        str(self.preflight_script),
                        "--vendor-root",
                        str(self.vendor_root),
                    ],
                    cwd=str(self.project_root),
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                    shell=False,
                    env=self._child_environment(),
                )
                if probe.returncode == 0:
                    payload = self._preflight_payload(probe.stdout)
                    if payload is not None:
                        environment_ready = True
                        provider = payload["provider"]
                        quick_model = payload["quick_model"]
                        deep_model = payload["deep_model"]
                    else:
                        preflight_error = AiResearchExecutionError(
                            "TradingAgents 配置预检没有返回有效结果。",
                            details={"category": "execution"},
                        )
                else:
                    preflight_error = self._classify_failure(probe.stderr, probe.returncode)
            except AiResearchExecutionError as error:
                preflight_error = error
            except (OSError, subprocess.SubprocessError):
                environment_ready = False

        if not source_installed:
            message = "TradingAgents 固定源码不完整，无法启动 AI 投研。"
        elif environment_ready:
            message = "TradingAgents 配置预检通过；实际模型连接将在任务启动时验证。"
        elif preflight_error is not None:
            message = preflight_error.message
            error_code = preflight_error.code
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
            "provider": provider,
            "quick_model": quick_model,
            "deep_model": deep_model,
            "error_code": error_code,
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
        if self.desktop_agent_launcher is not None:
            request_file = result_dir / "request.json"
            request_file.write_text(
                json.dumps(
                    {
                        "vendor_root": str(self.vendor_root),
                        "run_dir": str(result_dir),
                        "result_id": result_id,
                        "ticker": ticker,
                        "analysis_date": analysis_date,
                        "depth": depth,
                        "analysts": list(analysts),
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
                encoding="utf-8",
            )
            try:
                self.desktop_agent_launcher.submit(
                    AgentRequest(
                        request_id=result_id,
                        operation="ai_single_stock",
                        artifact_request_path=request_file,
                        result_path=result_file,
                    )
                )
            except DesktopAgentError as error:
                if error.code == "agent_timeout":
                    raise AiResearchTimeoutError(
                        f"Agent 分析超过 {self.timeout_seconds} 秒，任务已停止。"
                    ) from error
                if error.code == "model_authentication":
                    raise AiResearchAuthenticationError(
                        "模型服务拒绝了认证，请检查 Agent API 密钥。"
                    ) from error
                if error.code == "model_rate_limited":
                    raise AiResearchRateLimitError(
                        "模型服务触发限流或额度保护，请稍后重试。"
                    ) from error
                if error.code == "model_output_invalid":
                    raise AiResearchModelError("Agent 模型输出格式无效。") from error
                raise AiResearchExecutionError(
                    "隔离 Agent 执行失败，Core 服务仍保持运行。",
                    details={"category": error.code},
                ) from error
            finally:
                request_file.unlink(missing_ok=True)
            self.result(result_id)
            return result_id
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
                env=self._child_environment(),
            )
        except subprocess.TimeoutExpired as error:
            raise AiResearchTimeoutError(
                f"TradingAgents 分析超过 {self.timeout_seconds} 秒，任务已停止。",
                details={"timeout_seconds": self.timeout_seconds},
            ) from error
        except OSError as error:
            raise AiResearchExecutionError("TradingAgents 进程无法启动。") from error

        if process.returncode != 0:
            raise self._classify_failure(process.stderr, process.returncode)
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

    def research_context_reports(self, *, cutoff: date) -> list[dict[str, object]]:
        """Return a bounded allowlist of saved final reports for one approved model context."""
        if not isinstance(cutoff, date) or isinstance(cutoff, datetime):
            raise ValueError("TradingAgents development cutoff is invalid")
        if self.database is None:
            return []
        cutoff_at = datetime.combine(cutoff, time.max, tzinfo=UTC)
        with self.database.session_factory() as session:
            candidates = session.scalars(
                select(RunORM)
                .where(
                    RunORM.kind == "ai_single_stock",
                    RunORM.state == "succeeded",
                    RunORM.result_id.is_not(None),
                    RunORM.completed_at.is_not(None),
                    RunORM.completed_at <= cutoff_at,
                )
                .order_by(RunORM.completed_at.desc(), RunORM.id.desc())
                .limit(100)
            ).all()
        reports: list[dict[str, object]] = []
        for run in candidates:
            result_id = run.result_id
            if type(result_id) is not str or RESULT_ID_PATTERN.fullmatch(result_id) is None:
                continue
            try:
                payload = self.result(result_id)
            except (AiResearchResultError, OSError, TypeError, ValueError):
                continue
            ticker = payload.get("ticker")
            analysis_date = payload.get("analysis_date")
            signal = payload.get("signal")
            final_decision = payload.get("final_decision")
            complete_report = payload.get("complete_report")
            try:
                parsed_date = (
                    date.fromisoformat(analysis_date) if type(analysis_date) is str else None
                )
            except ValueError:
                parsed_date = None
            if (
                type(ticker) is not str
                or SAFE_REPORT_TICKER.fullmatch(ticker) is None
                or parsed_date is None
                or parsed_date > cutoff
                or type(signal) is not str
                or not signal.strip()
                or len(signal) > 80
                or type(final_decision) is not str
                or not final_decision.strip()
                or type(complete_report) is not str
                or not complete_report.strip()
            ):
                continue
            reports.append(
                {
                    "result_id": result_id,
                    "ticker": ticker,
                    "analysis_date": parsed_date.isoformat(),
                    "signal": signal.strip(),
                }
            )
            if len(reports) == MAX_CONTEXT_REPORTS:
                break
        return reports
