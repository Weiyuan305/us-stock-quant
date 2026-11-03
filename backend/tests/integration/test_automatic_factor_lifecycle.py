# ruff: noqa: E402
from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from sqlalchemy.exc import IntegrityError

BACKEND_ROOT = Path(__file__).resolve().parents[2]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from tests.application.test_factor_research import (
    development_panel,
    judge_panel,
    judge_recipe,
    proposal,
)
from tests.application.test_quant_research import ContextExporter, Harness
from tests.application.test_strategy_backtests import _qualified_metrics
from tests.domain.test_factor_judge import (
    _generate_golden_fixture,
    _judge,
    _panel_from_frame,
    _recipe,
    _trials,
)
from us_stock_quant.application.factor_evidence import FactorEvidenceService
from us_stock_quant.application.factor_lifecycle import FactorLifecycleService
from us_stock_quant.application.factor_research import AgentTrialLedger, FactorResearchService
from us_stock_quant.application.point_in_time import ResearchPanel
from us_stock_quant.application.quant_research import (
    HarnessResult,
    QuantResearchService,
    ResearchContextArtifact,
)
from us_stock_quant.application.strategy_backtests import (
    PROMOTION_SCENARIOS,
    evaluate_strategy_gates,
)
from us_stock_quant.application.strategy_compiler import StrategyCompiler
from us_stock_quant.domain.factor_judge import evaluate_expression
from us_stock_quant.domain.factor_lifecycle import FactorLifecycleState
from us_stock_quant.domain.research_protocol import canonical_factor_id
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    ActiveStrategyORM,
    BacktestORM,
    BacktestScenarioORM,
    BacktestScenarioPartitionORM,
    DataSnapshotORM,
    FactorEvaluationORM,
    QuantResearchRunORM,
    ResearchContextSnapshotORM,
    StrategyBacktestTrialCompletionORM,
    StrategyBacktestTrialORM,
    StrategyVersionORM,
)
from us_stock_quant.infrastructure.research_artifacts import ResearchArtifactStore

NOW = datetime(2026, 9, 2, 15, tzinfo=UTC)
FIXED_SCENARIOS = tuple(item.code for item in PROMOTION_SCENARIOS)
FIXED_BENCHMARKS = ("SPY", "investable_equal_weight")


@dataclass(frozen=True)
class _Gate:
    state: str


