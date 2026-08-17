from __future__ import annotations

import hashlib
from dataclasses import asdict, replace
from datetime import UTC, date, datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from us_stock_quant.application.point_in_time import (
    CoverageReport,
    ResearchPanel,
    _frame_checksum,
    _frame_schema,
)
from us_stock_quant.domain.factor_judge import (
    FactorJudge,
    _evaluation_evidence,
    _gate,
    calculate_factor_metrics,
    evaluate_expression,
    purged_walk_forward,
    rank_ic_gate,
)
from us_stock_quant.domain.research_protocol import (
    FACTOR_PROMOTION_V1,
    FactorRecipe,
    FactorSource,
    canonical_factor_id,
)
from us_stock_quant.domain.signals import canonical_checksum

FIXTURE = Path(__file__).parents[1] / "fixtures" / "factor_judge_panel.parquet"
FIXTURE_SHA256 = "9b5f1457e99bd72a95802ed37eba0f51a8a1f52cd3b7dc546b0cee7d0fef51fb"
HORIZONS = (1, 5, 20, 60)


def _recipe(**overrides: object) -> FactorRecipe:
    arguments: dict[str, object] = {
        "name": "Golden signal",
        "family": "quality",
        "source_dependencies": (FactorSource.PRICE_VOLUME,),
        "expression": {"operator": "column", "name": "signal"},
        "observation_policy": {"as_of": "session_close", "lag_sessions": 1, "missing": None},
        "expected_direction": 1,
        "primary_horizon": 20,
        "parent_factor_version_id": None,
    }
    arguments.update(overrides)
    return FactorRecipe.create(**arguments)  # type: ignore[arg-type]


def _coverage(development_count: int) -> CoverageReport:
    return CoverageReport(
        applicable_sources=(FactorSource.PRICE_VOLUME.value,),
        price_market_sessions=development_count,
        sec_quarters=None,
        news_sessions=None,
        news_clusters=None,
        median_coverage=1.0,
        fold_coverages=(1.0, 1.0, 1.0, 1.0, 1.0),
        minimum_fold_coverage=1.0,
        source_qualified={FactorSource.PRICE_VOLUME.value: True},
        missing_by_feature={"signal": 0.0},
        qualified=development_count >= FACTOR_PROMOTION_V1.minimum_price_market_sessions,
    )


def _coverage_json(report: CoverageReport) -> dict[str, object]:
    return {
        "applicable_sources": list(report.applicable_sources),
        "price_market_sessions": report.price_market_sessions,
        "sec_quarters": report.sec_quarters,
        "news_sessions": report.news_sessions,
        "news_clusters": report.news_clusters,
        "median_coverage": report.median_coverage,
        "fold_coverages": list(report.fold_coverages),
        "minimum_fold_coverage": report.minimum_fold_coverage,
        "source_qualified": dict(report.source_qualified),
        "missing_by_feature": dict(report.missing_by_feature),
        "qualified": report.qualified,
    }


