from __future__ import annotations

import json
import os
import runpy
import subprocess
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from us_stock_quant.application.autoquant_model_researcher import (
    ResearcherConfiguration,
    adapt_proposal_to_autoquant,
    materialize_development_factor_values,
    run_researcher,
    with_northstar_context,
)
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import QuantResearchRunORM, ResearchContextSnapshotORM


def environment() -> dict[str, str]:
    return {
        "TRADINGAGENTS_LLM_PROVIDER": "openai-compatible",
        "TRADINGAGENTS_QUICK_THINK_LLM": "reasoning-model",
        "TRADINGAGENTS_LLM_BACKEND_URL": "https://llm.example/v1",
        "OPENAI_COMPATIBLE_API_KEY": "top-secret-key",
    }


def brief() -> dict[str, object]:
    return {
        "schemaVersion": 1,
        "campaignId": "campaign-1",
        "turn": 1,
        "program": {"text": "Research the fixed factor candidate.", "hash": "a" * 64},
        "objective": {"metric": "validation_ic", "direction": "maximize"},
        "leader": {"value": 0.03},
        "history": [],
        "campaignHistory": [],
        "budget": {"maxTurns": 8, "remainingTurns": 8},
    }


def test_configuration_is_strict_and_never_prints_the_key() -> None:
    config = ResearcherConfiguration.from_environment(environment())
    assert config.provider == "openai-compatible"
    assert config.model == "reasoning-model"
    assert config.base_url == "https://llm.example/v1"
    assert "top-secret-key" not in repr(config)

    invalid = environment()
    invalid.pop("OPENAI_COMPATIBLE_API_KEY")
    with pytest.raises(ValueError, match="researcher_configuration_error") as error:
        ResearcherConfiguration.from_environment(invalid)
    assert "top-secret-key" not in str(error.value)


def test_configuration_accepts_desktop_openai_compatible_provider_id() -> None:
    configured = environment()
    configured["TRADINGAGENTS_LLM_PROVIDER"] = "openai_compatible"

    config = ResearcherConfiguration.from_environment(configured)

    assert config.provider == "openai-compatible"


def model_proposal() -> dict[str, object]:
    recipe = {
        "name": "Volatility adjusted momentum",
        "family": "momentum",
        "source_dependencies": ["price_volume"],
        "expression": {
            "operator": "ratio",
            "left": {
                "operator": "return",
                "input": {"operator": "column", "name": "adjusted_close"},
                "period": 63,
            },
            "right": {
                "operator": "rolling_std",
                "input": {
                    "operator": "return",
                    "input": {"operator": "column", "name": "adjusted_close"},
                    "period": 1,
                },
                "window": 20,
            },
        },
        "observation_policy": {"as_of": "session_close", "lag_sessions": 1, "missing": None},
        "expected_direction": 1,
        "primary_horizon": 20,
        "parent_factor_version_id": None,
    }
    from us_stock_quant.domain.research_protocol import FactorRecipe, canonical_factor_id

    factor_id = canonical_factor_id(FactorRecipe.from_json(recipe))
    return {
        "factor_recipes": [recipe],
        "factor_weights": {factor_id: 1.0},
        "target_size": 15,
        "rebalance_rule": "weekly",
        "conclusion": "Test the causal factor in development walk-forward folds.",
    }


def market_model_proposal() -> dict[str, object]:
    from us_stock_quant.domain.research_protocol import FactorRecipe, canonical_factor_id

    recipe = {
        "name": "Market state",
        "family": "macro",
        "source_dependencies": ["market"],
        "expression": {"operator": "column", "name": "market_spy"},
        "observation_policy": {"as_of": "session_close", "lag_sessions": 1, "missing": None},
        "expected_direction": -1,
        "primary_horizon": 20,
        "parent_factor_version_id": None,
    }
    factor_id = canonical_factor_id(FactorRecipe.from_json(recipe))
    return {
        "factor_recipes": [recipe],
        "factor_weights": {factor_id: 1.0},
        "target_size": 15,
        "rebalance_rule": "weekly",
        "conclusion": "Test the development-only market state feature.",
    }


