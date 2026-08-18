from __future__ import annotations

import json
import os
import stat
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from us_stock_quant.application.strategy_compiler import decode_agent_proposal
from us_stock_quant.domain.research_protocol import FactorSource, canonical_factor_id
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.research_artifacts import _reject_symlink_ancestors

MAX_NORTHSTAR_CONTEXT_BYTES = 256 * 1024
_AGENT_CONTEXT_KEYS = {"schema_version", "mode", "strategy", "development", "trading_reports"}
_STRATEGY_KEYS = {"id", "status"}
_DEVELOPMENT_KEYS = {"sources", "coverage"}
_COVERAGE_KEYS = {"median", "minimum_fold"}
_TRADING_REPORT_KEYS = {"ticker", "analysis_date", "signal"}
_AGENT_SOURCES = {"price_volume", "market", "sec", "news_ai"}
_STRATEGY_STATES = {"blocked", "unvalidated", "research_only", "paper_ready"}


def _bounded_ratio(value: object) -> bool:
    return type(value) in {int, float} and not isinstance(value, bool) and 0 <= float(value) <= 1


def validate_agent_context(value: object) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != _AGENT_CONTEXT_KEYS:
        raise ValueError("researcher_input_error")
    strategy = value["strategy"]
    development = value["development"]
    reports = value["trading_reports"]
    if (
        value["schema_version"] != 1
        or value["mode"] != "live"
        or not isinstance(strategy, dict)
        or set(strategy) != _STRATEGY_KEYS
        or type(strategy["id"]) is not str
        or not strategy["id"]
        or len(strategy["id"]) > 64
        or strategy["status"] not in _STRATEGY_STATES
        or not isinstance(development, dict)
        or set(development) != _DEVELOPMENT_KEYS
    ):
        raise ValueError("researcher_input_error")
    sources = development["sources"]
    coverage = development["coverage"]
    if (
        not isinstance(sources, list)
        or not sources
        or len(sources) > len(_AGENT_SOURCES)
        or any(source not in _AGENT_SOURCES for source in sources)
        or sources != sorted(set(sources))
        or not isinstance(coverage, dict)
        or set(coverage) != _COVERAGE_KEYS
        or not _bounded_ratio(coverage["median"])
        or not _bounded_ratio(coverage["minimum_fold"])
        or not isinstance(reports, list)
        or len(reports) > 20
    ):
        raise ValueError("researcher_input_error")
    for report in reports:
        if (
            not isinstance(report, dict)
            or set(report) != _TRADING_REPORT_KEYS
            or type(report["ticker"]) is not str
            or not report["ticker"]
            or len(report["ticker"]) > 16
            or type(report["analysis_date"]) is not str
            or len(report["analysis_date"]) != 10
            or type(report["signal"]) is not str
            or not report["signal"].strip()
            or len(report["signal"]) > 80
        ):
            raise ValueError("researcher_input_error")
    return value


@dataclass(frozen=True)
class ResearcherConfiguration:
    provider: str
    model: str
    base_url: str
    api_key: str = field(repr=False)

    @classmethod
    def from_environment(cls, environment: Mapping[str, str]) -> ResearcherConfiguration:
        provider = environment.get("TRADINGAGENTS_LLM_PROVIDER", "").strip().lower()
        model = environment.get("TRADINGAGENTS_QUICK_THINK_LLM", "").strip()
        base_url = environment.get("TRADINGAGENTS_LLM_BACKEND_URL", "").strip().rstrip("/")
        key_names = {
            "openai": ("OPENAI_API_KEY", "OPENAI_COMPATIBLE_API_KEY"),
            "openai-compatible": ("OPENAI_COMPATIBLE_API_KEY", "OPENAI_API_KEY"),
            "deepseek": ("DEEPSEEK_API_KEY",),
            "dashscope": ("DASHSCOPE_API_KEY", "DASHSCOPE_CN_API_KEY"),
        }
        api_key = next(
            (
                value.strip()
                for name in key_names.get(provider, ())
                if (value := environment.get(name)) is not None and value.strip()
            ),
            "",
        )
        parsed = urlsplit(base_url)
        valid_url = (
            parsed.scheme in {"http", "https"}
            and bool(parsed.netloc)
            and parsed.username is None
            and parsed.password is None
            and not parsed.query
            and not parsed.fragment
        )
        if (
            provider not in key_names
            or not model
            or len(model) > 200
            or not valid_url
            or not api_key
        ):
            raise ValueError("researcher_configuration_error")
        return cls(provider=provider, model=model, base_url=base_url, api_key=api_key)


