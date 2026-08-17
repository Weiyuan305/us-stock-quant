from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

ALLOWED_RECIPES = frozenset(
    {
        "momentum",
        "reversal",
        "volatility_adjusted_momentum",
        "relative_volume",
        "low_volatility",
    }
)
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
    context = {key: manifest[key] for key in NORTHSTAR_CONTEXT_KEYS if key in manifest}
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
                    "You are a bounded quantitative factor researcher. Use only the supplied "
                    "AutoQuant brief. Never trade, change the universe, change the Judge, use "
                    "network tools, or write arbitrary Python. Return one JSON object. Either "
                    "stop with {action:'stop', reason}, or propose one recipe from momentum, "
                    "reversal, volatility_adjusted_momentum, relative_volume, low_volatility. "
                    "A proposal has action, recipe, lookback (5..252), optional "
                    "volatility_window (5..126), hypothesis, expected_effect."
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


def _safe_text(value: object, maximum: int = 500) -> str:
    if type(value) is not str:
        raise ValueError("researcher_response_error")
    normalized = " ".join(value.split())
    if not normalized or len(normalized) > maximum:
        raise ValueError("researcher_response_error")
    return normalized


def _strict_integer(value: object, *, minimum: int, maximum: int) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError("researcher_response_error")
    return value


def _render_candidate(recipe: str, lookback: int, volatility_window: int) -> str:
    expressions = {
        "momentum": (
            f'return panel.groupby("asset", sort=False)["close"].pct_change({lookback}, '
            "fill_method=None)"
        ),
        "reversal": (
            f'return -panel.groupby("asset", sort=False)["close"].pct_change({lookback}, '
            "fill_method=None)"
        ),
        "relative_volume": (
            'volume = panel.groupby("asset", sort=False)["volume"]\n'
            f"    baseline = volume.transform(lambda values: values.rolling({lookback}, "
            "min_periods="
            f"{lookback}).mean())\n"
            "    return volume / baseline - 1.0"
        ),
        "low_volatility": (
            'returns = panel.groupby("asset", sort=False)["close"].pct_change('
            "fill_method=None)\n"
            f'    return -returns.groupby(panel["asset"], sort=False).transform(lambda values: '
            f"values.rolling({lookback}, min_periods={lookback}).std())"
        ),
        "volatility_adjusted_momentum": (
            'close = panel.groupby("asset", sort=False)["close"]\n'
            f"    momentum = close.pct_change({lookback}, fill_method=None)\n"
            "    daily = close.pct_change(fill_method=None)\n"
            '    volatility = daily.groupby(panel["asset"], sort=False).transform('
            "lambda values: "
            f"values.rolling({volatility_window}, min_periods={volatility_window}).std())\n"
            "    return momentum / volatility.where(volatility.gt(0))"
        ),
    }
    return (
        "from __future__ import annotations\n\n"
        "import pandas as pd\n\n\n"
        "def compute_factor(panel: pd.DataFrame) -> pd.Series:\n"
        f"    {expressions[recipe]}\n"
    )


def _write_candidate(worktree: Path, source: str) -> None:
    root = worktree.resolve()
    candidate = root / "factors" / "candidate.py"
    if candidate.is_symlink() or not candidate.parent.is_dir():
        raise ValueError("researcher_workspace_error")
    resolved_parent = candidate.parent.resolve()
    if resolved_parent != root / "factors":
        raise ValueError("researcher_workspace_error")
    temporary = candidate.with_name(f".{candidate.name}.tmp")
    if temporary.exists() or temporary.is_symlink():
        raise ValueError("researcher_workspace_error")
    try:
        temporary.write_text(source, encoding="utf-8")
        os.replace(temporary, candidate)
    finally:
        if temporary.exists():
            temporary.unlink()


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
    if not isinstance(response, dict):
        raise ValueError("researcher_response_error")
    action = response.get("action")
    if action == "stop":
        return {
            "schema_version": 1,
            "action": "stop",
            "reason": _safe_text(response.get("reason"), 500),
        }
    if action != "propose":
        raise ValueError("researcher_response_error")
    recipe = response.get("recipe")
    if recipe not in ALLOWED_RECIPES:
        raise ValueError("researcher_response_error")
    lookback = _strict_integer(response.get("lookback"), minimum=5, maximum=252)
    volatility_window = _strict_integer(
        response.get("volatility_window", 20),
        minimum=5,
        maximum=126,
    )
    hypothesis = _safe_text(response.get("hypothesis"), 500)
    expected_effect = _safe_text(response.get("expected_effect"), 500)
    _write_candidate(worktree, _render_candidate(recipe, lookback, volatility_window))
    strategy = f"{recipe}(lookback={lookback}"
    if recipe == "volatility_adjusted_momentum":
        strategy += f", volatility_window={volatility_window}"
    strategy += ")"
    return {
        "schema_version": 1,
        "action": "propose",
        "strategy": strategy,
        "hypothesis": hypothesis,
        "expected_effect": expected_effect,
    }
