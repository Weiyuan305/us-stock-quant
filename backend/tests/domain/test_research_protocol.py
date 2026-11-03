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
from us_stock_quant.domain.signals import canonical_checksum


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


def _qualified_evidence(
    recipe: FactorRecipe | None = None,
) -> tuple[dict[str, object], tuple[FactorGate, ...]]:
    return _source_aware_evidence(_recipe() if recipe is None else recipe)


def _source_aware_evidence(
    recipe: FactorRecipe,
    *,
    correlation: float = 0.80,
    ablation: float | None = None,
    optional_sources: tuple[FactorSource, ...] = (),
    optional_coverage: float | None = None,
) -> tuple[dict[str, object], tuple[FactorGate, ...]]:
    ablation_actual = (
        FACTOR_PROMOTION_V1.minimum_ablation_sharpe_gain if ablation is None else ablation
    )
    ablation_applicable = correlation > FACTOR_PROMOTION_V1.maximum_rank_correlation
    holdout = {
        "session_count": 252,
        "sessions_checksum": "a" * 64,
        "available_at": "2026-08-17T00:00:00+00:00",
    }
    for horizon in (1, 5, 20, 60):
        for metric in (
            "pearson_ic",
            "rank_ic",
            "icir",
            "direction_hit_rate",
            "quintile_spread",
        ):
            holdout[f"{metric}_{horizon}d"] = 0.1
    holdout["neutralized_rank_ic"] = 0.1
    holdout["turnover"] = 0.1
    holdout["primary_quintile_horizon"] = recipe.primary_horizon
    holdout["primary_quintile_usable_sessions"] = 252
    holdout["primary_quintile_coverage_ratio"] = 1.0
    holdout["primary_quintile_direction_pass"] = True
    holdout["primary_quintile_coverages_checksum"] = "b" * 64
    holdout["primary_quintile_spreads_checksum"] = "c" * 64
    holdout["evidence_checksum"] = canonical_checksum(holdout)
    metrics: dict[str, object] = {
        "source_dependencies": tuple(source.value for source in recipe.source_dependencies),
        "optional_source_dependencies": tuple(source.value for source in optional_sources),
        "judge_evidence": {
            "authority_snapshot_checksum": "a" * 64,
            "current_attempt_id": "attempt-3",
            "current_attempt_sequence": 3,
            "initial_registry_checksum": "b" * 64,
            "context_registry_checksum": "c" * 64,
            "existing_factor_registry_checksum": "d" * 64,
            "completed_trial_registry_checksum": "e" * 64,
            "observed_oos_sharpe": 0.50,
            "penalty_floor": 0.25,
            "dispersion_floor": 0.25,
            "policy_penalty_floor": (FACTOR_PROMOTION_V1.dsr_annualized_sharpe_penalty_floor),
            "policy_dispersion_floor": (FACTOR_PROMOTION_V1.dsr_annualized_sharpe_dispersion_floor),
            "available_at": "2026-08-17T00:00:00+00:00",
            "oos": {"session_count": 5, "sessions_checksum": "f" * 64},
            "holdout": holdout,
            "ablation": {
                "baseline_gross_sharpe": 0.50 if ablation_applicable else None,
                "baseline_net_sharpe": 0.40 if ablation_applicable else None,
                "baseline_turnover": 0.20 if ablation_applicable else None,
                "baseline_cost": 0.0003 if ablation_applicable else None,
                "combined_gross_sharpe": 0.60 if ablation_applicable else None,
                "combined_net_sharpe": (0.40 + ablation_actual if ablation_applicable else None),
                "combined_turnover": 0.25 if ablation_applicable else None,
                "combined_cost": 0.000375 if ablation_applicable else None,
            },
        },
    }
    gates: list[FactorGate] = []
    for definition in FACTOR_GATE_REGISTRY_V1:
        applicable = (
            definition.code
            not in {"minimum_sec_quarters", "minimum_news_sessions", "minimum_news_clusters"}
            and definition.code != "minimum_price_market_sessions"
        )
        if definition.code == "minimum_price_market_sessions":
            applicable = bool(
                {FactorSource.PRICE_VOLUME, FactorSource.MARKET} & set(recipe.source_dependencies)
            )
        elif definition.code == "minimum_sec_quarters":
            applicable = FactorSource.SEC in recipe.source_dependencies
        elif definition.code in {"minimum_news_sessions", "minimum_news_clusters"}:
            applicable = FactorSource.NEWS_AI in recipe.source_dependencies
        elif definition.code == "minimum_ablation_sharpe_gain":
            applicable = ablation_applicable
        elif definition.code == "optional_source_coverage":
            applicable = bool(optional_sources)

        if not applicable:
            metrics[definition.code] = None
            gates.append(
                FactorGate(
                    definition.code,
                    "not_applicable",
                    None,
                    None,
                    definition.hard,
                    definition.not_applicable_reason,
                )
            )
            continue
        actual: float | int
        if definition.code == "maximum_rank_correlation":
            actual = correlation
        elif definition.code == "minimum_ablation_sharpe_gain":
            actual = definition.threshold if ablation is None else ablation
        elif definition.code == "optional_source_coverage":
            actual = definition.threshold if optional_coverage is None else optional_coverage
        else:
            actual = definition.threshold
        state = "passed"
        if definition.direction == "minimum" and actual < definition.threshold:
            state = "failed" if definition.hard else "warning"
        elif definition.direction == "maximum" and actual > definition.threshold:
            state = "failed" if definition.hard else "warning"
        if definition.code == "optional_source_coverage" and actual < definition.threshold:
            state = "warning"
        gates.append(
            FactorGate(
                definition.code,
                state,
                actual,
                definition.threshold,
                definition.hard,
                definition.reason,
            )
        )
        metrics[definition.code] = actual
    return metrics, tuple(gates)


