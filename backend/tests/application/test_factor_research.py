from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from us_stock_quant.application.factor_research import FactorResearchService
from us_stock_quant.application.point_in_time import (
    CoverageReport,
    ResearchPanel,
    _frame_checksum,
    _frame_schema,
)
from us_stock_quant.application.strategy_compiler import StrategyCompiler
from us_stock_quant.domain.research_protocol import (
    FACTOR_PROMOTION_V1,
    FactorRecipe,
    FactorSource,
    canonical_factor_id,
)
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    FactorJudgeAttemptCompletionORM,
    FactorJudgeAttemptORM,
    QuantResearchRunORM,
    ResearchContextSnapshotORM,
)
from us_stock_quant.infrastructure.research_artifacts import ResearchArtifactStore


def recipe(*, window: int = 20, parent: str | None = None) -> FactorRecipe:
    return FactorRecipe.create(
        name="Bounded momentum",
        family="momentum",
        source_dependencies=(FactorSource.PRICE_VOLUME,),
        expression={
            "operator": "return",
            "input": {"operator": "column", "name": "adjusted_close"},
            "period": window,
        },
        observation_policy={"as_of": "session_close", "lag_sessions": 1, "missing": None},
        expected_direction=1,
        primary_horizon=20,
        parent_factor_version_id=parent,
    )


def database_with_run(path: Path) -> Database:
    database = Database.from_path(path)
    database.initialize()
    now = datetime(2026, 8, 18, tzinfo=UTC)
    with database.session_factory.begin() as session:
        session.add(
            QuantResearchRunORM(
                id="quant-run-1",
                mode="live",
                question="Research a bounded factor.",
                max_rounds=8,
                include_trading_reports=False,
                state="running",
                current_node="autoquant_session",
                completed_rounds=0,
                context_id=None,
                campaign_id=None,
                stop_reason=None,
                error_json=None,
                report_json=None,
                created_at=now,
                updated_at=now,
            )
        )
    return database


def test_register_is_content_addressed_and_content_change_forks_generation(tmp_path: Path) -> None:
    database = database_with_run(tmp_path / "research.sqlite3")
    service = FactorResearchService(database, panel_builder=None, artifact_store=None)
    try:
        first = service.register(recipe(), "quant-run-1")
        retry = service.register(recipe(), "quant-run-1")
        changed = service.register(
            recipe(window=21, parent=canonical_factor_id(recipe())), "quant-run-1"
        )

        assert first == retry
        assert first.id == canonical_factor_id(recipe())
        assert changed.id != first.id
        assert changed.recipe.parent_factor_version_id == first.id
    finally:
        database.engine.dispose()


def test_register_rejects_unknown_or_non_live_creator(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "research.sqlite3")
    database.initialize()
    service = FactorResearchService(database, panel_builder=None, artifact_store=None)
    try:
        try:
            service.register(recipe(), "missing-run")
        except KeyError as error:
            assert error.args == ("missing-run",)
        else:
            raise AssertionError("unknown run accepted")
    finally:
        database.engine.dispose()


def judge_recipe() -> FactorRecipe:
    return FactorRecipe.create(
        name="Golden bounded signal",
        family="momentum",
        source_dependencies=(FactorSource.PRICE_VOLUME,),
        expression={"operator": "column", "name": "signal"},
        observation_policy={"as_of": "session_close", "lag_sessions": 1, "missing": None},
        expected_direction=1,
        primary_horizon=20,
        parent_factor_version_id=None,
    )