ModelRequester = Callable[[ResearcherConfiguration, dict[str, Any]], str]


def with_northstar_context(
    brief: Mapping[str, Any],
    context_root: Path,
) -> dict[str, Any]:
    if not isinstance(brief, dict) or "northstar_context" in brief:
        raise ValueError("researcher_input_error")
    try:
        _reject_symlink_ancestors(context_root)
        root_metadata = os.lstat(context_root)
        if stat.S_ISLNK(root_metadata.st_mode) or not stat.S_ISDIR(root_metadata.st_mode):
            raise ValueError
        manifest_path = Path(os.path.abspath(os.fspath(context_root))) / "agent-context.json"
        _reject_symlink_ancestors(manifest_path)
        metadata = os.lstat(manifest_path)
        if (
            stat.S_ISLNK(metadata.st_mode)
            or not stat.S_ISREG(metadata.st_mode)
            or metadata.st_nlink != 1
            or metadata.st_size > MAX_NORTHSTAR_CONTEXT_BYTES
        ):
            raise ValueError
        descriptor = os.open(manifest_path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            raw = os.read(descriptor, MAX_NORTHSTAR_CONTEXT_BYTES + 1)
        finally:
            os.close(descriptor)
    except (OSError, ValueError):
        raise ValueError("researcher_input_error") from None
    if len(raw) > MAX_NORTHSTAR_CONTEXT_BYTES:
        raise ValueError("researcher_input_error")
    try:
        context = validate_agent_context(json.loads(raw.decode("utf-8")))
    except (UnicodeError, json.JSONDecodeError):
        raise ValueError("researcher_input_error") from None
    turn = brief.get("turn")
    objective = brief.get("objective")
    leader = brief.get("leader")
    history = brief.get("campaignHistory")
    budget = brief.get("budget")
    if (
        brief.get("schemaVersion") != 1
        or type(turn) is not int
        or turn < 1
        or not isinstance(objective, dict)
        or type(objective.get("metric")) is not str
        or type(objective.get("direction")) is not str
        or not isinstance(leader, dict)
        or type(leader.get("value")) not in {int, float}
        or isinstance(leader.get("value"), bool)
        or not isinstance(history, list)
        or not isinstance(budget, dict)
        or type(budget.get("maxTurns")) is not int
        or type(budget.get("remainingTurns")) is not int
    ):
        raise ValueError("researcher_input_error")
    safe_history: list[dict[str, object]] = []
    for item in history:
        if (
            not isinstance(item, dict)
            or type(item.get("turn")) is not int
            or type(item.get("hypothesis")) is not str
            or type(item.get("expectedEffect")) is not str
            or item.get("verdict") not in {"KEEP", "REVERT", "CRASH"}
        ):
            raise ValueError("researcher_input_error")
        safe_history.append(
            {
                "turn": item["turn"],
                "hypothesis": item["hypothesis"],
                "expected_effect": item["expectedEffect"],
                "verdict": item["verdict"],
            }
        )
    return {
        "schemaVersion": 1,
        "turn": turn,
        "objective": {
            "metric": objective["metric"],
            "direction": objective["direction"],
        },
        "leader": {"value": float(leader["value"])},
        "campaign_history": safe_history,
        "budget": {
            "max_turns": budget["maxTurns"],
            "remaining_turns": budget["remainingTurns"],
        },
        "northstar_context": context,
    }


def _model_payload(
    configuration: ResearcherConfiguration,
    brief: Mapping[str, Any],
) -> dict[str, Any]:
    bounded_brief = json.dumps(
        brief,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    if len(bounded_brief.encode()) > 1_500_000:
        raise ValueError("researcher_input_error")
    return {
        "model": configuration.model,
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "messages": [
            {
                "role": "system",
                "content": (
                    "You are a bounded quantitative factor researcher. Use only development and "
                    "walk-forward evidence supplied in the AutoQuant brief. Never trade, change "
                    "risk, change the fixed Judge, inspect the final holdout, use network tools, "
                    "or write Python. Return exactly one JSON object with only factor_recipes, "
                    "factor_weights, target_size, rebalance_rule, and conclusion. Factor recipes "
                    "must use the documented bounded expression AST and fixed null observation "
                    "policy. Do not return actions, orders, broker fields, model fields, or code."
                ),
            },
            {"role": "user", "content": bounded_brief},
        ],
    }


def _request_openai(configuration: ResearcherConfiguration, payload: dict[str, Any]) -> str:
    endpoint = f"{configuration.base_url}/chat/completions"
    try:
        with httpx.Client(follow_redirects=False, timeout=60.0) as client:
            response = client.post(
                endpoint,
                headers={
                    "Authorization": f"Bearer {configuration.api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )
            response.raise_for_status()
            if len(response.content) > 1_000_000:
                raise ValueError("researcher_response_error")
            body = response.json()
    except (httpx.HTTPError, json.JSONDecodeError, UnicodeError):
        raise ValueError("researcher_provider_error") from None
    try:
        content = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise ValueError("researcher_response_error") from None
    if type(content) is not str or not content.strip():
        raise ValueError("researcher_response_error")
    return content


def run_researcher(
    brief: Mapping[str, Any],
    *,
    worktree: Path,
    configuration: ResearcherConfiguration,
    request_model: ModelRequester = _request_openai,
) -> dict[str, Any]:
    if not isinstance(brief, dict) or brief.get("schemaVersion") != 1:
        raise ValueError("researcher_input_error")
    payload = _model_payload(configuration, brief)
    content = request_model(configuration, payload)
    try:
        response = json.loads(content)
    except json.JSONDecodeError:
        raise ValueError("researcher_response_error") from None
    try:
        proposal = decode_agent_proposal(response)
    except ValueError:
        raise ValueError("researcher_response_error") from None
    # Keep the workspace argument for the pinned AutoQuant command contract. The
    # bounded Agent no longer writes source code into it.
    if not isinstance(worktree, Path):
        raise ValueError("researcher_workspace_error")
    return proposal.to_json()


def adapt_proposal_to_autoquant(
    value: object,
    worktree: Path,
) -> dict[str, object]:
    """Translate the strict proposal into the pinned runtime's legacy envelope.

    The model never supplies Python. The only generated program delegates the
    already-validated expression AST to the deterministic domain evaluator.
    """

    try:
        proposal = decode_agent_proposal(value)
        if any(
            recipe.source_dependencies != (FactorSource.PRICE_VOLUME,)
            for recipe in proposal.factor_recipes
        ):
            raise ValueError
    except ValueError:
        raise ValueError("researcher_response_error") from None
    root = worktree.resolve()
    candidate = root / "factors" / "candidate.py"
    if candidate.is_symlink() or not candidate.parent.is_dir():
        raise ValueError("researcher_workspace_error")
    if candidate.parent.resolve() != root / "factors":
        raise ValueError("researcher_workspace_error")
    expressions = json.dumps(
        [recipe.to_json()["expression"] for recipe in proposal.factor_recipes],
        allow_nan=False,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    )
    factor_ids = [canonical_factor_id(recipe) for recipe in proposal.factor_recipes]
    weights = json.dumps(
        [
            proposal.factor_weights[factor_id] * recipe.expected_direction
            for factor_id, recipe in zip(factor_ids, proposal.factor_recipes, strict=True)
        ],
        allow_nan=False,
        ensure_ascii=True,
        separators=(",", ":"),
    )
    source = (
        "from __future__ import annotations\n\n"
        "import json\n\n"
        "import pandas as pd\n\n"
        "from us_stock_quant.domain.factor_judge import evaluate_expression\n\n\n"
        f"_EXPRESSIONS = json.loads({expressions!r})\n"
        f"_WEIGHTS = json.loads({weights!r})\n\n\n"
        "def compute_factor(panel: pd.DataFrame) -> pd.Series:\n"
        "    features = panel.rename(columns={'date': 'session', 'asset': 'ticker'}).copy()\n"
        "    features['session'] = pd.to_datetime(features['session']).dt.date\n"
        "    if 'adjusted_close' not in features:\n"
        "        features['adjusted_close'] = features['close']\n"
        "    values = [\n"
        "        evaluate_expression(expression, features).astype(float) * weight\n"
        "        for expression, weight in zip(_EXPRESSIONS, _WEIGHTS, strict=True)\n"
        "    ]\n"
        "    return pd.concat(values, axis=1).sum(axis=1, min_count=len(values))\n"
    )
    temporary = candidate.with_name(f".{candidate.name}.tmp")
    if temporary.exists() or temporary.is_symlink():
        raise ValueError("researcher_workspace_error")
    try:
        temporary.write_text(source, encoding="utf-8")
        os.replace(temporary, candidate)
    finally:
        if temporary.exists():
            temporary.unlink()
    return {
        "schema_version": 1,
        "action": "propose",
        "strategy": canonical_checksum(proposal.to_json()),
        "hypothesis": proposal.conclusion,
        "expected_effect": "Evaluate the validated AST on development-only evidence.",
    }