def test_promotion_policy_is_exact_and_agent_cannot_override_it() -> None:
    assert FACTOR_PROMOTION_V1.version == "factor-promotion-v1"
    assert FACTOR_PROMOTION_V1.holdout_sessions == 252
    assert FACTOR_PROMOTION_V1.strategy_holdout_sessions == 252
    assert FACTOR_PROMOTION_V1.minimum_rank_ic_20d == 0.02
    assert FACTOR_PROMOTION_V1.minimum_icir == 0.30
    assert FACTOR_PROMOTION_V1.maximum_rank_correlation == 0.85
    assert FACTOR_PROMOTION_V1.dsr_annualized_sharpe_dispersion_floor == 0.25
    assert FACTOR_PROMOTION_V1.dsr_annualized_sharpe_penalty_floor == 0.10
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
        recipe=recipe,
        id="evaluation-1",
        factor_version_id=version.id,
        context_snapshot_id="snapshot-1",
        data_manifest_checksum="b" * 64,
        judge_policy_version="factor-promotion-v1",
        metrics=evidence_metrics,
        gates=evidence_gates,
        artifacts={
            "summary": {"relative_path": "summary.json", "row_count": 1, "checksum": "c" * 64}
        },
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
        recipe,
    )

    metrics["minimum_rank_ic_20d"] = 0.0
    assert direct.metrics["minimum_rank_ic_20d"] == FACTOR_PROMOTION_V1.minimum_rank_ic_20d
    with pytest.raises(TypeError):
        direct.metrics["rank_ic_20d"] = 0.0  # type: ignore[index]
    with pytest.raises(ValueError, match="checksum"):
        replace(original, checksum="c" * 64)


def test_evaluation_validates_and_deep_freezes_typed_judge_evidence() -> None:
    recipe = _recipe()
    metrics, gates = _qualified_evidence(recipe)
    evaluation = FactorEvaluation.create(
        recipe=recipe,
        id="evaluation-judge-evidence",
        factor_version_id=canonical_factor_id(recipe),
        context_snapshot_id="snapshot-1",
        data_manifest_checksum="b" * 64,
        judge_policy_version=FACTOR_PROMOTION_V1.version,
        metrics=metrics,
        gates=gates,
        artifacts={},
        verdict="qualified",
        created_at=datetime(2026, 8, 17, tzinfo=UTC),
    )
    metrics["judge_evidence"]["holdout"]["session_count"] = 1  # type: ignore[index]
    assert evaluation.metrics["judge_evidence"]["holdout"]["session_count"] == 252  # type: ignore[index]
    hostile_metrics, hostile_gates = _qualified_evidence(recipe)
    hostile_holdout = dict(hostile_metrics["judge_evidence"]["holdout"])  # type: ignore[index,arg-type]
    hostile_holdout["session_count"] = 251
    hostile_metrics["judge_evidence"] = {  # type: ignore[index]
        **hostile_metrics["judge_evidence"],  # type: ignore[dict-item]
        "holdout": hostile_holdout,
    }
    with pytest.raises(ValueError, match="252|checksum"):
        FactorEvaluation.create(
            recipe=recipe,
            id="evaluation-hostile-holdout",
            factor_version_id=canonical_factor_id(recipe),
            context_snapshot_id="snapshot-1",
            data_manifest_checksum="b" * 64,
            judge_policy_version=FACTOR_PROMOTION_V1.version,
            metrics=hostile_metrics,
            gates=hostile_gates,
            artifacts={},
            verdict="qualified",
            created_at=datetime(2026, 8, 17, tzinfo=UTC),
        )


