from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from us_stock_quant.application.strategy_compiler import decode_agent_proposal
from us_stock_quant.domain.research_protocol import FactorSource, canonical_factor_id

MAX_NORTHSTAR_CONTEXT_BYTES = 256 * 1024
NORTHSTAR_CONTEXT_KEYS = (
    "mode",
    "snapshot_id",
    "latest_session",
    "strategy_id",
    "strategy_status",
    "strategy_evidence",
    "factor_studies",
    "portfolio",
    "trading_reports",
)


def _without_holdout(value: object) -> object:
    if isinstance(value, Mapping):
        return {
            key: sanitized
            for key, item in value.items()
            if type(key) is str
            and "holdout" not in key.casefold()
            and (sanitized := _without_holdout(item)) is not None
        }
    if isinstance(value, (tuple, list)):
        return [sanitized for item in value if (sanitized := _without_holdout(item)) is not None]
    if isinstance(value, str) and "holdout" in value.casefold():
        return None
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
    manifest_path = context_root.resolve() / "manifest.json"
    try:
        if not manifest_path.is_file() or manifest_path.is_symlink():
            raise ValueError("researcher_input_error")
        raw = manifest_path.read_bytes()
    except OSError:
        raise ValueError("researcher_input_error") from None
    if len(raw) > MAX_NORTHSTAR_CONTEXT_BYTES:
        raise ValueError("researcher_input_error")
    try:
        manifest = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        raise ValueError("researcher_input_error") from None
    if not isinstance(manifest, dict) or manifest.get("mode") != "live":
        raise ValueError("researcher_input_error")
    context = {
        key: _without_holdout(manifest[key])
        for key in NORTHSTAR_CONTEXT_KEYS
        if key in manifest and key != "trading_reports"
    }
    context["trading_reports"] = (
        _without_holdout(manifest.get("trading_reports", []))
        if manifest.get("include_trading_reports") is True
        else []
    )
    return {**brief, "northstar_context": context}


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
        if len(proposal.factor_recipes) != 1:
            raise ValueError
        recipe = proposal.factor_recipes[0]
        if recipe.source_dependencies != (FactorSource.PRICE_VOLUME,):
            raise ValueError
    except ValueError:
        raise ValueError("researcher_response_error") from None
    root = worktree.resolve()
    candidate = root / "factors" / "candidate.py"
    if candidate.is_symlink() or not candidate.parent.is_dir():
        raise ValueError("researcher_workspace_error")
    if candidate.parent.resolve() != root / "factors":
        raise ValueError("researcher_workspace_error")
    serialized = json.dumps(
        recipe.to_json()["expression"],
        allow_nan=False,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    )
    source = (
        "from __future__ import annotations\n\n"
        "import json\n\n"
        "import pandas as pd\n\n"
        "from us_stock_quant.domain.factor_judge import evaluate_expression\n\n\n"
        f"_EXPRESSION = json.loads({serialized!r})\n\n\n"
        "def compute_factor(panel: pd.DataFrame) -> pd.Series:\n"
        "    features = panel.rename(columns={'date': 'session', 'asset': 'ticker'}).copy()\n"
        "    features['session'] = pd.to_datetime(features['session']).dt.date\n"
        "    if 'adjusted_close' not in features:\n"
        "        features['adjusted_close'] = features['close']\n"
        "    return evaluate_expression(_EXPRESSION, features)\n"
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
    factor_id = canonical_factor_id(recipe)
    return {
        "schema_version": 1,
        "action": "propose",
        "strategy": factor_id,
        "hypothesis": proposal.conclusion,
        "expected_effect": "Evaluate the validated AST on development-only evidence.",
    }