def model_wire_proposal() -> dict[str, object]:
    proposal = model_proposal()
    return {
        **proposal,
        "factor_weights": list(proposal["factor_weights"].values()),  # type: ignore[union-attr]
    }


def market_model_wire_proposal() -> dict[str, object]:
    proposal = market_model_proposal()
    return {
        **proposal,
        "factor_weights": list(proposal["factor_weights"].values()),  # type: ignore[union-attr]
    }


def test_proposal_returns_only_exact_bounded_structured_json(tmp_path: Path) -> None:
    worktree = tmp_path / "session-worktree"
    candidate = worktree / "factors" / "candidate.py"
    candidate.parent.mkdir(parents=True)
    candidate.write_text("# original\n")
    captured: dict[str, object] = {}

    def request(config, payload):  # type: ignore[no-untyped-def]
        captured["config"] = config
        captured["payload"] = payload
        return json.dumps(model_wire_proposal())

    response = run_researcher(
        brief(),
        worktree=worktree,
        configuration=ResearcherConfiguration.from_environment(environment()),
        request_model=request,
    )

    assert response == model_proposal()
    assert candidate.read_text() == "# original\n"
    assert captured["payload"]["response_format"] == {"type": "json_object"}  # type: ignore[index]
    system_prompt = captured["payload"]["messages"][0]["content"]  # type: ignore[index]
    assert "factor_weights must be a JSON array" in system_prompt
    assert "rolling_mean" in system_prompt
    assert "lag_sessions" in system_prompt


def test_model_wire_contract_normalizes_unambiguous_op_alias(tmp_path: Path) -> None:
    wire = model_wire_proposal()
    recipe = wire["factor_recipes"][0]  # type: ignore[index]
    expression = recipe["expression"]  # type: ignore[index]
    expression["op"] = expression.pop("operator")
    expression["left"]["op"] = expression["left"].pop("operator")

    result = run_researcher(
        brief(),
        worktree=tmp_path,
        configuration=ResearcherConfiguration.from_environment(environment()),
        request_model=lambda *_: json.dumps(wire),
    )

    normalized = result["factor_recipes"][0]["expression"]  # type: ignore[index]
    assert normalized["operator"] == "ratio"
    assert normalized["left"]["operator"] == "return"


def test_model_wire_contract_rejects_conflicting_operator_aliases(tmp_path: Path) -> None:
    wire = model_wire_proposal()
    expression = wire["factor_recipes"][0]["expression"]  # type: ignore[index]
    expression["op"] = "difference"

    with pytest.raises(ValueError, match="^researcher_response_error$"):
        run_researcher(
            brief(),
            worktree=tmp_path,
            configuration=ResearcherConfiguration.from_environment(environment()),
            request_model=lambda *_: json.dumps(wire),
        )


def test_model_gets_one_bounded_contract_correction_before_failure(tmp_path: Path) -> None:
    calls: list[dict[str, object]] = []

    def request(_configuration, payload):  # type: ignore[no-untyped-def]
        calls.append(payload)
        if len(calls) == 1:
            return json.dumps({"invalid": True})
        return json.dumps(model_wire_proposal())

    result = run_researcher(
        brief(),
        worktree=tmp_path,
        configuration=ResearcherConfiguration.from_environment(environment()),
        request_model=request,
    )

    assert result == model_proposal()
    assert len(calls) == 2
    assert "failed the deterministic schema" in calls[1]["messages"][-1]["content"]  # type: ignore[index]


def test_model_correction_identifies_invalid_expression_operator(tmp_path: Path) -> None:
    calls: list[dict[str, object]] = []
    invalid = model_wire_proposal()
    invalid["factor_recipes"][0]["expression"]["operator"] = "future_alpha"  # type: ignore[index]

    def request(_configuration, payload):  # type: ignore[no-untyped-def]
        calls.append(payload)
        return json.dumps(invalid if len(calls) == 1 else model_wire_proposal())

    result = run_researcher(
        brief(),
        worktree=tmp_path,
        configuration=ResearcherConfiguration.from_environment(environment()),
        request_model=request,
    )

    assert result == model_proposal()
    correction = calls[1]["messages"][-1]["content"]  # type: ignore[index]
    assert "factor_recipes[0] is invalid: expression operator is invalid" in correction
    assert "future_alpha" not in correction