def test_factor_promotion_v1_rejects_all_pass_evaluation_without_judge_evidence() -> None:
    recipe = _recipe()
    metrics, gates = _qualified_evidence(recipe)
    metrics.pop("judge_evidence")

    with pytest.raises(ValueError, match="Judge evidence"):
        FactorEvaluation.create(
            recipe=recipe,
            id="evaluation-no-judge-authority",
            factor_version_id=canonical_factor_id(recipe),
            context_snapshot_id="snapshot-1",
            data_manifest_checksum="b" * 64,
            judge_policy_version=FACTOR_PROMOTION_V1.version,
            metrics=metrics,
            gates=gates,
            artifacts={},
            verdict="qualified",
            created_at=datetime(2026, 8, 17, 20, tzinfo=UTC),
        )


def test_evaluation_cannot_predate_authority_evidence_availability() -> None:
    recipe = _recipe()
    metrics, gates = _qualified_evidence(recipe)

    with pytest.raises(ValueError, match="available"):
        FactorEvaluation.create(
            recipe=recipe,
            id="evaluation-before-evidence",
            factor_version_id=canonical_factor_id(recipe),
            context_snapshot_id="snapshot-1",
            data_manifest_checksum="b" * 64,
            judge_policy_version=FACTOR_PROMOTION_V1.version,
            metrics=metrics,
            gates=gates,
            artifacts={},
            verdict="qualified",
            created_at=datetime(2026, 8, 16, 23, 59, tzinfo=UTC),
        )


def test_judge_evidence_direction_must_match_strict_primary_holdout_spread() -> None:
    recipe = _recipe()
    metrics, gates = _qualified_evidence(recipe)
    judge_evidence = dict(metrics["judge_evidence"])  # type: ignore[arg-type]
    holdout = dict(judge_evidence["holdout"])  # type: ignore[arg-type]
    holdout["primary_quintile_direction_pass"] = False
    holdout["evidence_checksum"] = canonical_checksum(
        {key: value for key, value in holdout.items() if key != "evidence_checksum"}
    )
    judge_evidence["holdout"] = holdout
    metrics["judge_evidence"] = judge_evidence

    with pytest.raises(ValueError, match="strict primary spread"):
        FactorEvaluation.create(
            recipe=recipe,
            id="evaluation-direction-mismatch",
            factor_version_id=canonical_factor_id(recipe),
            context_snapshot_id="snapshot-1",
            data_manifest_checksum="b" * 64,
            judge_policy_version=FACTOR_PROMOTION_V1.version,
            metrics=metrics,
            gates=gates,
            artifacts={},
            verdict="qualified",
            created_at=datetime(2026, 8, 17, tzinfo=UTC),
        )


def test_judge_evidence_holdout_direction_must_bind_quintile_gate() -> None:
    recipe = _recipe()
    metrics, gates = _qualified_evidence(recipe)
    judge_evidence = dict(metrics["judge_evidence"])  # type: ignore[arg-type]
    holdout = dict(judge_evidence["holdout"])  # type: ignore[arg-type]
    holdout["quintile_spread_20d"] = -0.1
    holdout["primary_quintile_direction_pass"] = False
    holdout["evidence_checksum"] = canonical_checksum(
        {key: value for key, value in holdout.items() if key != "evidence_checksum"}
    )
    judge_evidence["holdout"] = holdout
    metrics["judge_evidence"] = judge_evidence

    with pytest.raises(ValueError, match="holdout.*quintile gate"):
        FactorEvaluation.create(
            recipe=recipe,
            id="evaluation-hostile-negative-holdout",
            factor_version_id=canonical_factor_id(recipe),
            context_snapshot_id="snapshot-1",
            data_manifest_checksum="b" * 64,
            judge_policy_version=FACTOR_PROMOTION_V1.version,
            metrics=metrics,
            gates=gates,
            artifacts={},
            verdict="qualified",
            created_at=datetime(2026, 8, 17, tzinfo=UTC),
        )


