from __future__ import annotations

import hashlib
import math
from dataclasses import asdict, replace
from datetime import UTC, date
from pathlib import Path

import exchange_calendars as xcals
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
    _METRIC_CACHE,
    ExistingFactorEvidence,
    ExistingFactorRegistryEvidence,
    FactorJudge,
    TrialEvidence,
    TrialRegistryEvidence,
    _deflated_sharpe_probability,
    _evaluation_evidence,
    _gate,
    _quintile_returns,
    _session_statistic,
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
FIXTURE_SHA256 = "62226096fa4793d970facec69c03fd8247caf99aef8c92f74a97e5096242f271"
HORIZONS = (1, 5, 20, 60)


def _generate_golden_fixture() -> pd.DataFrame:
    """Independent deterministic adjusted-price-path fixture generator."""

    calendar = xcals.get_calendar("XNYS")
    axis = tuple(
        timestamp.date() for timestamp in calendar.sessions_in_range("2018-01-02", "2026-12-31")
    )
    visible_count = 1540
    total_count = visible_count + max(HORIZONS)
    alphas = (-0.8, 1.2, 0.3, -1.1, 0.9, -0.1, 1.5, -0.5, 0.6, -1.4, 0.1, 1.0)
    betas = (1.1, 0.7, 1.3, 0.9, 1.0, 0.8, 1.4, 0.75, 1.2, 0.85, 1.05, 0.95)
    rows: list[dict[str, object]] = []
    for ticker_index, alpha in enumerate(alphas):
        increments = np.asarray(
            [
                0.00025
                + alpha * 0.00045
                + 0.00038 * math.sin(position / 27 + ticker_index * 0.47)
                + 0.00022 * math.cos(position / 9 + ticker_index * 0.31)
                for position in range(total_count)
            ]
        )
        prices = 80.0 * np.exp(np.cumsum(increments))
        for position in range(visible_count):
            signal = prices[position] / prices[position - 20] - 1.0 if position >= 20 else np.nan
            row: dict[str, object] = {
                "session": axis[position],
                "ticker": f"T{ticker_index:02d}",
                "adjusted_close": float(prices[position]),
                "signal": float(signal),
                "industry": f"S{ticker_index % 3}",
                "market_cap": float((ticker_index + 2) ** 1.25 * 1e9 * (1 + position / 10_000)),
                "beta_252d": betas[ticker_index],
            }
            for horizon in HORIZONS:
                outcome_price = float(prices[position + horizon])
                row[f"outcome_adjusted_close_{horizon}d"] = outcome_price
                row[f"forward_return_{horizon}d"] = outcome_price / float(prices[position]) - 1.0
                row[f"outcome_session_{horizon}d"] = axis[position + horizon]
            rows.append(row)
    return (
        pd.DataFrame(rows).sort_values(["session", "ticker"], kind="stable").reset_index(drop=True)
    )


def _assert_fixture_derived_from_adjusted_prices(frame: pd.DataFrame) -> None:
    calendar = xcals.get_calendar("XNYS")
    sessions = tuple(sorted(frame["session"].unique()))
    extended = tuple(
        timestamp.date() for timestamp in calendar.sessions_in_range(sessions[0], "2026-12-31")
    )
    position = {session: index for index, session in enumerate(extended)}
    for horizon in HORIZONS:
        expected_outcomes = frame["session"].map(
            lambda session, width=horizon: extended[position[session] + width]
        )
        expected_returns = (
            frame[f"outcome_adjusted_close_{horizon}d"] / frame["adjusted_close"] - 1.0
        )
        assert frame[f"outcome_session_{horizon}d"].equals(expected_outcomes)
        assert np.allclose(
            frame[f"forward_return_{horizon}d"], expected_returns, rtol=0.0, atol=1e-14
        )


def _validation_sessions(panel: ResearchPanel) -> tuple[date, ...]:
    return tuple(
        session
        for fold in purged_walk_forward(
            panel.development_sessions,
            horizon=60,
            folds=5,
            purge=60,
            embargo=20,
        )
        for session in fold.validation
    )


def _empty_existing(panel: ResearchPanel) -> ExistingFactorRegistryEvidence:
    validation = set(_validation_sessions(panel))
    keys = tuple(
        map(
            tuple,
            panel.features.loc[
                panel.features["session"].isin(validation), ["session", "ticker"]
            ].itertuples(index=False, name=None),
        )
    )
    return ExistingFactorRegistryEvidence.empty(keys)


