from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

import exchange_calendars as xcals
import numpy as np
import pandas as pd
import pytest
from sqlalchemy import text

import us_stock_quant.domain.factor_judge as factor_judge_module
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
    JudgeRegistrySnapshot,
    TrialEvidence,
    TrialRegistryEvidence,
    _deflated_sharpe_probability,
    _evaluation_evidence,
    _gate,
    _global_nonoverlap,
    _long_only_portfolio,
    _neutralized_rank_ic,
    _quintile_returns,
    _session_statistic,
    _trial_penalty,
    calculate_factor_metrics,
    evaluate_expression,
    purged_walk_forward,
    rank_ic_gate,
)
from us_stock_quant.domain.models import DataMode
from us_stock_quant.domain.research_protocol import (
    FACTOR_PROMOTION_V1,
    FactorRecipe,
    FactorSource,
    canonical_factor_id,
)
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    FactorEvaluationORM,
    FactorJudgeAttemptCompletionORM,
    FactorJudgeAttemptORM,
    QuantResearchRunORM,
    ResearchContextSnapshotORM,
)
from us_stock_quant.infrastructure.research_repositories import (
    FactorEvaluationRecord,
    FactorRepository,
    FactorVersionRecord,
    ResearchUnitOfWork,
)

FIXTURE = Path(__file__).parents[1] / "fixtures" / "factor_judge_panel.parquet"
FIXTURE_SHA256 = "62226096fa4793d970facec69c03fd8247caf99aef8c92f74a97e5096242f271"
HORIZONS = (1, 5, 20, 60)


def _plain_json(value: object) -> object:
    if isinstance(value, Mapping):
        return {key: _plain_json(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_plain_json(item) for item in value]
    return value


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
                sequence=index,
                oos_sharpe=(0.0 if count == 1 else -0.5 + (index - 1) / (count - 1)),
                evaluation_checksum=hashlib.sha256(f"evaluation-{index}".encode()).hexdigest(),
            )
            for index in range(1, count + 1)
        )
    )


def _snapshot(
    panel: ResearchPanel,
    *,
    existing: ExistingFactorRegistryEvidence | None = None,
    completed_trials: TrialRegistryEvidence | None = None,
    penalty_floor: float = 0.0,
    dispersion_floor: float = 0.0,
    attempt_id: str = "attempt-current",
) -> JudgeRegistrySnapshot:
    trials = completed_trials or _trials()
    return factor_judge_module._make_judge_registry_snapshot(
        context_snapshot_id=panel.context_snapshot_id,
        factor_version_id=panel.factor_version_id,
        existing_factors=existing or _empty_existing(panel),
        completed_trials=trials,
        current_attempt_id=attempt_id,
        current_attempt_sequence=len(trials.trials) + 1,
        penalty_floor=penalty_floor,
        dispersion_floor=dispersion_floor,
        data_manifest_checksum=panel.manifest_checksum,
        factor_recipe_checksum=panel.factor_version_id,
        context_checksum=str(panel.manifest.get("context_checksum", "b" * 64)),
        context_manifest_checksum=canonical_checksum(
            {"test_context_snapshot_id": panel.context_snapshot_id}
        ),
        authority_lineage_checksum=canonical_checksum(
            {"test_authority_context": panel.context_snapshot_id}
        ),
    )


class _EvidenceProvider(
    factor_judge_module.JudgeEvidenceProvider,
):
    def __init__(self, snapshot: JudgeRegistrySnapshot) -> None:
        self.snapshot = snapshot
        self.calls: list[tuple[str, str]] = []

    def load_snapshot(self, *, recipe: FactorRecipe, panel: ResearchPanel) -> JudgeRegistrySnapshot:
        self.calls.append((panel.context_snapshot_id, canonical_factor_id(recipe)))
        return self.snapshot

    def verify_snapshot(self, snapshot: JudgeRegistrySnapshot) -> None:
        if snapshot is not self.snapshot:
            raise ValueError("test Judge authority does not own snapshot")


class _CallableSnapshotProvider:
    def __init__(self, snapshot: JudgeRegistrySnapshot) -> None:
        self.snapshot = snapshot

    def load_snapshot(
        self, *, context_snapshot_id: str, factor_version_id: str
    ) -> JudgeRegistrySnapshot:
        return self.snapshot


