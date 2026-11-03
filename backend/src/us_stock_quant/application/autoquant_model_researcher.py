from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import numpy as np
import pandas as pd

from us_stock_quant.application.strategy_compiler import decode_agent_proposal
from us_stock_quant.domain.factor_judge import evaluate_expression
from us_stock_quant.domain.research_protocol import FactorRecipe, FactorSource, canonical_factor_id
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.research_artifacts import _reject_symlink_ancestors

MAX_NORTHSTAR_CONTEXT_BYTES = 256 * 1024
_AGENT_CONTEXT_KEYS = {"schema_version", "mode", "strategy", "development", "trading_reports"}
_STRATEGY_KEYS = {"id"}
_DEVELOPMENT_KEYS = {"sources", "coverage"}
_DEVELOPMENT_KEYS_WITH_FEATURES = {"sources", "coverage", "features"}
_COVERAGE_KEYS = {"median", "minimum_fold"}
_TRADING_REPORT_KEYS = {"ticker", "analysis_date", "signal"}
_AGENT_SOURCES = {"price_volume", "market", "sec", "news_ai"}
_FEATURE_NAME = re.compile(r"^[a-z][a-z0-9_]{0,79}$")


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
        or not isinstance(development, dict)
        or set(development) not in (_DEVELOPMENT_KEYS, _DEVELOPMENT_KEYS_WITH_FEATURES)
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
    features = development.get("features")
    if features is not None:
        if (
            not isinstance(features, dict)
            or set(features) != set(sources)
            or any(
                not isinstance(values, list)
                or not values
                or len(values) > 256
                or values != sorted(set(values))
                or any(
                    type(item) is not str or _FEATURE_NAME.fullmatch(item) is None
                    for item in values
                )
                for values in features.values()
            )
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
        if provider == "openai_compatible":
            provider = "openai-compatible"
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
                    "must use the exact bounded contract below. factor_weights must be a JSON "
                    "array aligned one-to-one with factor_recipes; every weight must be greater "
                    "than zero and at most one, and the weights must sum to exactly one. Each "
                    "recipe must have "
                    "exactly name, family, source_dependencies, expression, observation_policy, "
                    "expected_direction, primary_horizon, and parent_factor_version_id. Use "
                    'observation_policy exactly {"as_of":"session_close","lag_sessions":1,'
                    '"missing":null}; expected_direction is -1 or 1; primary_horizon is one of '
                    "1, 5, 20, 60; parent_factor_version_id must be null. target_size is an "
                    "integer from 5 through 40 and rebalance_rule is weekly, biweekly, or "
                    "monthly. The only "
                    "expression operators and exact shapes are column(name), return(input,period), "
                    "rolling_mean(input,window), rolling_std(input,window), ratio(left,right), "
                    "difference(left,right), negate(input), winsorize(input,lower,upper), "
                    "zscore(input), and weighted_sum(terms), where each weighted_sum term has only "
                    "weight and input. Periods and windows are integers from 1 through 2520; "
                    "winsorize uses 0 <= lower < upper <= 1. Use only source dependencies and "
                    "feature columns explicitly listed "
                    "in northstar_context.development.features; unavailable sources are not "
                    "imputable. Do not return actions, orders, broker fields, model fields, or "
                    "code."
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


def _internalize_model_proposal(value: object) -> dict[str, object]:
    if not isinstance(value, Mapping) or set(value) != {
        "factor_recipes",
        "factor_weights",
        "target_size",
        "rebalance_rule",
        "conclusion",
    }:
        raise ValueError("proposal top-level keys do not match the exact contract")
    raw_recipes = value["factor_recipes"]
    raw_weights = value["factor_weights"]
    if not isinstance(raw_recipes, list) or not 1 <= len(raw_recipes) <= 32:
        raise ValueError("factor_recipes must contain between 1 and 32 recipes")
    if not isinstance(raw_weights, list) or len(raw_weights) != len(raw_recipes):
        raise ValueError("factor_weights must align one-to-one with factor_recipes")
    expected_recipe_keys = {
        "name",
        "family",
        "source_dependencies",
        "expression",
        "observation_policy",
        "expected_direction",
        "primary_horizon",
        "parent_factor_version_id",
    }
    allowed_sources = {item.value for item in FactorSource}
    normalized_recipes: list[dict[str, object]] = []
    for index, item in enumerate(raw_recipes):
        if not isinstance(item, Mapping) or set(item) != expected_recipe_keys:
            raise ValueError(f"factor_recipes[{index}] keys do not match the exact contract")
        sources = item.get("source_dependencies")
        if (
            not isinstance(sources, list)
            or not sources
            or len(sources) != len(set(sources))
            or any(type(source) is not str or source not in allowed_sources for source in sources)
        ):
            raise ValueError(
                f"factor_recipes[{index}] source_dependencies contain unavailable sources"
            )
        try:
            normalized = dict(item)
            normalized["expression"] = _normalize_expression_wire(normalized.get("expression"))
            normalized_recipes.append(normalized)
            FactorRecipe.from_json(normalized)
        except (TypeError, ValueError) as error:
            reason = str(error).strip()
            if not reason or len(reason) > 200:
                reason = "recipe fields are invalid"
            raise ValueError(f"factor_recipes[{index}] is invalid: {reason}") from None
    recipes = [FactorRecipe.from_json(item) for item in normalized_recipes]
    if any(
        type(weight) not in {int, float}
        or isinstance(weight, bool)
        or not math.isfinite(float(weight))
        or not 0 < float(weight) <= 1
        for weight in raw_weights
    ):
        raise ValueError("factor_weights must be finite numbers greater than zero and at most one")
    if not math.isclose(
        sum(float(weight) for weight in raw_weights),
        1.0,
        rel_tol=0.0,
        abs_tol=1e-9,
    ):
        raise ValueError("factor_weights must sum to exactly one")
    if type(value["target_size"]) is not int or not 5 <= value["target_size"] <= 40:
        raise ValueError("target_size must be an integer from 5 through 40")
    if value["rebalance_rule"] not in {"weekly", "biweekly", "monthly"}:
        raise ValueError("rebalance_rule must be weekly, biweekly, or monthly")
    conclusion = value["conclusion"]
    if type(conclusion) is not str or not conclusion.strip() or len(conclusion.strip()) > 4000:
        raise ValueError("conclusion must be non-blank and at most 4000 characters")
    return {
        "factor_recipes": normalized_recipes,
        "factor_weights": {
            canonical_factor_id(recipe): weight
            for recipe, weight in zip(recipes, raw_weights, strict=True)
        },
        "target_size": value["target_size"],
        "rebalance_rule": value["rebalance_rule"],
        "conclusion": value["conclusion"],
    }


def _normalize_expression_wire(value: object) -> object:
    if isinstance(value, Mapping):
        if "op" in value and "operator" in value:
            raise ValueError("expression cannot contain both op and operator")
        normalized = {
            ("operator" if key == "op" else key): _normalize_expression_wire(item)
            for key, item in value.items()
        }
        return normalized
    if isinstance(value, list):
        return [_normalize_expression_wire(item) for item in value]
    return value


def _expression_columns(value: object) -> set[str]:
    if not isinstance(value, Mapping):
        return set()
    columns = {str(value["name"])} if value.get("operator") == "column" else set()
    for item in value.values():
        if isinstance(item, Mapping):
            columns.update(_expression_columns(item))
        elif isinstance(item, (tuple, list)):
            for child in item:
                columns.update(_expression_columns(child))
    return columns


def _validate_proposal_context(proposal: object, brief: Mapping[str, Any]) -> None:
    context = brief.get("northstar_context")
    if not isinstance(context, Mapping):
        return
    development = context.get("development")
    if not isinstance(development, Mapping):
        raise ValueError("researcher_response_error")
    raw_sources = development.get("sources")
    if not isinstance(raw_sources, list):
        raise ValueError("researcher_response_error")
    available_sources = set(raw_sources)
    raw_features = development.get("features")
    feature_catalog = raw_features if isinstance(raw_features, Mapping) else None
    for recipe in proposal.factor_recipes:  # type: ignore[attr-defined]
        declared_sources = {item.value for item in recipe.source_dependencies}
        if not declared_sources <= available_sources:
            unavailable_sources = ", ".join(sorted(declared_sources - available_sources))
            raise ValueError(f"unavailable source dependencies: {unavailable_sources}")
        if feature_catalog is None:
            continue
        allowed_columns = {
            item
            for source in declared_sources
            for item in feature_catalog.get(source, ())
            if type(item) is str
        }
        unavailable_columns = _expression_columns(recipe.expression) - allowed_columns
        if unavailable_columns:
            raise ValueError(
                f"unavailable feature columns: {', '.join(sorted(unavailable_columns))}"
            )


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
    proposal = None
    for attempt in range(2):
        content = request_model(configuration, payload)
        try:
            response = json.loads(content)
            proposal = decode_agent_proposal(_internalize_model_proposal(response))
            _validate_proposal_context(proposal, brief)
        except (json.JSONDecodeError, ValueError) as error:
            if attempt == 1:
                raise ValueError("researcher_response_error") from None
            reason = str(error).strip()[:500] or "the response is not valid JSON"
            payload = {
                **payload,
                "messages": [
                    *payload["messages"],
                    {
                        "role": "user",
                        "content": (
                            "Your previous response failed the deterministic schema. "
                            f"The validator reported: {reason}. "
                            "Re-read the exact contract and available feature names, then return "
                            "one corrected JSON object only. Do not explain the correction."
                        ),
                    },
                ],
            }
            continue
        break
    if proposal is None:
        raise ValueError("researcher_response_error")
    # Keep the workspace argument for the pinned AutoQuant command contract. The
    # bounded Agent no longer writes source code into it.
    if not isinstance(worktree, Path):
        raise ValueError("researcher_workspace_error")
    return proposal.to_json()


def materialize_development_factor_values(
    value: object,
    *,
    panel_builder: object,
    context_snapshot_id: str,
) -> pd.DataFrame:
    """Materialize only PIT development values for the pinned AutoQuant Judge.

    This bridge never exposes forward returns or the final holdout. The formal
    Factor Judge rebuilds the same recipes independently before promotion.
    """

    proposal = decode_agent_proposal(value)
    frames: list[pd.DataFrame] = []
    expected_keys: pd.DataFrame | None = None
    panel_cache: dict[tuple[tuple[str, ...], tuple[str, ...]], Any] = {}
    for recipe in proposal.factor_recipes:
        factor_id = canonical_factor_id(recipe)
        cache_key = (
            tuple(source.value for source in recipe.source_dependencies),
            tuple(
                sorted(
                    column
                    for column in _expression_columns(recipe.expression)
                    if column.startswith("sec_")
                )
            ),
        )
        panel = panel_cache.get(cache_key)
        if panel is None:
            panel = panel_builder.build(  # type: ignore[attr-defined]
                factor_id, context_snapshot_id, agent_visible=True
            )
            panel_cache[cache_key] = panel
        if panel.holdout_sessions or panel.manifest.get("agent_visible") is not True:
            raise ValueError("researcher_workspace_error")
        features = panel.features
        if not {"session", "ticker"} <= set(features):
            raise ValueError("researcher_workspace_error")
        keys = features[["session", "ticker"]].copy()
        if keys.duplicated(["session", "ticker"]).any():
            raise ValueError("researcher_workspace_error")
        keys["session"] = keys["session"].map(lambda item: item.isoformat())
        keys["ticker"] = keys["ticker"].astype(str)
        if expected_keys is None:
            expected_keys = keys
        elif not expected_keys.equals(keys):
            raise ValueError("researcher_workspace_error")
        values = pd.to_numeric(
            evaluate_expression(recipe.expression, features),
            errors="coerce",
        )
        nonmissing = values.notna()
        if (nonmissing & ~np.isfinite(values)).any():
            raise ValueError("researcher_workspace_error")
        frames.append(
            values.astype(float) * proposal.factor_weights[factor_id] * recipe.expected_direction
        )
    if expected_keys is None or not frames:
        raise ValueError("researcher_workspace_error")
    combined = pd.concat(frames, axis=1).sum(axis=1, min_count=len(frames))
    observed = combined.notna()
    result = pd.DataFrame(
        {
            "timestamp": expected_keys.loc[observed, "session"],
            "asset": expected_keys.loc[observed, "ticker"],
            "value": combined.loc[observed],
        }
    ).sort_values(["timestamp", "asset"], kind="stable", ignore_index=True)
    if result.empty or len(result) > 500_000 or result.duplicated(["timestamp", "asset"]).any():
        raise ValueError("researcher_workspace_error")
    return result


def _atomic_regular_file(path: Path, content: bytes) -> None:
    if path.exists() or path.is_symlink():
        metadata = os.lstat(path)
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
            raise ValueError("researcher_workspace_error")
    temporary = path.with_name(f".{path.name}.creating")
    if temporary.exists() or temporary.is_symlink():
        raise ValueError("researcher_workspace_error")
    descriptor = os.open(
        temporary,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
        0o600,
    )
    try:
        written = 0
        while written < len(content):
            written += os.write(descriptor, content[written:])
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    os.replace(temporary, path)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0))
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def adapt_proposal_to_autoquant(
    value: object,
    worktree: Path,
    *,
    development_values: pd.DataFrame | None = None,
) -> dict[str, object]:
    """Translate the strict proposal into the pinned runtime's legacy envelope.

    The model never supplies Python. The only generated program delegates the
    already-validated expression AST to the deterministic domain evaluator.
    """

    try:
        proposal = decode_agent_proposal(value)
    except ValueError:
        raise ValueError("researcher_response_error") from None
    root = worktree.resolve()
    candidate = root / "factors" / "candidate.py"
    if candidate.is_symlink() or not candidate.parent.is_dir():
        raise ValueError("researcher_workspace_error")
    if candidate.parent.resolve() != root / "factors":
        raise ValueError("researcher_workspace_error")
    multi_source = any(
        recipe.source_dependencies != (FactorSource.PRICE_VOLUME,)
        for recipe in proposal.factor_recipes
    )
    if multi_source and development_values is None:
        raise ValueError("researcher_response_error")
    factor_ids = [canonical_factor_id(recipe) for recipe in proposal.factor_recipes]
    if development_values is not None:
        if tuple(development_values.columns) != (
            "timestamp",
            "asset",
            "value",
        ):
            raise ValueError("researcher_response_error")
        development_values = development_values.copy(deep=True)
        if (
            development_values.empty
            or len(development_values) > 500_000
            or development_values.duplicated(["timestamp", "asset"]).any()
            or development_values["asset"].map(type).ne(str).any()
            or development_values["asset"].map(lambda item: not item or len(item) > 16).any()
        ):
            raise ValueError("researcher_response_error")
        try:
            timestamps = pd.to_datetime(development_values["timestamp"], utc=True, errors="raise")
            values = pd.to_numeric(development_values["value"], errors="raise")
        except (TypeError, ValueError):
            raise ValueError("researcher_response_error") from None
        if np.isinf(values.to_numpy(dtype=float)).any():
            raise ValueError("researcher_response_error")
        development_values["timestamp"] = timestamps.dt.date.map(lambda item: item.isoformat())
        development_values["value"] = values.astype(float)
        if development_values.duplicated(["timestamp", "asset"]).any():
            raise ValueError("researcher_response_error")
        sidecar = candidate.with_name("candidate-values.csv")
        encoded = development_values.to_csv(index=False, lineterminator="\n").encode()
        if len(encoded) > 64 * 1024 * 1024:
            raise ValueError("researcher_response_error")
        sidecar_checksum = hashlib.sha256(encoded).hexdigest()
        _atomic_regular_file(sidecar, encoded)
        source = (
            "from __future__ import annotations\n\n"
            "import hashlib\n"
            "import io\n"
            "from pathlib import Path\n\n"
            "import pandas as pd\n\n\n"
            f"_EXPECTED_SHA256 = {sidecar_checksum!r}\n"
            "_RAW = Path(__file__).with_name('candidate-values.csv').read_bytes()\n"
            "if hashlib.sha256(_RAW).hexdigest() != _EXPECTED_SHA256:\n"
            "    raise ValueError('candidate factor evidence checksum mismatch')\n"
            "_VALUES = pd.read_csv(io.BytesIO(_RAW))\n"
            "if tuple(_VALUES.columns) != ('timestamp', 'asset', 'value'):\n"
            "    raise ValueError('candidate factor evidence schema mismatch')\n"
            "_VALUES['timestamp'] = pd.to_datetime(_VALUES['timestamp'], utc=True, "
            "errors='raise')\n"
            "if _VALUES.duplicated(['timestamp', 'asset']).any():\n"
            "    raise ValueError('candidate factor evidence contains duplicate keys')\n"
            "_SERIES = _VALUES.set_index(['timestamp', 'asset'])['value'].astype(float)\n\n\n"
            "def compute_factor(panel: pd.DataFrame) -> pd.Series:\n"
            "    keys = pd.MultiIndex.from_arrays([\n"
            "        pd.to_datetime(panel['timestamp'], utc=True, errors='raise'),\n"
            "        panel['asset'].astype(str),\n"
            "    ], names=['timestamp', 'asset'])\n"
            "    result = _SERIES.reindex(keys)\n"
            "    result.index = panel.index\n"
            "    return result\n"
        )
    else:
        expressions = json.dumps(
            [recipe.to_json()["expression"] for recipe in proposal.factor_recipes],
            allow_nan=False,
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )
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
            "    features = panel.rename(columns={\n"
            "        'date': 'session', 'timestamp': 'session', 'asset': 'ticker'\n"
            "    }).copy()\n"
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
        _atomic_regular_file(candidate, source.encode())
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