class _PersistedFixedBacktest:
    scenarios = FIXED_SCENARIOS
    benchmarks = FIXED_BENCHMARKS

    def __init__(self, database: Database) -> None:
        self.database = database
        self.calls: list[tuple[str, str, str]] = []
        self.backtest_id = "closed-loop-backtest"
        self.trial_id = "closed-loop-trial"

    def run(
        self,
        strategy_version_id: str,
        context_snapshot_id: str,
        *,
        protocol: str,
    ) -> SimpleNamespace:
        self.calls.append((strategy_version_id, context_snapshot_id, protocol))
        with self.database.session_factory.begin() as session:
            strategy = session.get(StrategyVersionORM, strategy_version_id)
            context = session.get(ResearchContextSnapshotORM, context_snapshot_id)
            active = session.get(ActiveStrategyORM, "live")
            assert strategy is not None and context is not None and active is not None
            formal_strategy = session.get(StrategyVersionORM, active.strategy_version_id)
            assert formal_strategy is not None
            if session.get(BacktestORM, self.backtest_id) is None:
                session.add(
                    DataSnapshotORM(
                        id="closed-loop-snapshot",
                        mode="live",
                        state="fresh",
                        latest_session=date(2026, 9, 1),
                        manifest_json={"authority": "fixed-offline-lifecycle-fixture-v1"},
                        checksum="8" * 64,
                        active=False,
                        created_at=NOW,
                    )
                )
                session.flush()
                session.add(
                    BacktestORM(
                        id=self.backtest_id,
                        snapshot_id="closed-loop-snapshot",
                        mode="live",
                        strategy="automatic-factor-lifecycle-v1",
                        strategy_version_id=strategy_version_id,
                        parameters_json={
                            "scenarios": list(self.scenarios),
                            "benchmarks": list(self.benchmarks),
                        },
                        metrics_json={"gates": [{"code": "fixture", "state": "passed"}]},
                        checksum="9" * 64,
                        created_at=NOW,
                    )
                )
                session.flush()
                scenario_ids: dict[str, str] = {}
                for scenario in PROMOTION_SCENARIOS:
                    scenario_id = f"closed-loop-{scenario.code}"
                    scenario_ids[scenario.code] = scenario_id
                    session.add(
                        BacktestScenarioORM(
                            id=scenario_id,
                            backtest_id=self.backtest_id,
                            strategy_version_id=strategy_version_id,
                            protocol="promotion",
                            scenario=scenario.code,
                            execution_protocol_json={"execution": scenario.execution},
                            start_session=date(2025, 1, 2),
                            end_session=date(2026, 9, 1),
                            folds_json=[],
                            costs_json={"cost_bps": scenario.cost_bps},
                            delay_sessions=1 if scenario.code == "delay_one_session" else 0,
                            capacity_json={"maximum_adv_participation": 0.05},
                            metrics_json={},
                            checksum=canonical_checksum({"fixture_scenario": scenario.code}),
                            created_at=NOW,
                        )
                    )
                session.flush()
                session.add(
                    StrategyBacktestTrialORM(
                        id=self.trial_id,
                        run_id=strategy.created_by_run_id,
                        strategy_version_id=strategy_version_id,
                        formal_strategy_version_id=formal_strategy.id,
                        active_strategy_event_id=active.activation_event_id,
                        active_strategy_lock_version=active.lock_version,
                        context_snapshot_id=context_snapshot_id,
                        protocol="promotion",
                        semantic_checksum="1" * 64,
                        strategy_content_checksum=strategy.content_checksum,
                        formal_strategy_content_checksum=formal_strategy.content_checksum,
                        context_checksum=context.checksum,
                        input_checksum="2" * 64,
                        evidence_checksum="3" * 64,
                        formal_evidence_checksum="4" * 64,
                        reservation_checksum="5" * 64,
                        created_at=NOW,
                    )
                )
                session.flush()
                benchmark_payload = {
                    "benchmarks": [
                        {"name": "SPY", "points": []},
                        {"name": "investable_equal_weight", "points": []},
                    ]
                }
                session.add(
                    BacktestScenarioPartitionORM(
                        id="closed-loop-base-partition",
                        trial_id=self.trial_id,
                        scenario_id=scenario_ids["base_open"],
                        scenario_code="base_open",
                        partition="full",
                        start_session=date(2025, 1, 2),
                        end_session=date(2026, 9, 1),
                        axis_json=["2025-01-02", "2026-09-01"],
                        axis_checksum="a" * 64,
                        candidate_result_json=benchmark_payload,
                        candidate_result_checksum="b" * 64,
                        formal_result_json=benchmark_payload,
                        formal_result_checksum="c" * 64,
                        comparison_metrics_json={},
                        authority_json={"authority": "fixed-offline-lifecycle-fixture-v1"},
                        artifact_manifest_json={"files": []},
                        checksum="d" * 64,
                        created_at=NOW,
                    )
                )
                session.add(
                    StrategyBacktestTrialCompletionORM(
                        trial_id=self.trial_id,
                        status="completed",
                        reason_code=None,
                        scenario_results_checksum="e" * 64,
                        gates_checksum="f" * 64,
                        strategy_content_checksum=strategy.content_checksum,
                        context_checksum=context.checksum,
                        input_checksum="2" * 64,
                        evidence_checksum="3" * 64,
                        formal_evidence_checksum="4" * 64,
                        dsr_evidence_json={"status": "completed"},
                        completion_checksum="5" * 64,
                        completed_at=NOW,
                    )
                )
        return SimpleNamespace(
            id=self.backtest_id,
            status="completed",
            gates=(_Gate("passed"),),
        )

    def trial_id_for_run(self, backtest_id: str) -> str:
        assert backtest_id == self.backtest_id
        return self.trial_id

    def completed_lifecycle_outcome(
        self,
        strategy_version_id: str,
        context_snapshot_id: str,
    ) -> tuple[str, str, tuple[str, ...]] | None:
        del strategy_version_id, context_snapshot_id
        return self.backtest_id, self.trial_id, ("passed",)