def test_high_correlation_ablation_gate_requires_complete_matching_evidence() -> None:
    recipe = _recipe()
    metrics, gates = _source_aware_evidence(recipe, correlation=0.90, ablation=0.10)
    judge_evidence = dict(metrics["judge_evidence"])  # type: ignore[arg-type]
    judge_evidence["ablation"] = {
        key: None
        for key in judge_evidence["ablation"]  # type: ignore[union-attr]
    }
    metrics["judge_evidence"] = judge_evidence

    with pytest.raises(ValueError, match="ablation evidence"):
        FactorEvaluation.create(
            recipe=recipe,
            id="evaluation-hostile-empty-ablation",
            factor_version_id=canonical_factor_id(recipe),
            context_snapshot_id="snapshot-1",
            data_manifest_checksum="b" * 64,
            judge_policy_version=FACTOR_PROMOTION_V1.version,
            metrics=metrics,
            gates=gates,
            artifacts={},
            verdict="qualified",
            created_at=datetime(2026, 8, 17, tzinfo=UTC),
        )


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


@pytest.mark.parametrize(
    "expression",
    [
        {"operator": "column", "name": "close", "extra": True},
        {
            "operator": "return",
            "input": {"operator": "column", "name": "close", "extra": True},
            "period": 20,
        },
        {
            "operator": "weighted_sum",
            "terms": [
                {"weight": 1.0, "input": {"operator": "column", "name": "close"}, "extra": 1}
            ],
        },
        {"operator": "return", "input": {"operator": "column", "name": "close"}, "period": 0},
        {
            "operator": "rolling_mean",
            "input": {"operator": "column", "name": "close"},
            "window": 2521,
        },
        {
            "operator": "winsorize",
            "input": {"operator": "column", "name": "close"},
            "lower": -0.01,
            "upper": 0.99,
        },
    ],
)
def test_factor_expression_operators_enforce_exact_recursive_schema_and_bounds(
    expression: dict[str, object],
) -> None:
    with pytest.raises(ValueError, match="expression"):
        _recipe(expression=expression)


def test_factor_evaluation_applies_only_source_specific_history_gates() -> None:
    recipe = _recipe(source_dependencies=(FactorSource.SEC,))
    metrics, gates = _source_aware_evidence(recipe)
    evaluation = FactorEvaluation.create(
        recipe=recipe,
        id="evaluation-sec",
        factor_version_id=canonical_factor_id(recipe),
        context_snapshot_id="snapshot-1",
        data_manifest_checksum="b" * 64,
        judge_policy_version=FACTOR_PROMOTION_V1.version,
        metrics=metrics,
        gates=gates,
        artifacts={},
        verdict="qualified",
        created_at=datetime(2026, 8, 17, tzinfo=UTC),
    )

    by_code = {gate.code: gate for gate in evaluation.gates}
    assert by_code["minimum_sec_quarters"].state == "passed"
    assert by_code["minimum_price_market_sessions"].state == "not_applicable"
    assert by_code["minimum_news_sessions"].actual is None
    assert by_code["minimum_news_clusters"].threshold is None
    assert evaluation.metrics["source_dependencies"] == ("sec",)


