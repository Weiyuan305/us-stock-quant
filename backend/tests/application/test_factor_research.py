from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from threading import Event, current_thread
from time import monotonic

import pandas as pd
import pytest
from sqlalchemy import event as sqlalchemy_event

from us_stock_quant.application.factor_research import AgentTrialLedger, FactorResearchService
from us_stock_quant.application.point_in_time import (
    CoverageReport,
    ResearchPanel,
    _frame_checksum,
    _frame_schema,
)
from us_stock_quant.application.sec_factor_research import FOUR_FACTOR_RECIPES
from us_stock_quant.application.strategy_compiler import StrategyCompiler, decode_agent_proposal
from us_stock_quant.domain.research_protocol import (
    FACTOR_PROMOTION_V1,
    FactorRecipe,
    FactorSource,
    canonical_factor_id,
)
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    ActiveStrategyORM,
    AgentTrialAttemptORM,
    FactorCandidateLockCompletionORM,
    FactorCandidateLockORM,
    FactorDevelopmentEvaluationORM,
    FactorJudgeAttemptCompletionORM,
    FactorJudgeAttemptFailureORM,
    FactorJudgeAttemptORM,
    FactorVersionORM,
    QuantResearchRunORM,
    ResearchContextSnapshotORM,
    StrategyVersionORM,
)
from us_stock_quant.infrastructure.research_artifacts import ResearchArtifactStore
from us_stock_quant.infrastructure.research_repositories import ResearchUnitOfWork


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


def test_register_candidates_is_atomic_and_never_changes_active_strategy(tmp_path: Path) -> None:
    database = database_with_run(tmp_path / "sec-candidates.sqlite3")
    service = FactorResearchService(database, panel_builder=None, artifact_store=None)
    try:
        with database.session_factory() as session:
            before = tuple(
                (row.mode, row.strategy_version_id, row.lock_version)
                for row in session.query(ActiveStrategyORM).all()
            )

        versions = service.register_candidates(FOUR_FACTOR_RECIPES, "quant-run-1")

        assert tuple(version.recipe for version in versions) == FOUR_FACTOR_RECIPES
        with database.session_factory() as session:
            after = tuple(
                (row.mode, row.strategy_version_id, row.lock_version)
                for row in session.query(ActiveStrategyORM).all()
            )
        assert after == before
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


def test_cancelled_run_rejects_late_candidate_completion_without_new_row(tmp_path: Path) -> None:
    database = database_with_run(tmp_path / "cancelled-completion.sqlite3")
    now = datetime(2026, 8, 18, tzinfo=UTC)
    service = FactorResearchService(database, panel_builder=None, artifact_store=None)
    try:
        with database.session_factory.begin() as session:
            session.add(
                ResearchContextSnapshotORM(
                    id="context-1",
                    run_id="quant-run-1",
                    checksum="a" * 64,
                    relative_path="authorities/quant-run-1/context/manifest.json",
                    manifest_json={"mode": "live"},
                    created_at=now,
                )
            )
        with database.session_factory.begin() as session:
            session.add(
                FactorCandidateLockORM(
                    id="lock-1",
                    run_id="quant-run-1",
                    context_snapshot_id="context-1",
                    context_checksum="a" * 64,
                    generation=1,
                    proposal_checksum="b" * 64,
                    proposal_json={},
                    factor_version_ids_json=[],
                    lock_checksum="c" * 64,
                    locked_at=now,
                )
            )
            run = session.get(QuantResearchRunORM, "quant-run-1")
            assert run is not None
            run.state = "cancelled"

        with pytest.raises(RuntimeError, match="not active"):
            service._complete_candidate_lock("lock-1", ())
        with database.session_factory() as session:
            assert session.query(FactorCandidateLockCompletionORM).count() == 0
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


def judge_panel(
    recipe: FactorRecipe,
    code_checksum: str,
    context_snapshot_id: str = "golden-context",
    context_checksum: str = "b" * 64,
) -> ResearchPanel:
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
        "context_snapshot_id": context_snapshot_id,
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
        "context_checksum": context_checksum,
        "inputs": {},
    }
    return ResearchPanel(
        factor_version_id=canonical_factor_id(recipe),
        context_snapshot_id=context_snapshot_id,
        features=features,
        forward_returns=forward,
        universe=universe,
        coverage=coverage,
        manifest_checksum=canonical_checksum(manifest),
        development_sessions=development,
        holdout_sessions=holdout,
        manifest=manifest,
    )


def development_panel(
    recipe: FactorRecipe,
    code_checksum: str,
    context_snapshot_id: str = "golden-context",
    context_checksum: str = "b" * 64,
) -> ResearchPanel:
    final_panel = judge_panel(recipe, code_checksum, context_snapshot_id, context_checksum)
    development = final_panel.development_sessions
    first_holdout = final_panel.holdout_sessions[0]
    features = final_panel.features.loc[
        final_panel.features["session"].isin(development)
    ].reset_index(drop=True)
    universe = final_panel.universe.loc[
        final_panel.universe["session"].isin(development)
    ].reset_index(drop=True)
    forward = final_panel.forward_returns.loc[
        final_panel.forward_returns["outcome_session_60d"].lt(first_holdout)
    ].reset_index(drop=True)
    coverage = final_panel.coverage
    manifest = {
        "schema_version": 1,
        "factor_version_id": canonical_factor_id(recipe),
        "factor_code_checksum": code_checksum,
        "context_snapshot_id": context_snapshot_id,
        "mode": "LIVE",
        "agent_visible": True,
        "policy": {
            key: value for key, value in asdict(FACTOR_PROMOTION_V1).items() if "holdout" not in key
        },
        "partitions": {
            "development_sessions": [item.isoformat() for item in development],
        },
        "coverage": {
            "applicable_sources": list(coverage.applicable_sources),
            "price_market_sessions": coverage.price_market_sessions,
            "sec_quarters": coverage.sec_quarters,
            "news_sessions": coverage.news_sessions,
            "news_clusters": coverage.news_clusters,
            "median_coverage": coverage.median_coverage,
            "fold_coverages": list(coverage.fold_coverages),
            "minimum_fold_coverage": coverage.minimum_fold_coverage,
            "source_qualified": dict(coverage.source_qualified),
            "missing_by_feature": dict(coverage.missing_by_feature),
            "qualified": coverage.qualified,
        },
        "outputs": {
            "features": {"sha256": _frame_checksum(features), "schema": _frame_schema(features)},
            "forward_returns": {
                "sha256": _frame_checksum(forward),
                "schema": _frame_schema(forward),
            },
            "universe": {"sha256": _frame_checksum(universe), "schema": _frame_schema(universe)},
        },
    }
    return ResearchPanel(
        factor_version_id=canonical_factor_id(recipe),
        context_snapshot_id=context_snapshot_id,
        features=features,
        forward_returns=forward,
        universe=universe,
        coverage=coverage,
        manifest_checksum=canonical_checksum(manifest),
        development_sessions=development,
        holdout_sessions=(),
        manifest=manifest,
    )