def _trials(count: int = 3) -> TrialRegistryEvidence:
    return TrialRegistryEvidence.create(
        tuple(
            TrialEvidence.create(
                trial_id=f"trial-{index:03d}",
                oos_sharpe=(0.0 if count == 1 else -21.5 + 43.0 * (index - 1) / (count - 1)),
                evaluation_checksum=hashlib.sha256(f"evaluation-{index}".encode()).hexdigest(),
            )
            for index in range(1, count + 1)
        )
    )


def _metrics(
    panel: ResearchPanel,
    *,
    recipe: FactorRecipe | None = None,
    existing: ExistingFactorRegistryEvidence | None = None,
    trial_count: int = 3,
):
    return calculate_factor_metrics(
        recipe or _recipe(),
        panel,
        existing or _empty_existing(panel),
        _trials(trial_count),
        trial_count=trial_count,
    )


def _existing_registry(
    panel: ResearchPanel, values: pd.Series, *, direction: int = 1
) -> ExistingFactorRegistryEvidence:
    validation = set(_validation_sessions(panel))
    frame = panel.features[["session", "ticker"]].copy()
    frame["value"] = values.to_numpy()
    rows = tuple(
        frame.loc[frame["session"].isin(validation), ["session", "ticker", "value"]]
        .sort_values(["session", "ticker"], kind="stable")
        .itertuples(index=False, name=None)
    )
    factor = ExistingFactorEvidence.create(
        factor_version_id="factor-existing-v1", direction=direction, aligned_values=rows
    )
    return ExistingFactorRegistryEvidence.create(
        tuple((session, ticker) for session, ticker, _ in rows), (factor,)
    )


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
    frame = pd.read_parquet(FIXTURE)
    pd.testing.assert_frame_equal(frame, _generate_golden_fixture(), check_exact=True)
    _assert_fixture_derived_from_adjusted_prices(frame)
    return frame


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
    sessions = tuple(
        timestamp.date()
        for timestamp in xcals.get_calendar("XNYS").sessions_in_range("2020-01-02", "2022-01-03")[
            :120
        ]
    )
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
    first = _metrics(golden_panel)
    second = _metrics(golden_panel)

    assert first == second
    assert first.pearson_ic == pytest.approx(
        {
            1: 0.9489916106242435,
            5: 0.9305431219433413,
            20: 0.8613383438052915,
            60: 0.7487799260401071,
        }
    )
    assert first.rank_ic == pytest.approx(
        {
            1: 0.9240605390502722,
            5: 0.9049625938742982,
            20: 0.8380336296147386,
            60: 0.7385663617696473,
        }
    )
    assert first.icir == pytest.approx(
        {
            1: 273.2675443999131,
            5: 100.83500841056681,
            20: 27.021535466563208,
            60: 14.260539208466557,
        }
    )
    assert first.direction_hit_rate == pytest.approx({horizon: 1.0 for horizon in HORIZONS})
    assert first.quintile_spreads == pytest.approx(
        {
            1: 0.001306544897430664,
            5: 0.006415467855850625,
            20: 0.02381659784022182,
            60: 0.058689409724213965,
        }
    )
    assert first.quintile_fold_ratio == pytest.approx(1.0)
    assert first.neutralized_rank_ic == pytest.approx(0.6473054666073147)
    assert first.maximum_rank_correlation == pytest.approx(0.0)
    assert first.ablation_sharpe_gain is None
    assert first.turnover == pytest.approx(0.02158273381294964)
    assert first.coverage == pytest.approx(
        {
            "median": 1.0,
            "minimum_fold": 1.0,
            "price_market_sessions": 1288,
            "validation_sessions": 974,
        }
    )
    assert first.deflated_sharpe_probability == pytest.approx(0.9614034243575774)


def test_constant_and_one_sector_factors_fail_closed(golden_frame: pd.DataFrame) -> None:
    constant = golden_frame.copy()
    constant["signal"] = 1.0
    constant_panel = _panel_from_frame(constant)
    constant_metrics = _metrics(constant_panel, trial_count=1)
    assert constant_metrics.rank_ic[20] is None
    assert FactorJudge().evaluate(
        _recipe(), constant_panel, _empty_existing(constant_panel), trials=_trials(1), trial_count=1
    ).verdict in {
        "blocked",
        "failed",
    }

    one_sector = golden_frame.copy()
    one_sector["industry"] = "ONLY"
    sector_panel = _panel_from_frame(one_sector)
    sector_metrics = _metrics(sector_panel, trial_count=1)
    assert sector_metrics.neutralized_rank_ic is None


