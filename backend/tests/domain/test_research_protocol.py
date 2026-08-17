from dataclasses import FrozenInstanceError
from datetime import UTC, datetime

import pytest

from us_stock_quant.domain.research_protocol import (
    FACTOR_PROMOTION_V1,
    FactorEvaluation,
    FactorGate,
    FactorRecipe,
    FactorSource,
    FactorVersion,
    ResearchFailure,
    StrategyFactor,
    StrategyRecipe,
    StrategyVersion,
    canonical_factor_id,
    canonical_strategy_id,
)


def _recipe(**overrides: object) -> FactorRecipe:
    arguments: dict[str, object] = {
        "name": "20-day momentum",
        "family": "momentum",
        "source_dependencies": (FactorSource.PRICE_VOLUME,),
        "expression": {
            "operator": "rolling_mean",
            "input": {
                "operator": "return",
                "input": {"operator": "column", "name": "adjusted_close"},
                "period": 20,
            },
            "window": 20,
        },
        "observation_policy": {"as_of": "session_close", "lag_sessions": 1},
        "expected_direction": 1,
        "primary_horizon": 20,
        "parent_factor_version_id": None,
    }
    arguments.update(overrides)
    return FactorRecipe.create(**arguments)  # type: ignore[arg-type]


def test_promotion_policy_is_exact_and_agent_cannot_override_it() -> None:
    assert FACTOR_PROMOTION_V1.version == "factor-promotion-v1"
    assert FACTOR_PROMOTION_V1.holdout_sessions == 252
    assert FACTOR_PROMOTION_V1.minimum_rank_ic_20d == 0.02
    assert FACTOR_PROMOTION_V1.minimum_icir == 0.30
    assert FACTOR_PROMOTION_V1.maximum_rank_correlation == 0.85
    assert FACTOR_PROMOTION_V1.maximum_adv_participation == 0.05
    with pytest.raises(FrozenInstanceError):
        FACTOR_PROMOTION_V1.holdout_sessions = 1  # type: ignore[misc]


def test_factor_recipe_is_canonical_and_uses_timestamp_independent_id() -> None:
    recipe = _recipe()
    reordered = _recipe(
        expression={
            "window": 20,
            "input": {
                "period": 20,
                "input": {"name": "adjusted_close", "operator": "column"},
                "operator": "return",
            },
            "operator": "rolling_mean",
        }
    )

    assert recipe.to_json() == FactorRecipe.from_json(recipe.to_json()).to_json()
    assert canonical_factor_id(recipe) == canonical_factor_id(reordered)
    assert len(canonical_factor_id(recipe)) == 64


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("expected_direction", True),
        ("primary_horizon", True),
        ("primary_horizon", 10),
    ],
)
def test_factor_recipe_rejects_non_boolean_integer_contract_violations(
    field: str, value: int | bool
) -> None:
    with pytest.raises(ValueError):
        _recipe(**{field: value})


@pytest.mark.parametrize(
    "expression",
    [
        {"operator": "unknown", "name": "adjusted_close"},
        {"operator": "column", "name": ""},
        {"operator": "return", "input": {"operator": "column", "name": "close"}},
        {
            "operator": "rolling_mean",
            "input": {"operator": "column", "name": "close"},
            "window": True,
        },
        {"operator": "ratio", "left": {"operator": "column", "name": "a"}},
        {"operator": "weighted_sum", "terms": []},
    ],
)
def test_factor_recipe_rejects_malformed_expression_nodes(expression: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="expression"):
        _recipe(expression=expression)


def test_factor_recipe_rejects_unknown_sources_and_blank_ids() -> None:
    with pytest.raises(ValueError, match="source"):
        _recipe(source_dependencies=("vendor_x",))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="parent factor"):
        _recipe(parent_factor_version_id=" ")
    with pytest.raises(ValueError, match="name"):
        _recipe(name=" ")


def test_factor_version_requires_canonical_id_and_safe_checksum() -> None:
    recipe = _recipe()
    version = FactorVersion(
        id=canonical_factor_id(recipe),
        recipe=recipe,
        code_checksum="a" * 64,
        created_by_run_id=None,
        created_at=datetime(2026, 8, 17, tzinfo=UTC),
    )

    assert version.id == canonical_factor_id(recipe)
    with pytest.raises(ValueError, match="canonical"):
        FactorVersion("not-canonical", recipe, "a" * 64, None, version.created_at)


@pytest.mark.parametrize("actual", [float("nan"), float("inf")])
def test_factor_gate_rejects_non_finite_metrics(actual: float) -> None:
    with pytest.raises(ValueError, match="finite"):
        FactorGate("rank_ic", "passed", actual, 0.02, True, "rank IC")


def test_factor_gate_rejects_non_boolean_hard_flag_and_invalid_state() -> None:
    with pytest.raises(ValueError, match="hard"):
        FactorGate("rank_ic", "passed", 0.03, 0.02, 1, "rank IC")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="state"):
        FactorGate("rank_ic", "ignored", 0.03, 0.02, True, "rank IC")