@pytest.mark.parametrize(
    ("source", "applicable_codes"),
    [
        (FactorSource.PRICE_VOLUME, {"minimum_price_market_sessions"}),
        (FactorSource.MARKET, {"minimum_price_market_sessions"}),
        (FactorSource.SEC, {"minimum_sec_quarters"}),
        (FactorSource.NEWS_AI, {"minimum_news_sessions", "minimum_news_clusters"}),
    ],
)
def test_history_gate_applicability_is_fixed_by_exact_factor_sources(
    source: FactorSource, applicable_codes: set[str]
) -> None:
    recipe = _recipe(source_dependencies=(source,))
    metrics, gates = _source_aware_evidence(recipe)
    history_codes = {
        "minimum_price_market_sessions",
        "minimum_sec_quarters",
        "minimum_news_sessions",
        "minimum_news_clusters",
    }
    states = {gate.code: gate.state for gate in gates if gate.code in history_codes}
    assert {code for code, state in states.items() if state == "passed"} == applicable_codes
    assert {code for code, state in states.items() if state == "not_applicable"} == (
        history_codes - applicable_codes
    )

    with pytest.raises(ValueError, match="source dependencies"):
        FactorEvaluation.create(
            recipe=recipe,
            id="evaluation-source-mismatch",
            factor_version_id=canonical_factor_id(recipe),
            context_snapshot_id="snapshot-1",
            data_manifest_checksum="b" * 64,
            judge_policy_version=FACTOR_PROMOTION_V1.version,
            metrics={
                **metrics,
                "source_dependencies": (
                    FactorSource.PRICE_VOLUME.value
                    if source is not FactorSource.PRICE_VOLUME
                    else FactorSource.SEC.value,
                ),
            },
            gates=gates,
            artifacts={},
            verdict="qualified",
            created_at=datetime(2026, 8, 17, tzinfo=UTC),
        )


def test_missing_applicable_factor_evidence_blocks_with_null_actual() -> None:
    recipe = _recipe()
    metrics, gates = _source_aware_evidence(recipe)
    definition = FACTOR_GATE_REGISTRY_V1[0]
    missing = FactorGate(
        definition.code,
        "failed",
        None,
        definition.threshold,
        definition.hard,
        definition.missing_reason,
    )
    evaluation = FactorEvaluation.create(
        recipe=recipe,
        id="evaluation-missing",
        factor_version_id=canonical_factor_id(recipe),
        context_snapshot_id="snapshot-1",
        data_manifest_checksum="b" * 64,
        judge_policy_version=FACTOR_PROMOTION_V1.version,
        metrics={**metrics, definition.code: None},
        gates=(missing, *gates[1:]),
        artifacts={},
        verdict="blocked",
        created_at=datetime(2026, 8, 17, tzinfo=UTC),
    )
    assert evaluation.verdict == "blocked"


def test_correlation_and_ablation_form_one_conditional_redundancy_branch() -> None:
    recipe = _recipe()
    metrics, gates = _source_aware_evidence(recipe, correlation=0.90, ablation=0.10)
    correlation_index = next(
        index for index, gate in enumerate(gates) if gate.code == "maximum_rank_correlation"
    )
    failed_correlation = replace(gates[correlation_index], state="failed")
    gates = (*gates[:correlation_index], failed_correlation, *gates[correlation_index + 1 :])
    evaluation = FactorEvaluation.create(
        recipe=recipe,
        id="evaluation-redundancy",
        factor_version_id=canonical_factor_id(recipe),
        context_snapshot_id="snapshot-1",
        data_manifest_checksum="b" * 64,
        judge_policy_version=FACTOR_PROMOTION_V1.version,
        metrics=metrics,
        gates=gates,
        artifacts={},
        verdict="qualified",
        created_at=datetime(2026, 8, 17, tzinfo=UTC),
    )
    assert evaluation.verdict == "qualified"

    ablation_index = next(
        index for index, gate in enumerate(gates) if gate.code == "minimum_ablation_sharpe_gain"
    )
    failed_ablation = replace(gates[ablation_index], state="failed", actual=0.09)
    failed_metrics = {**metrics, "minimum_ablation_sharpe_gain": 0.09}
    failed_judge_evidence = dict(failed_metrics["judge_evidence"])  # type: ignore[arg-type]
    failed_ablation_evidence = dict(failed_judge_evidence["ablation"])  # type: ignore[arg-type]
    failed_ablation_evidence["combined_net_sharpe"] = 0.49
    failed_judge_evidence["ablation"] = failed_ablation_evidence
    failed_metrics["judge_evidence"] = failed_judge_evidence
    with pytest.raises(ValueError, match="derived"):
        FactorEvaluation.create(
            recipe=recipe,
            id="evaluation-redundancy-failed",
            factor_version_id=canonical_factor_id(recipe),
            context_snapshot_id="snapshot-1",
            data_manifest_checksum="b" * 64,
            judge_policy_version=FACTOR_PROMOTION_V1.version,
            metrics=failed_metrics,
            gates=(*gates[:ablation_index], failed_ablation, *gates[ablation_index + 1 :]),
            artifacts={},
            verdict="qualified",
            created_at=datetime(2026, 8, 17, tzinfo=UTC),
        )