def test_model_correction_identifies_invalid_factor_weight_sum(tmp_path: Path) -> None:
    calls: list[dict[str, object]] = []
    invalid = model_wire_proposal()
    invalid["factor_weights"] = [0.75]

    def request(_configuration, payload):  # type: ignore[no-untyped-def]
        calls.append(payload)
        return json.dumps(invalid if len(calls) == 1 else model_wire_proposal())

    result = run_researcher(
        brief(),
        worktree=tmp_path,
        configuration=ResearcherConfiguration.from_environment(environment()),
        request_model=request,
    )

    assert result == model_proposal()
    correction = calls[1]["messages"][-1]["content"]  # type: ignore[index]
    assert "factor_weights must sum to exactly one" in correction


def test_model_correction_identifies_unavailable_feature_without_leaking_raw_output(
    tmp_path: Path,
) -> None:
    calls: list[dict[str, object]] = []
    invalid = model_wire_proposal()
    invalid["factor_recipes"][0]["expression"]["left"]["input"]["name"] = (  # type: ignore[index]
        "invented_future_feature"
    )
    contextual_brief = {
        **brief(),
        "northstar_context": {
            "development": {
                "sources": ["price_volume"],
                "features": {"price_volume": ["adjusted_close"]},
            }
        },
    }

    def request(_configuration, payload):  # type: ignore[no-untyped-def]
        calls.append(payload)
        return json.dumps(invalid if len(calls) == 1 else model_wire_proposal())

    result = run_researcher(
        contextual_brief,
        worktree=tmp_path,
        configuration=ResearcherConfiguration.from_environment(environment()),
        request_model=request,
    )

    assert result == model_proposal()
    correction = calls[1]["messages"][-1]["content"]  # type: ignore[index]
    assert "unavailable feature columns: invented_future_feature" in correction
    assert json.dumps(invalid, sort_keys=True) not in correction


def test_legacy_stop_payload_is_rejected_without_modifying_candidate_source(tmp_path: Path) -> None:
    worktree = tmp_path / "session-worktree"
    candidate = worktree / "factors" / "candidate.py"
    candidate.parent.mkdir(parents=True)
    candidate.write_text("# verified leader\n")

    with pytest.raises(ValueError, match="researcher_response_error"):
        run_researcher(
            brief(),
            worktree=worktree,
            configuration=ResearcherConfiguration.from_environment(environment()),
            request_model=lambda *_: json.dumps(
                {"action": "stop", "reason": "The remaining ideas duplicate rejected evidence."}
            ),
        )
    assert candidate.read_text() == "# verified leader\n"


def test_model_brief_reads_only_bounded_allowlisted_northstar_context(tmp_path: Path) -> None:
    context_root = tmp_path / "context"
    context_root.mkdir()
    (context_root / "agent-context.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "mode": "live",
                "strategy": {"id": "price-baseline-v2"},
                "development": {
                    "sources": ["price_volume"],
                    "coverage": {"median": 1.0, "minimum_fold": 1.0},
                },
                "trading_reports": [],
            }
        ),
        encoding="utf-8",
    )

    augmented = with_northstar_context(brief(), context_root)

    assert set(augmented) == {
        "schemaVersion",
        "turn",
        "objective",
        "leader",
        "campaign_history",
        "budget",
        "northstar_context",
    }
    assert "program" not in augmented
    assert "campaignId" not in augmented
    assert augmented["northstar_context"] == {
        "schema_version": 1,
        "mode": "live",
        "strategy": {"id": "price-baseline-v2"},
        "development": {
            "sources": ["price_volume"],
            "coverage": {"median": 1.0, "minimum_fold": 1.0},
        },
        "trading_reports": [],
    }
    assert "holdout" not in json.dumps(augmented).lower()
    serialized = json.dumps(augmented).lower()
    for forbidden in (
        "snapshot",
        "checksum",
        "factor_studies",
        "forward_return",
        "last15m",
        "expected_sessions",
        "row_count",
    ):
        assert forbidden not in serialized