def _judge(
    panel: ResearchPanel,
    *,
    existing: ExistingFactorRegistryEvidence | None = None,
    completed_trials: TrialRegistryEvidence | None = None,
    penalty_floor: float = 0.0,
    dispersion_floor: float = 0.0,
) -> FactorJudge:
    return FactorJudge(
        _EvidenceProvider(
            _snapshot(
                panel,
                existing=existing,
                completed_trials=completed_trials,
                penalty_floor=penalty_floor,
                dispersion_floor=dispersion_floor,
            )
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
        _snapshot(
            panel,
            existing=existing,
            completed_trials=_trials(trial_count),
        ),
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


def _factor_record(recipe: FactorRecipe) -> FactorVersionRecord:
    payload = recipe.to_json()
    return FactorVersionRecord(
        id=canonical_factor_id(recipe),
        name=recipe.name,
        family=recipe.family,
        source_dependencies_json=tuple(source.value for source in recipe.source_dependencies),
        expression_json=payload["expression"],  # type: ignore[arg-type]
        observation_policy_json=payload["observation_policy"],  # type: ignore[arg-type]
        expected_direction=recipe.expected_direction,
        primary_horizon=recipe.primary_horizon,
        code_checksum="a" * 64,
        parent_factor_version_id=recipe.parent_factor_version_id,
        created_by_run_id=None,
        created_at=datetime(2026, 8, 17, tzinfo=UTC),
    )


def _judge_database(tmp_path: Path) -> Database:
    database = Database.from_path(tmp_path / "judge.sqlite3")
    database.initialize()
    with database.session_factory() as session:
        session.add(
            QuantResearchRunORM(
                id="golden-run",
                mode="live",
                question="Judge authority integration",
                max_rounds=3,
                include_trading_reports=False,
                state="running",
                current_node="formalizing",
                completed_rounds=3,
                context_id="golden-context",
                campaign_id=None,
                stop_reason=None,
                error_json=None,
                report_json=None,
                created_at=datetime(2026, 8, 17, tzinfo=UTC),
                updated_at=datetime(2026, 8, 17, tzinfo=UTC),
            )
        )
        session.add(
            ResearchContextSnapshotORM(
                id="golden-context",
                run_id="golden-run",
                checksum="b" * 64,
                relative_path="contexts/golden.json",
                manifest_json={},
                created_at=datetime(2026, 8, 17, tzinfo=UTC),
            )
        )
        session.commit()
    return database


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
    # libm may differ by a few ULPs across arm64 macOS and x86_64 Linux.
    # The fixture bytes remain pinned above; this independently recomputes the
    # economic path with a tolerance far below any stored/accepted signal unit.
    pd.testing.assert_frame_equal(
        frame,
        _generate_golden_fixture(),
        check_exact=False,
        rtol=1e-12,
        atol=1e-12,
    )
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
        FactorJudge(_EvidenceProvider.__new__(_EvidenceProvider), policy=forged)


def test_judge_rejects_an_unsealed_callable_snapshot_provider(
    golden_panel: ResearchPanel,
) -> None:
    invalid = (
        _CallableSnapshotProvider(_snapshot(golden_panel)),
        _snapshot(golden_panel),
        {},
        1,
    )
    for provider in invalid:
        with pytest.raises(ValueError, match="repository-backed|authority"):
            FactorJudge(provider)  # type: ignore[arg-type]


def test_registry_snapshot_has_no_public_self_signing_factory() -> None:
    assert not hasattr(JudgeRegistrySnapshot, "create")
    assert not hasattr(factor_judge_module, "_TEST_JUDGE_PROVIDER_SEAL")
    assert not hasattr(factor_judge_module, "_testing_judge_registry_snapshot")


def test_judge_loads_authority_from_provider_and_request_cannot_supply_it(
    golden_panel: ResearchPanel,
) -> None:
    snapshot = _snapshot(golden_panel)
    provider = _EvidenceProvider(snapshot)
    judge = FactorJudge(provider)

    evaluation = judge.evaluate(_recipe(), golden_panel)

    assert provider.calls == [(golden_panel.context_snapshot_id, golden_panel.factor_version_id)]
    assert evaluation.metrics["judge_evidence"]["authority_snapshot_checksum"] == (
        snapshot.snapshot_checksum
    )
    with pytest.raises(TypeError):
        judge.evaluate(  # type: ignore[call-arg]
            _recipe(),
            golden_panel,
            _empty_existing(golden_panel),
            trials=_trials(),
            trial_count=3,
        )


def test_authority_snapshot_rejects_tamper_understatement_and_wrong_identity(
    golden_panel: ResearchPanel,
) -> None:
    snapshot = _snapshot(golden_panel)
    assert snapshot.initial_registry_checksum == canonical_checksum(
        {
            "existing_factor_registry_checksum": _empty_existing(golden_panel).registry_checksum,
            "completed_trial_registry_checksum": TrialRegistryEvidence.empty().registry_checksum,
        }
    )
    with pytest.raises(ValueError, match="snapshot checksum"):
        replace(snapshot, penalty_floor=1.0)
    with pytest.raises(ValueError, match="checksum"):
        replace(snapshot, completed_trials=_trials(2))
    with pytest.raises(ValueError, match="current attempt.*historical"):
        factor_judge_module._make_judge_registry_snapshot(
            context_snapshot_id=golden_panel.context_snapshot_id,
            factor_version_id=golden_panel.factor_version_id,
            existing_factors=_empty_existing(golden_panel),
            completed_trials=_trials(1),
            current_attempt_id="trial-001",
            current_attempt_sequence=2,
            penalty_floor=0.0,
            dispersion_floor=0.0,
        )
    first_attempt = _snapshot(
        golden_panel,
        completed_trials=TrialRegistryEvidence.empty(),
        attempt_id="attempt-1",
    )
    assert first_attempt.current_attempt_sequence == 1
    assert first_attempt.completed_trials.trials == ()
    assert not hasattr(first_attempt, "current_evaluation_checksum")

    wrong = factor_judge_module._make_judge_registry_snapshot(
        context_snapshot_id="different-context",
        factor_version_id=golden_panel.factor_version_id,
        existing_factors=_empty_existing(golden_panel),
        completed_trials=_trials(),
        current_attempt_id="attempt-current",
        current_attempt_sequence=4,
        penalty_floor=0.0,
        dispersion_floor=0.0,
    )
    with pytest.raises(ValueError, match="context|identity"):
        FactorJudge(_EvidenceProvider(wrong)).evaluate(_recipe(), golden_panel)


def test_repository_provider_roundtrip_preserves_history_floors_and_restart_safety(
    golden_frame: pd.DataFrame,
    tmp_path: Path,
) -> None:
    database = _judge_database(tmp_path)
    first_recipe = _recipe()
    first_panel = _panel_from_frame(golden_frame, recipe=first_recipe)
    with ResearchUnitOfWork(database) as unit:
        unit.factors.add_version(_factor_record(first_recipe))
        unit.commit()
    with ResearchUnitOfWork(database) as unit:
        provider = unit.factors.judge_evidence_provider()
        first = FactorJudge(provider).evaluate(first_recipe, first_panel)
        unit.factors.add_evaluation(FactorEvaluationRecord.from_domain(first))
        unit.factors.add_evaluation(FactorEvaluationRecord.from_domain(first))
        unit.commit()

    with ResearchUnitOfWork(database) as unit:
        stored = unit.factors.get_evaluation(first.id)
        assert stored is not None
        assert (
            FactorJudge(unit.factors.judge_evidence_provider()).evaluate(first_recipe, first_panel)
            == first
        )

    second_recipe = _recipe(
        name="Golden signal second",
        expression={
            "operator": "negate",
            "input": {"operator": "column", "name": "signal"},
        },
    )
    second_panel = _panel_from_frame(golden_frame, recipe=second_recipe)
    with ResearchUnitOfWork(database) as unit:
        unit.factors.add_version(_factor_record(second_recipe))
        unit.commit()
    with ResearchUnitOfWork(database) as unit:
        second = FactorJudge(unit.factors.judge_evidence_provider()).evaluate(
            second_recipe, second_panel
        )
        unit.factors.add_evaluation(FactorEvaluationRecord.from_domain(second))
        unit.commit()

    first_evidence = first.metrics["judge_evidence"]
    second_evidence = second.metrics["judge_evidence"]
    assert first.id == first_evidence["current_attempt_id"]
    assert second.id == second_evidence["current_attempt_id"]
    assert first_evidence["current_attempt_sequence"] == 1
    assert second_evidence["current_attempt_sequence"] == 2
    assert (
        second_evidence["completed_trial_registry_checksum"]
        != (first_evidence["completed_trial_registry_checksum"])
    )
    assert (
        second_evidence["existing_factor_registry_checksum"]
        != (first_evidence["existing_factor_registry_checksum"])
    )
    assert second_evidence["penalty_floor"] >= first_evidence["penalty_floor"]
    assert second_evidence["dispersion_floor"] >= first_evidence["dispersion_floor"]

    abandoned_recipe = _recipe(name="Abandoned attempt")
    abandoned_panel = _panel_from_frame(golden_frame, recipe=abandoned_recipe)
    with ResearchUnitOfWork(database) as unit:
        unit.factors.add_version(_factor_record(abandoned_recipe))
        unit.commit()
    with ResearchUnitOfWork(database) as unit:
        abandoned = FactorJudge(unit.factors.judge_evidence_provider()).evaluate(
            abandoned_recipe, abandoned_panel
        )
        abandoned_judge_evidence = dict(abandoned.metrics["judge_evidence"])
        abandoned_judge_evidence.update(
            {
                "authority_snapshot_checksum": "f" * 64,
                "current_attempt_sequence": 1,
                "completed_trial_registry_checksum": (
                    TrialRegistryEvidence.empty().registry_checksum
                ),
                "penalty_floor": 0.0,
                "dispersion_floor": 0.25,
            }
        )
        forged = FactorEvaluationRecord.from_domain(
            type(abandoned).create(
                recipe=abandoned_recipe,
                id=abandoned.id,
                factor_version_id=abandoned.factor_version_id,
                context_snapshot_id=abandoned.context_snapshot_id,
                data_manifest_checksum=abandoned.data_manifest_checksum,
                judge_policy_version=abandoned.judge_policy_version,
                metrics={**abandoned.metrics, "judge_evidence": abandoned_judge_evidence},
                gates=abandoned.gates,
                artifacts=abandoned.artifacts,
                verdict=abandoned.verdict,
                created_at=abandoned.created_at,
            )
        )
        with pytest.raises(ValueError, match="lineage|authority|historical|deterministic"):
            unit.factors.add_evaluation(forged)
        assert abandoned.metrics["judge_evidence"]["current_attempt_sequence"] == 3
        assert abandoned.metrics["judge_evidence"]["dispersion_floor"] > 0
        unit.commit()
    with ResearchUnitOfWork(database) as unit:
        unit.factors.add_evaluation(FactorEvaluationRecord.from_domain(abandoned))
        unit.commit()
    with ResearchUnitOfWork(database) as unit:
        assert unit.factors.get_evaluation(abandoned.id) == FactorEvaluationRecord.from_domain(
            abandoned
        )


def test_repository_allows_only_one_open_attempt_per_context_under_concurrency(
    golden_frame: pd.DataFrame,
    tmp_path: Path,
) -> None:
    database = _judge_database(tmp_path)
    first_recipe = _recipe(name="Concurrent factor A")
    second_recipe = _recipe(name="Concurrent factor B")
    with ResearchUnitOfWork(database) as unit:
        unit.factors.add_version(_factor_record(first_recipe))
        unit.factors.add_version(_factor_record(second_recipe))
        unit.commit()

    def reserve(recipe: FactorRecipe) -> JudgeRegistrySnapshot:
        with ResearchUnitOfWork(database) as unit:
            return unit.factors.judge_evidence_provider().load_snapshot(
                recipe=recipe,
                panel=_panel_from_frame(golden_frame, recipe=recipe),
            )

    with ThreadPoolExecutor(max_workers=2) as executor:
        first_future = executor.submit(reserve, first_recipe)
        second_future = executor.submit(reserve, second_recipe)
        outcomes: list[JudgeRegistrySnapshot | Exception] = []
        for future in (first_future, second_future):
            try:
                outcomes.append(future.result())
            except Exception as error:  # noqa: BLE001 - assert the concurrent loser below
                outcomes.append(error)

    reservations = [item for item in outcomes if isinstance(item, JudgeRegistrySnapshot)]
    failures = [item for item in outcomes if isinstance(item, Exception)]
    assert len(reservations) == 1
    assert reservations[0].current_attempt_sequence == 1
    assert len(failures) == 1
    assert "open Judge attempt" in str(failures[0])
    with database.session_factory() as session:
        assert session.execute(text("SELECT COUNT(*) FROM factor_judge_attempts")).scalar_one() == 1


def test_open_reservation_restarts_exactly_and_blocks_a_different_candidate_until_completion(
    golden_frame: pd.DataFrame,
    tmp_path: Path,
) -> None:
    database = _judge_database(tmp_path)
    first_recipe = _recipe(name="Crash before completion")
    second_recipe = _recipe(name="After restart")
    with ResearchUnitOfWork(database) as unit:
        unit.factors.add_version(_factor_record(first_recipe))
        unit.factors.add_version(_factor_record(second_recipe))
        unit.commit()

    with ResearchUnitOfWork(database) as unit:
        first = unit.factors.judge_evidence_provider().load_snapshot(
            recipe=first_recipe,
            panel=_panel_from_frame(golden_frame, recipe=first_recipe),
        )
        unit.rollback()

    restarted = Database.from_path(tmp_path / "judge.sqlite3")
    restarted.initialize()
    with ResearchUnitOfWork(restarted) as unit:
        retry = unit.factors.judge_evidence_provider().load_snapshot(
            recipe=first_recipe,
            panel=_panel_from_frame(golden_frame, recipe=first_recipe),
        )
        assert retry == first
        with pytest.raises(ValueError, match="open Judge attempt"):
            unit.factors.judge_evidence_provider().load_snapshot(
                recipe=second_recipe,
                panel=_panel_from_frame(golden_frame, recipe=second_recipe),
            )

    with ResearchUnitOfWork(restarted) as unit:
        completed = FactorJudge(unit.factors.judge_evidence_provider()).evaluate(
            first_recipe,
            _panel_from_frame(golden_frame, recipe=first_recipe),
        )
        assert completed.id == first.current_attempt_id
        unit.factors.add_evaluation(FactorEvaluationRecord.from_domain(completed))
        unit.commit()

    with ResearchUnitOfWork(restarted) as unit:
        second = unit.factors.judge_evidence_provider().load_snapshot(
            recipe=second_recipe,
            panel=_panel_from_frame(golden_frame, recipe=second_recipe),
        )

    assert first.current_attempt_sequence == 1
    assert second.current_attempt_sequence == 2
    assert first.current_attempt_id != second.current_attempt_id


def test_completed_evaluation_remains_valid_after_a_later_completion(
    golden_frame: pd.DataFrame,
    tmp_path: Path,
) -> None:
    database = _judge_database(tmp_path)
    first_recipe = _recipe(name="Stable old read A")
    second_recipe = _recipe(name="Stable old read B")
    first_panel = _panel_from_frame(golden_frame, recipe=first_recipe)
    second_panel = _panel_from_frame(golden_frame, recipe=second_recipe)
    with ResearchUnitOfWork(database) as unit:
        unit.factors.add_version(_factor_record(first_recipe))
        unit.factors.add_version(_factor_record(second_recipe))
        unit.commit()
    with ResearchUnitOfWork(database) as unit:
        first = FactorJudge(unit.factors.judge_evidence_provider()).evaluate(
            first_recipe, first_panel
        )
        unit.factors.add_evaluation(FactorEvaluationRecord.from_domain(first))
        unit.commit()
    with ResearchUnitOfWork(database) as unit:
        before = unit.factors.get_evaluation(first.id)
        second = FactorJudge(unit.factors.judge_evidence_provider()).evaluate(
            second_recipe, second_panel
        )
        unit.factors.add_evaluation(FactorEvaluationRecord.from_domain(second))
        unit.commit()
    with ResearchUnitOfWork(database) as unit:
        assert unit.factors.get_evaluation(first.id) == before


def test_null_sharpe_attempts_cannot_reset_the_fixed_monotone_dsr_penalty(
    golden_frame: pd.DataFrame,
    tmp_path: Path,
) -> None:
    database = _judge_database(tmp_path)
    null_frame = golden_frame.assign(signal=1.0)
    recipes = tuple(_recipe(name=f"Null Sharpe {index}") for index in range(1, 4))
    with ResearchUnitOfWork(database) as unit:
        for recipe in recipes:
            unit.factors.add_version(_factor_record(recipe))
        unit.commit()

    penalties: list[float] = []
    for recipe in recipes[:2]:
        restarted = Database.from_path(tmp_path / "judge.sqlite3")
        restarted.initialize()
        with ResearchUnitOfWork(restarted) as unit:
            evaluation = FactorJudge(unit.factors.judge_evidence_provider()).evaluate(
                recipe, _panel_from_frame(null_frame, recipe=recipe)
            )
            evidence = evaluation.metrics["judge_evidence"]
            assert evidence["observed_oos_sharpe"] is None
            assert evidence["policy_dispersion_floor"] == 0.25
            assert evidence["policy_penalty_floor"] == 0.10
            penalties.append(float(evidence["penalty_floor"]))
            unit.factors.add_evaluation(FactorEvaluationRecord.from_domain(evaluation))
            unit.commit()

    restarted = Database.from_path(tmp_path / "judge.sqlite3")
    restarted.initialize()
    with ResearchUnitOfWork(restarted) as unit:
        snapshot = unit.factors.judge_evidence_provider().load_snapshot(
            recipe=recipes[2], panel=_panel_from_frame(golden_frame, recipe=recipes[2])
        )

    assert snapshot.current_attempt_sequence == 3
    assert len(snapshot.completed_trials.trials) == 2
    assert all(trial.oos_sharpe is None for trial in snapshot.completed_trials.trials)
    assert penalties[0] == 0.0
    assert penalties[1] > 0.0
    assert snapshot.penalty_floor >= penalties[1]
    assert snapshot.dispersion_floor >= 0.25


def test_attempt_lineage_walk_is_topological_and_linear_for_one_hundred_attempts() -> None:
    rows = tuple(SimpleNamespace(id=f"attempt-{index}", sequence=index) for index in range(1, 101))
    calls: list[tuple[int | None, int]] = []

    result = FactorRepository._walk_judge_attempt_lineage(
        rows,
        lambda previous, current: (
            calls.append((None if previous is None else previous.sequence, current.sequence))
            or current.sequence
        ),
    )

    assert len(calls) == 100
    assert calls == [(None, 1), *((index - 1, index) for index in range(2, 101))]
    assert result["attempt-100"] == 100


def test_repository_recomputes_exact_judge_output_before_completion(
    golden_frame: pd.DataFrame,
    tmp_path: Path,
) -> None:
    database = _judge_database(tmp_path)
    recipe = _recipe(name="Forged evaluation")
    panel = _panel_from_frame(golden_frame, recipe=recipe)
    with ResearchUnitOfWork(database) as unit:
        unit.factors.add_version(_factor_record(recipe))
        unit.commit()
    with ResearchUnitOfWork(database) as unit:
        evaluation = FactorJudge(unit.factors.judge_evidence_provider()).evaluate(recipe, panel)
        metrics = dict(evaluation.metrics)
        forged_actual = float(metrics["minimum_rank_ic_20d"]) + 0.001
        metrics["minimum_rank_ic_20d"] = forged_actual
        gates = tuple(
            _gate(gate.code, forged_actual) if gate.code == "minimum_rank_ic_20d" else gate
            for gate in evaluation.gates
        )
        forged = type(evaluation).create(
            recipe=recipe,
            id=evaluation.id,
            factor_version_id=evaluation.factor_version_id,
            context_snapshot_id=evaluation.context_snapshot_id,
            data_manifest_checksum=evaluation.data_manifest_checksum,
            judge_policy_version=evaluation.judge_policy_version,
            metrics=metrics,
            gates=gates,
            artifacts=evaluation.artifacts,
            verdict=evaluation.verdict,
            created_at=evaluation.created_at,
        )
        with pytest.raises(ValueError, match="deterministic|completion|authority"):
            unit.factors.add_evaluation(FactorEvaluationRecord.from_domain(forged))


def test_exact_completion_is_idempotent_but_conflicting_retry_fails_closed(
    golden_frame: pd.DataFrame,
    tmp_path: Path,
) -> None:
    database = _judge_database(tmp_path)
    recipe = _recipe(name="Idempotent completion")
    panel = _panel_from_frame(golden_frame, recipe=recipe)
    with ResearchUnitOfWork(database) as unit:
        unit.factors.add_version(_factor_record(recipe))
        unit.commit()
    with ResearchUnitOfWork(database) as unit:
        first = FactorJudge(unit.factors.judge_evidence_provider()).evaluate(recipe, panel)
        unit.factors.add_evaluation(FactorEvaluationRecord.from_domain(first))
        unit.commit()

    with ResearchUnitOfWork(database) as unit:
        retry = FactorJudge(unit.factors.judge_evidence_provider()).evaluate(recipe, panel)
        assert retry == first
        unit.factors.add_evaluation(FactorEvaluationRecord.from_domain(retry))
        unit.commit()

    changed_metrics = dict(first.metrics)
    changed_actual = float(changed_metrics["minimum_rank_ic_20d"]) + 0.001
    changed_metrics["minimum_rank_ic_20d"] = changed_actual
    changed_gates = tuple(
        _gate(gate.code, changed_actual) if gate.code == "minimum_rank_ic_20d" else gate
        for gate in first.gates
    )
    conflict = type(first).create(
        recipe=recipe,
        id=first.id,
        factor_version_id=first.factor_version_id,
        context_snapshot_id=first.context_snapshot_id,
        data_manifest_checksum=first.data_manifest_checksum,
        judge_policy_version=first.judge_policy_version,
        metrics=changed_metrics,
        gates=changed_gates,
        artifacts=first.artifacts,
        verdict=first.verdict,
        created_at=first.created_at,
    )
    with (
        ResearchUnitOfWork(database) as unit,
        pytest.raises(ValueError, match="conflict|deterministic|completion"),
    ):
        unit.factors.add_evaluation(FactorEvaluationRecord.from_domain(conflict))


def test_restart_rejects_a_canonical_self_signed_evaluation_row_after_tamper(
    golden_frame: pd.DataFrame,
    tmp_path: Path,
) -> None:
    database = _judge_database(tmp_path)
    recipe = _recipe(name="Restart tamper")
    panel = _panel_from_frame(golden_frame, recipe=recipe)
    with ResearchUnitOfWork(database) as unit:
        unit.factors.add_version(_factor_record(recipe))
        unit.commit()
    with ResearchUnitOfWork(database) as unit:
        evaluation = FactorJudge(unit.factors.judge_evidence_provider()).evaluate(recipe, panel)
        unit.factors.add_evaluation(FactorEvaluationRecord.from_domain(evaluation))
        unit.commit()

    metrics = dict(evaluation.metrics)
    changed_actual = float(metrics["minimum_rank_ic_20d"]) + 0.001
    metrics["minimum_rank_ic_20d"] = changed_actual
    gates = tuple(
        _gate(gate.code, changed_actual) if gate.code == "minimum_rank_ic_20d" else gate
        for gate in evaluation.gates
    )
    forged = type(evaluation).create(
        recipe=recipe,
        id=evaluation.id,
        factor_version_id=evaluation.factor_version_id,
        context_snapshot_id=evaluation.context_snapshot_id,
        data_manifest_checksum=evaluation.data_manifest_checksum,
        judge_policy_version=evaluation.judge_policy_version,
        metrics=metrics,
        gates=gates,
        artifacts=evaluation.artifacts,
        verdict=evaluation.verdict,
        created_at=evaluation.created_at,
    )
    forged_record = FactorEvaluationRecord.from_domain(forged)
    with database.session_factory() as session:
        session.execute(text("DROP TRIGGER trg_factor_evaluations_update_immutable"))
        session.execute(text("DROP TRIGGER trg_factor_judge_attempt_completions_update_immutable"))
        row = session.get(FactorEvaluationORM, evaluation.id)
        attempt = session.get(FactorJudgeAttemptORM, evaluation.id)
        completion = session.get(FactorJudgeAttemptCompletionORM, evaluation.id)
        assert row is not None
        assert attempt is not None
        assert completion is not None
        forged_metrics = _plain_json(forged_record.metrics_json)
        forged_gates = _plain_json(forged_record.gates_json)
        assert isinstance(forged_metrics, dict)
        assert isinstance(forged_gates, list)
        row.metrics_json = forged_metrics
        row.gates_json = forged_gates
        row.checksum = forged.checksum
        metrics_checksum = canonical_checksum(forged_metrics)
        gates_checksum = canonical_checksum(forged_gates)
        completion.evaluation_checksum = forged.checksum
        completion.metrics_checksum = metrics_checksum
        completion.gates_checksum = gates_checksum
        completion.completion_checksum = canonical_checksum(
            {
                "attempt_id": completion.attempt_id,
                "reservation_checksum": attempt.reservation_checksum,
                "evaluation_id": completion.evaluation_id,
                "evaluation_checksum": forged.checksum,
                "observed_oos_sharpe": completion.observed_oos_sharpe,
                "metrics_checksum": metrics_checksum,
                "gates_checksum": gates_checksum,
                "holdout_checksum": completion.holdout_checksum,
                "factor_values_checksum": completion.factor_values_checksum,
                "completed_at": forged.created_at,
            }
        )
        session.commit()

    restarted = Database.from_path(tmp_path / "judge.sqlite3")
    with (
        ResearchUnitOfWork(restarted) as unit,
        pytest.raises(ValueError, match="deterministic Judge output"),
    ):
        unit.factors.get_evaluation(evaluation.id)


def test_test_fake_can_evaluate_but_cannot_persist_as_production_authority(
    golden_frame: pd.DataFrame,
    tmp_path: Path,
) -> None:
    database = _judge_database(tmp_path)
    recipe = _recipe(name="Test fake cannot persist")
    panel = _panel_from_frame(golden_frame, recipe=recipe)
    with ResearchUnitOfWork(database) as unit:
        unit.factors.add_version(_factor_record(recipe))
        unit.commit()
    fake_evaluation = FactorJudge(_EvidenceProvider(_snapshot(panel))).evaluate(recipe, panel)

    with (
        ResearchUnitOfWork(database) as unit,
        pytest.raises(ValueError, match="repository-issued|authority"),
    ):
        unit.factors.add_evaluation(FactorEvaluationRecord.from_domain(fake_evaluation))


def test_failed_attempt_counts_as_trial_but_not_as_existing_factor(
    golden_frame: pd.DataFrame,
    tmp_path: Path,
) -> None:
    database = _judge_database(tmp_path)
    failed_recipe = _recipe(name="Failed holdout")
    base = _panel_from_frame(golden_frame, recipe=failed_recipe)
    hostile = golden_frame.copy()
    hostile.loc[hostile["session"].isin(base.holdout_sessions), "forward_return_20d"] *= -1.0
    failed_panel = _panel_from_frame(hostile, recipe=failed_recipe)
    next_recipe = _recipe(name="Next candidate")
    with ResearchUnitOfWork(database) as unit:
        unit.factors.add_version(_factor_record(failed_recipe))
        unit.factors.add_version(_factor_record(next_recipe))
        unit.commit()
    with ResearchUnitOfWork(database) as unit:
        failed = FactorJudge(unit.factors.judge_evidence_provider()).evaluate(
            failed_recipe, failed_panel
        )
        assert failed.verdict == "failed"
        unit.factors.add_evaluation(FactorEvaluationRecord.from_domain(failed))
        unit.commit()

    with ResearchUnitOfWork(database) as unit:
        snapshot = unit.factors.judge_evidence_provider().load_snapshot(
            recipe=next_recipe,
            panel=_panel_from_frame(golden_frame, recipe=next_recipe),
        )

    assert snapshot.current_attempt_sequence == 2
    assert len(snapshot.completed_trials.trials) == 1
    assert snapshot.existing_factors.factors == ()


def test_qualified_cross_source_factor_values_round_trip_without_current_feature_columns(
    golden_frame: pd.DataFrame,
    tmp_path: Path,
) -> None:
    database = _judge_database(tmp_path)
    legacy_recipe = _recipe(
        name="Legacy SEC market factor",
        source_dependencies=(FactorSource.SEC, FactorSource.MARKET),
        expression={"operator": "column", "name": "legacy_signal"},
    )
    legacy_panel = _panel_from_frame(golden_frame, recipe=legacy_recipe)
    legacy_features = legacy_panel.features.rename(columns={"signal": "legacy_signal"})
    legacy_coverage = replace(
        legacy_panel.coverage,
        applicable_sources=(FactorSource.MARKET.value, FactorSource.SEC.value),
        sec_quarters=12,
        source_qualified={FactorSource.MARKET.value: True, FactorSource.SEC.value: True},
        missing_by_feature={"legacy_signal": 0.0},
    )
    legacy_manifest = dict(legacy_panel.manifest)
    legacy_manifest["coverage"] = _coverage_json(legacy_coverage)
    legacy_manifest["outputs"] = {
        **legacy_manifest["outputs"],  # type: ignore[dict-item]
        "features": {
            "sha256": _frame_checksum(legacy_features),
            "schema": _frame_schema(legacy_features),
        },
    }
    legacy_panel = ResearchPanel(
        factor_version_id=legacy_panel.factor_version_id,
        context_snapshot_id=legacy_panel.context_snapshot_id,
        features=legacy_features,
        forward_returns=legacy_panel.forward_returns,
        universe=legacy_panel.universe,
        coverage=legacy_coverage,
        manifest_checksum=canonical_checksum(legacy_manifest),
        development_sessions=legacy_panel.development_sessions,
        holdout_sessions=legacy_panel.holdout_sessions,
        manifest=legacy_manifest,
    )
    current_recipe = _recipe(name="Current price factor")
    current_panel = _panel_from_frame(golden_frame, recipe=current_recipe)
    with ResearchUnitOfWork(database) as unit:
        unit.factors.add_version(_factor_record(legacy_recipe))
        unit.factors.add_version(_factor_record(current_recipe))
        unit.commit()
    with ResearchUnitOfWork(database) as unit:
        legacy = FactorJudge(unit.factors.judge_evidence_provider()).evaluate(
            legacy_recipe, legacy_panel
        )
        assert legacy.verdict == "qualified"
        unit.factors.add_evaluation(FactorEvaluationRecord.from_domain(legacy))
        unit.commit()

    with ResearchUnitOfWork(database) as unit:
        snapshot = unit.factors.judge_evidence_provider().load_snapshot(
            recipe=current_recipe,
            panel=current_panel,
        )

    assert tuple(item.factor_version_id for item in snapshot.existing_factors.factors) == (
        canonical_factor_id(legacy_recipe),
    )
    assert snapshot.existing_factors.factors[0].aligned_values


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
    assert set(splits[0].embargoed) <= set(splits[2].train)


def test_global_nonoverlap_never_resets_at_a_fold_boundary() -> None:
    sessions = tuple(
        timestamp.date()
        for timestamp in xcals.get_calendar("XNYS").sessions_in_range("2025-01-02", "2025-04-30")[
            :70
        ]
    )
    starts = (sessions[0], sessions[10], sessions[20], sessions[25], sessions[40])
    series = pd.Series(range(len(starts)), index=starts, dtype=float)
    returns = pd.DataFrame(
        {
            "session": starts,
            "outcome_session_20d": tuple(sessions[sessions.index(item) + 20] for item in starts),
        }
    )

    selected = _global_nonoverlap(series, 20, returns)

    assert tuple(selected.index) == (sessions[0], sessions[20], sessions[40])


def test_long_only_ablation_uses_top_book_returns_and_full_book_turnover() -> None:
    sessions = (date(2025, 1, 2), date(2025, 1, 30), date(2025, 2, 28))
    outcomes = (date(2025, 1, 30), date(2025, 2, 28), date(2025, 3, 28))
    rows: list[dict[str, object]] = []
    for session_index, (session, outcome) in enumerate(zip(sessions, outcomes, strict=True)):
        for ticker_index in range(10):
            score = float(ticker_index if session_index < 2 else 9 - ticker_index)
            rows.append(
                {
                    "session": session,
                    "ticker": f"T{ticker_index}",
                    "score": score,
                    "forward_return_20d": -0.05 + ticker_index * 0.01,
                    "outcome_session_20d": outcome,
                }
            )
    frame = pd.DataFrame(rows)

    gross, turnover = _long_only_portfolio(
        frame, "score", "forward_return_20d", "outcome_session_20d"
    )

    assert gross.iloc[0] == pytest.approx(0.035)
    assert turnover.tolist() == pytest.approx([1.0, 1 / 414, 1.0])


def test_long_only_ablation_liquidates_and_reenters_across_a_cohort_gap() -> None:
    sessions = (date(2025, 1, 2), date(2025, 2, 3))
    outcomes = (date(2025, 1, 30), date(2025, 3, 3))
    frame = pd.DataFrame(
        [
            {
                "session": session,
                "ticker": f"T{ticker}",
                "score": float(ticker),
                "forward_return_20d": ticker / 100,
                "outcome_session_20d": outcome,
            }
            for session, outcome in zip(sessions, outcomes, strict=True)
            for ticker in range(10)
        ]
    )

    _, turnover = _long_only_portfolio(frame, "score", "forward_return_20d", "outcome_session_20d")

    assert turnover.tolist() == pytest.approx([2.0, 1.0])


def test_ablation_baseline_and_combined_share_one_investable_universe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sessions = (date(2025, 1, 2), date(2025, 1, 30))
    rows = [
        {
            "session": session,
            "ticker": f"T{ticker}",
            "factor_value": np.nan if session == sessions[0] and ticker == 9 else float(ticker),
            "forward_return_20d": ticker / 100,
            "outcome_session_20d": date(2025, 1, 30)
            if session == sessions[0]
            else date(2025, 2, 28),
        }
        for session in sessions
        for ticker in range(10)
    ]
    values = pd.DataFrame(rows)
    aligned_values = tuple(
        (row["session"], row["ticker"], float(9 - int(str(row["ticker"])[1:]))) for row in rows
    )
    evidence = ExistingFactorEvidence.create(
        factor_version_id="existing-1", direction=1, aligned_values=aligned_values
    )
    existing = pd.DataFrame(aligned_values, columns=("session", "ticker", "existing_value"))
    observed_keys: list[tuple[tuple[date, str], ...]] = []
    original = factor_judge_module._long_only_portfolio

    def capture(
        frame: pd.DataFrame,
        score_column: str,
        return_column: str,
        outcome_column: str,
    ) -> tuple[pd.Series, pd.Series]:
        usable = frame.dropna(subset=[score_column, return_column])
        observed_keys.append(
            tuple(usable[["session", "ticker"]].itertuples(index=False, name=None))
        )
        return original(frame, score_column, return_column, outcome_column)

    monkeypatch.setattr(factor_judge_module, "_long_only_portfolio", capture)
    factor_judge_module._ablation_gain(values, [(evidence, existing)], 20, 1)

    assert observed_keys[0] == observed_keys[1]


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
            60: 13.047246017363658,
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
    assert first.deflated_sharpe_probability == pytest.approx(1.0)


def test_constant_and_one_sector_factors_fail_closed(golden_frame: pd.DataFrame) -> None:
    constant = golden_frame.copy()
    constant["signal"] = 1.0
    constant_panel = _panel_from_frame(constant)
    constant_metrics = _metrics(constant_panel, trial_count=1)
    assert constant_metrics.rank_ic[20] is None
    assert _judge(constant_panel, completed_trials=_trials(1)).evaluate(
        _recipe(), constant_panel
    ).verdict in {
        "blocked",
        "failed",
    }

    one_sector = golden_frame.copy()
    one_sector["industry"] = "ONLY"
    sector_panel = _panel_from_frame(one_sector)
    sector_metrics = _metrics(sector_panel, trial_count=1)
    assert sector_metrics.neutralized_rank_ic is None


def test_neutralization_fails_closed_below_minimum_exposure_coverage() -> None:
    tickers = [f"T{index:02d}" for index in range(10)]
    frame = pd.DataFrame(
        {
            "session": [date(2026, 8, 17)] * 10,
            "ticker": tickers,
            "factor_value": [0.3, 1.2, -0.4, 2.1, 0.8, -1.0, 1.7, -0.2, 0.5, 2.8],
            "forward_return_20d": [
                0.01,
                0.03,
                -0.02,
                0.05,
                0.02,
                -0.03,
                0.04,
                -0.01,
                0.015,
                0.06,
            ],
            "sector": ["Technology"] * 5 + ["Industrials"] * 5,
            "market_cap": [
                math.nan,
                math.nan,
                math.nan,
                1.4e9,
                2.0e9,
                2.8e9,
                3.9e9,
                5.1e9,
                7.4e9,
                9.0e9,
            ],
            "beta_252d": [0.8, 1.1, 0.7, 1.3, 0.9, 1.5, 0.6, 1.0, 1.4, 1.2],
        }
    )

    assert _neutralized_rank_ic(frame, 20) is None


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


@pytest.mark.parametrize("sequence", [0, -1, True, 1.0])
def test_current_attempt_sequence_must_be_exact_and_repository_issued(
    golden_panel: ResearchPanel, sequence: object
) -> None:
    with pytest.raises(ValueError, match="sequence"):
        factor_judge_module._make_judge_registry_snapshot(
            context_snapshot_id=golden_panel.context_snapshot_id,
            factor_version_id=golden_panel.factor_version_id,
            existing_factors=_empty_existing(golden_panel),
            completed_trials=TrialRegistryEvidence.empty(),
            current_attempt_id="attempt-1",
            current_attempt_sequence=sequence,  # type: ignore[arg-type]
            penalty_floor=0.0,
            dispersion_floor=0.0,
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
    metrics = calculate_factor_metrics(
        _recipe(),
        golden_panel,
        _snapshot(golden_panel, existing=registry, completed_trials=_trials(2)),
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

    evaluation = _judge(golden_panel, existing=registry, completed_trials=_trials(2)).evaluate(
        _recipe(), golden_panel
    )
    assert evaluation.verdict == "failed"


def test_agent_readable_panel_cannot_execute_final_qualification(
    golden_frame: pd.DataFrame,
) -> None:
    sessions = tuple(sorted(golden_frame["session"].unique()))[:1348]
    agent = _panel_from_frame(
        golden_frame.loc[golden_frame["session"].isin(sessions)], agent_visible=True
    )

    with pytest.raises(ValueError, match="Judge-only"):
        _judge(agent).evaluate(_recipe(), agent)


def test_judge_returns_canonical_evaluation_without_secret_or_order_side_effects(
    golden_panel: ResearchPanel,
) -> None:
    evaluation = _judge(golden_panel).evaluate(_recipe(), golden_panel)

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


def test_judge_accepts_the_canonical_live_mode_emitted_by_point_in_time_builder(
    golden_panel: ResearchPanel,
) -> None:
    manifest = dict(golden_panel.manifest)
    manifest["mode"] = DataMode.LIVE.value
    production_panel = ResearchPanel(
        factor_version_id=golden_panel.factor_version_id,
        context_snapshot_id=golden_panel.context_snapshot_id,
        features=golden_panel.features,
        forward_returns=golden_panel.forward_returns,
        universe=golden_panel.universe,
        coverage=golden_panel.coverage,
        manifest_checksum=canonical_checksum(manifest),
        development_sessions=golden_panel.development_sessions,
        holdout_sessions=golden_panel.holdout_sessions,
        manifest=manifest,
    )

    evaluation = _judge(production_panel).evaluate(_recipe(), production_panel)

    assert evaluation.verdict == "qualified"


def test_judge_rehashes_panel_coverage_and_outputs_instead_of_trusting_mutation(
    golden_frame: pd.DataFrame,
) -> None:
    stale_coverage = _panel_from_frame(golden_frame)
    object.__setattr__(stale_coverage, "coverage", _coverage(1))
    with pytest.raises(ValueError, match="coverage authority"):
        _judge(stale_coverage, completed_trials=_trials(1)).evaluate(_recipe(), stale_coverage)

    stale_output = _panel_from_frame(golden_frame)
    stale_output._features.loc[0, "signal"] = 999.0  # type: ignore[attr-defined]
    with pytest.raises(ValueError, match="output authority"):
        _judge(stale_output, completed_trials=_trials(1)).evaluate(_recipe(), stale_output)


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
    with pytest.raises(ValueError, match="COMPLETED"):
        replace(trial, state="RUNNING")


def test_metrics_use_only_canonical_validation_oos_and_holdout_is_separate(
    golden_frame: pd.DataFrame,
) -> None:
    panel = _panel_from_frame(golden_frame)
    changed = golden_frame.copy()
    changed.loc[changed["session"].isin(panel.holdout_sessions), "forward_return_20d"] *= -1.0
    changed_panel = _panel_from_frame(changed)
    first = calculate_factor_metrics(_recipe(), panel, _snapshot(panel))
    second = calculate_factor_metrics(_recipe(), changed_panel, _snapshot(changed_panel))
    assert first.rank_ic == second.rank_ic
    assert first.quintile_spreads == second.quintile_spreads
    assert first.holdout_metrics != second.holdout_metrics
    assert first.oos_sessions == _validation_sessions(panel)
    assert first.coverage["validation_sessions"] == len(first.oos_sessions)


def test_holdout_primary_quintile_direction_is_a_hard_gate(
    golden_frame: pd.DataFrame,
) -> None:
    base_panel = _panel_from_frame(golden_frame)
    reversed_holdout = golden_frame.copy()
    reversed_holdout.loc[
        reversed_holdout["session"].isin(base_panel.holdout_sessions), "forward_return_20d"
    ] *= -1.0
    panel = _panel_from_frame(reversed_holdout)

    evaluation = _judge(panel).evaluate(_recipe(), panel)
    gate = next(item for item in evaluation.gates if item.code == "minimum_quintile_fold_ratio")
    holdout = evaluation.metrics["judge_evidence"]["holdout"]

    assert gate.state == "failed"
    assert evaluation.verdict == "failed"
    assert holdout["quintile_spread_20d"] < 0
    assert holdout["primary_quintile_direction_pass"] is False
    assert holdout["primary_quintile_usable_sessions"] == 252
    assert holdout["primary_quintile_coverage_ratio"] == pytest.approx(1.0)


@pytest.mark.parametrize("primary_horizon", [1, 5, 60])
@pytest.mark.parametrize("result", ["negative", "missing"])
def test_holdout_gate_uses_the_recipe_primary_horizon(
    golden_frame: pd.DataFrame,
    primary_horizon: int,
    result: str,
) -> None:
    recipe = _recipe(primary_horizon=primary_horizon)
    base_panel = _panel_from_frame(golden_frame, recipe=recipe)
    hostile = golden_frame.copy()
    target = f"forward_return_{primary_horizon}d"
    holdout_rows = hostile["session"].isin(base_panel.holdout_sessions)
    if result == "negative":
        hostile.loc[holdout_rows, target] *= -1.0
    else:
        hostile.loc[holdout_rows, target] = np.nan
    panel = _panel_from_frame(hostile, recipe=recipe)

    evaluation = _judge(panel).evaluate(recipe, panel)
    gate = next(item for item in evaluation.gates if item.code == "minimum_quintile_fold_ratio")
    holdout = evaluation.metrics["judge_evidence"]["holdout"]

    assert holdout["primary_quintile_horizon"] == primary_horizon
    if result == "missing":
        assert holdout[f"quintile_spread_{primary_horizon}d"] is None
    else:
        assert holdout[f"quintile_spread_{primary_horizon}d"] < 0
    assert holdout["primary_quintile_direction_pass"] is (False if result == "negative" else None)
    assert gate.state == "failed"
    assert evaluation.verdict != "qualified"


def test_missing_holdout_primary_quintile_coverage_blocks(
    golden_frame: pd.DataFrame,
) -> None:
    base_panel = _panel_from_frame(golden_frame)
    missing_holdout = golden_frame.copy()
    missing_holdout.loc[
        missing_holdout["session"].isin(base_panel.holdout_sessions), "forward_return_20d"
    ] = np.nan
    panel = _panel_from_frame(missing_holdout)

    evaluation = _judge(panel).evaluate(_recipe(), panel)
    gate = next(item for item in evaluation.gates if item.code == "minimum_quintile_fold_ratio")
    holdout = evaluation.metrics["judge_evidence"]["holdout"]

    assert gate.actual is None
    assert gate.state == "failed"
    assert evaluation.verdict == "blocked"
    assert holdout["quintile_spread_20d"] is None
    assert holdout["primary_quintile_direction_pass"] is None
    assert holdout["primary_quintile_usable_sessions"] == 0


def test_known_negative_holdout_fails_even_when_coverage_is_insufficient(
    golden_frame: pd.DataFrame,
) -> None:
    base_panel = _panel_from_frame(golden_frame)
    partial_negative = golden_frame.copy()
    usable = set(base_panel.holdout_sessions[:176])
    partial_negative.loc[partial_negative["session"].isin(usable), "forward_return_20d"] *= -1.0
    partial_negative.loc[
        partial_negative["session"].isin(set(base_panel.holdout_sessions) - usable),
        "forward_return_20d",
    ] = np.nan
    panel = _panel_from_frame(partial_negative)

    evaluation = _judge(panel).evaluate(_recipe(), panel)
    gate = next(item for item in evaluation.gates if item.code == "minimum_quintile_fold_ratio")

    assert gate.actual == 0.0
    assert gate.state == "failed"
    assert evaluation.verdict == "failed"
    assert (
        evaluation.metrics["judge_evidence"]["holdout"][  # type: ignore[index]
            "primary_quintile_direction_pass"
        ]
        is False
    )


def test_metrics_reject_non_snapshot_authority(
    golden_panel: ResearchPanel,
) -> None:
    with pytest.raises(ValueError, match="trusted Judge"):
        calculate_factor_metrics(_recipe(), golden_panel, {})  # type: ignore[arg-type]


def test_dsr_matches_independent_published_formula_and_penalty_is_monotone() -> None:
    returns = pd.Series([0.010, -0.004, 0.008, 0.003, -0.002, 0.009, 0.001, 0.006])
    trials = TrialRegistryEvidence.create(
        tuple(
            TrialEvidence.create(
                trial_id=f"trial-{index}",
                sequence=index,
                oos_sharpe=value,
                evaluation_checksum=hashlib.sha256(f"evaluation-{index}".encode()).hexdigest(),
            )
            for index, value in enumerate((-0.2, 0.0, 0.25, 0.45), start=1)
        )
    )
    snapshot = factor_judge_module._make_judge_registry_snapshot(
        context_snapshot_id="context",
        factor_version_id="f" * 64,
        existing_factors=ExistingFactorRegistryEvidence.empty(()),
        completed_trials=trials,
        current_attempt_id="attempt-5",
        current_attempt_sequence=5,
        penalty_floor=0.0,
        dispersion_floor=0.0,
    )
    actual = _deflated_sharpe_probability(returns, horizon=20, snapshot=snapshot)
    usable = returns.astype(float)
    sr = usable.mean() / usable.std(ddof=1)
    trial_sigma = np.std([trial.oos_sharpe for trial in trials.trials], ddof=1) / np.sqrt(252 / 20)
    normal = __import__("statistics").NormalDist()
    expected_max = trial_sigma * (
        (1 - 0.5772156649015329) * normal.inv_cdf(1 - 1 / 5)
        + 0.5772156649015329 * normal.inv_cdf(1 - 1 / (5 * np.e))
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
                sequence=len(trials.trials) + index,
                oos_sharpe=trial.oos_sharpe,
                evaluation_checksum=hashlib.sha256(f"extra-{index}".encode()).hexdigest(),
            )
            for index, trial in enumerate(trials.trials, start=1)
        )
    )
    penalty, dispersion = _trial_penalty(snapshot, horizon=20)
    more_snapshot = factor_judge_module._make_judge_registry_snapshot(
        context_snapshot_id="context",
        factor_version_id="f" * 64,
        existing_factors=ExistingFactorRegistryEvidence.empty(()),
        completed_trials=more,
        current_attempt_id="attempt-9",
        current_attempt_sequence=9,
        penalty_floor=penalty,
        dispersion_floor=dispersion,
    )
    assert _deflated_sharpe_probability(returns, horizon=20, snapshot=more_snapshot) <= actual


def test_dsr_floor_survives_adversarial_extremes_then_appended_zeros() -> None:
    returns = pd.Series([0.01, -0.004, 0.008, 0.003, -0.002, 0.009, 0.001, 0.006])

    def history(values: tuple[float, ...]) -> TrialRegistryEvidence:
        return TrialRegistryEvidence.create(
            tuple(
                TrialEvidence.create(
                    trial_id=f"trial-{index}",
                    sequence=index,
                    oos_sharpe=value,
                    evaluation_checksum=hashlib.sha256(f"evaluation-{index}".encode()).hexdigest(),
                )
                for index, value in enumerate(values, start=1)
            )
        )

    first = factor_judge_module._make_judge_registry_snapshot(
        context_snapshot_id="context",
        factor_version_id="f" * 64,
        existing_factors=ExistingFactorRegistryEvidence.empty(()),
        completed_trials=history((-1.0, 1.0)),
        current_attempt_id="attempt-3",
        current_attempt_sequence=3,
        penalty_floor=0.0,
        dispersion_floor=0.0,
    )
    first_penalty, first_dispersion = _trial_penalty(first, horizon=20)
    appended = factor_judge_module._make_judge_registry_snapshot(
        context_snapshot_id="context",
        factor_version_id="f" * 64,
        existing_factors=ExistingFactorRegistryEvidence.empty(()),
        completed_trials=history((-1.0, 1.0, *(0.0 for _ in range(20)))),
        current_attempt_id="attempt-23",
        current_attempt_sequence=23,
        penalty_floor=first_penalty,
        dispersion_floor=first_dispersion,
    )
    appended_penalty, appended_dispersion = _trial_penalty(appended, horizon=20)

    assert appended_penalty >= first_penalty
    assert appended_dispersion >= first_dispersion
    assert _deflated_sharpe_probability(returns, horizon=20, snapshot=appended) <= (
        _deflated_sharpe_probability(returns, horizon=20, snapshot=first)
    )


def test_evaluation_binds_registry_and_holdout_evidence_and_uses_outcome_close(
    golden_panel: ResearchPanel,
) -> None:
    existing = _empty_existing(golden_panel)
    trials = _trials()
    snapshot = _snapshot(golden_panel, existing=existing, completed_trials=trials)
    evaluation = FactorJudge(_EvidenceProvider(snapshot)).evaluate(_recipe(), golden_panel)
    judge_evidence = evaluation.metrics["judge_evidence"]
    assert judge_evidence["existing_factor_registry_checksum"] == existing.registry_checksum
    assert judge_evidence["completed_trial_registry_checksum"] == trials.registry_checksum
    assert judge_evidence["current_attempt_sequence"] == len(trials.trials) + 1
    assert judge_evidence["holdout"]["session_count"] == 252
    last_outcome = golden_panel.forward_returns["outcome_session_60d"].dropna().max()
    expected_close = (
        xcals.get_calendar("XNYS").session_close(pd.Timestamp(last_outcome)).to_pydatetime()
    )
    assert evaluation.created_at == expected_close
    assert judge_evidence["holdout"]["available_at"] == expected_close.isoformat()


def test_attempt_identity_is_stable_while_registry_changes_checksum_and_cost_evidence(
    golden_panel: ResearchPanel,
) -> None:
    features = golden_panel.features
    values = pd.Series(features["signal"].to_numpy(), index=features.index)
    positive = _existing_registry(golden_panel, values, direction=1)
    negative = _existing_registry(golden_panel, values, direction=-1)
    trials = _trials(2)
    first = _judge(golden_panel, existing=positive, completed_trials=trials).evaluate(
        _recipe(), golden_panel
    )
    second = _judge(golden_panel, existing=negative, completed_trials=trials).evaluate(
        _recipe(), golden_panel
    )
    assert first.id == second.id == "attempt-current"
    assert first.checksum != second.checksum
    ablation = first.metrics["judge_evidence"]["ablation"]
    assert ablation["baseline_cost"] == pytest.approx(
        ablation["baseline_turnover"] * FACTOR_PROMOTION_V1.base_cost_bps / 10_000.0
    )
    assert ablation["combined_cost"] == pytest.approx(
        ablation["combined_turnover"] * FACTOR_PROMOTION_V1.base_cost_bps / 10_000.0
    )
    assert ablation["baseline_net_sharpe"] <= ablation["baseline_gross_sharpe"]
    assert ablation["combined_net_sharpe"] <= ablation["combined_gross_sharpe"]


def test_snapshot_registry_must_cover_exact_validation_grid(golden_panel: ResearchPanel) -> None:
    with pytest.raises(ValueError, match="complete OOS"):
        calculate_factor_metrics(
            _recipe(),
            golden_panel,
            factor_judge_module._make_judge_registry_snapshot(
                context_snapshot_id=golden_panel.context_snapshot_id,
                factor_version_id=golden_panel.factor_version_id,
                existing_factors=ExistingFactorRegistryEvidence.empty(()),
                completed_trials=_trials(),
                current_attempt_id="attempt-current",
                current_attempt_sequence=4,
                penalty_floor=0.0,
                dispersion_floor=0.0,
            ),
        )


def test_focused_golden_metric_cache_is_bounded(golden_panel: ResearchPanel) -> None:
    _METRIC_CACHE.clear()
    snapshot = _snapshot(golden_panel)
    first = calculate_factor_metrics(_recipe(), golden_panel, snapshot)
    second = calculate_factor_metrics(_recipe(), golden_panel, snapshot)
    assert first is second
    assert len(_METRIC_CACHE) == 1