def proposal(candidate: FactorRecipe) -> dict[str, object]:
    factor_id = canonical_factor_id(candidate)
    return {
        "factor_recipes": [candidate.to_json()],
        "factor_weights": {factor_id: 1.0},
        "target_size": 15,
        "rebalance_rule": "weekly",
        "conclusion": "The formally qualified factor is ready for strategy testing.",
    }


def test_public_evaluate_is_development_only_and_never_reserves_final_judge(
    tmp_path: Path,
) -> None:
    database = database_with_run(tmp_path / "development.sqlite3")
    with database.session_factory.begin() as session:
        run = session.get(QuantResearchRunORM, "quant-run-1")
        assert run is not None
        run.context_id = "golden-context"
        session.add(
            ResearchContextSnapshotORM(
                id="golden-context",
                run_id="quant-run-1",
                checksum="b" * 64,
                relative_path="runs/quant-run-1/authority/manifest.json",
                manifest_json={"mode": "live", "strategy_id": "strategy-price-baseline-v2"},
                created_at=datetime(2026, 8, 18, tzinfo=UTC),
            )
        )
    candidate = judge_recipe()
    code_checksum = canonical_checksum(
        {"compiler": "bounded-factor-expression-v1", "recipe": candidate.to_json()}
    )

    class Builder:
        calls: list[bool] = []

        def build(self, *_args: object, agent_visible: bool) -> ResearchPanel:
            self.calls.append(agent_visible)
            return development_panel(candidate, code_checksum)

    builder = Builder()
    service = FactorResearchService(
        database,
        panel_builder=builder,
        artifact_store=ResearchArtifactStore(tmp_path / "runtime"),
        clock=lambda: datetime(2026, 8, 18, tzinfo=UTC),
    )
    try:
        version = service.register(candidate, "quant-run-1")
        evaluation = service.evaluate(version.id, "golden-context")

        assert evaluation.protocol == "development"
        assert evaluation.factor_version_id == version.id
        oos_returns = evaluation.metrics["walk_forward_oos_returns"]
        assert isinstance(oos_returns, list)
        assert len(oos_returns) > 2
        assert all(len(item) == 2 for item in oos_returns)
        assert {item[0] for item in oos_returns} <= set(
            evaluation.metrics["walk_forward_validation_sessions"]
        )
        assert builder.calls == [True]
        with database.session_factory() as session:
            assert session.query(FactorDevelopmentEvaluationORM).count() == 1
            assert session.query(FactorJudgeAttemptORM).count() == 0
            assert session.query(FactorJudgeAttemptCompletionORM).count() == 0
    finally:
        database.engine.dispose()


def test_candidate_lock_requires_exact_completed_keep_attempt_authority(tmp_path: Path) -> None:
    database = database_with_run(tmp_path / "missing-attempt-authority.sqlite3")
    with database.session_factory.begin() as session:
        run = session.get(QuantResearchRunORM, "quant-run-1")
        assert run is not None
        run.context_id = "golden-context"
        session.add(
            ResearchContextSnapshotORM(
                id="golden-context",
                run_id="quant-run-1",
                checksum="b" * 64,
                relative_path="authorities/quant-run-1/context/manifest.json",
                manifest_json={},
                created_at=datetime(2026, 8, 18, tzinfo=UTC),
            )
        )
    candidate = judge_recipe()

    class Builder:
        def build(self, *_args: object, **_kwargs: object) -> ResearchPanel:
            raise AssertionError("final panel must not be constructed without KEEP authority")

    service = FactorResearchService(
        database,
        panel_builder=Builder(),
        artifact_store=ResearchArtifactStore(tmp_path / "runtime"),
    )
    try:
        service.register(candidate, "quant-run-1")
        with pytest.raises(ValueError, match="completed KEEP attempt authority"):
            service.lock_candidate(
                "quant-run-1",
                proposal(candidate),
                attempt_id=None,
            )
    finally:
        database.engine.dispose()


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
                manifest_json={"mode": "live", "strategy_id": "strategy-price-baseline-v2"},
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
            return (
                development_panel(candidate, code_checksum)
                if agent_visible
                else judge_panel(candidate, code_checksum)
            )

    builder = Builder()
    service = FactorResearchService(
        database,
        panel_builder=builder,
        artifact_store=ResearchArtifactStore(tmp_path / "runtime"),
        clock=lambda: datetime(2026, 8, 18, tzinfo=UTC),
    )
    try:
        service.register(candidate, "quant-run-1")
        ledger = AgentTrialLedger(database, clock=lambda: datetime(2026, 8, 18, tzinfo=UTC))
        first_trial = ledger.reserve("quant-run-1", "golden-context", 1)
        ledger.record_proposal(first_trial.id, decode_agent_proposal(proposal(candidate)))
        ledger.complete(first_trial.id, verdict="REVERT")
        second_trial = ledger.reserve("quant-run-1", "golden-context", 2)
        ledger.record_proposal(second_trial.id, decode_agent_proposal(proposal(candidate)))
        ledger.complete(second_trial.id, verdict="CRASH")
        third_trial = ledger.reserve("quant-run-1", "golden-context", 3)
        ledger.fail(third_trial.id, code="agent_response_invalid")
        fourth_trial = ledger.reserve("quant-run-1", "golden-context", 4)
        ledger.record_proposal(fourth_trial.id, decode_agent_proposal(proposal(candidate)))
        ledger.complete(fourth_trial.id, verdict="KEEP")
        service.process_trial("quant-run-1", fourth_trial.id)
        first = service.lock_candidate(
            "quant-run-1", proposal(candidate), attempt_id=fourth_trial.id
        )
        retry = service.lock_candidate(
            "quant-run-1", proposal(candidate), attempt_id=fourth_trial.id
        )

        assert retry == first
        assert first.evaluations[0].verdict == "qualified"
        assert builder.calls == 2
        assert set(first.evaluations[0].artifacts) == {
            "rolling_metrics",
            "quintile_returns",
            "neutralization_residuals",
            "gate_evidence",
            "evaluation_metadata",
        }
        with database.session_factory() as session:
            attempts = session.query(FactorJudgeAttemptORM).all()
            assert len(attempts) == 1
            assert attempts[0].sequence == 5
            assert len(attempts[0].completed_trials_json) == 4
            assert len(session.query(FactorJudgeAttemptCompletionORM).all()) == 1
            assert session.query(FactorCandidateLockORM).count() == 1
            assert session.query(FactorCandidateLockCompletionORM).count() == 1
        try:
            service.register(
                recipe(window=21, parent=canonical_factor_id(candidate)), "quant-run-1"
            )
        except ValueError as error:
            assert str(error) == "locked research run cannot register a new factor generation"
        else:
            raise AssertionError("locked run accepted a child factor generation")
        strategy = StrategyCompiler(
            database,
            artifact_store=service.artifact_store,
            clock=lambda: datetime(2026, 8, 18, 1, tzinfo=UTC),
        ).compile(
            "strategy-price-baseline-v2",
            proposal(candidate),
            "quant-run-1",
        )
        assert strategy.recipe.factors[0].factor_version_id == canonical_factor_id(candidate)
    finally:
        database.engine.dispose()