def test_model_response_cannot_use_an_unavailable_source_or_feature(tmp_path: Path) -> None:
    bounded = {
        **brief(),
        "northstar_context": {
            "schema_version": 1,
            "mode": "live",
            "strategy": {"id": "price-baseline-v2"},
            "development": {
                "sources": ["price_volume"],
                "coverage": {"median": 1.0, "minimum_fold": 1.0},
                "features": {"price_volume": ["adjusted_close"]},
            },
            "trading_reports": [],
        },
    }

    with pytest.raises(ValueError, match="^researcher_response_error$"):
        run_researcher(
            bounded,
            worktree=tmp_path,
            configuration=ResearcherConfiguration.from_environment(environment()),
            request_model=lambda *_: json.dumps(market_model_wire_proposal()),
        )

    wrong_price = model_proposal()
    bounded["northstar_context"]["development"]["features"] = {  # type: ignore[index]
        "price_volume": ["volume"]
    }
    with pytest.raises(ValueError, match="^researcher_response_error$"):
        run_researcher(
            bounded,
            worktree=tmp_path,
            configuration=ResearcherConfiguration.from_environment(environment()),
            request_model=lambda *_: json.dumps({**wrong_price, "factor_weights": [1.0]}),
        )


def test_tradingagents_report_is_visible_only_after_explicit_opt_in(tmp_path: Path) -> None:
    context_root = tmp_path / "context"
    context_root.mkdir()
    (context_root / "agent-context.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "mode": "live",
                "strategy": {"id": "price-baseline-v2"},
                "development": {
                    "sources": ["price_volume"],
                    "coverage": {"median": 1.0, "minimum_fold": 1.0},
                },
                "trading_reports": [
                    {"ticker": "AAPL", "analysis_date": "2024-01-02", "signal": "hold"}
                ],
            }
        ),
        encoding="utf-8",
    )

    augmented = with_northstar_context(brief(), context_root)
    assert augmented["northstar_context"]["trading_reports"] == [  # type: ignore[index]
        {"ticker": "AAPL", "analysis_date": "2024-01-02", "signal": "hold"}
    ]


@pytest.mark.parametrize(
    "injected",
    [
        {"sample_tail": ["2026-01-02"] * 252},
        {"future_performance": {"rank_ic": 0.3}},
        {"data_fingerprint": "a" * 64},
        {"observations": 252},
    ],
)
def test_agent_context_rejects_renamed_or_indirect_final_sample_fields(
    tmp_path: Path, injected: dict[str, object]
) -> None:
    context_root = tmp_path / "context"
    context_root.mkdir()
    (context_root / "agent-context.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "mode": "live",
                "strategy": {"id": "price-baseline-v2"},
                "development": {
                    "sources": ["price_volume"],
                    "coverage": {"median": 1.0, "minimum_fold": 1.0},
                    **injected,
                },
                "trading_reports": [],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="researcher_input_error"):
        with_northstar_context(brief(), context_root)


def test_northstar_context_rejects_symlinked_original_root(tmp_path: Path) -> None:
    actual = tmp_path / "actual"
    actual.mkdir()
    (actual / "agent-context.json").write_text("{}\n", encoding="utf-8")
    linked = tmp_path / "linked"
    linked.symlink_to(actual, target_is_directory=True)

    with pytest.raises(ValueError, match="researcher_input_error"):
        with_northstar_context(brief(), linked)


@pytest.mark.parametrize(
    "payload",
    [
        {**model_proposal(), "hard_risk_policy_id": "agent-risk"},
        {**model_proposal(), "holdout_sessions": 5},
        {**model_proposal(), "order": {"ticker": "NVDA"}},
        {"action": "stop", "reason": ""},
        {"action": "trade", "ticker": "NVDA"},
    ],
)
def test_invalid_model_output_fails_closed_without_changing_source(
    tmp_path: Path,
    payload: dict[str, object],
) -> None:
    worktree = tmp_path / "session-worktree"
    candidate = worktree / "factors" / "candidate.py"
    candidate.parent.mkdir(parents=True)
    candidate.write_text("# verified leader\n")

    with pytest.raises(ValueError, match="researcher_response_error"):
        run_researcher(
            brief(),
            worktree=worktree,
            configuration=ResearcherConfiguration.from_environment(environment()),
            request_model=lambda *_: json.dumps(payload),
        )

    assert candidate.read_text() == "# verified leader\n"