def test_only_fixed_optional_unused_source_warning_can_make_verdict_limited() -> None:
    recipe = _recipe()
    metrics, gates = _source_aware_evidence(
        recipe,
        optional_sources=(FactorSource.SEC,),
        optional_coverage=0.50,
    )
    optional_index = next(
        index for index, gate in enumerate(gates) if gate.code == "optional_source_coverage"
    )
    warning = replace(gates[optional_index], state="warning")
    evaluation = FactorEvaluation.create(
        recipe=recipe,
        id="evaluation-limited",
        factor_version_id=canonical_factor_id(recipe),
        context_snapshot_id="snapshot-1",
        data_manifest_checksum="b" * 64,
        judge_policy_version=FACTOR_PROMOTION_V1.version,
        metrics=metrics,
        gates=(*gates[:optional_index], warning, *gates[optional_index + 1 :]),
        artifacts={},
        verdict="limited",
        created_at=datetime(2026, 8, 17, tzinfo=UTC),
    )
    assert evaluation.verdict == "limited"

    with pytest.raises(ValueError, match="optional source"):
        FactorEvaluation.create(
            recipe=recipe,
            id="evaluation-overlap",
            factor_version_id=canonical_factor_id(recipe),
            context_snapshot_id="snapshot-1",
            data_manifest_checksum="b" * 64,
            judge_policy_version=FACTOR_PROMOTION_V1.version,
            metrics={
                **metrics,
                "optional_source_dependencies": (FactorSource.PRICE_VOLUME.value,),
            },
            gates=(*gates[:optional_index], warning, *gates[optional_index + 1 :]),
            artifacts={},
            verdict="limited",
            created_at=datetime(2026, 8, 17, tzinfo=UTC),
        )


def test_missing_declared_optional_source_coverage_is_a_fixed_limited_gate() -> None:
    recipe = _recipe()
    metrics, gates = _source_aware_evidence(recipe, optional_sources=(FactorSource.SEC,))
    definition = FACTOR_GATE_REGISTRY_V1[-1]
    optional_index = next(index for index, gate in enumerate(gates) if gate.code == definition.code)
    missing = FactorGate(
        definition.code,
        "warning",
        None,
        definition.threshold,
        definition.hard,
        definition.missing_reason,
    )
    evaluation = FactorEvaluation.create(
        recipe=recipe,
        id="evaluation-optional-source-missing",
        factor_version_id=canonical_factor_id(recipe),
        context_snapshot_id="snapshot-1",
        data_manifest_checksum="b" * 64,
        judge_policy_version=FACTOR_PROMOTION_V1.version,
        metrics={**metrics, definition.code: None},
        gates=(*gates[:optional_index], missing, *gates[optional_index + 1 :]),
        artifacts={},
        verdict="limited",
        created_at=datetime(2026, 8, 17, tzinfo=UTC),
    )

    assert evaluation.metrics[definition.code] is None
    assert evaluation.gates[optional_index].reason == definition.missing_reason

    with pytest.raises(ValueError, match="optional source coverage"):
        FactorGate(
            definition.code,
            "passed",
            None,
            definition.threshold,
            definition.hard,
            definition.missing_reason,
        )
    with pytest.raises(ValueError, match="optional source coverage"):
        FactorGate(
            definition.code,
            "warning",
            None,
            definition.threshold,
            definition.hard,
            "The optional provider was unavailable.",
        )
    with pytest.raises(ValueError, match="zero"):
        FactorGate(
            definition.code,
            "warning",
            0.0,
            definition.threshold,
            definition.hard,
            definition.reason,
        )
    with pytest.raises(ValueError, match="applicability"):
        not_applicable = FactorGate(
            definition.code,
            "not_applicable",
            None,
            None,
            definition.hard,
            definition.not_applicable_reason,
        )
        FactorEvaluation.create(
            recipe=recipe,
            id="evaluation-optional-source-not-applicable",
            factor_version_id=canonical_factor_id(recipe),
            context_snapshot_id="snapshot-1",
            data_manifest_checksum="b" * 64,
            judge_policy_version=FACTOR_PROMOTION_V1.version,
            metrics={**metrics, definition.code: None},
            gates=(*gates[:optional_index], not_applicable, *gates[optional_index + 1 :]),
            artifacts={},
            verdict="limited",
            created_at=datetime(2026, 8, 17, tzinfo=UTC),
        )