def _active_checksum(database: Database) -> str:
    with database.session_factory() as session:
        active = session.get(ActiveStrategyORM, "live")
        assert active is not None
        return canonical_checksum(
            {
                "strategy_version_id": active.strategy_version_id,
                "activation_event_id": active.activation_event_id,
                "lock_version": active.lock_version,
            }
        )


def _panel_with_authority(
    panel: ResearchPanel,
    *,
    code_checksum: str,
    context_id: str,
    context_checksum: str,
) -> ResearchPanel:
    def plain(value: object) -> object:
        if isinstance(value, Mapping):
            return {key: plain(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [plain(item) for item in value]
        return value

    manifest = plain(panel.manifest)
    assert isinstance(manifest, dict)
    manifest["factor_code_checksum"] = code_checksum
    manifest["context_snapshot_id"] = context_id
    if manifest["agent_visible"] is False:
        manifest["context_checksum"] = context_checksum
    return ResearchPanel(
        factor_version_id=panel.factor_version_id,
        context_snapshot_id=context_id,
        features=panel.features,
        forward_returns=panel.forward_returns,
        universe=panel.universe,
        coverage=panel.coverage,
        manifest_checksum=canonical_checksum(manifest),
        development_sessions=panel.development_sessions,
        holdout_sessions=panel.holdout_sessions,
        manifest=manifest,
    )


def _persist_random_noise_negative_control(
    database: Database,
    artifact_root: Path,
) -> str:
    run_id = "negative-control-run"
    context_id = "negative-control-context"
    context_checksum = "7" * 64
    with database.session_factory.begin() as session:
        session.add(
            QuantResearchRunORM(
                id=run_id,
                mode="live",
                question="CI deterministic random-noise negative control",
                max_rounds=3,
                include_trading_reports=False,
                state="running",
                current_node="autoquant_session",
                completed_rounds=0,
                context_id=context_id,
                campaign_id=None,
                stop_reason=None,
                error_json=None,
                report_json=None,
                created_at=NOW,
                updated_at=NOW,
            )
        )
        session.add(
            ResearchContextSnapshotORM(
                id=context_id,
                run_id=run_id,
                checksum=context_checksum,
                relative_path="negative-controls/random-noise/context.json",
                manifest_json={"mode": "live", "negative_control": "random_noise"},
                created_at=NOW,
            )
        )

    recipe = _recipe(name="CI deterministic random-noise negative control")
    exact_proposal = proposal(recipe)
    code_checksum = canonical_checksum(
        {"compiler": "bounded-factor-expression-v1", "recipe": recipe.to_json()}
    )
    frame = _generate_golden_fixture()
    frame["signal"] = np.random.default_rng(20260902).standard_normal(len(frame))

    class _NegativeControlBuilder:
        def build(
            self,
            factor_version_id: str,
            context_snapshot_id: str,
            *,
            agent_visible: bool,
        ) -> ResearchPanel:
            assert factor_version_id == canonical_factor_id(recipe)
            assert context_snapshot_id == context_id
            return _panel_with_authority(
                _panel_from_frame(frame, recipe=recipe, agent_visible=agent_visible),
                code_checksum=code_checksum,
                context_id=context_id,
                context_checksum=context_checksum,
            )

    ledger = AgentTrialLedger(database, clock=lambda: NOW)
    artifacts = ResearchArtifactStore(artifact_root)
    service = FactorResearchService(
        database,
        panel_builder=_NegativeControlBuilder(),
        artifact_store=artifacts,
        trial_ledger=ledger,
        clock=lambda: NOW,
    )
    attempt = ledger.reserve(run_id, context_id, 1)
    ledger.record_proposal(attempt.id, exact_proposal)
    ledger.complete(attempt.id, verdict="KEEP")
    service.process_trial(run_id, attempt.id)
    locked = service.lock_candidate(run_id, exact_proposal, attempt_id=attempt.id)
    evaluation = locked.evaluations[0]
    assert evaluation.verdict in {"blocked", "failed"}

    evidence = FactorEvidenceService(database, artifacts, ledger).read(canonical_factor_id(recipe))
    assert evidence is not None
    # The negative control completed its Judge and was statistically rejected;
    # it is not a retryable execution crash. Keep the immutable verdict separate.
    assert evaluation.verdict == "failed"
    assert evidence.lifecycle_state == "rejected"
    assert evidence.first_hard_failure is not None
    with pytest.raises(IntegrityError, match="immutable"):
        with database.engine.begin() as connection:
            connection.exec_driver_sql(
                "UPDATE factor_evaluations SET verdict='qualified' WHERE id=?",
                (evaluation.id,),
            )
    with database.session_factory() as session:
        stored = session.get(FactorEvaluationORM, evaluation.id)
        assert stored is not None
        assert stored.verdict == evaluation.verdict
        assert stored.checksum == evaluation.checksum
    return evaluation.id


def test_phrase_to_shadow_candidate_is_complete_idempotent_and_not_active(
    tmp_path: Path,
) -> None:
    runtime = tmp_path / "runtime"
    database = Database.from_path(runtime / "quant.sqlite3")
    database.initialize()
    ledger = AgentTrialLedger(database, clock=lambda: NOW)
    recipe = judge_recipe()
    exact_proposal = proposal(recipe)
    artifacts = ResearchArtifactStore(tmp_path / "factor-artifacts")
    code_checksum = canonical_checksum(
        {"compiler": "bounded-factor-expression-v1", "recipe": recipe.to_json()}
    )

    class _Exporter(ContextExporter):
        def freeze(self, run_id: str, **kwargs: object) -> ResearchContextArtifact:
            artifact = super().freeze(run_id, **kwargs)  # type: ignore[arg-type]
            return ResearchContextArtifact(
                id="golden-context",
                checksum="b" * 64,
                relative_path=artifact.relative_path,
                manifest={
                    **artifact.manifest,
                    "strategy_id": "strategy-price-baseline-v2",
                    "snapshot_id": "closed-loop-snapshot",
                },
                agent_relative_path=artifact.agent_relative_path,
                agent_manifest=artifact.agent_manifest,
            )

    class _Harness(Harness):
        def run(self, context, *, question: str, max_rounds: int, run_id: str):  # type: ignore[no-untyped-def]
            del question, max_rounds
            attempt = ledger.reserve(run_id, context.id, 1)
            ledger.record_proposal(attempt.id, exact_proposal)
            ledger.complete(attempt.id, verdict="KEEP")
            return HarnessResult(
                campaign_id="automatic-lifecycle-campaign",
                status="stopped",
                reason="The preregistered candidate reached the fixed boundary.",
                rounds_completed=1,
                verdicts={"KEEP": 1, "REVERT": 0, "CRASH": 0},
                report={"conclusion": exact_proposal["conclusion"]},
                trials=(
                    {
                        "round": 1,
                        "verdict": "KEEP",
                        "experiment_id": "automatic-lifecycle-experiment",
                        "attempt_id": attempt.id,
                        "proposal": exact_proposal,
                    },
                ),
            )

    class _Builder:
        def build(
            self,
            factor_version_id: str,
            context_snapshot_id: str,
            *,
            agent_visible: bool,
        ):  # type: ignore[no-untyped-def]
            del factor_version_id, context_snapshot_id
            return (
                development_panel(recipe, code_checksum)
                if agent_visible
                else judge_panel(recipe, code_checksum)
            )

    backtests = _PersistedFixedBacktest(database)
    lifecycle = FactorLifecycleService(database, backtests, clock=lambda: NOW)
    research = QuantResearchService(
        database,
        tmp_path / "quant-research",
        exporter=_Exporter(tmp_path / "quant-research"),
        harness=_Harness(),
        factor_research=FactorResearchService(
            database,
            panel_builder=_Builder(),
            artifact_store=artifacts,
            trial_ledger=ledger,
            clock=lambda: NOW,
        ),
        strategy_compiler=StrategyCompiler(database, artifact_store=artifacts, clock=lambda: NOW),
        trial_ledger=ledger,
        lifecycle=lifecycle,
        inline=True,
    )
    try:
        active_before = _active_checksum(database)
        run_id = research.create(
            question="12-1 momentum with quality confirmation",
            max_rounds=3,
            include_trading_reports=False,
        )
        research.approve(run_id)

        run = research.get(run_id)
        assert run is not None
        first = lifecycle.snapshot_for_run(run_id)
        resumed = lifecycle.run(first.id)

        assert run["state"] == "succeeded"
        assert len(run["formal_factor_version_ids"]) == 1
        assert len(run["formal_evaluation_ids"]) == 1
        assert first == resumed
        assert first.state is FactorLifecycleState.STRATEGY_CANDIDATE
        assert first.backtest_id == backtests.backtest_id
        assert first.backtest_trial_id == backtests.trial_id
        assert backtests.scenarios == FIXED_SCENARIOS
        assert backtests.benchmarks == FIXED_BENCHMARKS
        assert len(backtests.calls) == 1
        assert _active_checksum(database) == active_before

        negative_control_evaluation_id = _persist_random_noise_negative_control(
            database,
            tmp_path / "negative-control-artifacts",
        )
        output = tmp_path / "automatic-factor-lifecycle-verification.json"
        verification = subprocess.run(
            [
                sys.executable,
                str(BACKEND_ROOT.parent / "scripts" / "verify-factor-lifecycle.py"),
                "--mode",
                "offline",
                "--runtime",
                str(runtime),
                "--run-id",
                run_id,
                "--max-rounds",
                "3",
                "--negative-control-evaluation-id",
                negative_control_evaluation_id,
                "--output",
                str(output),
            ],
            cwd=BACKEND_ROOT.parent,
            check=False,
            capture_output=True,
            text=True,
            shell=False,
        )
        report = json.loads(output.read_text(encoding="utf-8"))
        assert verification.returncode == 0
        assert report["verified"] is True
        assert report["backtest"]["scenarios"] == sorted(FIXED_SCENARIOS)
        assert report["backtest"]["benchmarks"] == list(FIXED_BENCHMARKS)
        assert report["negative_control_gate"]["passed"] is True
        assert report["negative_control_gate"]["verdict"] in {"blocked", "failed"}
        assert report["active_strategy_unchanged"] is True
    finally:
        research.close()
        database.engine.dispose()


def test_fixed_negative_controls_fail_closed_at_their_own_gate() -> None:
    frame = _generate_golden_fixture()

    random_noise = frame.copy()
    random_noise["signal"] = np.random.default_rng(20260902).standard_normal(len(frame))
    random_panel = _panel_from_frame(random_noise)
    random_evaluation = _judge(random_panel, completed_trials=_trials(1)).evaluate(
        _recipe(), random_panel
    )
    assert random_evaluation.verdict in {"blocked", "failed"}

    with pytest.raises(ValueError, match="column is unavailable"):
        evaluate_expression(
            {"operator": "column", "name": "forward_return_20d"},
            random_panel.features,
        )

    cliff_gates = evaluate_strategy_gates(_qualified_metrics(better_fold_ratio=0.20))
    assert next(item for item in cliff_gates if item.code == "walk_forward_majority").state == (
        "failed"
    )

    turnover_cost_gates = evaluate_strategy_gates(
        _qualified_metrics(cost_30bps_ir=-0.1, breakeven_cost_multiple=0.5)
    )
    failed = {item.code for item in turnover_cost_gates if item.state == "failed"}
    assert {"cost_30bps_ir", "breakeven_cost"} <= failed