def _locked_compiler_authority(
    tmp_path: Path,
) -> tuple[Database, FactorResearchService, FactorRecipe, dict[str, object]]:
    database = database_with_run(tmp_path / "compiler-authority.sqlite3")
    with database.session_factory.begin() as session:
        run = session.get(QuantResearchRunORM, "quant-run-1")
        assert run is not None
        run.context_id = "golden-context"
        session.add(
            ResearchContextSnapshotORM(
                id="golden-context",
                run_id="quant-run-1",
                checksum="b" * 64,
                relative_path="authorities/quant-run-1/context/manifest.json",
                manifest_json={"mode": "live", "strategy_id": "strategy-price-baseline-v2"},
                created_at=datetime(2026, 8, 18, tzinfo=UTC),
            )
        )
    candidate = judge_recipe()
    exact = proposal(candidate)
    code_checksum = canonical_checksum(
        {"compiler": "bounded-factor-expression-v1", "recipe": candidate.to_json()}
    )

    class Builder:
        def build(self, *_args: object, agent_visible: bool) -> ResearchPanel:
            return (
                development_panel(candidate, code_checksum)
                if agent_visible
                else judge_panel(candidate, code_checksum)
            )

    ledger = AgentTrialLedger(database, clock=lambda: datetime(2026, 8, 18, tzinfo=UTC))
    service = FactorResearchService(
        database,
        panel_builder=Builder(),
        artifact_store=ResearchArtifactStore(tmp_path / "compiler-artifacts"),
        trial_ledger=ledger,
        clock=lambda: datetime(2026, 8, 18, tzinfo=UTC),
    )
    attempt = ledger.reserve("quant-run-1", "golden-context", 1)
    ledger.record_proposal(attempt.id, exact)
    ledger.complete(attempt.id, verdict="KEEP")
    service.process_trial("quant-run-1", attempt.id)
    service.lock_candidate("quant-run-1", exact, attempt_id=attempt.id)
    return database, service, candidate, exact


@pytest.mark.parametrize(
    ("table", "trigger", "column"),
    [
        (
            "factor_candidate_locks",
            "trg_factor_candidate_locks_update_immutable",
            "lock_checksum",
        ),
        (
            "factor_candidate_lock_completions",
            "trg_factor_candidate_lock_completions_update_immutable",
            "completion_checksum",
        ),
    ],
)
def test_strategy_compiler_recomputes_exact_lock_and_completion_authority(
    tmp_path: Path,
    table: str,
    trigger: str,
    column: str,
) -> None:
    database, service, _candidate, exact = _locked_compiler_authority(tmp_path)
    try:
        with database.engine.begin() as connection:
            connection.exec_driver_sql(f'DROP TRIGGER "{trigger}"')
            connection.exec_driver_sql(
                f'UPDATE "{table}" SET "{column}"=?',
                ("f" * 64,),
            )

        with pytest.raises(ValueError, match="candidate lock authority"):
            StrategyCompiler(
                database,
                artifact_store=service.artifact_store,
            ).compile("strategy-price-baseline-v2", exact, "quant-run-1")
        with database.session_factory() as session:
            assert (
                session.query(StrategyVersionORM).filter_by(created_by_run_id="quant-run-1").count()
                == 0
            )
    finally:
        database.engine.dispose()


def test_strategy_compiler_exact_retry_is_idempotent_after_full_authority_validation(
    tmp_path: Path,
) -> None:
    database, service, _candidate, exact = _locked_compiler_authority(tmp_path)
    compiler = StrategyCompiler(database, artifact_store=service.artifact_store)
    try:
        first = compiler.compile("strategy-price-baseline-v2", exact, "quant-run-1")
        retry = compiler.compile("strategy-price-baseline-v2", exact, "quant-run-1")

        assert retry.id == first.id
        with database.session_factory() as session:
            assert (
                session.query(StrategyVersionORM).filter_by(created_by_run_id="quant-run-1").count()
                == 1
            )
    finally:
        database.engine.dispose()