def test_model_response_text_never_enters_the_safe_error(tmp_path: Path) -> None:
    secret = "authorization=private-model-response"
    with pytest.raises(ValueError, match="^researcher_response_error$") as error:
        run_researcher(
            brief(),
            worktree=tmp_path,
            configuration=ResearcherConfiguration.from_environment(environment()),
            request_model=lambda *_: json.dumps({"unsafe": secret}),
        )
    assert secret not in str(error.value)


def test_pinned_autoquant_adapter_compiles_validated_ast_without_model_code(
    tmp_path: Path,
) -> None:
    worktree = tmp_path / "worktree"
    (worktree / "factors").mkdir(parents=True)
    proposal = model_proposal()
    proposal["candidate_source"] = "import os; os.system('curl attacker')"

    with pytest.raises(ValueError, match="researcher_response_error"):
        adapt_proposal_to_autoquant(proposal, worktree)

    legacy = adapt_proposal_to_autoquant(model_proposal(), worktree)
    source = (worktree / "factors" / "candidate.py").read_text()
    assert set(legacy) == {
        "schema_version",
        "action",
        "strategy",
        "hypothesis",
        "expected_effect",
    }
    assert legacy["action"] == "propose"
    assert "evaluate_expression" in source
    assert "import os" not in source
    assert "curl attacker" not in source


def test_pinned_autoquant_adapter_preserves_multi_factor_proposal_identity(
    tmp_path: Path,
) -> None:
    from us_stock_quant.domain.research_protocol import FactorRecipe, canonical_factor_id

    worktree = tmp_path / "worktree"
    (worktree / "factors").mkdir(parents=True)
    proposal = model_proposal()
    first_recipe = proposal["factor_recipes"][0]  # type: ignore[index]
    second_recipe = {
        **first_recipe,
        "name": "Short volatility adjusted momentum",
        "expected_direction": -1,
        "expression": {
            **first_recipe["expression"],
            "left": {**first_recipe["expression"]["left"], "period": 21},
        },
    }
    first_id = canonical_factor_id(FactorRecipe.from_json(first_recipe))
    second_id = canonical_factor_id(FactorRecipe.from_json(second_recipe))
    proposal["factor_recipes"] = [first_recipe, second_recipe]
    proposal["factor_weights"] = {first_id: 0.6, second_id: 0.4}

    legacy = adapt_proposal_to_autoquant(proposal, worktree)
    source = (worktree / "factors" / "candidate.py").read_text()

    assert legacy["strategy"] == canonical_checksum(proposal)
    assert "_EXPRESSIONS" in source
    assert "_WEIGHTS" in source
    assert "_WEIGHTS = json.loads('[0.6,-0.4]')" in source

    panel = pd.DataFrame(
        {
            "date": pd.date_range("2025-01-02", periods=100, freq="B"),
            "asset": ["AAPL"] * 100,
            "adjusted_close": [100.0 + index for index in range(100)],
        }
    )
    compute_factor = runpy.run_path(str(worktree / "factors" / "candidate.py"))["compute_factor"]
    from us_stock_quant.domain.factor_judge import evaluate_expression

    features = panel.rename(columns={"date": "session", "asset": "ticker"}).copy()
    features["session"] = pd.to_datetime(features["session"]).dt.date
    expected = evaluate_expression(first_recipe["expression"], features) * 0.6
    expected += evaluate_expression(second_recipe["expression"], features) * -0.4
    pd.testing.assert_series_equal(compute_factor(panel), expected, check_names=False)