def test_insufficient_folds_and_reversed_horizons_fail_closed(golden_frame: pd.DataFrame) -> None:
    sessions = tuple(sorted(golden_frame["session"].unique()))[:260]
    short = golden_frame.loc[golden_frame["session"].isin(sessions)]
    short_panel = _panel_from_frame(short)
    with pytest.raises(ValueError, match="insufficient"):
        _metrics(short_panel, trial_count=1)

    nonfinite = short.copy()
    nonfinite["forward_return_20d"] = np.inf
    with pytest.raises(ValueError, match="Out of range|finite"):
        _panel_from_frame(nonfinite)

    reversed_frame = golden_frame.copy()
    reversed_frame["outcome_session_20d"] = reversed_frame["session"]
    with pytest.raises(ValueError, match="horizon|outcome"):
        reversed_panel = _panel_from_frame(reversed_frame)
        _metrics(reversed_panel, trial_count=1)


@pytest.mark.parametrize("trial_count", [0, -1, True, 1.0])
def test_trial_count_must_be_an_exact_positive_integer(
    golden_panel: ResearchPanel, trial_count: object
) -> None:
    with pytest.raises(ValueError, match="trial count"):
        calculate_factor_metrics(
            _recipe(),
            golden_panel,
            _empty_existing(golden_panel),
            _trials(1),
            trial_count=trial_count,  # type: ignore[arg-type]
        )


def test_more_trials_never_reduce_the_multiple_testing_penalty(
    golden_panel: ResearchPanel,
) -> None:
    one = _metrics(golden_panel, trial_count=1)
    many = _metrics(golden_panel, trial_count=100)
    assert many.deflated_sharpe_probability <= one.deflated_sharpe_probability


def test_correlation_branch_uses_strict_threshold_and_ablation_only_above_it(
    golden_panel: ResearchPanel,
) -> None:
    features = golden_panel.features
    index = pd.MultiIndex.from_frame(features[["session", "ticker"]])
    exactly_candidate = pd.Series(features["signal"].to_numpy(), index=index)
    registry = _existing_registry(golden_panel, exactly_candidate)
    metrics = calculate_factor_metrics(_recipe(), golden_panel, registry, _trials(2), trial_count=2)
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
        _recipe(), golden_panel, registry, trials=_trials(2), trial_count=2
    )
    assert evaluation.verdict == "failed"


def test_agent_readable_panel_cannot_execute_final_qualification(
    golden_frame: pd.DataFrame,
) -> None:
    sessions = tuple(sorted(golden_frame["session"].unique()))[:1348]
    agent = _panel_from_frame(
        golden_frame.loc[golden_frame["session"].isin(sessions)], agent_visible=True
    )

    evaluation = FactorJudge().evaluate(
        _recipe(), agent, _empty_existing(agent), trials=_trials(), trial_count=3
    )

    assert evaluation.verdict == "blocked"
    assert evaluation.metrics["minimum_rank_ic_20d"] is None
    assert evaluation.metrics["minimum_deflated_sharpe_probability"] is None


def test_judge_returns_canonical_evaluation_without_secret_or_order_side_effects(
    golden_panel: ResearchPanel,
) -> None:
    evaluation = FactorJudge().evaluate(
        _recipe(), golden_panel, _empty_existing(golden_panel), trials=_trials(), trial_count=3
    )

    assert evaluation.factor_version_id == canonical_factor_id(_recipe())
    assert evaluation.context_snapshot_id == golden_panel.context_snapshot_id
    assert evaluation.data_manifest_checksum == golden_panel.manifest_checksum
    assert evaluation.judge_policy_version == FACTOR_PROMOTION_V1.version
    last_outcome = golden_panel.forward_returns["outcome_session_60d"].dropna().max()
    assert evaluation.created_at == (
        xcals.get_calendar("XNYS")
        .session_close(pd.Timestamp(last_outcome))
        .to_pydatetime()
        .astimezone(UTC)
    )
    assert evaluation.verdict == "qualified"


def test_judge_rehashes_panel_coverage_and_outputs_instead_of_trusting_mutation(
    golden_frame: pd.DataFrame,
) -> None:
    stale_coverage = _panel_from_frame(golden_frame)
    object.__setattr__(stale_coverage, "coverage", _coverage(1))
    with pytest.raises(ValueError, match="coverage authority"):
        FactorJudge().evaluate(
            _recipe(),
            stale_coverage,
            _empty_existing(stale_coverage),
            trials=_trials(1),
            trial_count=1,
        )

    stale_output = _panel_from_frame(golden_frame)
    stale_output._features.loc[0, "signal"] = 999.0  # type: ignore[attr-defined]
    with pytest.raises(ValueError, match="output authority"):
        FactorJudge().evaluate(
            _recipe(), stale_output, _empty_existing(stale_output), trials=_trials(1), trial_count=1
        )


