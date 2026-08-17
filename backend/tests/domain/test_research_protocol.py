from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime

import pytest

from us_stock_quant.domain.research_protocol import (
    FACTOR_GATE_REGISTRY_V1,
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
    canonical_strategy_content_checksum,
    canonical_strategy_id,
    validate_promotion_policy,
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
        "observation_policy": {"as_of": "session_close", "lag_sessions": 1, "missing": None},
        "expected_direction": 1,
        "primary_horizon": 20,
        "parent_factor_version_id": None,
    }
    arguments.update(overrides)
    return FactorRecipe.create(**arguments)  # type: ignore[arg-type]


def _qualified_evidence() -> tuple[dict[str, float | int], tuple[FactorGate, ...]]:
    metrics: dict[str, float | int] = {}
    gates: list[FactorGate] = []
    for definition in FACTOR_GATE_REGISTRY_V1:
        actual = definition.threshold
        metrics[definition.code] = actual
        gates.append(
            FactorGate(
                definition.code,
                "passed",
                actual,
                definition.threshold,
                definition.hard,
                definition.reason,
            )
        )
    return metrics, tuple(gates)


def test_promotion_policy_is_exact_and_agent_cannot_override_it() -> None:
    assert FACTOR_PROMOTION_V1.version == "factor-promotion-v1"
    assert FACTOR_PROMOTION_V1.holdout_sessions == 252
    assert FACTOR_PROMOTION_V1.minimum_rank_ic_20d == 0.02
    assert FACTOR_PROMOTION_V1.minimum_icir == 0.30
    assert FACTOR_PROMOTION_V1.maximum_rank_correlation == 0.85
    assert FACTOR_PROMOTION_V1.maximum_adv_participation == 0.05
    with pytest.raises(FrozenInstanceError):
        FACTOR_PROMOTION_V1.holdout_sessions = 1  # type: ignore[misc]


def test_promotion_policy_validator_rejects_same_version_forgery() -> None:
    assert validate_promotion_policy(FACTOR_PROMOTION_V1) is FACTOR_PROMOTION_V1

    forged = replace(FACTOR_PROMOTION_V1, minimum_rank_ic_20d=0.0)
    with pytest.raises(ValueError, match="canonical"):
        validate_promotion_policy(forged)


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


def test_direct_factor_recipe_construction_validates_and_deep_freezes_inputs() -> None:
    expression = {
        "operator": "rolling_mean",
        "input": {"operator": "column", "name": "adjusted_close"},
        "window": 20,
    }
    observation_policy = {"as_of": "session_close", "lag_sessions": 1, "missing": None}
    recipe = FactorRecipe(
        name="close",
        family="price",
        source_dependencies=(FactorSource.PRICE_VOLUME,),
        expression=expression,
        observation_policy=observation_policy,
        expected_direction=1,
        primary_horizon=20,
        parent_factor_version_id=None,
    )

    expression["input"]["name"] = "altered"  # type: ignore[index]
    observation_policy["missing"] = 0
    assert recipe.expression["input"]["name"] == "adjusted_close"  # type: ignore[index]
    assert recipe.observation_policy["missing"] is None
    with pytest.raises(TypeError):
        recipe.expression["input"]["name"] = "altered"  # type: ignore[index]
    with pytest.raises(ValueError, match="expected direction"):
        FactorRecipe(
            "close",
            "price",
            (FactorSource.PRICE_VOLUME,),
            {"operator": "column", "name": "adjusted_close"},
            {"as_of": "session_close", "lag_sessions": 1, "missing": None},
            1.0,  # type: ignore[arg-type]
            20,
            None,
        )