def _panel_from_frame(
    frame: pd.DataFrame,
    *,
    recipe: FactorRecipe | None = None,
    agent_visible: bool = False,
) -> ResearchPanel:
    recipe = recipe or _recipe()
    sessions = tuple(sorted(frame["session"].unique()))
    if agent_visible:
        development = sessions
        holdout: tuple[date, ...] = ()
    else:
        assert len(sessions) > FACTOR_PROMOTION_V1.holdout_sessions
        development = sessions[: -FACTOR_PROMOTION_V1.holdout_sessions]
        holdout = sessions[-FACTOR_PROMOTION_V1.holdout_sessions :]
    visible = development if agent_visible else sessions
    materialized = frame.loc[frame["session"].isin(visible)].copy()
    feature_columns = [
        "session",
        "ticker",
        "signal",
        "industry",
        "market_cap",
        "beta_252d",
    ]
    return_columns = ["session", "ticker"] + [
        name
        for horizon in HORIZONS
        for name in (f"forward_return_{horizon}d", f"outcome_session_{horizon}d")
    ]
    features = materialized[feature_columns].reset_index(drop=True)
    forward_returns = materialized[return_columns].reset_index(drop=True)
    if agent_visible:
        forward_returns = forward_returns.loc[
            forward_returns["outcome_session_60d"].isin(development)
        ].reset_index(drop=True)
    universe = materialized[["session", "ticker"]].reset_index(drop=True)
    report = _coverage(len(development))
    factor_id = canonical_factor_id(recipe)
    manifest: dict[str, object] = {
        "schema_version": 1,
        "factor_version_id": factor_id,
        "factor_code_checksum": "a" * 64,
        "context_snapshot_id": "golden-context",
        "mode": "LIVE",
        "agent_visible": agent_visible,
        "policy": {
            key: value
            for key, value in asdict(FACTOR_PROMOTION_V1).items()
            if not agent_visible or "holdout" not in key
        },
        "partitions": {"development_sessions": [session.isoformat() for session in development]},
        "coverage": _coverage_json(report),
        "outputs": {
            "features": {"sha256": _frame_checksum(features), "schema": _frame_schema(features)},
            "forward_returns": {
                "sha256": _frame_checksum(forward_returns),
                "schema": _frame_schema(forward_returns),
            },
            "universe": {"sha256": _frame_checksum(universe), "schema": _frame_schema(universe)},
        },
    }
    if not agent_visible:
        manifest["context_checksum"] = "b" * 64
        manifest["inputs"] = {}
        manifest["partitions"]["holdout_sessions"] = [  # type: ignore[index]
            session.isoformat() for session in holdout
        ]
    return ResearchPanel(
        factor_version_id=factor_id,
        context_snapshot_id="golden-context",
        features=features,
        forward_returns=forward_returns,
        universe=universe,
        coverage=report,
        manifest_checksum=canonical_checksum(manifest),
        development_sessions=development,
        holdout_sessions=holdout,
        manifest=manifest,
    )


@pytest.fixture(scope="module")
def golden_frame() -> pd.DataFrame:
    assert hashlib.sha256(FIXTURE.read_bytes()).hexdigest() == FIXTURE_SHA256
    return pd.read_parquet(FIXTURE)


@pytest.fixture(scope="module")
def golden_panel(golden_frame: pd.DataFrame) -> ResearchPanel:
    return _panel_from_frame(golden_frame)


@pytest.mark.parametrize(("actual", "passed"), [(0.019999, False), (0.020000, True)])
def test_rank_ic_gate_has_an_inclusive_exact_boundary(actual: float, passed: bool) -> None:
    gate = rank_ic_gate(actual, FACTOR_PROMOTION_V1)
    assert (gate.state == "passed") is passed


def test_every_fixed_gate_accepts_its_exact_equality_boundary() -> None:
    from us_stock_quant.domain.research_protocol import FACTOR_GATE_REGISTRY_V1

    for definition in FACTOR_GATE_REGISTRY_V1:
        assert _gate(definition.code, definition.threshold).state == "passed"


def test_judge_rejects_same_version_policy_forgery() -> None:
    forged = replace(FACTOR_PROMOTION_V1, minimum_rank_ic_20d=0.0)
    with pytest.raises(ValueError, match="canonical"):
        FactorJudge(forged)


def test_purge_and_embargo_use_ordered_session_positions() -> None:
    sessions = tuple(date(2000 + index, 1, 2) for index in range(120))
    splits = purged_walk_forward(sessions, horizon=5, folds=5, purge=5, embargo=2)

    assert len(splits) == 5
    for split in splits:
        assert len(split.purged) == 5
        assert len(split.embargoed) == 2
        assert set(split.train).isdisjoint(split.purged)
        assert set(split.validation).isdisjoint(split.embargoed)
        assert max(sessions.index(item) for item in split.train) < min(
            sessions.index(item) for item in split.validation
        )


@pytest.mark.parametrize(
    "sessions",
    [
        (date(2025, 1, 3), date(2025, 1, 2)),
        (date(2025, 1, 2), date(2025, 1, 2)),
        tuple(date(2025, 1, day) for day in range(1, 10)),
    ],
)
def test_walk_forward_rejects_reversed_duplicate_or_insufficient_sessions(
    sessions: tuple[date, ...],
) -> None:
    with pytest.raises(ValueError, match="session|insufficient"):
        purged_walk_forward(sessions, horizon=5, folds=5, purge=5, embargo=2)