def test_walk_forward_requires_purge_at_least_horizon_and_exact_xnys_axis() -> None:
    calendar = xcals.get_calendar("XNYS")
    sessions = tuple(
        timestamp.date()
        for timestamp in calendar.sessions_in_range("2018-01-02", "2025-01-02")[:1200]
    )
    with pytest.raises(ValueError, match="purge.*horizon"):
        purged_walk_forward(sessions, horizon=60, folds=5, purge=59, embargo=20)
    with pytest.raises(ValueError, match="XNYS"):
        purged_walk_forward(
            sessions[:400] + sessions[401:], horizon=60, folds=5, purge=60, embargo=20
        )


def test_spearman_uses_average_ranks_while_quintiles_only_use_ticker_tie_break() -> None:
    session = date(2025, 1, 2)
    frame = pd.DataFrame(
        {
            "session": [session] * 6,
            "ticker": ["F", "A", "E", "B", "D", "C"],
            "factor_value": [2.0, 1.0, 2.0, 1.0, 2.0, 1.0],
            "forward_return_1d": [0.06, 0.01, 0.05, 0.02, 0.04, 0.03],
        }
    )
    permuted = frame.sample(frac=1.0, random_state=9).reset_index(drop=True)
    first = _session_statistic(frame, "forward_return_1d", rank=True)
    second = _session_statistic(permuted, "forward_return_1d", rank=True)
    expected = (
        frame["factor_value"]
        .rank(method="average")
        .corr(frame["forward_return_1d"].rank(method="average"))
    )
    assert expected == pytest.approx(0.87831006565368)
    assert first.iloc[0] == pytest.approx(expected)
    assert second.iloc[0] == pytest.approx(expected)
    first_quintile = _quintile_returns(frame, "forward_return_1d", 1)
    assert first_quintile.iloc[0] == pytest.approx(0.045)
    assert first_quintile.equals(_quintile_returns(permuted, "forward_return_1d", 1))


def test_typed_registries_reject_stale_checksums_incomplete_grid_and_duplicate_trials(
    golden_panel: ResearchPanel,
) -> None:
    empty = _empty_existing(golden_panel)
    rows = tuple((session, ticker, 1.0) for session, ticker in empty.full_key_grid)
    incomplete = ExistingFactorEvidence.create(
        factor_version_id="factor-existing-v1", direction=1, aligned_values=rows[:-1]
    )
    with pytest.raises(ValueError, match="complete OOS"):
        ExistingFactorRegistryEvidence.create(empty.full_key_grid, (incomplete,))
    with pytest.raises(ValueError, match="checksum"):
        replace(empty, registry_checksum="0" * 64)
    trial = _trials(1).trials[0]
    with pytest.raises(ValueError, match="unique"):
        TrialRegistryEvidence.create((trial, trial))


def test_metrics_use_only_canonical_validation_oos_and_holdout_is_separate(
    golden_frame: pd.DataFrame,
) -> None:
    panel = _panel_from_frame(golden_frame)
    changed = golden_frame.copy()
    changed.loc[changed["session"].isin(panel.holdout_sessions), "forward_return_20d"] *= -1.0
    changed_panel = _panel_from_frame(changed)
    first = calculate_factor_metrics(
        _recipe(), panel, _empty_existing(panel), _trials(), trial_count=3
    )
    second = calculate_factor_metrics(
        _recipe(), changed_panel, _empty_existing(changed_panel), _trials(), trial_count=3
    )
    assert first.rank_ic == second.rank_ic
    assert first.quintile_spreads == second.quintile_spreads
    assert first.holdout_metrics != second.holdout_metrics
    assert first.oos_sessions == _validation_sessions(panel)
    assert first.coverage["validation_sessions"] == len(first.oos_sessions)


def test_trial_count_cannot_understate_or_disagree_with_registry(
    golden_panel: ResearchPanel,
) -> None:
    with pytest.raises(ValueError, match="trial count.*registry"):
        calculate_factor_metrics(
            _recipe(), golden_panel, _empty_existing(golden_panel), _trials(3), trial_count=2
        )

    with pytest.raises(ValueError, match="typed registry"):
        calculate_factor_metrics(  # type: ignore[arg-type]
            _recipe(), golden_panel, {}, _trials(3), trial_count=3
        )