def test_direct_evaluation_construction_freezes_and_verifies_checksum() -> None:
    recipe = _recipe()
    version = FactorVersion(
        canonical_factor_id(recipe), recipe, "a" * 64, None, datetime(2026, 8, 17, tzinfo=UTC)
    )
    evidence_metrics, evidence_gates = _qualified_evidence()
    original = FactorEvaluation.create(
        id="evaluation-1",
        factor_version_id=version.id,
        context_snapshot_id="snapshot-1",
        data_manifest_checksum="b" * 64,
        judge_policy_version="factor-promotion-v1",
        metrics=evidence_metrics,
        gates=evidence_gates,
        artifacts={"summary": "artifact-1"},
        verdict="qualified",
        created_at=datetime(2026, 8, 17, tzinfo=UTC),
    )
    metrics = dict(evidence_metrics)
    direct = FactorEvaluation(
        original.id,
        original.factor_version_id,
        original.context_snapshot_id,
        original.data_manifest_checksum,
        original.judge_policy_version,
        metrics,
        original.gates,
        dict(original.artifacts),
        original.verdict,
        original.checksum,
        original.created_at,
    )

    metrics["minimum_rank_ic_20d"] = 0.0
    assert direct.metrics["minimum_rank_ic_20d"] == FACTOR_PROMOTION_V1.minimum_rank_ic_20d
    with pytest.raises(TypeError):
        direct.metrics["rank_ic_20d"] = 0.0  # type: ignore[index]
    with pytest.raises(ValueError, match="checksum"):
        replace(original, checksum="c" * 64)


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
        definition = FACTOR_GATE_REGISTRY_V1[6]
        FactorGate(
            definition.code,
            "passed",
            actual,
            definition.threshold,
            definition.hard,
            definition.reason,
        )


def test_factor_gate_rejects_non_boolean_hard_flag_and_invalid_state() -> None:
    definition = FACTOR_GATE_REGISTRY_V1[6]
    with pytest.raises(ValueError, match="hard"):
        FactorGate(  # type: ignore[arg-type]
            definition.code, "passed", 0.03, definition.threshold, 1, definition.reason
        )
    with pytest.raises(ValueError, match="state"):
        FactorGate(
            definition.code,
            "ignored",
            0.03,
            definition.threshold,
            definition.hard,
            definition.reason,
        )


def test_gate_and_failure_text_must_use_fixed_safe_messages() -> None:
    definition = FACTOR_GATE_REGISTRY_V1[6]
    with pytest.raises(ValueError, match="reason"):
        FactorGate(
            definition.code,
            "passed",
            0.03,
            definition.threshold,
            definition.hard,
            "Bearer secret-token",
        )
    with pytest.raises(ValueError, match="message"):
        ResearchFailure("agent_failed", False, "provider returned secret-token")

    assert (
        FactorGate(
            definition.code,
            "passed",
            0.03,
            definition.threshold,
            definition.hard,
            definition.reason,
        ).reason
        == definition.reason
    )
    failure = ResearchFailure("lookahead_detected", False, "Look-ahead validation failed.")
    assert failure.message == ("Look-ahead validation failed.")


def test_factor_evaluation_freezes_metrics_gates_and_artifacts() -> None:
    recipe = _recipe()
    version = FactorVersion(
        canonical_factor_id(recipe), recipe, "a" * 64, None, datetime(2026, 8, 17, tzinfo=UTC)
    )
    evidence_metrics, evidence_gates = _qualified_evidence()
    evaluation = FactorEvaluation.create(
        id="evaluation-1",
        factor_version_id=version.id,
        context_snapshot_id="snapshot-1",
        data_manifest_checksum="b" * 64,
        judge_policy_version="factor-promotion-v1",
        metrics=evidence_metrics,
        gates=evidence_gates,
        artifacts={"summary": "artifact-1"},
        verdict="qualified",
        created_at=datetime(2026, 8, 17, tzinfo=UTC),
    )

    assert evaluation.checksum
    with pytest.raises(TypeError):
        evaluation.metrics["minimum_rank_ic_20d"] = 0.0  # type: ignore[index]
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