def test_expression_uses_exact_ast_and_never_converts_missing_to_zero() -> None:
    features = pd.DataFrame(
        {
            "session": [date(2025, 1, 2), date(2025, 1, 2), date(2025, 1, 3), date(2025, 1, 3)],
            "ticker": ["B", "A", "B", "A"],
            "close": [2.0, 1.0, np.inf, np.nan],
        }
    )
    expression = {
        "operator": "weighted_sum",
        "terms": [
            {"weight": 1.0, "input": {"operator": "column", "name": "close"}},
            {
                "weight": -1.0,
                "input": {
                    "operator": "rolling_mean",
                    "input": {"operator": "column", "name": "close"},
                    "window": 2,
                },
            },
        ],
    }

    result = evaluate_expression(expression, features)

    assert result.index.equals(features.index)
    assert result.iloc[:2].isna().all()
    assert result.iloc[2:].isna().all()


def test_golden_fixture_metrics_are_exact_and_repeatable(golden_panel: ResearchPanel) -> None:
    first = calculate_factor_metrics(_recipe(), golden_panel, {}, trial_count=3)
    second = calculate_factor_metrics(_recipe(), golden_panel, {}, trial_count=3)

    assert first == second
    assert first.pearson_ic == pytest.approx(
        {
            1: 0.9355000226489478,
            5: 0.9861166471339025,
            20: 0.9964781424455438,
            60: 0.9988223138507263,
        }
    )
    assert first.rank_ic == pytest.approx(
        {
            1: 0.9213906249999998,
            5: 0.9755758928571427,
            20: 0.9872187499999998,
            60: 0.9926741071428569,
        }
    )
    assert first.icir == pytest.approx(
        {1: 608.0944205322179, 5: 1540.5746691820234, 20: 2273.608890238108, 60: 2644.9599703557474}
    )
    assert first.direction_hit_rate == pytest.approx({horizon: 1.0 for horizon in HORIZONS})
    assert first.quintile_spreads == pytest.approx(
        {
            1: 0.015543902339405937,
            5: 0.034780399574289106,
            20: 0.069540012137141,
            60: 0.12046445948627507,
        }
    )
    assert first.quintile_fold_ratio == pytest.approx(1.0)
    assert first.neutralized_rank_ic == pytest.approx(0.8179642857142856)
    assert first.maximum_rank_correlation == pytest.approx(0.0)
    assert first.ablation_sharpe_gain is None
    assert first.turnover == pytest.approx(0.7754846779237023)
    assert first.coverage == pytest.approx(
        {"median": 1.0, "minimum_fold": 1.0, "price_market_sessions": 1348}
    )
    assert first.deflated_sharpe_probability == pytest.approx(1.0)


def test_constant_and_one_sector_factors_fail_closed(golden_frame: pd.DataFrame) -> None:
    constant = golden_frame.copy()
    constant["signal"] = 1.0
    constant_metrics = calculate_factor_metrics(
        _recipe(), _panel_from_frame(constant), {}, trial_count=1
    )
    assert constant_metrics.rank_ic[20] is None
    assert FactorJudge().evaluate(
        _recipe(), _panel_from_frame(constant), {}, trial_count=1
    ).verdict in {
        "blocked",
        "failed",
    }

    one_sector = golden_frame.copy()
    one_sector["industry"] = "ONLY"
    sector_metrics = calculate_factor_metrics(
        _recipe(), _panel_from_frame(one_sector), {}, trial_count=1
    )
    assert sector_metrics.neutralized_rank_ic is None


def test_insufficient_folds_and_reversed_horizons_fail_closed(golden_frame: pd.DataFrame) -> None:
    sessions = tuple(sorted(golden_frame["session"].unique()))[:260]
    short = golden_frame.loc[golden_frame["session"].isin(sessions)]
    metrics = calculate_factor_metrics(_recipe(), _panel_from_frame(short), {}, trial_count=1)
    assert metrics.quintile_fold_ratio is None

    nonfinite = short.copy()
    nonfinite["forward_return_20d"] = np.inf
    with pytest.raises(ValueError, match="Out of range|finite"):
        _panel_from_frame(nonfinite)

    reversed_frame = golden_frame.copy()
    reversed_frame["outcome_session_20d"] = reversed_frame["session"]
    with pytest.raises(ValueError, match="horizon|outcome"):
        calculate_factor_metrics(_recipe(), _panel_from_frame(reversed_frame), {}, trial_count=1)