def test_dsr_matches_independent_published_formula_and_penalty_is_monotone() -> None:
    returns = pd.Series([0.010, -0.004, 0.008, 0.003, -0.002, 0.009, 0.001, 0.006])
    trials = TrialRegistryEvidence.create(
        tuple(
            TrialEvidence.create(
                trial_id=f"trial-{index}",
                oos_sharpe=value,
                evaluation_checksum=hashlib.sha256(f"evaluation-{index}".encode()).hexdigest(),
            )
            for index, value in enumerate((-0.2, 0.0, 0.25, 0.45), start=1)
        )
    )
    actual = _deflated_sharpe_probability(returns, horizon=20, trials=trials)
    usable = returns.astype(float)
    sr = usable.mean() / usable.std(ddof=1)
    trial_sigma = np.std([trial.oos_sharpe for trial in trials.trials], ddof=1) / np.sqrt(252 / 20)
    normal = __import__("statistics").NormalDist()
    expected_max = trial_sigma * (
        (1 - 0.5772156649015329) * normal.inv_cdf(1 - 1 / 4)
        + 0.5772156649015329 * normal.inv_cdf(1 - 1 / (4 * np.e))
    )
    denominator = np.sqrt(
        (1 - usable.skew() * sr + ((usable.kurt() + 2) / 4) * sr**2) / (len(usable) - 1)
    )
    expected = normal.cdf((sr - expected_max) / denominator)
    assert 0.90 < actual < 0.97
    assert actual == pytest.approx(expected)
    more = TrialRegistryEvidence.create(
        trials.trials
        + tuple(
            TrialEvidence.create(
                trial_id=f"extra-{index}",
                oos_sharpe=trial.oos_sharpe,
                evaluation_checksum=hashlib.sha256(f"extra-{index}".encode()).hexdigest(),
            )
            for index, trial in enumerate(trials.trials)
        )
    )
    assert _deflated_sharpe_probability(returns, horizon=20, trials=more) <= actual


def test_evaluation_binds_registry_and_holdout_evidence_and_uses_outcome_close(
    golden_panel: ResearchPanel,
) -> None:
    existing = _empty_existing(golden_panel)
    trials = _trials()
    evaluation = FactorJudge().evaluate(
        _recipe(), golden_panel, existing, trials=trials, trial_count=3
    )
    judge_evidence = evaluation.metrics["judge_evidence"]
    assert judge_evidence["existing_factor_registry_checksum"] == existing.registry_checksum
    assert judge_evidence["trial_registry_checksum"] == trials.registry_checksum
    assert judge_evidence["holdout"]["session_count"] == 252
    last_outcome = golden_panel.forward_returns["outcome_session_60d"].dropna().max()
    expected_close = (
        xcals.get_calendar("XNYS").session_close(pd.Timestamp(last_outcome)).to_pydatetime()
    )
    assert evaluation.created_at == expected_close
    assert judge_evidence["holdout"]["available_at"] == expected_close.isoformat()


def test_registry_identity_changes_evaluation_identity_and_cost_is_return_units(
    golden_panel: ResearchPanel,
) -> None:
    features = golden_panel.features
    values = pd.Series(features["signal"].to_numpy(), index=features.index)
    positive = _existing_registry(golden_panel, values, direction=1)
    negative = _existing_registry(golden_panel, values, direction=-1)
    trials = _trials(2)
    first = FactorJudge().evaluate(_recipe(), golden_panel, positive, trials=trials, trial_count=2)
    second = FactorJudge().evaluate(_recipe(), golden_panel, negative, trials=trials, trial_count=2)
    assert first.id != second.id
    assert first.checksum != second.checksum
    ablation = first.metrics["judge_evidence"]["ablation"]
    assert ablation["combined_cost"] == pytest.approx(
        ablation["combined_turnover"] * FACTOR_PROMOTION_V1.base_cost_bps / 10_000.0
    )
    assert ablation["combined_net_sharpe"] <= ablation["combined_gross_sharpe"]


def test_agent_registry_must_cover_exact_validation_grid(golden_frame: pd.DataFrame) -> None:
    sessions = tuple(sorted(golden_frame["session"].unique()))[:1348]
    agent = _panel_from_frame(
        golden_frame.loc[golden_frame["session"].isin(sessions)], agent_visible=True
    )
    with pytest.raises(ValueError, match="complete OOS"):
        FactorJudge().evaluate(
            _recipe(),
            agent,
            ExistingFactorRegistryEvidence.empty(()),
            trials=_trials(),
            trial_count=3,
        )


def test_focused_golden_runtime_is_bounded(golden_panel: ResearchPanel) -> None:
    import time

    _METRIC_CACHE.clear()
    started = time.perf_counter()
    calculate_factor_metrics(
        _recipe(), golden_panel, _empty_existing(golden_panel), _trials(), trial_count=3
    )
    assert time.perf_counter() - started < 20.0