@pytest.mark.parametrize(
    "artifacts",
    [
        {"summary": "artifacts/report.json"},
        {
            "summary": {
                "relative_path": "/absolute/report.json",
                "row_count": 1,
                "checksum": "a" * 64,
            }
        },
        {"summary": {"relative_path": "../report.json", "row_count": 1, "checksum": "a" * 64}},
        {"summary": {"relative_path": "report.json", "row_count": True, "checksum": "a" * 64}},
        {"summary": {"relative_path": "report.json", "row_count": -1, "checksum": "a" * 64}},
        {"summary": {"relative_path": "report.json", "row_count": 1, "checksum": "not-sha"}},
        {
            "summary": {
                "relative_path": "report.json",
                "row_count": 1,
                "checksum": "a" * 64,
                "raw": "secret",
            }
        },
    ],
)
def test_evaluation_artifact_manifest_accepts_only_safe_exact_entries(
    artifacts: dict[str, object],
) -> None:
    recipe = _recipe()
    metrics, gates = _source_aware_evidence(recipe)
    with pytest.raises(ValueError, match="artifact"):
        FactorEvaluation.create(
            recipe=recipe,
            id="evaluation-artifact",
            factor_version_id=canonical_factor_id(recipe),
            context_snapshot_id="snapshot-1",
            data_manifest_checksum="b" * 64,
            judge_policy_version=FACTOR_PROMOTION_V1.version,
            metrics=metrics,
            gates=gates,
            artifacts=artifacts,
            verdict="qualified",
            created_at=datetime(2026, 8, 17, tzinfo=UTC),
        )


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
        recipe=recipe,
        id="evaluation-1",
        factor_version_id=version.id,
        context_snapshot_id="snapshot-1",
        data_manifest_checksum="b" * 64,
        judge_policy_version="factor-promotion-v1",
        metrics=evidence_metrics,
        gates=evidence_gates,
        artifacts={
            "summary": {"relative_path": "summary.json", "row_count": 1, "checksum": "c" * 64}
        },
        verdict="qualified",
        created_at=datetime(2026, 8, 17, tzinfo=UTC),
    )

    assert evaluation.checksum
    with pytest.raises(TypeError):
        evaluation.metrics["minimum_rank_ic_20d"] = 0.0  # type: ignore[index]
    with pytest.raises(ValueError, match="policy"):
        FactorEvaluation.create(
            recipe=recipe,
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


@pytest.mark.parametrize("primary_horizon", [1, 5, 60])
def test_positive_primary_horizon_holdout_can_qualify(primary_horizon: int) -> None:
    recipe = _recipe(primary_horizon=primary_horizon)
    metrics, gates = _qualified_evidence(recipe)

    evaluation = FactorEvaluation.create(
        recipe=recipe,
        id=f"evaluation-{primary_horizon}d",
        factor_version_id=canonical_factor_id(recipe),
        context_snapshot_id="snapshot-1",
        data_manifest_checksum="b" * 64,
        judge_policy_version=FACTOR_PROMOTION_V1.version,
        metrics=metrics,
        gates=gates,
        artifacts={},
        verdict="qualified",
        created_at=datetime(2026, 8, 17, tzinfo=UTC),
    )

    assert (
        evaluation.metrics["judge_evidence"]["holdout"][  # type: ignore[index]
            "primary_quintile_horizon"
        ]
        == primary_horizon
    )
    assert evaluation.verdict == "qualified"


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
        "optional_source_coverage",
    )
    assert all(item.hard for item in FACTOR_GATE_REGISTRY_V1[:-1])
    assert FACTOR_GATE_REGISTRY_V1[-1].hard is False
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
    recipe = _recipe()
    metrics, gates = _qualified_evidence(recipe)
    common = {
        "recipe": recipe,
        "id": "evaluation-hostile",
        "factor_version_id": canonical_factor_id(recipe),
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
    recipe = _recipe()
    metrics, gates = _qualified_evidence(recipe)
    common = {
        "recipe": recipe,
        "id": "evaluation-derived",
        "factor_version_id": canonical_factor_id(recipe),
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


def test_strategy_factor_has_a_canonical_json_identity() -> None:
    assert StrategyFactor("factor-a", 0.6, -1).to_json() == {
        "factor_version_id": "factor-a",
        "weight": 0.6,
        "direction": -1,
    }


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