def test_factor_gate_registry_is_complete_fixed_and_immutable() -> None:
    assert tuple(item.code for item in FACTOR_GATE_REGISTRY_V1) == (
        "minimum_price_market_sessions",
        "minimum_sec_quarters",
        "minimum_news_sessions",
        "minimum_news_clusters",
        "minimum_median_coverage",
        "minimum_fold_coverage",
        "minimum_rank_ic_20d",
        "minimum_icir",
        "minimum_direction_hit_rate",
        "minimum_aligned_horizons",
        "maximum_reverse_rank_ic",
        "minimum_quintile_fold_ratio",
        "minimum_neutralized_rank_ic",
        "maximum_rank_correlation",
        "minimum_ablation_sharpe_gain",
        "minimum_deflated_sharpe_probability",
    )
    assert all(item.hard for item in FACTOR_GATE_REGISTRY_V1)
    with pytest.raises(FrozenInstanceError):
        FACTOR_GATE_REGISTRY_V1[0].threshold = 1  # type: ignore[misc]


def test_factor_gate_rejects_unknown_code_and_definition_forgery() -> None:
    definition = FACTOR_GATE_REGISTRY_V1[6]
    with pytest.raises(ValueError, match="registered"):
        FactorGate("agent_gate", "passed", 1.0, 1.0, True, "A promotion gate was evaluated.")
    with pytest.raises(ValueError, match="threshold"):
        FactorGate(
            definition.code,
            "passed",
            definition.threshold,
            0.0,
            definition.hard,
            definition.reason,
        )
    count_definition = FACTOR_GATE_REGISTRY_V1[0]
    with pytest.raises(ValueError, match="integer"):
        FactorGate(
            count_definition.code,
            "passed",
            float(count_definition.threshold),
            count_definition.threshold,
            count_definition.hard,
            count_definition.reason,
        )
    with pytest.raises(ValueError, match="hard"):
        FactorGate(
            definition.code,
            "passed",
            definition.threshold,
            definition.threshold,
            False,
            definition.reason,
        )


def test_factor_evaluation_rejects_missing_duplicate_unknown_metrics_and_asserted_verdict() -> None:
    metrics, gates = _qualified_evidence()
    common = {
        "id": "evaluation-hostile",
        "factor_version_id": "factor-a",
        "context_snapshot_id": "snapshot-1",
        "data_manifest_checksum": "b" * 64,
        "judge_policy_version": FACTOR_PROMOTION_V1.version,
        "artifacts": {},
        "created_at": datetime(2026, 8, 17, tzinfo=UTC),
    }
    with pytest.raises(ValueError, match="metrics"):
        FactorEvaluation.create(
            **common, metrics={**metrics, "agent_metric": 1.0}, gates=gates, verdict="qualified"
        )  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="gates"):
        FactorEvaluation.create(**common, metrics=metrics, gates=gates[:-1], verdict="qualified")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="duplicate"):
        FactorEvaluation.create(
            **common, metrics=metrics, gates=(*gates, gates[-1]), verdict="qualified"
        )  # type: ignore[arg-type]
    failed = replace(gates[6], state="failed", actual=0.0)
    failed_gates = (*gates[:6], failed, *gates[7:])
    with pytest.raises(ValueError, match="derived"):
        FactorEvaluation.create(
            **common, metrics={**metrics, failed.code: 0.0}, gates=failed_gates, verdict="qualified"
        )  # type: ignore[arg-type]


def test_factor_evaluation_derives_blocked_failed_and_qualified_verdicts() -> None:
    metrics, gates = _qualified_evidence()
    common = {
        "id": "evaluation-derived",
        "factor_version_id": "factor-a",
        "context_snapshot_id": "snapshot-1",
        "data_manifest_checksum": "b" * 64,
        "judge_policy_version": FACTOR_PROMOTION_V1.version,
        "artifacts": {},
        "created_at": datetime(2026, 8, 17, tzinfo=UTC),
    }
    qualified = FactorEvaluation.create(**common, metrics=metrics, gates=gates, verdict="qualified")  # type: ignore[arg-type]
    assert qualified.verdict == "qualified"
    history_failure = replace(gates[0], state="failed", actual=0)
    blocked = FactorEvaluation.create(
        **{**common, "id": "evaluation-blocked"},
        metrics={**metrics, history_failure.code: 0},
        gates=(history_failure, *gates[1:]),
        verdict="blocked",
    )  # type: ignore[arg-type]
    assert blocked.verdict == "blocked"
    evidence_failure = replace(gates[6], state="failed", actual=0.0)
    failed = FactorEvaluation.create(
        **{**common, "id": "evaluation-failed"},
        metrics={**metrics, evidence_failure.code: 0.0},
        gates=(*gates[:6], evidence_failure, *gates[7:]),
        verdict="failed",
    )  # type: ignore[arg-type]
    assert failed.verdict == "failed"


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