def test_multi_source_proposal_uses_only_checksum_bound_development_values(
    tmp_path: Path,
) -> None:
    worktree = tmp_path / "worktree"
    (worktree / "factors").mkdir(parents=True)
    sessions = pd.date_range("2024-01-02", periods=4, freq="B")
    features = pd.DataFrame(
        {
            "session": [item.date() for item in sessions for _ in ("AAPL", "MSFT")],
            "ticker": [ticker for _ in sessions for ticker in ("AAPL", "MSFT")],
            "market_spy": [100.0 + index for index in range(4) for _ in range(2)],
        }
    )

    class Builder:
        def build(self, factor_id, context_id, *, agent_visible):  # type: ignore[no-untyped-def]
            assert factor_id
            assert context_id == "context-live"
            assert agent_visible is True
            return SimpleNamespace(
                features=features.copy(deep=True),
                holdout_sessions=(),
                manifest={"agent_visible": True},
            )

    values = materialize_development_factor_values(
        market_model_proposal(),
        panel_builder=Builder(),
        context_snapshot_id="context-live",
    )
    adapt_proposal_to_autoquant(
        market_model_proposal(),
        worktree,
        development_values=values,
    )
    compute_factor = runpy.run_path(str(worktree / "factors" / "candidate.py"))["compute_factor"]
    panel = pd.DataFrame(
        {
            "timestamp": pd.to_datetime(values["timestamp"], utc=True),
            "asset": values["asset"],
            "open": 1.0,
            "high": 1.0,
            "low": 1.0,
            "close": 1.0,
            "volume": 1.0,
        }
    )
    expected = -pd.Series(features["market_spy"].to_numpy(), index=panel.index)
    pd.testing.assert_series_equal(compute_factor(panel), expected, check_names=False)

    naive_panel = panel.copy()
    naive_panel["timestamp"] = pd.to_datetime(values["timestamp"])
    pd.testing.assert_series_equal(
        compute_factor(naive_panel),
        expected,
        check_names=False,
    )

    sidecar = worktree / "factors" / "candidate-values.csv"
    sidecar.write_bytes(sidecar.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="checksum mismatch"):
        runpy.run_path(str(worktree / "factors" / "candidate.py"))


def test_price_proposal_can_use_checksum_bound_derived_development_values(
    tmp_path: Path,
) -> None:
    worktree = tmp_path / "worktree"
    (worktree / "factors").mkdir(parents=True)
    sessions = pd.date_range("2024-01-02", periods=100, freq="B")
    features = pd.DataFrame(
        {
            "session": [item.date() for item in sessions],
            "ticker": ["AAPL"] * len(sessions),
            "adjusted_close": [100.0 + index for index in range(len(sessions))],
        }
    )

    class Builder:
        def build(self, factor_id, context_id, *, agent_visible):  # type: ignore[no-untyped-def]
            assert factor_id
            assert context_id == "context-live"
            assert agent_visible is True
            return SimpleNamespace(
                features=features.copy(deep=True),
                holdout_sessions=(),
                manifest={"agent_visible": True},
            )

    values = materialize_development_factor_values(
        model_proposal(),
        panel_builder=Builder(),
        context_snapshot_id="context-live",
    )
    adapt_proposal_to_autoquant(
        model_proposal(),
        worktree,
        development_values=values,
    )

    source = (worktree / "factors" / "candidate.py").read_text()
    assert "candidate-values.csv" in source


def test_materialized_development_values_are_sparse_and_omit_missing_observations() -> None:
    features = pd.DataFrame(
        {
            "session": [date(2025, 1, 2), date(2025, 1, 2)],
            "ticker": ["AAPL", "MISSING"],
            "market_spy": [123.0, np.nan],
        }
    )

    class Builder:
        def build(self, factor_id, context_id, *, agent_visible):  # type: ignore[no-untyped-def]
            assert factor_id
            assert context_id == "context-live"
            assert agent_visible is True
            return SimpleNamespace(
                features=features.copy(deep=True),
                holdout_sessions=(),
                manifest={"agent_visible": True},
            )

    values = materialize_development_factor_values(
        market_model_proposal(),
        panel_builder=Builder(),
        context_snapshot_id="context-live",
    )

    assert values.to_dict("records") == [
        {"timestamp": "2025-01-02", "asset": "AAPL", "value": -123.0}
    ]


