from __future__ import annotations

import copy
import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, field_validator

_MAX_LAUNCH_BYTES = 256 * 1024
_MAX_ARTIFACT_BYTES = 2 * 1024 * 1024


class AgentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    request_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")
    operation: Literal["ai_single_stock", "autoquant_campaign", "self_test"]
    artifact_request_path: Path = Field(strict=False)
    result_path: Path = Field(strict=False)


class AgentLaunchEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    request: AgentRequest
    secrets: dict[str, SecretStr] = Field(default_factory=dict)
    model_configuration: dict[str, str] = Field(default_factory=dict)
    runtime_root: Path = Field(strict=False)

    @field_validator("secrets")
    @classmethod
    def validate_secrets(cls, value: dict[str, SecretStr]) -> dict[str, SecretStr]:
        allowed = {"OPENAI_COMPATIBLE_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"}
        if set(value) - allowed or any(
            not secret.get_secret_value().strip()
            or len(secret.get_secret_value().encode()) > 16_384
            for secret in value.values()
        ):
            raise ValueError("invalid secret input")
        return value

    @field_validator("model_configuration")
    @classmethod
    def validate_configuration(cls, value: dict[str, str]) -> dict[str, str]:
        allowed = {
            "TRADINGAGENTS_LLM_PROVIDER",
            "TRADINGAGENTS_DEEP_THINK_LLM",
            "TRADINGAGENTS_QUICK_THINK_LLM",
            "TRADINGAGENTS_LLM_BACKEND_URL",
            "TRADINGAGENTS_OUTPUT_LANGUAGE",
        }
        if set(value) - allowed or any(
            not item.strip() or len(item) > 512 for item in value.values()
        ):
            raise ValueError("invalid model configuration")
        return value


def _emit(event: dict[str, object]) -> None:
    print(json.dumps(event, ensure_ascii=False, separators=(",", ":")), flush=True)


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file() or path.is_symlink() or path.stat().st_size > _MAX_ARTIFACT_BYTES:
        raise ValueError("invalid_agent_request")
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("invalid_agent_request")
    return value


def _validate_paths(envelope: AgentLaunchEnvelope) -> tuple[Path, Path, Path]:
    root = envelope.runtime_root.resolve()
    request_path = envelope.request.artifact_request_path.resolve()
    result_path = envelope.request.result_path.resolve()
    if root == Path(root.anchor) or any(
        path == root or not path.is_relative_to(root) for path in (request_path, result_path)
    ):
        raise ValueError("invalid_agent_request")
    return root, request_path, result_path


@contextmanager
def _isolated_model_environment(envelope: AgentLaunchEnvelope):  # type: ignore[no-untyped-def]
    previous = os.environ.copy()
    os.environ.clear()
    os.environ.update(envelope.model_configuration)
    os.environ.update(
        {name: secret.get_secret_value() for name, secret in envelope.secrets.items()}
    )
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(previous)


def _run_ai(payload: dict[str, Any], result_path: Path) -> None:
    required = {
        "vendor_root",
        "run_dir",
        "result_id",
        "ticker",
        "analysis_date",
        "depth",
        "analysts",
    }
    if set(payload) != required:
        raise ValueError("invalid_agent_request")
    analysts = payload["analysts"]
    if (
        not isinstance(analysts, list)
        or not analysts
        or any(item not in {"market", "social", "news", "fundamentals"} for item in analysts)
    ):
        raise ValueError("invalid_agent_request")
    vendor_root = Path(str(payload["vendor_root"])).resolve()
    run_dir = Path(str(payload["run_dir"])).resolve()
    sys.path.insert(0, str(vendor_root))
    from tradingagents.default_config import DEFAULT_CONFIG
    from tradingagents.graph.trading_graph import TradingAgentsGraph

    config = copy.deepcopy(DEFAULT_CONFIG)
    config["results_dir"] = str(run_dir / "native-results")
    config["data_cache_dir"] = str(run_dir / "data-cache")
    config["memory_log_path"] = str(run_dir / "memory" / "trading_memory.md")
    config["max_debate_rounds"] = int(payload["depth"])
    config["max_risk_discuss_rounds"] = int(payload["depth"])
    graph = TradingAgentsGraph(selected_analysts=tuple(analysts), debug=False, config=config)
    final_state, signal = graph.propagate(str(payload["ticker"]), str(payload["analysis_date"]))
    report_path = graph.save_reports(final_state, str(payload["ticker"]), run_dir / "reports")
    fields = (
        "market_report",
        "sentiment_report",
        "news_report",
        "fundamentals_report",
        "investment_plan",
        "trader_investment_plan",
        "final_trade_decision",
    )
    sections = {
        field: value
        for field in fields
        if isinstance((value := final_state.get(field)), str) and value.strip()
    }
    result = {
        "result_id": payload["result_id"],
        "ticker": payload["ticker"],
        "analysis_date": payload["analysis_date"],
        "depth": payload["depth"],
        "analysts": analysts,
        "signal": str(signal),
        "final_decision": str(final_state.get("final_trade_decision", "")),
        "sections": sections,
        "complete_report": report_path.read_text(encoding="utf-8"),
    }
    _atomic_json(result_path, result)