@pytest.mark.parametrize("trial_count", [0, -1, True, 1.0])
def test_trial_count_must_be_an_exact_positive_integer(
    golden_panel: ResearchPanel, trial_count: object
) -> None:
    with pytest.raises(ValueError, match="trial count"):
        calculate_factor_metrics(_recipe(), golden_panel, {}, trial_count=trial_count)  # type: ignore[arg-type]


def test_more_trials_never_reduce_the_multiple_testing_penalty(
    golden_panel: ResearchPanel,
) -> None:
    one = calculate_factor_metrics(_recipe(), golden_panel, {}, trial_count=1)
    many = calculate_factor_metrics(_recipe(), golden_panel, {}, trial_count=100)
    assert many.deflated_sharpe_probability <= one.deflated_sharpe_probability


def test_correlation_branch_uses_strict_threshold_and_ablation_only_above_it(
    golden_panel: ResearchPanel,
) -> None:
    features = golden_panel.features
    index = pd.MultiIndex.from_frame(features[["session", "ticker"]])
    exactly_candidate = pd.Series(features["signal"].to_numpy(), index=index)
    metrics = calculate_factor_metrics(
        _recipe(), golden_panel, {"existing": exactly_candidate}, trial_count=2
    )
    assert metrics.maximum_rank_correlation == pytest.approx(1.0)
    assert metrics.ablation_sharpe_gain == pytest.approx(0.0)

    equality_metrics = replace(
        metrics, maximum_rank_correlation=FACTOR_PROMOTION_V1.maximum_rank_correlation
    )
    _, equality_gates = _evaluation_evidence(_recipe(), golden_panel, equality_metrics)
    equality_by_code = {gate.code: gate for gate in equality_gates}
    assert equality_by_code["maximum_rank_correlation"].state == "passed"
    assert equality_by_code["minimum_ablation_sharpe_gain"].state == "not_applicable"

    evaluation = FactorJudge().evaluate(
        _recipe(), golden_panel, {"existing": exactly_candidate}, trial_count=2
    )
    assert evaluation.verdict == "failed"


def test_agent_readable_panel_cannot_execute_final_qualification(
    golden_frame: pd.DataFrame,
) -> None:
    sessions = tuple(sorted(golden_frame["session"].unique()))[:1348]
    agent = _panel_from_frame(
        golden_frame.loc[golden_frame["session"].isin(sessions)], agent_visible=True
    )

    evaluation = FactorJudge().evaluate(_recipe(), agent, {}, trial_count=3)

    assert evaluation.verdict == "blocked"
    assert evaluation.metrics["minimum_rank_ic_20d"] is None
    assert evaluation.metrics["minimum_deflated_sharpe_probability"] is None


def test_judge_returns_canonical_evaluation_without_secret_or_order_side_effects(
    golden_panel: ResearchPanel,
) -> None:
    evaluation = FactorJudge().evaluate(_recipe(), golden_panel, {}, trial_count=3)

    assert evaluation.factor_version_id == canonical_factor_id(_recipe())
    assert evaluation.context_snapshot_id == golden_panel.context_snapshot_id
    assert evaluation.data_manifest_checksum == golden_panel.manifest_checksum
    assert evaluation.judge_policy_version == FACTOR_PROMOTION_V1.version
    assert evaluation.created_at == datetime.combine(
        golden_panel.holdout_sessions[-1], datetime.min.time(), tzinfo=UTC
    )
    assert evaluation.verdict == "qualified"


def test_judge_rehashes_panel_coverage_and_outputs_instead_of_trusting_mutation(
    golden_frame: pd.DataFrame,
) -> None:
    stale_coverage = _panel_from_frame(golden_frame)
    object.__setattr__(stale_coverage, "coverage", _coverage(1))
    with pytest.raises(ValueError, match="coverage authority"):
        FactorJudge().evaluate(_recipe(), stale_coverage, {}, trial_count=1)

    stale_output = _panel_from_frame(golden_frame)
    stale_output._features.loc[0, "signal"] = 999.0  # type: ignore[attr-defined]
    with pytest.raises(ValueError, match="output authority"):
        FactorJudge().evaluate(_recipe(), stale_output, {}, trial_count=1)
