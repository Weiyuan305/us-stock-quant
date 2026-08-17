from __future__ import annotations

import json
from pathlib import Path

import pytest

from us_stock_quant.application.autoquant_model_researcher import (
    ResearcherConfiguration,
    adapt_proposal_to_autoquant,
    run_researcher,
    with_northstar_context,
)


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


def test_proposal_returns_only_exact_bounded_structured_json(tmp_path: Path) -> None:
    worktree = tmp_path / "session-worktree"
    candidate = worktree / "factors" / "candidate.py"
    candidate.parent.mkdir(parents=True)
    candidate.write_text("# original\n")
    captured: dict[str, object] = {}

    def request(config, payload):  # type: ignore[no-untyped-def]
        captured["config"] = config
        captured["payload"] = payload
        return json.dumps(model_proposal())

    response = run_researcher(
        brief(),
        worktree=worktree,
        configuration=ResearcherConfiguration.from_environment(environment()),
        request_model=request,
    )

    assert response == model_proposal()
    assert candidate.read_text() == "# original\n"
    assert captured["payload"]["response_format"] == {"type": "json_object"}  # type: ignore[index]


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
    (context_root / "manifest.json").write_text(
        json.dumps(
            {
                "mode": "live",
                "snapshot_id": "live-1",
                "latest_session": "2026-08-12",
                "strategy_id": "price-baseline-v2",
                "strategy_status": "research_only",
                "strategy_evidence": {"holdout_sharpe": 1.01},
                "factor_studies": [{"factor": "momentum", "status": "available"}],
                "portfolio": {"positions": [{"ticker": "AAPL", "shares": 2}]},
                "trading_reports": [{"ticker": "AAPL", "report_excerpt": "Saved report"}],
                "include_trading_reports": False,
                "files": [{"path": "must-not-survive"}],
                "snapshot_checksum": "must-not-survive",
            }
        ),
        encoding="utf-8",
    )

    augmented = with_northstar_context(brief(), context_root)

    assert augmented["northstar_context"] == {
        "mode": "live",
        "snapshot_id": "live-1",
        "latest_session": "2026-08-12",
        "strategy_id": "price-baseline-v2",
        "strategy_status": "research_only",
        "strategy_evidence": {},
        "factor_studies": [{"factor": "momentum", "status": "available"}],
        "portfolio": {"positions": [{"ticker": "AAPL", "shares": 2}]},
        "trading_reports": [],
    }
    assert "must-not-survive" not in json.dumps(augmented)
    assert "holdout" not in json.dumps(augmented).lower()


def test_tradingagents_report_is_visible_only_after_explicit_opt_in(tmp_path: Path) -> None:
    context_root = tmp_path / "context"
    context_root.mkdir()
    (context_root / "manifest.json").write_text(
        json.dumps(
            {
                "mode": "live",
                "include_trading_reports": True,
                "trading_reports": [{"ticker": "AAPL", "report_excerpt": "Saved report"}],
            }
        ),
        encoding="utf-8",
    )

    augmented = with_northstar_context(brief(), context_root)
    assert augmented["northstar_context"]["trading_reports"] == [  # type: ignore[index]
        {"ticker": "AAPL", "report_excerpt": "Saved report"}
    ]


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