def _run_autoquant(payload: dict[str, Any], result_path: Path) -> None:
    from us_stock_quant.application.factor_research import AgentTrialLedger
    from us_stock_quant.application.quant_research import ResearchContextArtifact
    from us_stock_quant.application.quant_research_adapters import AutoQuantHarness
    from us_stock_quant.infrastructure.database import Database

    required = {
        "project_root",
        "runtime_root",
        "database_path",
        "context",
        "question",
        "max_rounds",
        "run_id",
    }
    if set(payload) != required or not isinstance(payload["context"], dict):
        raise ValueError("invalid_agent_request")
    context = ResearchContextArtifact(**payload["context"])
    database = Database.from_path(Path(str(payload["database_path"])))
    try:
        result = AutoQuantHarness(
            Path(str(payload["project_root"])),
            Path(str(payload["runtime_root"])),
            trial_ledger=AgentTrialLedger(database),
            database_path=Path(str(payload["database_path"])),
            researcher_command=(sys.executable, "autoquant-researcher"),
        ).run(
            context,
            question=str(payload["question"]),
            max_rounds=int(payload["max_rounds"]),
            run_id=str(payload["run_id"]),
        )
        _atomic_json(
            result_path,
            {
                "campaign_id": result.campaign_id,
                "status": result.status,
                "reason": result.reason,
                "rounds_completed": result.rounds_completed,
                "verdicts": result.verdicts,
                "report": result.report,
                "trials": list(result.trials),
            },
        )
    finally:
        database.engine.dispose()


def _atomic_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")),
        encoding="utf-8",
    )
    os.replace(temporary, path)


def serve_agent_from_stdin() -> int:
    raw = sys.stdin.buffer.readline(_MAX_LAUNCH_BYTES + 1)
    request_id: str | None = None
    try:
        if not raw or len(raw) > _MAX_LAUNCH_BYTES:
            raise ValueError
        value = json.loads(raw.decode("utf-8"))
        envelope = AgentLaunchEnvelope.model_validate(value)
        request_id = envelope.request.request_id
        _, request_path, result_path = _validate_paths(envelope)
        payload = _read_json(request_path)
        _emit({"request_id": request_id, "event": "accepted"})
        _emit(
            {
                "request_id": request_id,
                "event": "progress",
                "completed_steps": 0,
                "total_steps": 1,
                "current_node": envelope.request.operation,
            }
        )
        with _isolated_model_environment(envelope):
            if envelope.request.operation == "ai_single_stock":
                _run_ai(payload, result_path)
            elif envelope.request.operation == "autoquant_campaign":
                _run_autoquant(payload, result_path)
            else:
                _atomic_json(result_path, {"status": "ok"})
        _emit(
            {
                "request_id": request_id,
                "event": "completed",
                "completed_steps": 1,
                "total_steps": 1,
                "artifact_path": str(result_path),
            }
        )
        return 0
    except (ValidationError, UnicodeError, json.JSONDecodeError, ValueError):
        _emit(
            {
                **({"request_id": request_id} if request_id is not None else {}),
                "event": "failed",
                "error_code": "invalid_agent_request",
                "retryable": False,
            }
        )
        return 2
    except Exception as error:
        diagnostic = type(error).__name__.lower() + " " + str(error).lower()
        if any(marker in diagnostic for marker in ("401", "unauthorized", "authentication")):
            code, retryable = "model_authentication", False
        elif any(marker in diagnostic for marker in ("429", "rate limit", "quota")):
            code, retryable = "model_rate_limited", True
        elif any(marker in diagnostic for marker in ("json", "schema", "output")):
            code, retryable = "model_output_invalid", False
        else:
            code, retryable = "agent_failed", True
        _emit(
            {
                **({"request_id": request_id} if request_id is not None else {}),
                "event": "failed",
                "error_code": code,
                "retryable": retryable,
            }
        )
        return 1


def self_test() -> int:
    _emit({"event": "self_test_ok"})
    return 0