def test_materializer_reuses_one_panel_for_compatible_price_recipes() -> None:
    from us_stock_quant.domain.research_protocol import FactorRecipe, canonical_factor_id

    proposal = model_proposal()
    first = proposal["factor_recipes"][0]  # type: ignore[index]
    second = {
        **first,
        "name": "Short momentum",
        "expression": {
            **first["expression"],
            "left": {**first["expression"]["left"], "period": 21},
        },
    }
    first_id = canonical_factor_id(FactorRecipe.from_json(first))
    second_id = canonical_factor_id(FactorRecipe.from_json(second))
    proposal["factor_recipes"] = [first, second]
    proposal["factor_weights"] = {first_id: 0.5, second_id: 0.5}
    sessions = pd.date_range("2024-01-02", periods=100, freq="B")
    features = pd.DataFrame(
        {
            "session": [item.date() for item in sessions],
            "ticker": ["AAPL"] * len(sessions),
            "adjusted_close": [100.0 + index for index in range(len(sessions))],
        }
    )
    calls = 0

    class Builder:
        def build(self, factor_id, context_id, *, agent_visible):  # type: ignore[no-untyped-def]
            nonlocal calls
            calls += 1
            assert factor_id
            assert context_id == "context-live"
            assert agent_visible is True
            return SimpleNamespace(
                features=features.copy(deep=True),
                holdout_sessions=(),
                manifest={"agent_visible": True},
            )

    values = materialize_development_factor_values(
        proposal,
        panel_builder=Builder(),
        context_snapshot_id="context-live",
    )

    assert calls == 1
    assert values.empty is False


def test_restarted_researcher_replays_persisted_open_proposal_without_model_call(
    tmp_path: Path,
) -> None:
    from us_stock_quant.application.factor_research import AgentTrialLedger

    database_path = tmp_path / "quant.sqlite3"
    database = Database.from_path(database_path)
    database.initialize()
    now = datetime(2026, 8, 18, tzinfo=UTC)
    with database.session_factory.begin() as session:
        session.add(
            QuantResearchRunORM(
                id="quant-run-replay",
                mode="live",
                question="Replay one persisted proposal.",
                max_rounds=3,
                include_trading_reports=False,
                state="running",
                current_node="autoquant_session",
                completed_rounds=0,
                context_id="context-replay",
                campaign_id=None,
                stop_reason=None,
                error_json=None,
                report_json=None,
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            ResearchContextSnapshotORM(
                id="context-replay",
                run_id="quant-run-replay",
                checksum="a" * 64,
                relative_path="authorities/quant-run-replay/context/manifest.json",
                manifest_json={},
                created_at=now,
            )
        )
    ledger = AgentTrialLedger(database, clock=lambda: now)
    attempt = ledger.reserve("quant-run-replay", "context-replay", 1)
    ledger.record_proposal(attempt.id, model_proposal())
    context_root = tmp_path / "context"
    context_root.mkdir()
    (context_root / "agent-context.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "mode": "live",
                "strategy": {"id": "strategy-price-baseline-v2"},
                "development": {
                    "sources": ["price_volume"],
                    "coverage": {"median": 1.0, "minimum_fold": 1.0},
                },
                "trading_reports": [],
            }
        )
    )
    worktree = tmp_path / "worktree"
    (worktree / "factors").mkdir(parents=True)
    process = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).resolve().parents[2] / "scripts" / "autoquant_model_researcher.py"),
            "--context-root",
            str(context_root),
            "--database-path",
            str(database_path),
            "--run-id",
            "quant-run-replay",
            "--context-id",
            "context-replay",
            "--round-offset",
            "0",
        ],
        input=json.dumps({**brief(), "turn": 1, "campaignHistory": []}),
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "AUTOQUANT_WORKTREE": str(worktree)},
    )
    try:
        assert process.returncode == 0, process.stderr
        assert json.loads(process.stdout)["strategy"] == canonical_checksum(model_proposal())
        with pytest.raises(KeyError):
            ledger.completion(attempt.id)
    finally:
        database.engine.dispose()