def test_strategy_recipe_normalizes_factor_order_for_canonical_ids() -> None:
    unsorted = StrategyRecipe.create(
        factors=(StrategyFactor("factor-b", 0.4, -1), StrategyFactor("factor-a", 0.6, 1)),
        target_size=20,
        rebalance_rule="monthly",
        hard_risk_policy_id="northstar-hard-risk-v1",
    )
    sorted_recipe = StrategyRecipe(
        factors=(StrategyFactor("factor-a", 0.6, 1), StrategyFactor("factor-b", 0.4, -1)),
        target_size=20,
        rebalance_rule="monthly",
        hard_risk_policy_id="northstar-hard-risk-v1",
    )

    assert [factor.factor_version_id for factor in unsorted.factors] == ["factor-a", "factor-b"]
    assert canonical_strategy_id(None, unsorted) == canonical_strategy_id(None, sorted_recipe)


@pytest.mark.parametrize(
    "factors",
    [
        (StrategyFactor("factor-a", 0.5, 1), StrategyFactor("factor-a", 0.5, -1)),
        (StrategyFactor("factor-a", 0.9, 1),),
    ],
)
def test_strategy_recipe_rejects_duplicate_factors_and_non_normalized_weights(
    factors: tuple[StrategyFactor, ...],
) -> None:
    with pytest.raises(ValueError):
        StrategyRecipe.create(
            factors=factors,
            target_size=20,
            rebalance_rule="monthly",
            hard_risk_policy_id="northstar-hard-risk-v1",
        )


@pytest.mark.parametrize("direction", [0, True, 1.0, -1.0, 2])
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
        content_checksum=canonical_strategy_content_checksum(recipe),
        created_at=datetime(2026, 8, 17, tzinfo=UTC),
    )

    assert version.id == canonical_strategy_id("strategy-parent-1", recipe)
    with pytest.raises(ValueError, match="canonical"):
        StrategyVersion("bad", "strategy-parent-1", recipe, None, "c" * 64, version.created_at)
    with pytest.raises(ValueError, match="content checksum"):
        StrategyVersion(
            canonical_strategy_id("strategy-parent-1", recipe),
            "strategy-parent-1",
            recipe,
            None,
            "c" * 64,
            version.created_at,
        )


@pytest.mark.parametrize(
    "observation_policy",
    [
        {"as_of": "session_open", "lag_sessions": 1, "missing": None},
        {"as_of": "session_close", "lag_sessions": 0, "missing": None},
        {"as_of": "session_close", "lag_sessions": 1, "missing": 0},
        {"as_of": "session_close", "lag_sessions": 1, "missing": None, "fill": 0},
    ],
)
def test_observation_policy_is_fixed_and_forbids_imputation(
    observation_policy: dict[str, object],
) -> None:
    with pytest.raises(ValueError, match="observation policy"):
        _recipe(observation_policy=observation_policy)


def test_research_failure_accepts_only_approved_public_codes() -> None:
    failure = ResearchFailure("lookahead_detected", False, "Look-ahead validation failed.")

    assert failure.code == "lookahead_detected"
    assert failure.retryable is False
    with pytest.raises(ValueError, match="code"):
        ResearchFailure("secret_provider_error", False, "Agent operation failed.")
    with pytest.raises(ValueError, match="retryable"):
        ResearchFailure("agent_failed", 1, "Agent operation failed.")  # type: ignore[arg-type]