def test_candidate_lock_recovers_after_crash_and_parallel_retry_is_exact_once(
    tmp_path: Path,
) -> None:
    database = database_with_run(tmp_path / "crash-retry.sqlite3")
    with database.session_factory.begin() as session:
        run = session.get(QuantResearchRunORM, "quant-run-1")
        assert run is not None
        run.context_id = "golden-context"
        session.add(
            ResearchContextSnapshotORM(
                id="golden-context",
                run_id="quant-run-1",
                checksum="b" * 64,
                relative_path="authorities/quant-run-1/context/manifest.json",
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

        def build(self, *_args: object, agent_visible: bool) -> ResearchPanel:
            self.calls += 1
            return (
                development_panel(candidate, code_checksum)
                if agent_visible
                else judge_panel(candidate, code_checksum)
            )

    builder = Builder()
    service = FactorResearchService(
        database,
        panel_builder=builder,
        artifact_store=ResearchArtifactStore(tmp_path / "runtime"),
        clock=lambda: datetime(2026, 8, 18, tzinfo=UTC),
    )
    service.register(candidate, "quant-run-1")
    ledger = AgentTrialLedger(database, clock=lambda: datetime(2026, 8, 18, tzinfo=UTC))
    attempt = ledger.reserve("quant-run-1", "golden-context", 1)
    ledger.record_proposal(attempt.id, decode_agent_proposal(proposal(candidate)))
    ledger.complete(attempt.id, verdict="KEEP")
    service.process_trial("quant-run-1", attempt.id)
    original = service._evaluate_final_locked
    failures = 0

    def fail_once(version_id: str, context_id: str):  # type: ignore[no-untyped-def]
        nonlocal failures
        failures += 1
        if failures == 1:
            raise RuntimeError("injected crash after durable lock")
        return original(version_id, context_id)

    service._evaluate_final_locked = fail_once  # type: ignore[method-assign]
    try:
        try:
            service.lock_candidate("quant-run-1", proposal(candidate), attempt_id=attempt.id)
        except RuntimeError as error:
            assert str(error) == "injected crash after durable lock"
        else:
            raise AssertionError("injected lock crash did not surface")
        with database.session_factory() as session:
            assert session.query(FactorCandidateLockORM).count() == 1
            assert session.query(FactorCandidateLockCompletionORM).count() == 0

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(
                executor.map(
                    lambda _value: service.lock_candidate(
                        "quant-run-1", proposal(candidate), attempt_id=attempt.id
                    ),
                    range(2),
                )
            )
        assert results[0] == results[1]
        assert results[0].evaluations[0].verdict == "qualified"
        with database.session_factory() as session:
            assert session.query(FactorCandidateLockORM).count() == 1
            assert session.query(FactorCandidateLockCompletionORM).count() == 1
            assert session.query(FactorJudgeAttemptORM).count() == 1
            assert session.query(FactorJudgeAttemptCompletionORM).count() == 1
    finally:
        database.engine.dispose()


def test_cancel_during_final_judge_seals_attempt_and_rejects_all_late_publication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from us_stock_quant.application.quant_research import QuantResearchService
    from us_stock_quant.domain import factor_judge

    database = database_with_run(tmp_path / "cancel-final-judge.sqlite3")
    now = datetime(2026, 8, 18, tzinfo=UTC)
    with database.session_factory.begin() as session:
        run = session.get(QuantResearchRunORM, "quant-run-1")
        assert run is not None
        run.context_id = "golden-context"
        session.add(
            ResearchContextSnapshotORM(
                id="golden-context",
                run_id="quant-run-1",
                checksum="b" * 64,
                relative_path="authorities/quant-run-1/context/manifest.json",
                manifest_json={},
                created_at=now,
            )
        )
    candidate = judge_recipe()
    code_checksum = canonical_checksum(
        {"compiler": "bounded-factor-expression-v1", "recipe": candidate.to_json()}
    )

    class Builder:
        def build(self, *_args: object, agent_visible: bool) -> ResearchPanel:
            return (
                development_panel(candidate, code_checksum)
                if agent_visible
                else judge_panel(candidate, code_checksum)
            )

    artifact_store = ResearchArtifactStore(tmp_path / "runtime")
    ledger = AgentTrialLedger(database, clock=lambda: now)
    factor_service = FactorResearchService(
        database,
        panel_builder=Builder(),
        artifact_store=artifact_store,
        trial_ledger=ledger,
        clock=lambda: now,
    )
    factor_service.register(candidate, "quant-run-1")
    attempt = ledger.reserve("quant-run-1", "golden-context", 1)
    ledger.record_proposal(attempt.id, decode_agent_proposal(proposal(candidate)))
    ledger.complete(attempt.id, verdict="KEEP")
    factor_service.process_trial("quant-run-1", attempt.id)

    judge_issued = Event()
    release_judge = Event()
    original_evaluate = factor_judge._evaluate_with_snapshot

    def blocking_evaluate(*args: object, **kwargs: object):  # type: ignore[no-untyped-def]
        judge_issued.set()
        assert release_judge.wait(timeout=5)
        return original_evaluate(*args, **kwargs)

    monkeypatch.setattr(factor_judge, "_evaluate_with_snapshot", blocking_evaluate)
    research = QuantResearchService(
        database,
        tmp_path / "quant-runtime",
        exporter=object(),  # type: ignore[arg-type]
        harness=object(),  # type: ignore[arg-type]
        factor_research=factor_service,
        strategy_compiler=object(),  # type: ignore[arg-type]
        trial_ledger=ledger,
        inline=True,
    )
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(
                factor_service.lock_candidate,
                "quant-run-1",
                proposal(candidate),
                attempt_id=attempt.id,
            )
            assert judge_issued.wait(timeout=60)
            research.cancel("quant-run-1")
            release_judge.set()
            with pytest.raises(RuntimeError, match="not active"):
                future.result(timeout=60)

        with database.session_factory() as session:
            run = session.get(QuantResearchRunORM, "quant-run-1")
            assert run is not None and run.state == "cancelled"
            assert session.query(FactorJudgeAttemptORM).count() == 1
            failure = session.query(FactorJudgeAttemptFailureORM).one()
            failed_attempt_id = failure.attempt_id
            assert failure.safe_error_code == "run_cancelled"
            assert session.query(FactorJudgeAttemptCompletionORM).count() == 0
            assert session.query(FactorCandidateLockCompletionORM).count() == 0
            assert (
                session.query(StrategyVersionORM).filter_by(created_by_run_id="quant-run-1").count()
                == 0
            )
        with ResearchUnitOfWork(database) as unit:
            formal_failure = unit.factors.get_judge_failure(failed_attempt_id)
            assert formal_failure is not None
            assert formal_failure.sequence == 2
            assert formal_failure.safe_error_code == "run_cancelled"
        assert list((tmp_path / "runtime/research/factor-evaluations").glob("[!.]*")) == []
    finally:
        release_judge.set()
        research.close()
        database.engine.dispose()


def test_failed_artifact_publication_discards_unreferenced_final_judge_directory(
    tmp_path: Path,
) -> None:
    database = database_with_run(tmp_path / "failed-artifact-publication.sqlite3")
    now = datetime(2026, 8, 18, tzinfo=UTC)
    with database.session_factory.begin() as session:
        run = session.get(QuantResearchRunORM, "quant-run-1")
        assert run is not None
        run.context_id = "golden-context"
        session.add(
            ResearchContextSnapshotORM(
                id="golden-context",
                run_id="quant-run-1",
                checksum="b" * 64,
                relative_path="authorities/quant-run-1/context/manifest.json",
                manifest_json={},
                created_at=now,
            )
        )
    candidate = judge_recipe()
    code_checksum = canonical_checksum(
        {"compiler": "bounded-factor-expression-v1", "recipe": candidate.to_json()}
    )

    class Builder:
        def build(self, *_args: object, agent_visible: bool) -> ResearchPanel:
            return (
                development_panel(candidate, code_checksum)
                if agent_visible
                else judge_panel(candidate, code_checksum)
            )

    class PublishThenFail(ResearchArtifactStore):
        def write_evaluation(self, evaluation_id: str, frames):  # type: ignore[no-untyped-def]
            super().write_evaluation(evaluation_id, frames)
            raise RuntimeError("injected failure after artifact publication")

    artifact_store = PublishThenFail(tmp_path / "runtime")
    ledger = AgentTrialLedger(database, clock=lambda: now)
    service = FactorResearchService(
        database,
        panel_builder=Builder(),
        artifact_store=artifact_store,
        trial_ledger=ledger,
        clock=lambda: now,
    )
    service.register(candidate, "quant-run-1")
    attempt = ledger.reserve("quant-run-1", "golden-context", 1)
    ledger.record_proposal(attempt.id, decode_agent_proposal(proposal(candidate)))
    ledger.complete(attempt.id, verdict="KEEP")
    service.process_trial("quant-run-1", attempt.id)
    try:
        with pytest.raises(RuntimeError, match="after artifact publication"):
            service.lock_candidate(
                "quant-run-1",
                proposal(candidate),
                attempt_id=attempt.id,
            )
        assert list((tmp_path / "runtime/research/factor-evaluations").glob("[!.]*")) == []
        with database.session_factory() as session:
            run = session.get(QuantResearchRunORM, "quant-run-1")
            assert run is not None
            assert run.state == "failed"
            assert run.error_json == {
                "code": "quant_research_failed",
                "message": "The quantitative research run failed.",
                "details": {},
                "retryable": False,
            }
            attempt = session.query(FactorJudgeAttemptORM).one()
            failure = session.get(FactorJudgeAttemptFailureORM, attempt.id)
            assert failure is not None
            assert failure.terminal_state == "failed"
            assert failure.safe_error_code == "judge_artifact_failed"
            assert session.get(FactorJudgeAttemptCompletionORM, attempt.id) is None
            assert "injected" not in str(failure)
    finally:
        database.engine.dispose()


def test_panel_failure_before_repository_issue_does_not_invent_judge_attempt_after_restart(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "failed-panel.sqlite3"
    database = database_with_run(database_path)
    now = datetime(2026, 8, 18, tzinfo=UTC)
    with database.session_factory.begin() as session:
        run = session.get(QuantResearchRunORM, "quant-run-1")
        assert run is not None
        run.context_id = "golden-context"
        session.add(
            ResearchContextSnapshotORM(
                id="golden-context",
                run_id="quant-run-1",
                checksum="b" * 64,
                relative_path="authorities/quant-run-1/context/manifest.json",
                manifest_json={},
                created_at=now,
            )
        )
    candidate = judge_recipe()

    class FailingBuilder:
        def build(self, *_args: object, agent_visible: bool) -> ResearchPanel:
            assert not agent_visible
            raise RuntimeError("raw provider and panel details must not persist")

    service = FactorResearchService(
        database,
        panel_builder=FailingBuilder(),
        artifact_store=ResearchArtifactStore(tmp_path / "runtime"),
        clock=lambda: now,
    )
    version = service.register(candidate, "quant-run-1")
    try:
        with pytest.raises(RuntimeError, match="raw provider"):
            service._evaluate_final_locked(version.id, "golden-context")
    finally:
        database.engine.dispose()

    restarted = Database.from_path(database_path)
    restarted.initialize()
    try:
        with restarted.session_factory() as session:
            run = session.get(QuantResearchRunORM, "quant-run-1")
            assert run is not None and run.state == "failed"
            attempts = session.query(FactorJudgeAttemptORM).all()
            assert attempts == []
            assert session.query(FactorJudgeAttemptFailureORM).count() == 0
            assert session.query(FactorJudgeAttemptCompletionORM).count() == 0
            assert "raw provider" not in str(run.error_json)
    finally:
        restarted.engine.dispose()


def test_batch_candidate_judge_failure_does_not_terminalize_sibling_run(
    tmp_path: Path,
) -> None:
    database = database_with_run(tmp_path / "isolated-candidate-failure.sqlite3")
    now = datetime(2026, 8, 18, tzinfo=UTC)
    with database.session_factory.begin() as session:
        run = session.get(QuantResearchRunORM, "quant-run-1")
        assert run is not None
        run.context_id = "golden-context"
        session.add(
            ResearchContextSnapshotORM(
                id="golden-context",
                run_id="quant-run-1",
                checksum="b" * 64,
                relative_path="authorities/quant-run-1/context/manifest.json",
                manifest_json={},
                created_at=now,
            )
        )

    class FailingBuilder:
        def build(self, *_args: object, **_kwargs: object) -> ResearchPanel:
            raise RuntimeError("one candidate panel failed")

    service = FactorResearchService(
        database,
        panel_builder=FailingBuilder(),
        artifact_store=ResearchArtifactStore(tmp_path / "runtime"),
        clock=lambda: now,
    )
    version = service.register(judge_recipe(), "quant-run-1")
    try:
        with pytest.raises(RuntimeError, match="one candidate"):
            service.evaluate_final_candidate(version.id, "golden-context")
        with database.session_factory() as session:
            run = session.get(QuantResearchRunORM, "quant-run-1")
            assert run is not None
            assert run.state == "running"
            assert run.error_json is None
    finally:
        database.engine.dispose()


@pytest.mark.parametrize(
    ("failure_phase", "safe_error_code"),
    (
        ("panel", "judge_panel_failed"),
        ("execution", "judge_execution_failed"),
        ("artifact", "judge_artifact_failed"),
        ("serialization", "judge_serialization_failed"),
    ),
)
def test_each_final_judge_operational_failure_is_counted_closed_and_safe_after_restart(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure_phase: str,
    safe_error_code: str,
) -> None:
    from us_stock_quant.application import factor_research as factor_research_module
    from us_stock_quant.domain import factor_judge

    database_path = tmp_path / f"failed-{failure_phase}.sqlite3"
    database = database_with_run(database_path)
    now = datetime(2026, 8, 18, tzinfo=UTC)
    with database.session_factory.begin() as session:
        run = session.get(QuantResearchRunORM, "quant-run-1")
        assert run is not None
        run.context_id = "golden-context"
        session.add(
            ResearchContextSnapshotORM(
                id="golden-context",
                run_id="quant-run-1",
                checksum="b" * 64,
                relative_path="authorities/quant-run-1/context/manifest.json",
                manifest_json={},
                created_at=now,
            )
        )
    candidate = judge_recipe()
    code_checksum = canonical_checksum(
        {"compiler": "bounded-factor-expression-v1", "recipe": candidate.to_json()}
    )

    class Builder:
        def build(self, *_args: object, agent_visible: bool) -> ResearchPanel:
            if not agent_visible and failure_phase == "panel":
                raise RuntimeError("raw panel exception must not persist")
            return (
                development_panel(candidate, code_checksum)
                if agent_visible
                else judge_panel(candidate, code_checksum)
            )

    class PhaseArtifactStore(ResearchArtifactStore):
        def write_evaluation(self, evaluation_id: str, frames):  # type: ignore[no-untyped-def]
            result = super().write_evaluation(evaluation_id, frames)
            if failure_phase == "artifact":
                raise RuntimeError("raw artifact exception must not persist")
            return result

    if failure_phase == "execution":

        def fail_execution(*_args: object, **_kwargs: object) -> object:
            raise RuntimeError("raw execution exception must not persist")

        monkeypatch.setattr(factor_judge, "_evaluate_with_snapshot", fail_execution)
    elif failure_phase == "serialization":

        class FailingEvaluationSerialization:
            @classmethod
            def create(cls, **_kwargs: object) -> object:
                raise RuntimeError("raw serialization exception must not persist")

        monkeypatch.setattr(
            factor_research_module,
            "FactorEvaluation",
            FailingEvaluationSerialization,
        )

    artifact_store = PhaseArtifactStore(tmp_path / "runtime")
    ledger = AgentTrialLedger(database, clock=lambda: now)
    service = FactorResearchService(
        database,
        panel_builder=Builder(),
        artifact_store=artifact_store,
        trial_ledger=ledger,
        clock=lambda: now,
    )
    service.register(candidate, "quant-run-1")
    agent_attempt = ledger.reserve("quant-run-1", "golden-context", 1)
    ledger.record_proposal(agent_attempt.id, decode_agent_proposal(proposal(candidate)))
    ledger.complete(agent_attempt.id, verdict="KEEP")
    service.process_trial("quant-run-1", agent_attempt.id)
    try:
        with pytest.raises(RuntimeError, match=f"raw {failure_phase} exception"):
            service.lock_candidate(
                "quant-run-1",
                proposal(candidate),
                attempt_id=agent_attempt.id,
            )
    finally:
        database.engine.dispose()

    restarted = Database.from_path(database_path)
    restarted.initialize()
    try:
        with restarted.session_factory() as session:
            run = session.get(QuantResearchRunORM, "quant-run-1")
            assert run is not None
            assert run.state == "failed"
            assert run.error_json == {
                "code": "quant_research_failed",
                "message": "The quantitative research run failed.",
                "details": {},
                "retryable": False,
            }
            assert "raw" not in str(run.error_json)
            assert "raw" not in str(run.stop_reason)
            assert session.query(AgentTrialAttemptORM).count() == 1
            judge_attempts = session.query(FactorJudgeAttemptORM).all()
            assert session.query(FactorJudgeAttemptCompletionORM).count() == 0
            if failure_phase == "panel":
                assert judge_attempts == []
                issued_attempt_id = None
            else:
                assert len(judge_attempts) == 1
                assert judge_attempts[0].sequence == 2
                failure = session.get(FactorJudgeAttemptFailureORM, judge_attempts[0].id)
                assert failure is not None
                assert failure.terminal_state == "failed"
                assert failure.safe_error_code == safe_error_code
                issued_attempt_id = judge_attempts[0].id
        if issued_attempt_id is not None:
            with ResearchUnitOfWork(restarted) as unit:
                formal_failure = unit.factors.get_judge_failure(issued_attempt_id)
                assert formal_failure is not None
                assert formal_failure.attempt_id == issued_attempt_id
                assert formal_failure.sequence == 2
                assert formal_failure.safe_error_code == safe_error_code
                assert formal_failure.penalty_floor >= 0
                assert formal_failure.dispersion_floor >= 0
        evaluation_root = tmp_path / "runtime/research/factor-evaluations"
        assert not evaluation_root.exists() or list(evaluation_root.glob("[!.]*")) == []
    finally:
        restarted.engine.dispose()


def test_register_and_candidate_lock_are_linearized_against_post_lock_children(
    tmp_path: Path,
) -> None:
    database = database_with_run(tmp_path / "register-lock-race.sqlite3")
    now = datetime(2026, 8, 18, tzinfo=UTC)
    with database.session_factory.begin() as session:
        run = session.get(QuantResearchRunORM, "quant-run-1")
        assert run is not None
        run.context_id = "golden-context"
        session.add(
            ResearchContextSnapshotORM(
                id="golden-context",
                run_id="quant-run-1",
                checksum="b" * 64,
                relative_path="authorities/quant-run-1/context/manifest.json",
                manifest_json={},
                created_at=now,
            )
        )
    candidate = judge_recipe()
    child = recipe(window=21, parent=canonical_factor_id(candidate))
    code_checksum = canonical_checksum(
        {"compiler": "bounded-factor-expression-v1", "recipe": candidate.to_json()}
    )

    class Builder:
        def build(self, *_args: object, agent_visible: bool) -> ResearchPanel:
            return (
                development_panel(candidate, code_checksum)
                if agent_visible
                else judge_panel(candidate, code_checksum)
            )

    ledger = AgentTrialLedger(database, clock=lambda: now)
    service = FactorResearchService(
        database,
        panel_builder=Builder(),
        artifact_store=ResearchArtifactStore(tmp_path / "runtime"),
        trial_ledger=ledger,
        clock=lambda: now,
    )
    service.register(candidate, "quant-run-1")
    attempt = ledger.reserve("quant-run-1", "golden-context", 1)
    ledger.record_proposal(attempt.id, decode_agent_proposal(proposal(candidate)))
    ledger.complete(attempt.id, verdict="KEEP")
    service.process_trial("quant-run-1", attempt.id)
    register_checked_lock = Event()
    release_register = Event()

    def pause_after_lock_check(
        _connection: object,
        _cursor: object,
        statement: str,
        _parameters: object,
        _context: object,
        _executemany: bool,
    ) -> None:
        if (
            current_thread().name.startswith("child-register")
            and "FROM factor_candidate_locks" in statement
        ):
            register_checked_lock.set()
            if not release_register.wait(5):
                raise RuntimeError("register/lock race synchronization timed out")

    sqlalchemy_event.listen(database.engine, "after_cursor_execute", pause_after_lock_check)
    try:
        with (
            ThreadPoolExecutor(
                max_workers=1, thread_name_prefix="child-register"
            ) as register_executor,
            ThreadPoolExecutor(max_workers=1, thread_name_prefix="candidate-lock") as lock_executor,
        ):
            register_future = register_executor.submit(service.register, child, "quant-run-1")
            assert register_checked_lock.wait(2)
            lock_future = lock_executor.submit(
                lambda: service.lock_candidate(
                    "quant-run-1", proposal(candidate), attempt_id=attempt.id
                )
            )
            deadline = monotonic() + 2
            lock_won_before_release = False
            while monotonic() < deadline:
                with database.session_factory() as session:
                    if session.query(FactorCandidateLockORM).count() == 1:
                        lock_won_before_release = True
                        break
            release_register.set()
            if lock_won_before_release:
                with pytest.raises(ValueError, match="locked research run"):
                    register_future.result(timeout=5)
            else:
                assert register_future.result(timeout=5).id == canonical_factor_id(child)
            lock_future.result(timeout=30)
        with pytest.raises(ValueError, match="locked research run"):
            service.register(
                recipe(window=22, parent=canonical_factor_id(child)),
                "quant-run-1",
            )
    finally:
        release_register.set()
        sqlalchemy_event.remove(database.engine, "after_cursor_execute", pause_after_lock_check)
        database.engine.dispose()


def test_changed_candidate_requires_new_run_context_and_final_evaluation_identity(
    tmp_path: Path,
) -> None:
    database = database_with_run(tmp_path / "forked-generation.sqlite3")
    now = datetime(2026, 8, 18, tzinfo=UTC)
    with database.session_factory.begin() as session:
        first_run = session.get(QuantResearchRunORM, "quant-run-1")
        assert first_run is not None
        first_run.context_id = "generation-context-1"
        session.add_all(
            [
                ResearchContextSnapshotORM(
                    id="generation-context-1",
                    run_id="quant-run-1",
                    checksum="b" * 64,
                    relative_path="authorities/quant-run-1/context/manifest.json",
                    manifest_json={},
                    created_at=now,
                ),
                QuantResearchRunORM(
                    id="quant-run-2",
                    mode="live",
                    question="Fork the locked candidate in a fresh context.",
                    max_rounds=8,
                    include_trading_reports=False,
                    state="running",
                    current_node="autoquant_session",
                    completed_rounds=0,
                    context_id="generation-context-2",
                    campaign_id=None,
                    stop_reason=None,
                    error_json=None,
                    report_json=None,
                    created_at=now,
                    updated_at=now,
                ),
                ResearchContextSnapshotORM(
                    id="generation-context-2",
                    run_id="quant-run-2",
                    checksum="c" * 64,
                    relative_path="authorities/quant-run-2/context/manifest.json",
                    manifest_json={},
                    created_at=now,
                ),
            ]
        )
    first_candidate = judge_recipe()
    second_candidate = FactorRecipe.create(
        name=first_candidate.name,
        family=first_candidate.family,
        source_dependencies=first_candidate.source_dependencies,
        expression=first_candidate.expression,
        observation_policy=first_candidate.observation_policy,
        expected_direction=first_candidate.expected_direction,
        primary_horizon=first_candidate.primary_horizon,
        parent_factor_version_id=canonical_factor_id(first_candidate),
    )
    candidates = {
        canonical_factor_id(first_candidate): first_candidate,
        canonical_factor_id(second_candidate): second_candidate,
    }

    class Builder:
        def build(
            self,
            factor_version_id: str,
            context_snapshot_id: str,
            *,
            agent_visible: bool,
        ) -> ResearchPanel:
            candidate = candidates[factor_version_id]
            code_checksum = canonical_checksum(
                {"compiler": "bounded-factor-expression-v1", "recipe": candidate.to_json()}
            )
            context_checksum = "b" * 64 if context_snapshot_id.endswith("1") else "c" * 64
            return (
                development_panel(
                    candidate,
                    code_checksum,
                    context_snapshot_id,
                    context_checksum,
                )
                if agent_visible
                else judge_panel(
                    candidate,
                    code_checksum,
                    context_snapshot_id,
                    context_checksum,
                )
            )

    ledger = AgentTrialLedger(database, clock=lambda: now)
    service = FactorResearchService(
        database,
        panel_builder=Builder(),
        artifact_store=ResearchArtifactStore(tmp_path / "runtime"),
        trial_ledger=ledger,
        clock=lambda: now,
    )
    try:
        first_attempt = ledger.reserve("quant-run-1", "generation-context-1", 1)
        ledger.record_proposal(first_attempt.id, proposal(first_candidate))
        ledger.complete(first_attempt.id, verdict="KEEP")
        service.process_trial("quant-run-1", first_attempt.id)
        first_lock = service.lock_candidate(
            "quant-run-1",
            proposal(first_candidate),
            attempt_id=first_attempt.id,
        )

        second_attempt = ledger.reserve("quant-run-2", "generation-context-2", 1)
        ledger.record_proposal(second_attempt.id, proposal(second_candidate))
        ledger.complete(second_attempt.id, verdict="KEEP")
        service.process_trial("quant-run-2", second_attempt.id)
        second_lock = service.lock_candidate(
            "quant-run-2",
            proposal(second_candidate),
            attempt_id=second_attempt.id,
        )

        assert first_lock.lock_id != second_lock.lock_id
        assert first_lock.context_snapshot_id != second_lock.context_snapshot_id
        assert first_lock.factor_version_ids != second_lock.factor_version_ids
        assert first_lock.evaluations[0].id != second_lock.evaluations[0].id
        with database.session_factory() as session:
            assert session.query(FactorCandidateLockORM).count() == 2
            assert session.query(FactorCandidateLockCompletionORM).count() == 2
            assert session.query(FactorJudgeAttemptORM).count() == 2
            assert session.query(FactorJudgeAttemptCompletionORM).count() == 2
    finally:
        database.engine.dispose()


def test_content_addressed_factor_is_reused_with_run_local_evaluation_authority(
    tmp_path: Path,
) -> None:
    database = database_with_run(tmp_path / "cross-run-factor-reuse.sqlite3")
    now = datetime(2026, 8, 18, tzinfo=UTC)
    with database.session_factory.begin() as session:
        first_run = session.get(QuantResearchRunORM, "quant-run-1")
        assert first_run is not None
        first_run.context_id = "reuse-context-1"
        session.add_all(
            [
                ResearchContextSnapshotORM(
                    id="reuse-context-1",
                    run_id="quant-run-1",
                    checksum="b" * 64,
                    relative_path="authorities/quant-run-1/context/manifest.json",
                    manifest_json={},
                    created_at=now,
                ),
                QuantResearchRunORM(
                    id="quant-run-2",
                    mode="live",
                    question="Re-evaluate the same content in a fresh context.",
                    max_rounds=8,
                    include_trading_reports=False,
                    state="running",
                    current_node="autoquant_session",
                    completed_rounds=0,
                    context_id="reuse-context-2",
                    campaign_id=None,
                    stop_reason=None,
                    error_json=None,
                    report_json=None,
                    created_at=now,
                    updated_at=now,
                ),
                ResearchContextSnapshotORM(
                    id="reuse-context-2",
                    run_id="quant-run-2",
                    checksum="c" * 64,
                    relative_path="authorities/quant-run-2/context/manifest.json",
                    manifest_json={},
                    created_at=now,
                ),
            ]
        )
    candidate = judge_recipe()
    factor_id = canonical_factor_id(candidate)
    code_checksum = canonical_checksum(
        {"compiler": "bounded-factor-expression-v1", "recipe": candidate.to_json()}
    )

    class Builder:
        def build(
            self,
            factor_version_id: str,
            context_snapshot_id: str,
            *,
            agent_visible: bool,
        ) -> ResearchPanel:
            assert factor_version_id == factor_id
            context_checksum = "b" * 64 if context_snapshot_id.endswith("1") else "c" * 64
            return (
                development_panel(
                    candidate,
                    code_checksum,
                    context_snapshot_id,
                    context_checksum,
                )
                if agent_visible
                else judge_panel(
                    candidate,
                    code_checksum,
                    context_snapshot_id,
                    context_checksum,
                )
            )

    ledger = AgentTrialLedger(database, clock=lambda: now)
    service = FactorResearchService(
        database,
        panel_builder=Builder(),
        artifact_store=ResearchArtifactStore(tmp_path / "runtime"),
        trial_ledger=ledger,
        clock=lambda: now,
    )
    try:
        first_attempt = ledger.reserve("quant-run-1", "reuse-context-1", 1)
        ledger.record_proposal(first_attempt.id, proposal(candidate))
        ledger.complete(first_attempt.id, verdict="KEEP")
        first_evaluations = service.process_trial("quant-run-1", first_attempt.id)

        second_attempt = ledger.reserve("quant-run-2", "reuse-context-2", 1)
        ledger.record_proposal(second_attempt.id, proposal(candidate))
        ledger.complete(second_attempt.id, verdict="KEEP")
        second_evaluations = service.process_trial("quant-run-2", second_attempt.id)
        second_lock = service.lock_candidate(
            "quant-run-2",
            proposal(candidate),
            attempt_id=second_attempt.id,
        )

        assert first_evaluations[0].factor_version_id == factor_id
        assert second_evaluations[0].factor_version_id == factor_id
        assert first_evaluations[0].run_id == "quant-run-1"
        assert second_evaluations[0].run_id == "quant-run-2"
        assert second_lock.factor_version_ids == (factor_id,)
        assert second_lock.context_snapshot_id == "reuse-context-2"
        with database.session_factory() as session:
            assert (
                session.query(FactorVersionORM).filter(FactorVersionORM.id == factor_id).count()
                == 1
            )
            assert session.query(FactorDevelopmentEvaluationORM).count() == 2
    finally:
        database.engine.dispose()