def judge_panel(recipe: FactorRecipe, code_checksum: str) -> ResearchPanel:
    frame = pd.read_parquet(Path(__file__).parents[1] / "fixtures" / "factor_judge_panel.parquet")
    sessions = tuple(sorted(frame["session"].unique()))
    development = sessions[: -FACTOR_PROMOTION_V1.holdout_sessions]
    holdout = sessions[-FACTOR_PROMOTION_V1.holdout_sessions :]
    features = frame[["session", "ticker", "signal", "industry", "market_cap", "beta_252d"]].copy()
    forward = frame[
        ["session", "ticker"]
        + [
            name
            for horizon in (1, 5, 20, 60)
            for name in (f"forward_return_{horizon}d", f"outcome_session_{horizon}d")
        ]
    ].copy()
    universe = frame[["session", "ticker"]].copy()
    coverage = CoverageReport(
        applicable_sources=(FactorSource.PRICE_VOLUME.value,),
        price_market_sessions=len(development),
        sec_quarters=None,
        news_sessions=None,
        news_clusters=None,
        median_coverage=1.0,
        fold_coverages=(1.0, 1.0, 1.0, 1.0, 1.0),
        minimum_fold_coverage=1.0,
        source_qualified={FactorSource.PRICE_VOLUME.value: True},
        missing_by_feature={"signal": 0.0},
        qualified=True,
    )
    coverage_json = {
        "applicable_sources": list(coverage.applicable_sources),
        "price_market_sessions": coverage.price_market_sessions,
        "sec_quarters": None,
        "news_sessions": None,
        "news_clusters": None,
        "median_coverage": 1.0,
        "fold_coverages": [1.0] * 5,
        "minimum_fold_coverage": 1.0,
        "source_qualified": {FactorSource.PRICE_VOLUME.value: True},
        "missing_by_feature": {"signal": 0.0},
        "qualified": True,
    }
    manifest = {
        "schema_version": 1,
        "factor_version_id": canonical_factor_id(recipe),
        "factor_code_checksum": code_checksum,
        "context_snapshot_id": "golden-context",
        "mode": "LIVE",
        "agent_visible": False,
        "policy": asdict(FACTOR_PROMOTION_V1),
        "partitions": {
            "development_sessions": [item.isoformat() for item in development],
            "holdout_sessions": [item.isoformat() for item in holdout],
        },
        "coverage": coverage_json,
        "outputs": {
            "features": {"sha256": _frame_checksum(features), "schema": _frame_schema(features)},
            "forward_returns": {
                "sha256": _frame_checksum(forward),
                "schema": _frame_schema(forward),
            },
            "universe": {"sha256": _frame_checksum(universe), "schema": _frame_schema(universe)},
        },
        "context_checksum": "b" * 64,
        "inputs": {},
    }
    return ResearchPanel(
        factor_version_id=canonical_factor_id(recipe),
        context_snapshot_id="golden-context",
        features=features,
        forward_returns=forward,
        universe=universe,
        coverage=coverage,
        manifest_checksum=canonical_checksum(manifest),
        development_sessions=development,
        holdout_sessions=holdout,
        manifest=manifest,
    )


def test_lock_uses_durable_repository_attempt_and_final_sample_exactly_once(tmp_path: Path) -> None:
    database = database_with_run(tmp_path / "judge.sqlite3")
    with database.session_factory.begin() as session:
        run = session.get(QuantResearchRunORM, "quant-run-1")
        assert run is not None
        run.context_id = "golden-context"
        session.add(
            ResearchContextSnapshotORM(
                id="golden-context",
                run_id="quant-run-1",
                checksum="b" * 64,
                relative_path="runs/quant-run-1/context/manifest.json",
                manifest_json={},
                created_at=datetime(2026, 8, 18, tzinfo=UTC),
            )
        )
    candidate = judge_recipe()
    code_checksum = canonical_checksum(
        {"compiler": "bounded-factor-expression-v1", "recipe": candidate.to_json()}
    )

    class Builder:
        calls = 0

        def build(
            self,
            factor_version_id: str,
            context_snapshot_id: str,
            *,
            agent_visible: bool,
        ) -> ResearchPanel:
            self.calls += 1
            assert factor_version_id == canonical_factor_id(candidate)
            assert context_snapshot_id == "golden-context"
            assert agent_visible is False
            return judge_panel(candidate, code_checksum)

    builder = Builder()
    service = FactorResearchService(
        database,
        panel_builder=builder,
        artifact_store=ResearchArtifactStore(tmp_path / "runtime"),
        clock=lambda: datetime(2026, 8, 18, tzinfo=UTC),
    )
    try:
        service.register(candidate, "quant-run-1")
        first = service.lock_candidate("quant-run-1")
        retry = service.lock_candidate("quant-run-1")

        assert retry == first
        assert first.verdict == "qualified"
        assert builder.calls == 1
        assert set(first.artifacts) == {
            "rolling_metrics",
            "quintile_returns",
            "neutralization_residuals",
            "gate_evidence",
            "evaluation_metadata",
        }
        with database.session_factory() as session:
            assert len(session.query(FactorJudgeAttemptORM).all()) == 1
            assert len(session.query(FactorJudgeAttemptCompletionORM).all()) == 1
        strategy = StrategyCompiler(
            database, clock=lambda: datetime(2026, 8, 18, 1, tzinfo=UTC)
        ).compile(
            "strategy-price-baseline-v2",
            {
                "factor_recipes": [candidate.to_json()],
                "factor_weights": {canonical_factor_id(candidate): 1.0},
                "target_size": 15,
                "rebalance_rule": "weekly",
                "conclusion": "The formally qualified factor is ready for strategy testing.",
            },
            "quant-run-1",
        )
        assert strategy.recipe.factors[0].factor_version_id == canonical_factor_id(candidate)
    finally:
        database.engine.dispose()