def test_factor_evaluation_freezes_metrics_gates_and_artifacts() -> None:
    recipe = _recipe()
    version = FactorVersion(
        canonical_factor_id(recipe), recipe, "a" * 64, None, datetime(2026, 8, 17, tzinfo=UTC)
    )
    evaluation = FactorEvaluation.create(
        id="evaluation-1",
        factor_version_id=version.id,
        context_snapshot_id="snapshot-1",
        data_manifest_checksum="b" * 64,
        judge_policy_version="factor-promotion-v1",
        metrics={"rank_ic_20d": 0.03},
        gates=(FactorGate("rank_ic", "passed", 0.03, 0.02, True, "rank IC"),),
        artifacts={"summary": "artifact-1"},
        verdict="qualified",
        created_at=datetime(2026, 8, 17, tzinfo=UTC),
    )

    assert evaluation.checksum
    with pytest.raises(TypeError):
        evaluation.metrics["rank_ic_20d"] = 0.0  # type: ignore[index]
    with pytest.raises(ValueError, match="policy"):
        FactorEvaluation.create(
            id="evaluation-2",
            factor_version_id=version.id,
            context_snapshot_id="snapshot-1",
            data_manifest_checksum="b" * 64,
            judge_policy_version="mutable-policy",
            metrics={},
            gates=(),
            artifacts={},
            verdict="qualified",
            created_at=datetime(2026, 8, 17, tzinfo=UTC),
        )


def test_strategy_recipe_accepts_only_agent_editable_fields() -> None:
    recipe = StrategyRecipe.create(
        factors=(StrategyFactor("factor-a", 0.6, 1), StrategyFactor("factor-b", 0.4, -1)),
        target_size=20,
        rebalance_rule="monthly",
        hard_risk_policy_id="northstar-hard-risk-v1",
    )
    assert sum(item.weight for item in recipe.factors) == pytest.approx(1.0)
    assert recipe.to_json() == StrategyRecipe.from_json(recipe.to_json()).to_json()
    with pytest.raises(ValueError, match="rebalance rule"):
        StrategyRecipe.create(
            factors=(StrategyFactor("factor-a", 1.0, 1),),
            target_size=20,
            rebalance_rule="intraday",
            hard_risk_policy_id="northstar-hard-risk-v1",
        )


@pytest.mark.parametrize(
    "factors",
    [
        (StrategyFactor("factor-a", 0.5, 1), StrategyFactor("factor-a", 0.5, -1)),
        (StrategyFactor("factor-a", 0.9, 1),),
    ],
)
def test_strategy_recipe_rejects_duplicate_factors_and_non_normalized_weights(
    factors: tuple[StrategyFactor, ...]
) -> None:
    with pytest.raises(ValueError):
        StrategyRecipe.create(
            factors=factors,
            target_size=20,
            rebalance_rule="monthly",
            hard_risk_policy_id="northstar-hard-risk-v1",
        )


@pytest.mark.parametrize("direction", [0, True, 2])
def test_strategy_factor_rejects_invalid_directions(direction: int | bool) -> None:
    with pytest.raises(ValueError, match="direction"):
        StrategyFactor("factor-a", 1.0, direction)


def test_strategy_recipe_rejects_non_boolean_integer_target_size_and_wrong_risk_policy() -> None:
    with pytest.raises(ValueError, match="target size"):
        StrategyRecipe.create(
            factors=(StrategyFactor("factor-a", 1.0, 1),),
            target_size=True,  # type: ignore[arg-type]
            rebalance_rule="monthly",
            hard_risk_policy_id="northstar-hard-risk-v1",
        )
    with pytest.raises(ValueError, match="hard risk"):
        StrategyRecipe.create(
            factors=(StrategyFactor("factor-a", 1.0, 1),),
            target_size=20,
            rebalance_rule="monthly",
            hard_risk_policy_id="other-policy",
        )


def test_strategy_version_requires_timestamp_independent_canonical_id() -> None:
    recipe = StrategyRecipe.create(
        factors=(StrategyFactor("factor-a", 1.0, 1),),
        target_size=20,
        rebalance_rule="monthly",
        hard_risk_policy_id="northstar-hard-risk-v1",
    )
    version = StrategyVersion(
        id=canonical_strategy_id("strategy-parent-1", recipe),
        parent_version_id="strategy-parent-1",
        recipe=recipe,
        created_by_run_id="run-1",
        content_checksum="c" * 64,
        created_at=datetime(2026, 8, 17, tzinfo=UTC),
    )

    assert version.id == canonical_strategy_id("strategy-parent-1", recipe)
    with pytest.raises(ValueError, match="canonical"):
        StrategyVersion("bad", "strategy-parent-1", recipe, None, "c" * 64, version.created_at)


def test_research_failure_accepts_only_approved_public_codes() -> None:
    failure = ResearchFailure("lookahead_detected", False, "lookahead detected")

    assert failure.code == "lookahead_detected"
    assert failure.retryable is False
    with pytest.raises(ValueError, match="code"):
        ResearchFailure("secret_provider_error", False, "do not expose raw provider output")
    with pytest.raises(ValueError, match="retryable"):
        ResearchFailure("agent_failed", 1, "agent failed")  # type: ignore[arg-type]
