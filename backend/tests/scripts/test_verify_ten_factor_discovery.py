# ruff: noqa: E402
from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import asdict
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

BACKEND_ROOT = Path(__file__).parents[2]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from tests.application.test_strategy_backtests import (
    DeterministicRunner,
    FixedInputAuthority,
)
from tests.application.test_strategy_backtests import (
    _inputs as baseline_inputs,
)
from tests.application.test_strategy_backtests import (
    _sessions as strategy_sessions,
)
from tests.infrastructure.test_backtest_evidence import (
    _persist_task4_context,
)
from tests.infrastructure.test_backtest_evidence import (
    _repository as backtest_evidence_repository,
)
from us_stock_quant.application.factor_blend import (
    FactorBlendCandidate,
    FactorFamilyEqualCompiler,
)
from us_stock_quant.application.factor_discovery import FactorDiscoveryService
from us_stock_quant.application.factor_research import AgentTrialLedger, FactorResearchService
from us_stock_quant.application.strategy_backtests import (
    StrategyBacktestService,
    _strategy_backtest_inputs,
)
from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.factor_discovery import public_evidence_ten_v1
from us_stock_quant.domain.factor_judge import purged_walk_forward
from us_stock_quant.domain.factor_lifecycle import FactorLifecycleJob, FactorLifecycleState
from us_stock_quant.domain.research_protocol import (
    FACTOR_PROMOTION_V1,
    StrategyFactor,
    StrategyRecipe,
    canonical_strategy_content_checksum,
    canonical_strategy_id,
)
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.domain.strategy_backtest import (
    BenchmarkPoint,
    DailyPortfolioPoint,
    StrategyBacktestResult,
)
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.factor_research_schema_v0011 import BASELINE_ID
from us_stock_quant.infrastructure.orm import (
    BacktestORM,
    BacktestScenarioPartitionORM,
    FactorDevelopmentEvaluationORM,
    FactorDiscoveryCandidateORM,
    FactorDiscoveryEventORM,
    FactorEvaluationORM,
    FactorJudgeAttemptCompletionORM,
    FactorJudgeAttemptORM,
    FactorLifecycleJobORM,
    FactorVersionORM,
    QuantResearchRunORM,
    ResearchContextSnapshotORM,
    StrategyVersionFactorORM,
    StrategyVersionORM,
)
from us_stock_quant.infrastructure.research_artifacts import ResearchArtifactStore

ROOT = Path(__file__).parents[3]
SCRIPT = ROOT / "scripts" / "verify-ten-factor-discovery.py"
NOW = datetime(2026, 9, 4, 12, tzinfo=UTC)


def _module():  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location("verify_ten_factor_discovery", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _event(sequence: int, previous: str | None, **changes: object):  # type: ignore[no-untyped-def]
    body = {
        "batch_id": "batch-1",
        "candidate_id": "candidate-1",
        "sequence": sequence,
        "event_type": "registered",
        "from_state": None,
        "to_state": "registered",
        "payload": {},
        "previous_checksum": previous,
    }
    body.update(changes)
    return SimpleNamespace(
        batch_id=body["batch_id"],
        candidate_id=body["candidate_id"],
        sequence=body["sequence"],
        event_type=body["event_type"],
        from_state=body["from_state"],
        to_state=body["to_state"],
        payload_json=body["payload"],
        previous_checksum=body["previous_checksum"],
        checksum=canonical_checksum(body),
    )


def test_event_chain_rejects_sequence_or_checksum_drift() -> None:
    module = _module()
    first = _event(1, None)
    second = _event(
        2,
        first.checksum,
        event_type="qualified",
        from_state="judge_locked",
        to_state="qualified",
    )

    assert module.validate_event_chain("batch-1", (first, second)) == first.checksum
    second.previous_checksum = "0" * 64
    assert module.validate_event_chain("batch-1", (first, second)) is None


def test_created_blend_requires_family_equal_normalized_weights() -> None:
    module = _module()
    included = ["factor-a", "factor-b", "factor-c"]
    payload = {
        "state": "created",
        "included_factor_ids": included,
        "weights": {item: 1 / 3 for item in included},
        "excluded": {},
        "correlation_evidence_checksum": "a" * 64,
    }
    payload["checksum"] = canonical_checksum(
        {"authority": "northstar-factor-family-equal-v1", **payload}
    )
    families = {"factor-a": "momentum", "factor-b": "quality", "factor-c": "value"}

    assert (
        module.validate_created_blend(
            payload,
            families,
            qualified_factor_ids=frozenset(included),
        )
        is True
    )
    payload["weights"]["factor-a"] = 0.9
    assert (
        module.validate_created_blend(
            payload,
            families,
            qualified_factor_ids=frozenset(included),
        )
        is False
    )


def test_created_blend_rejects_unqualified_negative_or_unequal_family_weights() -> None:
    module = _module()
    included = ["mom-a", "mom-b", "quality", "value"]
    families = {
        "mom-a": "momentum",
        "mom-b": "momentum",
        "quality": "quality",
        "value": "value",
    }

    def payload(weights: dict[str, float]) -> dict[str, object]:
        value: dict[str, object] = {
            "state": "created",
            "included_factor_ids": included,
            "weights": weights,
            "excluded": {},
            "correlation_evidence_checksum": "a" * 64,
        }
        value["checksum"] = canonical_checksum(
            {"authority": "northstar-factor-family-equal-v1", **value}
        )
        return value

    valid = payload({"mom-a": 1 / 6, "mom-b": 1 / 6, "quality": 1 / 3, "value": 1 / 3})
    assert (
        module.validate_created_blend(
            valid,
            families,
            qualified_factor_ids=frozenset(included),
        )
        is True
    )
    assert (
        module.validate_created_blend(
            valid,
            families,
            qualified_factor_ids=frozenset({"mom-a", "quality", "value"}),
        )
        is False
    )

    negative = payload({"mom-a": -0.1, "mom-b": 13 / 30, "quality": 1 / 3, "value": 1 / 3})
    assert (
        module.validate_created_blend(
            negative,
            families,
            qualified_factor_ids=frozenset(included),
        )
        is False
    )

    unequal = payload({"mom-a": 0.1, "mom-b": 7 / 30, "quality": 1 / 3, "value": 1 / 3})
    assert (
        module.validate_created_blend(
            unequal,
            families,
            qualified_factor_ids=frozenset(included),
        )
        is False
    )


def _context_manifest(
    run_id: str,
    *,
    warmup_sessions: int = 252,
    outer_gap: bool = False,
) -> dict[str, object]:
    calendar = TradingCalendar()
    required_research = (
        FACTOR_PROMOTION_V1.minimum_price_market_sessions
        + FACTOR_PROMOTION_V1.holdout_sessions
        + FACTOR_PROMOTION_V1.purge_sessions
        + FACTOR_PROMOTION_V1.strategy_holdout_sessions
    )
    source = calendar.sessions_in_range(date(2014, 1, 2), date(2026, 12, 31))
    selected = source[: warmup_sessions + required_research + int(outer_gap)]
    development_start = warmup_sessions
    holdout_start = development_start + FACTOR_PROMOTION_V1.minimum_price_market_sessions
    embargo_start = holdout_start + FACTOR_PROMOTION_V1.holdout_sessions
    outer_start = embargo_start + FACTOR_PROMOTION_V1.purge_sessions
    partitions = {
        "warmup_sessions": [item.isoformat() for item in selected[:development_start]],
        "development_sessions": [
            item.isoformat() for item in selected[development_start:holdout_start]
        ],
        "factor_holdout_sessions": [
            item.isoformat() for item in selected[holdout_start:embargo_start]
        ],
        "factor_to_strategy_embargo_sessions": [
            item.isoformat() for item in selected[embargo_start:outer_start]
        ],
        "strategy_holdout_sessions": [
            item.isoformat()
            for item in selected[
                outer_start + int(outer_gap) : outer_start
                + int(outer_gap)
                + FACTOR_PROMOTION_V1.strategy_holdout_sessions
            ]
        ],
    }
    expected_sessions = [
        item
        for name in (
            "warmup_sessions",
            "development_sessions",
            "factor_holdout_sessions",
            "factor_to_strategy_embargo_sessions",
            "strategy_holdout_sessions",
        )
        for item in partitions[name]
    ]
    without_checksum = {
        "schema_version": 1,
        "mode": "live",
        "run_id": run_id,
        "latest_session": expected_sessions[-1],
        "market_data": {
            "calendar": "XNYS",
            "expected_sessions": expected_sessions,
            "partitions": partitions,
            "first_session": expected_sessions[0],
            "last_session": expected_sessions[-1],
        },
    }
    return {
        **without_checksum,
        "context_checksum": canonical_checksum(without_checksum),
    }


def _valid_factor_partitions(
    context_manifest: Mapping[str, object] | None = None,
) -> dict[str, object]:
    market_data = None if context_manifest is None else context_manifest.get("market_data")
    frozen = market_data.get("partitions") if isinstance(market_data, Mapping) else None
    if isinstance(frozen, Mapping):
        return {
            "development_sessions": list(frozen["development_sessions"]),
            "holdout_sessions": list(frozen["factor_holdout_sessions"]),
            "factor_to_strategy_embargo_sessions": list(
                frozen["factor_to_strategy_embargo_sessions"]
            ),
            "strategy_holdout_sessions": [],
        }
    axis = TradingCalendar().sessions_in_range(date(2015, 1, 2), date(2022, 12, 30))
    development_end = FACTOR_PROMOTION_V1.minimum_price_market_sessions
    holdout_end = development_end + FACTOR_PROMOTION_V1.holdout_sessions
    embargo_end = holdout_end + FACTOR_PROMOTION_V1.purge_sessions
    selected = axis[:embargo_end]
    assert len(selected) == embargo_end
    return {
        "development_sessions": [item.isoformat() for item in selected[:development_end]],
        "holdout_sessions": [item.isoformat() for item in selected[development_end:holdout_end]],
        "factor_to_strategy_embargo_sessions": [
            item.isoformat() for item in selected[holdout_end:embargo_end]
        ],
        "strategy_holdout_sessions": [],
    }


def _artifact_frames(
    *,
    evaluation_id: str,
    factor_version_id: str,
    context_snapshot_id: str,
    data_manifest_checksum: str,
    verdict: str,
) -> dict[str, object]:
    return {
        "rolling_metrics": pd.DataFrame(
            [
                {
                    "horizon": 20,
                    "pearson_ic": 0.05,
                    "rank_ic": 0.05,
                    "icir": 0.5,
                    "direction_hit_rate": 0.75,
                }
            ]
        ),
        "quintile_returns": pd.DataFrame([{"horizon": 20, "quintile_spread": 0.02}]),
        "neutralization_residuals": pd.DataFrame([{"neutralized_rank_ic": 0.03, "turnover": 0.2}]),
        "gate_evidence": {
            "gates": [
                {
                    "code": "minimum_rank_ic_20d",
                    "state": "passed" if verdict == "qualified" else "failed",
                    "actual": 0.05 if verdict == "qualified" else 0.0,
                    "threshold": 0.02,
                    "hard": True,
                    "reason": "The fixed gate was evaluated.",
                }
            ],
            "ablation": {
                "baseline_gross_sharpe": 0.2,
                "baseline_net_sharpe": 0.1,
                "baseline_turnover": 0.3,
                "baseline_cost": 0.001,
                "combined_gross_sharpe": 0.4,
                "combined_net_sharpe": 0.3,
                "combined_turnover": 0.4,
                "combined_cost": 0.002,
            },
        },
        "evaluation_metadata": {
            "schema_version": 1,
            "mode": "live",
            "evaluation_id": evaluation_id,
            "factor_version_id": factor_version_id,
            "context_snapshot_id": context_snapshot_id,
            "data_manifest_checksum": data_manifest_checksum,
            "judge_policy_version": FACTOR_PROMOTION_V1.version,
            "verdict": verdict,
            "created_at": NOW.isoformat(),
        },
    }


def _fixed_context_partitions(sessions: tuple[date, ...]) -> dict[str, list[str]]:
    required_research = (
        FACTOR_PROMOTION_V1.minimum_price_market_sessions
        + FACTOR_PROMOTION_V1.holdout_sessions
        + FACTOR_PROMOTION_V1.purge_sessions
        + FACTOR_PROMOTION_V1.strategy_holdout_sessions
    )
    assert len(sessions) >= 252 + required_research
    research_start = len(sessions) - required_research
    holdout_start = research_start + FACTOR_PROMOTION_V1.minimum_price_market_sessions
    embargo_start = holdout_start + FACTOR_PROMOTION_V1.holdout_sessions
    outer_start = embargo_start + FACTOR_PROMOTION_V1.purge_sessions
    return {
        "warmup_sessions": [item.isoformat() for item in sessions[:research_start]],
        "development_sessions": [
            item.isoformat() for item in sessions[research_start:holdout_start]
        ],
        "factor_holdout_sessions": [
            item.isoformat() for item in sessions[holdout_start:embargo_start]
        ],
        "factor_to_strategy_embargo_sessions": [
            item.isoformat() for item in sessions[embargo_start:outer_start]
        ],
        "strategy_holdout_sessions": [item.isoformat() for item in sessions[outer_start:]],
    }


def _persist_three_layer_backtest_context(tmp_path: Path) -> object:
    calendar = TradingCalendar()
    strategy_axis = strategy_sessions()
    prefix: list[date] = []
    cursor = strategy_axis[0]
    for _ in range(776):
        cursor = calendar.previous_session(cursor)
        prefix.append(cursor)
    sessions = (*reversed(prefix), *strategy_axis)
    assert len(sessions) == 2076
    persisted = _persist_task4_context(
        tmp_path,
        evidence_start=sessions[0],
        evidence_end=sessions[-1],
        complete_backtest_evidence=True,
        membership_schema_v3=True,
    )
    partitions = _fixed_context_partitions(sessions)

    membership_path = persisted.authority_root / "development-membership.json"
    membership = json.loads(membership_path.read_text(encoding="utf-8"))
    membership["partitions"] = partitions
    membership_path.write_text(
        json.dumps(membership, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )

    context_path = persisted.authority_root / "manifest.json"
    manifest = json.loads(context_path.read_text(encoding="utf-8"))
    manifest["market_data"]["partitions"] = partitions
    for item in manifest["files"]:
        if item["path"] == "development-membership.json":
            item["bytes"] = membership_path.stat().st_size
            item["sha256"] = hashlib.sha256(membership_path.read_bytes()).hexdigest()
            break
    manifest["publication"]["authority_files_checksum"] = canonical_checksum(manifest["files"])
    manifest.pop("context_checksum")
    context_checksum = canonical_checksum(manifest)
    manifest["context_checksum"] = context_checksum
    context_path.write_text(
        json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    context_id = f"context-{context_checksum[:24]}"
    with persisted.database.engine.begin() as connection:
        for trigger in (
            "trg_research_context_snapshots_update_immutable",
            "trg_research_context_snapshots_delete_immutable",
        ):
            connection.exec_driver_sql(f"DROP TRIGGER {trigger}")
    with persisted.database.session_factory.begin() as session:
        old = session.get(ResearchContextSnapshotORM, persisted.context_id)
        run = session.get(QuantResearchRunORM, "quant-run-backtest-evidence")
        assert old is not None and run is not None
        relative_path = old.relative_path
        created_at = old.created_at
        session.delete(old)
        session.flush()
        run.context_id = context_id
        session.add(
            ResearchContextSnapshotORM(
                id=context_id,
                run_id=run.id,
                checksum=context_checksum,
                relative_path=relative_path,
                manifest_json=manifest,
                created_at=created_at,
            )
        )
    return SimpleNamespace(
        database=persisted.database,
        snapshot_store=persisted.snapshot_store,
        context_root=persisted.context_root,
        context_id=context_id,
        authority_root=persisted.authority_root,
        first_asset_path=persisted.first_asset_path,
    )


class _PromotionRunner(DeterministicRunner):
    def __init__(self, candidate_id: str, *, gates_passed: bool = True) -> None:
        self.candidate_id = candidate_id
        self.gates_passed = gates_passed

    def run(self, **kwargs: object) -> StrategyBacktestResult:
        result = super().run(**kwargs)
        strategy = kwargs["strategy"]
        scenario = kwargs["scenario"]
        initial_cash = float(kwargs["initial_cash"])
        assert isinstance(strategy, StrategyRecipe)
        is_candidate = canonical_strategy_id(BASELINE_ID, strategy) == self.candidate_id
        scenario_return = {
            "next_open:15.0": 0.24,
            "next_open:30.0": 0.20,
            "next_open:50.0": 0.15,
            "next_vwap:15.0": 0.18,
            "delayed_open:15.0": 0.16,
        }[f"{scenario.execution}:{scenario.commission_bps}"]  # type: ignore[attr-defined]
        if not is_candidate:
            scenario_return = 0.02
        elif not self.gates_passed:
            scenario_return = -0.05
        progress = np.linspace(0.0, scenario_return, len(result.daily))
        oscillation = np.sin(np.arange(len(result.daily))) * (0.005 if is_candidate else 0.01)
        navs = tuple(initial_cash * (1 + value) for value in progress + oscillation)
        daily = tuple(
            DailyPortfolioPoint(
                session=point.session,
                cash=nav,
                holdings=(),
                market_value=0.0,
                nav=nav,
                weights=(),
                cash_weight=1.0,
            )
            for point, nav in zip(result.daily, navs, strict=True)
        )
        benchmarks = tuple(
            (
                name,
                tuple(
                    BenchmarkPoint(point.session, initial_cash, "valued", None) for point in daily
                ),
            )
            for name in ("QQQ", "SPY", "formal_strategy")
        )
        return StrategyBacktestResult.create(
            strategy=strategy,
            scenario=scenario,  # type: ignore[arg-type]
            daily=daily,
            trades=(),
            rejections=(),
            benchmarks=benchmarks,
            input_checksum=result.input_checksum,
        )


def _seed_discovery(
    tmp_path: Path,
    *,
    qualified_sequences: frozenset[int],
    backtest_ready: bool,
    context_warmup_sessions: int = 252,
    context_outer_gap: bool = False,
    factor_partitions_match_context: bool = True,
) -> tuple[
    Path,
    Database,
    FactorDiscoveryService,
    str,
    str,
    dict[str, str],
    object | None,
]:
    runtime = tmp_path / "runtime"
    if backtest_ready:
        persisted = _persist_three_layer_backtest_context(tmp_path)
        database = persisted.database
        context_id = persisted.context_id
        run_id = "quant-run-backtest-evidence"
        with database.session_factory.begin() as session:
            run = session.get(QuantResearchRunORM, run_id)
            assert run is not None
            run.max_rounds = 10
            run.state = "running"
            run.current_node = "factor_discovery"
            run.completed_rounds = 0
            run.runtime_round_offset = 0
            run.formal_state = "agent_running"
            run.formal_factor_version_ids_json = None
            run.formal_evaluation_ids_json = None
            run.formal_strategy_version_id = None
    else:
        persisted = None
        database = Database.from_path(runtime / "quant.sqlite3")
        database.initialize()
        run_id = "ten-factor-run"
        context_id = "ten-factor-context"
        manifest = _context_manifest(
            run_id,
            warmup_sessions=context_warmup_sessions,
            outer_gap=context_outer_gap,
        )
        with database.session_factory.begin() as session:
            session.add(
                QuantResearchRunORM(
                    id=run_id,
                    mode="live",
                    question="Verify one ten-factor discovery batch.",
                    max_rounds=10,
                    include_trading_reports=False,
                    state="running",
                    current_node="factor_discovery",
                    completed_rounds=0,
                    runtime_round_offset=0,
                    formal_state="agent_running",
                    execution_owner_id=None,
                    execution_fence=0,
                    context_id=context_id,
                    campaign_id=None,
                    stop_reason=None,
                    error_json=None,
                    report_json=None,
                    formal_factor_version_ids_json=None,
                    formal_evaluation_ids_json=None,
                    formal_strategy_version_id=None,
                    created_at=NOW,
                    updated_at=NOW,
                )
            )
            session.add(
                ResearchContextSnapshotORM(
                    id=context_id,
                    run_id=run_id,
                    checksum=str(manifest["context_checksum"]),
                    relative_path="authorities/ten-factor-run/context/manifest.json",
                    manifest_json=manifest,
                    created_at=NOW,
                )
            )

    ledger = AgentTrialLedger(database, clock=lambda: NOW)
    research = FactorResearchService(
        database,
        panel_builder=None,
        artifact_store=None,
        trial_ledger=ledger,
        clock=lambda: NOW,
    )
    discovery = FactorDiscoveryService(
        database,
        factor_research=research,
        trial_ledger=ledger,
        context_factory=lambda: (run_id, context_id),
        clock=lambda: NOW,
    )
    batch = discovery.create(
        public_evidence_ten_v1().id,
        idempotency_key="ten-factor-verifier-fixture",
    )
    ledger.complete_batch(tuple((item.trial_attempt_id, "KEEP") for item in batch.candidates))

    artifacts = ResearchArtifactStore(runtime / "factor-research")
    evaluations: dict[str, str] = {}
    with database.session_factory() as session:
        context = session.get(ResearchContextSnapshotORM, context_id)
        candidates = tuple(
            session.query(FactorDiscoveryCandidateORM)
            .filter_by(batch_id=batch.id)
            .order_by(FactorDiscoveryCandidateORM.sequence)
        )
        factors = {
            item.id: item
            for item in session.query(FactorVersionORM).filter(
                FactorVersionORM.id.in_([item.factor_version_id for item in candidates])
            )
        }
    assert context is not None and len(candidates) == 10 and len(factors) == 10

    evidence = _valid_factor_partitions(context.manifest_json)
    if not factor_partitions_match_context:
        factor_axis = [
            *evidence["development_sessions"],
            *evidence["holdout_sessions"],
            *evidence["factor_to_strategy_embargo_sessions"],
        ]
        shifted = [
            TradingCalendar().previous_session(date.fromisoformat(str(factor_axis[0]))).isoformat(),
            *factor_axis[:-1],
        ]
        development_end = FACTOR_PROMOTION_V1.minimum_price_market_sessions
        holdout_end = development_end + FACTOR_PROMOTION_V1.holdout_sessions
        evidence = {
            "development_sessions": shifted[:development_end],
            "holdout_sessions": shifted[development_end:holdout_end],
            "factor_to_strategy_embargo_sessions": shifted[holdout_end:],
            "strategy_holdout_sessions": [],
        }
    panel_evidence_checksum = canonical_checksum(evidence)
    policy_checksum = canonical_checksum(asdict(FACTOR_PROMOTION_V1))
    for candidate in candidates:
        factor = factors[candidate.factor_version_id]
        development_id = canonical_checksum(
            {
                "protocol": "development",
                "factor_version_id": factor.id,
                "context_snapshot_id": context_id,
                "agent_attempt_id": candidate.trial_attempt_id,
            }
        )
        development_metrics = {
            "walk_forward_fold_rank_ic": [0.08, 0.09, 0.07, 0.10, 0.08],
            "walk_forward_oos_returns": [
                [f"2025-01-{index:02d}", candidate.sequence * index / 10_000]
                for index in range(1, 6)
            ],
            "walk_forward_validation_sessions": [f"2025-01-{index:02d}" for index in range(1, 6)],
        }
        development_payload = {
            "id": development_id,
            "factor_version_id": factor.id,
            "context_snapshot_id": context_id,
            "run_id": run_id,
            "agent_attempt_id": candidate.trial_attempt_id,
            "protocol": "development",
            "data_manifest_checksum": panel_evidence_checksum,
            "metrics": development_metrics,
            "created_at": NOW,
        }
        evaluation_id = canonical_checksum(
            {
                "authority": "ten-factor-verifier-judge-v1",
                "batch_id": batch.id,
                "candidate_id": candidate.id,
            }
        )
        evaluations[factor.id] = evaluation_id
        verdict = "qualified" if candidate.sequence in qualified_sequences else "failed"
        panel_manifest = {
            "context_snapshot_id": context_id,
            "context_checksum": context.checksum,
            "factor_version_id": factor.id,
        }
        data_manifest_checksum = canonical_checksum(panel_manifest)
        manifest = artifacts.write_evaluation(
            evaluation_id,
            _artifact_frames(
                evaluation_id=evaluation_id,
                factor_version_id=factor.id,
                context_snapshot_id=context_id,
                data_manifest_checksum=data_manifest_checksum,
                verdict=verdict,
            ),
        )
        gates = [
            {
                "code": "minimum_rank_ic_20d",
                "state": "passed" if verdict == "qualified" else "failed",
                "actual": 0.05 if verdict == "qualified" else 0.0,
                "threshold": 0.02,
                "hard": True,
                "reason": "The fixed gate was evaluated.",
            }
        ]
        metrics = {"fixture_rank_ic": 0.05 if verdict == "qualified" else 0.0}
        evaluation_payload = {
            "id": evaluation_id,
            "factor_version_id": factor.id,
            "context_snapshot_id": context_id,
            "data_manifest_checksum": data_manifest_checksum,
            "judge_policy_version": FACTOR_PROMOTION_V1.version,
            "metrics": metrics,
            "gates": gates,
            "artifacts": manifest,
            "verdict": verdict,
            "created_at": NOW,
        }
        evaluation_checksum = canonical_checksum(evaluation_payload)
        attempt_payload = {
            "context_snapshot_id": context_id,
            "factor_version_id": factor.id,
            "sequence": 10 + candidate.sequence,
            "panel_manifest_checksum": canonical_checksum(panel_manifest),
            "panel_evidence_checksum": panel_evidence_checksum,
            "factor_recipe_checksum": factor.id,
            "factor_code_checksum": factor.code_checksum,
            "judge_policy_checksum": policy_checksum,
            "context_checksum": context.checksum,
            "context_manifest_checksum": canonical_checksum(context.manifest_json),
        }
        reservation_checksum = canonical_checksum(
            {"authority": "ten-factor-verifier-judge-reservation-v1", **attempt_payload}
        )
        metrics_checksum = canonical_checksum(metrics)
        gates_checksum = canonical_checksum(gates)
        holdout_checksum = canonical_checksum(evidence["holdout_sessions"])
        factor_values: list[list[object]] = []
        factor_values_checksum = canonical_checksum(
            {
                "factor_version_id": factor.id,
                "context_snapshot_id": context_id,
                "panel_manifest_checksum": data_manifest_checksum,
                "values": factor_values,
            }
        )
        completion_payload = {
            "attempt_id": evaluation_id,
            "reservation_checksum": reservation_checksum,
            "evaluation_id": evaluation_id,
            "evaluation_checksum": evaluation_checksum,
            "observed_oos_sharpe": 0.5,
            "metrics_checksum": metrics_checksum,
            "gates_checksum": gates_checksum,
            "holdout_checksum": holdout_checksum,
            "factor_values_checksum": factor_values_checksum,
            "completed_at": NOW,
        }
        with database.session_factory.begin() as session:
            session.add(
                FactorDevelopmentEvaluationORM(
                    id=development_id,
                    factor_version_id=factor.id,
                    context_snapshot_id=context_id,
                    run_id=run_id,
                    agent_attempt_id=candidate.trial_attempt_id,
                    protocol="development",
                    data_manifest_checksum=panel_evidence_checksum,
                    metrics_json=development_metrics,
                    checksum=canonical_checksum(development_payload),
                    created_at=NOW,
                )
            )
            session.add(
                FactorJudgeAttemptORM(
                    id=evaluation_id,
                    idempotency_key=canonical_checksum(
                        {"authority": "ten-factor-verifier-judge-idempotency-v1", **attempt_payload}
                    ),
                    panel_manifest_json=panel_manifest,
                    panel_evidence_json=evidence,
                    judge_policy_version=FACTOR_PROMOTION_V1.version,
                    existing_factors_json={},
                    existing_factor_registry_checksum=canonical_checksum({}),
                    completed_trials_json=[],
                    completed_trial_registry_checksum=canonical_checksum([]),
                    authority_parent_checksum=canonical_checksum(
                        {
                            "authority": "ten-factor-verifier-judge-parent-v1",
                            "sequence": candidate.sequence,
                        }
                    ),
                    penalty_floor=0.0,
                    dispersion_floor=0.0,
                    reservation_checksum=reservation_checksum,
                    issued_at=NOW,
                    **attempt_payload,
                )
            )
            session.add(
                FactorEvaluationORM(
                    id=evaluation_id,
                    factor_version_id=factor.id,
                    context_snapshot_id=context_id,
                    data_manifest_checksum=data_manifest_checksum,
                    judge_policy_version=FACTOR_PROMOTION_V1.version,
                    metrics_json=metrics,
                    gates_json=gates,
                    artifacts_manifest_json=manifest,
                    verdict=verdict,
                    checksum=evaluation_checksum,
                    created_at=NOW,
                )
            )
            session.flush()
            session.add(
                FactorJudgeAttemptCompletionORM(
                    attempt_id=evaluation_id,
                    evaluation_id=evaluation_id,
                    evaluation_checksum=evaluation_checksum,
                    observed_oos_sharpe=0.5,
                    metrics_checksum=metrics_checksum,
                    gates_checksum=gates_checksum,
                    holdout_checksum=holdout_checksum,
                    factor_values_json=factor_values,
                    factor_values_checksum=factor_values_checksum,
                    completion_checksum=canonical_checksum(completion_payload),
                    completed_at=NOW,
                )
            )
        discovery._append_event(
            batch.id,
            candidate.id,
            "development_running",
            "registered",
            "development_running",
            {"safe_failure_code": None},
        )
        discovery._append_event(
            batch.id,
            candidate.id,
            "development_completed",
            "development_running",
            "development_completed",
            {
                "development_evaluation_id": development_id,
                "development_metrics": development_metrics,
            },
        )
        discovery._append_event(
            batch.id,
            candidate.id,
            "judge_locked",
            "development_completed",
            "judge_locked",
            {"safe_failure_code": None},
        )
        terminal = "qualified" if verdict == "qualified" else "rejected"
        discovery._append_event(
            batch.id,
            candidate.id,
            terminal,
            "judge_locked",
            terminal,
            {"evaluation_id": evaluation_id, "safe_failure_code": None},
        )
    return runtime, database, discovery, batch.id, run_id, evaluations, persisted


def _compile_fixture_blend(
    database: Database,
    discovery: FactorDiscoveryService,
    batch_id: str,
    evaluations: dict[str, str],
    *,
    qualified_sequences: frozenset[int],
) -> tuple[dict[str, object], tuple[FactorDiscoveryCandidateORM, ...]]:
    with database.session_factory() as session:
        candidates = tuple(
            session.query(FactorDiscoveryCandidateORM)
            .filter_by(batch_id=batch_id)
            .order_by(FactorDiscoveryCandidateORM.sequence)
        )
    qualified = tuple(item for item in candidates if item.sequence in qualified_sequences)
    result = FactorFamilyEqualCompiler().compile(
        tuple(
            FactorBlendCandidate(
                item.factor_version_id,
                evaluations[item.factor_version_id],
                item.family,
                0.05,
                tuple(item.sequence * index / 10_000 for index in range(1, 6)),
            )
            for item in qualified
        )
    )
    payload: dict[str, object] = {
        "state": result.state,
        "included_factor_ids": list(result.included_factor_ids),
        "weights": dict(result.weights),
        "excluded": dict(result.excluded),
        "correlation_evidence_checksum": result.correlation_evidence_checksum,
        "checksum": result.checksum,
        "source_evaluation_ids": [evaluations[item.factor_version_id] for item in qualified],
        "source_evaluations": {
            item.factor_version_id: evaluations[item.factor_version_id] for item in qualified
        },
        "development_sessions_checksum": canonical_checksum(
            tuple(f"2025-01-{index:02d}" for index in range(1, 6))
        ),
    }
    discovery._append_event(
        batch_id,
        None,
        "blend_created" if result.state == "created" else "blend_blocked",
        None,
        "registered",
        payload,
    )
    return payload, candidates


def _create_challenger(
    database: Database,
    *,
    run_id: str,
    blend: dict[str, object],
) -> tuple[str, StrategyRecipe]:
    weights = dict(blend["weights"])
    factor_ids = tuple(str(item) for item in blend["included_factor_ids"])
    with database.session_factory() as session:
        factors = {
            item.id: item
            for item in session.query(FactorVersionORM).filter(FactorVersionORM.id.in_(factor_ids))
        }
    recipe = StrategyRecipe.create(
        factors=tuple(
            StrategyFactor(
                factor_id, float(weights[factor_id]), factors[factor_id].expected_direction
            )
            for factor_id in factor_ids
        ),
        target_size=15,
        rebalance_rule="biweekly",
        hard_risk_policy_id="northstar-hard-risk-v1",
    )
    strategy_id = canonical_strategy_id(BASELINE_ID, recipe)
    content_checksum = canonical_strategy_content_checksum(recipe)
    with database.session_factory.begin() as session:
        session.add(
            StrategyVersionORM(
                id=strategy_id,
                parent_version_id=BASELINE_ID,
                target_size=recipe.target_size,
                rebalance_rule=recipe.rebalance_rule,
                hard_risk_policy_id=recipe.hard_risk_policy_id,
                created_by_run_id=run_id,
                content_checksum=content_checksum,
                created_at=NOW,
            )
        )
        session.flush()
        session.add_all(
            [
                StrategyVersionFactorORM(
                    strategy_version_id=strategy_id,
                    factor_version_id=item.factor_version_id,
                    weight=item.weight,
                    direction=item.direction,
                    transform_json={"operator": "identity"},
                    missing_policy_json={"missing": None},
                )
                for item in recipe.factors
            ]
        )
    return strategy_id, recipe


def _run_outer_backtest(
    runtime: Path,
    database: Database,
    persisted: object,
    *,
    run_id: str,
    context_id: str,
    strategy_id: str,
    strategy: StrategyRecipe,
    evaluation_ids: tuple[str, ...],
    gates_passed: bool = True,
) -> tuple[StrategyBacktestService, str, str]:
    with database.session_factory() as session:
        context = session.get(ResearchContextSnapshotORM, context_id)
    assert context is not None
    formal = baseline_inputs(
        database,
        context_id,
        "snapshot-live-task4",
        context_checksum=context.checksum,
    )
    market_data = context.manifest_json["market_data"]
    input_sessions = tuple(date.fromisoformat(item) for item in market_data["expected_sessions"])
    development_sessions = input_sessions[: -FACTOR_PROMOTION_V1.strategy_holdout_sessions]
    holdout_sessions = input_sessions[-FACTOR_PROMOTION_V1.strategy_holdout_sessions :]
    base_scores = pd.DataFrame(
        [
            {
                "session": session,
                "ticker": ticker,
                "available_at": TradingCalendar().session_close(session),
            }
            for session in input_sessions
            for ticker in tuple("ABCDE")
        ]
    )
    candidate_scores = base_scores.copy()
    ordinal = candidate_scores.groupby("session").cumcount().astype(float)
    for index, factor in enumerate(strategy.factors, start=1):
        candidate_scores[factor.factor_version_id] = ordinal * index
    formal_scores = base_scores.copy()
    formal_ordinal = formal_scores.groupby("session").cumcount().astype(float)
    for index, factor in enumerate(formal.formal_strategy.factors, start=1):
        formal_scores[factor.factor_version_id] = formal_ordinal * index
    folds = purged_walk_forward(
        development_sessions,
        horizon=60,
        folds=5,
        purge=FACTOR_PROMOTION_V1.purge_sessions,
        embargo=FACTOR_PROMOTION_V1.embargo_sessions,
    )
    inputs = _strategy_backtest_inputs(
        strategy_version_id=strategy_id,
        run_id=run_id,
        parent_version_id=BASELINE_ID,
        context_snapshot_id=context_id,
        context_checksum=context.checksum,
        source_snapshot_id=formal.source_snapshot_id,
        strategy=strategy,
        factor_scores=candidate_scores,
        formal_strategy_version_id=formal.formal_strategy_version_id,
        formal_strategy_content_checksum=formal.formal_strategy_content_checksum,
        formal_strategy=formal.formal_strategy,
        formal_factor_scores=formal_scores,
        development_sessions=development_sessions,
        holdout_sessions=holdout_sessions,
        folds=folds,
        evaluation_ids=evaluation_ids,
        deflated_sharpe_probability=0.96,
        generation=1,
        authority_checksum=canonical_checksum(
            {"authority": "ten-factor-verifier-backtest-input-v1", "strategy_id": strategy_id}
        ),
    )
    service = StrategyBacktestService(
        database,
        FixedInputAuthority(inputs),
        backtest_evidence_repository(persisted),  # type: ignore[arg-type]
        backtester=_PromotionRunner(strategy_id, gates_passed=gates_passed),
        clock=lambda: NOW,
        artifact_root=runtime / "strategy-backtest-artifacts",
    )
    outcome = service.run(strategy_id, context_id, protocol="promotion")
    assert outcome.status == "completed"
    assert all(gate.state == "passed" for gate in outcome.gates) is gates_passed
    return service, outcome.id, service.trial_id_for_run(outcome.id)


def _build_blocked_report_runtime(
    tmp_path: Path,
    *,
    context_warmup_sessions: int = 252,
    context_outer_gap: bool = False,
    factor_partitions_match_context: bool = True,
) -> tuple[Path, str]:
    qualified = frozenset({1, 7})
    runtime, database, discovery, batch_id, _run_id, evaluations, _persisted = _seed_discovery(
        tmp_path,
        qualified_sequences=qualified,
        backtest_ready=False,
        context_warmup_sessions=context_warmup_sessions,
        context_outer_gap=context_outer_gap,
        factor_partitions_match_context=factor_partitions_match_context,
    )
    blend, candidates = _compile_fixture_blend(
        database,
        discovery,
        batch_id,
        evaluations,
        qualified_sequences=qualified,
    )
    assert blend["state"] == "blocked_insufficient_families"
    included = tuple(item.factor_version_id for item in candidates if item.sequence in qualified)
    discovery._terminalize_run(
        discovery.get(batch_id),
        state="rejected",
        factor_ids=included,
        evaluation_ids=tuple(evaluations[item] for item in included),
        strategy_version_id=None,
        reason="The frozen blend has fewer than three qualified families.",
    )
    database.engine.dispose()
    return runtime, batch_id


def _build_passed_report_runtime(
    tmp_path: Path,
    *,
    gates_passed: bool = True,
) -> tuple[Path, Database, str, str, str, str]:
    qualified = frozenset({1, 3, 4, 7, 9})
    (
        runtime,
        database,
        discovery,
        batch_id,
        run_id,
        evaluations,
        persisted,
    ) = _seed_discovery(
        tmp_path,
        qualified_sequences=qualified,
        backtest_ready=True,
    )
    assert persisted is not None
    blend, candidates = _compile_fixture_blend(
        database,
        discovery,
        batch_id,
        evaluations,
        qualified_sequences=qualified,
    )
    assert blend["state"] == "created"
    strategy_id, strategy = _create_challenger(
        database,
        run_id=run_id,
        blend=blend,
    )
    discovery._append_event(
        batch_id,
        None,
        "strategy_compiled",
        None,
        "registered",
        {"strategy_version_id": strategy_id},
    )
    included = tuple(str(item) for item in blend["included_factor_ids"])
    with database.session_factory.begin() as session:
        run = session.get(QuantResearchRunORM, run_id)
        assert run is not None
        run.state = "succeeded"
        run.current_node = "complete"
        run.completed_rounds = 10
        run.formal_state = "completed"
        run.formal_factor_version_ids_json = list(included)
        run.formal_evaluation_ids_json = [evaluations[item] for item in included]
        run.formal_strategy_version_id = strategy_id
    _service, backtest_id, trial_id = _run_outer_backtest(
        runtime,
        database,
        persisted,
        run_id=run_id,
        context_id=discovery.get(batch_id).context_snapshot_id,
        strategy_id=strategy_id,
        strategy=strategy,
        evaluation_ids=tuple(evaluations[item] for item in included),
        gates_passed=gates_passed,
    )
    context_id = discovery.get(batch_id).context_snapshot_id
    pending = FactorLifecycleJob.pending(
        run_id=run_id,
        context_snapshot_id=context_id,
        strategy_version_id=strategy_id,
        input_checksum=canonical_strategy_content_checksum(strategy),
        now=NOW,
    )
    lifecycle_state = (
        FactorLifecycleState.STRATEGY_CANDIDATE
        if gates_passed
        else FactorLifecycleState.QUALIFIED_NOT_ACTIVE
    )
    lifecycle_payload = FactorLifecycleJob._payload(
        job_id=pending.id,
        run_id=run_id,
        context_snapshot_id=context_id,
        strategy_version_id=strategy_id,
        input_checksum=canonical_strategy_content_checksum(strategy),
        state=lifecycle_state,
        attempt_count=1,
        backtest_id=backtest_id,
        backtest_trial_id=trial_id,
        safe_failure_code=None,
    )
    with database.session_factory.begin() as session:
        session.add(
            FactorLifecycleJobORM(
                id=pending.id,
                run_id=run_id,
                context_snapshot_id=context_id,
                strategy_version_id=strategy_id,
                input_checksum=canonical_strategy_content_checksum(strategy),
                state=lifecycle_state.value,
                attempt_count=1,
                backtest_id=backtest_id,
                backtest_trial_id=trial_id,
                safe_failure_code=None,
                last_heartbeat_at=NOW,
                checksum=canonical_checksum(lifecycle_payload),
                created_at=NOW,
                updated_at=NOW,
            )
        )
    discovery._append_event(
        batch_id,
        None,
        "strategy_backtest_started",
        None,
        "registered",
        {"strategy_version_id": strategy_id, "lifecycle_job_id": pending.id},
    )
    discovery._append_event(
        batch_id,
        None,
        "strategy_backtest_completed",
        None,
        "registered",
        {
            "strategy_version_id": strategy_id,
            "lifecycle_job_id": pending.id,
            "strategy_lifecycle_state": lifecycle_state.value,
            "backtest_id": backtest_id,
            "strategy_failure_code": None,
        },
    )
    discovery._terminalize_run(
        discovery.get(batch_id),
        state="succeeded",
        factor_ids=included,
        evaluation_ids=tuple(evaluations[item] for item in included),
        strategy_version_id=strategy_id,
        reason="The challenger passed the fixed outer-holdout promotion protocol.",
    )
    return runtime, database, batch_id, strategy_id, backtest_id, pending.id


def test_factor_partitions_require_exact_ordered_disjoint_contract() -> None:
    module = _module()
    evidence = _valid_factor_partitions()

    assert module.validate_factor_partitions(evidence) is True

    duplicate = {**evidence, "development_sessions": list(evidence["development_sessions"])}
    duplicate["development_sessions"][10] = duplicate["development_sessions"][9]
    assert module.validate_factor_partitions(duplicate) is False

    reversed_holdout = {**evidence, "holdout_sessions": list(evidence["holdout_sessions"])}
    reversed_holdout["holdout_sessions"][0:2] = reversed(reversed_holdout["holdout_sessions"][0:2])
    assert module.validate_factor_partitions(reversed_holdout) is False

    overlapping = {
        **evidence,
        "holdout_sessions": list(evidence["holdout_sessions"]),
    }
    overlapping["holdout_sessions"][0] = evidence["development_sessions"][-1]
    assert module.validate_factor_partitions(overlapping) is False

    wrong_length = {**evidence, "factor_to_strategy_embargo_sessions": ["2020-01-01"]}
    assert module.validate_factor_partitions(wrong_length) is False

    weekend = {**evidence, "development_sessions": list(evidence["development_sessions"])}
    weekend["development_sessions"][0] = "2015-01-03"
    assert module.validate_factor_partitions(weekend) is False


def test_outer_holdout_axis_must_equal_frozen_context_partition() -> None:
    module = _module()
    manifest = _context_manifest("run-outer-axis")
    context = SimpleNamespace(
        checksum=manifest["context_checksum"],
        manifest_json=manifest,
    )
    partitions = module.validate_context_partitions(context)
    assert partitions is not None
    frozen = partitions["strategy_holdout_sessions"]
    shifted = (*frozen[1:], TradingCalendar().next_session(frozen[-1]))

    assert (
        module.validate_outer_holdout_axis(
            [item.isoformat() for item in frozen],
            context_partitions=partitions,
        )
        is True
    )
    assert (
        module.validate_outer_holdout_axis(
            [item.isoformat() for item in shifted],
            context_partitions=partitions,
        )
        is False
    )


@pytest.mark.parametrize(
    ("state", "safe_failure_code", "qualified_families", "expected"),
    [
        (
            "blocked_insufficient_families",
            None,
            {"momentum", "quality"},
            "insufficient_qualified_families",
        ),
        (
            "blocked_evidence_incomplete",
            "development_evidence_incomplete",
            {"momentum", "quality", "value"},
            "development_evidence_incomplete",
        ),
        (
            "blocked_evidence_incomplete",
            "development_evidence_incomplete",
            {"momentum", "quality"},
            None,
        ),
    ],
)
def test_blocked_blend_classifies_only_its_true_validated_reason(
    state: str,
    safe_failure_code: str | None,
    qualified_families: set[str],
    expected: str | None,
) -> None:
    module = _module()
    payload: dict[str, object] = {
        "state": state,
        "included_factor_ids": [],
        "weights": {},
        "excluded": {},
    }
    if state == "blocked_insufficient_families":
        payload.update(
            {
                "correlation_evidence_checksum": "a" * 64,
                "checksum": canonical_checksum(
                    {
                        "authority": "northstar-factor-family-equal-v1",
                        "state": state,
                        "included_factor_ids": [],
                        "weights": {},
                        "excluded": {},
                        "correlation_evidence_checksum": "a" * 64,
                    }
                ),
            }
        )
    else:
        payload.update(
            {
                "safe_failure_code": safe_failure_code,
                "checksum": canonical_checksum(
                    {
                        "authority": "northstar-factor-family-equal-v1",
                        "batch_id": "batch-1",
                        "state": state,
                    }
                ),
            }
        )

    assert (
        module.validate_blocked_blend(
            payload,
            batch_id="batch-1",
            qualified_families=frozenset(qualified_families),
        )
        == expected
    )

    payload["checksum"] = "0" * 64
    assert (
        module.validate_blocked_blend(
            payload,
            batch_id="batch-1",
            qualified_families=frozenset(qualified_families),
        )
        is None
    )


def test_collect_report_reports_real_constructed_blocked_batch(tmp_path: Path) -> None:
    module = _module()
    runtime, batch_id = _build_blocked_report_runtime(tmp_path)

    report = module.collect_report(runtime, batch_id=batch_id)

    assert report["status"] == "blocked"
    assert report["failure_code"] == "insufficient_qualified_families"
    assert report["blend"]["valid"] is True
    # No outer trial exists to bind and verify the active strategy event/lock.
    # Not checked is distinct from a verified strategy change.
    assert report["challenger"]["active_strategy_unchanged"] is None


@pytest.mark.parametrize(
    ("context_warmup_sessions", "context_outer_gap"),
    ((251, False), (252, True)),
)
def test_collect_report_rejects_invalid_context_partition_authority(
    tmp_path: Path,
    context_warmup_sessions: int,
    context_outer_gap: bool,
) -> None:
    module = _module()
    runtime, batch_id = _build_blocked_report_runtime(
        tmp_path,
        context_warmup_sessions=context_warmup_sessions,
        context_outer_gap=context_outer_gap,
    )

    report = module.collect_report(runtime, batch_id=batch_id)

    assert report["status"] == "failed"
    assert report["failure_code"] == "integrity_failed"


def test_collect_report_rejects_judge_partitions_not_bound_to_context(
    tmp_path: Path,
) -> None:
    module = _module()
    runtime, batch_id = _build_blocked_report_runtime(
        tmp_path,
        factor_partitions_match_context=False,
    )

    report = module.collect_report(runtime, batch_id=batch_id)

    assert report["status"] == "failed"
    assert report["failure_code"] == "integrity_failed"
    assert all(not item["valid"] for item in report["authority"]["judge_partitions"])


def test_collect_report_reports_real_constructed_passed_batch(tmp_path: Path) -> None:
    module = _module()
    runtime, database, batch_id, strategy_id, backtest_id, _job_id = _build_passed_report_runtime(
        tmp_path
    )

    report = module.collect_report(runtime, batch_id=batch_id)

    assert report["status"] == "passed"
    assert report["failure_code"] is None
    assert report["challenger"] == {
        **report["challenger"],
        "strategy_version_id": strategy_id,
        "backtest_id": backtest_id,
        "outer_holdout_valid": True,
    }
    database.engine.dispose()


def test_collect_report_distinguishes_failed_gates_from_incomplete_outer_holdout(
    tmp_path: Path,
) -> None:
    module = _module()
    runtime, database, batch_id, strategy_id, backtest_id, _job_id = _build_passed_report_runtime(
        tmp_path, gates_passed=False
    )

    report = module.collect_report(runtime, batch_id=batch_id)

    assert report["status"] == "blocked"
    assert report["failure_code"] == "judge_gate_failed"
    assert report["challenger"] == {
        **report["challenger"],
        "strategy_version_id": strategy_id,
        "backtest_id": backtest_id,
        "strategy_lifecycle_state": "qualified_not_active",
        "outer_holdout_valid": True,
        "gates_passed": False,
        "active_strategy_unchanged": True,
    }
    database.engine.dispose()


def test_collect_report_rejects_unbound_outer_lifecycle_event(tmp_path: Path) -> None:
    module = _module()
    runtime, database, batch_id, _strategy_id, _backtest_id, _job_id = _build_passed_report_runtime(
        tmp_path
    )
    with database.engine.begin() as connection:
        connection.exec_driver_sql("DROP TRIGGER trg_factor_discovery_events_update_immutable")

    def rewrite(**changes: object) -> None:
        with database.session_factory.begin() as session:
            event = (
                session.query(FactorDiscoveryEventORM)
                .filter_by(batch_id=batch_id, event_type="strategy_backtest_completed")
                .one()
            )
            event.payload_json = {**event.payload_json, **changes}
            event.checksum = canonical_checksum(
                {
                    "batch_id": batch_id,
                    "candidate_id": event.candidate_id,
                    "sequence": event.sequence,
                    "event_type": event.event_type,
                    "from_state": event.from_state,
                    "to_state": event.to_state,
                    "payload": event.payload_json,
                    "previous_checksum": event.previous_checksum,
                }
            )

    for changes in (
        {"strategy_lifecycle_state": "qualified_not_active"},
        {"strategy_lifecycle_state": "strategy_candidate", "backtest_id": "f" * 64},
        {
            "backtest_id": _backtest_id,
            "strategy_failure_code": "cost_rejected",
        },
    ):
        rewrite(**changes)
        report = module.collect_report(runtime, batch_id=batch_id)
        assert report["status"] == "blocked"
        assert report["failure_code"] == "outer_holdout_incomplete"
        assert report["challenger"]["outer_holdout_valid"] is False
    database.engine.dispose()


def test_collect_report_rejects_outer_scenario_axis_gate_and_checksum_drift(
    tmp_path: Path,
) -> None:
    module = _module()
    runtime, database, batch_id, _strategy_id, backtest_id, _job_id = _build_passed_report_runtime(
        tmp_path
    )
    with database.engine.begin() as connection:
        for trigger in (
            "trg_backtests_update_versioned_immutable",
            "trg_backtest_scenario_partitions_update_immutable",
            "trg_backtest_scenario_partitions_delete_immutable",
        ):
            connection.exec_driver_sql(f"DROP TRIGGER {trigger}")

    with database.session_factory.begin() as session:
        parent = session.get(BacktestORM, backtest_id)
        assert parent is not None
        original_metrics = json.loads(json.dumps(parent.metrics_json))
        original_checksum = parent.checksum
        changed = json.loads(json.dumps(parent.metrics_json))
        changed["gates"][0]["state"] = "failed"
        parent.metrics_json = changed
        parent.checksum = canonical_checksum(
            {
                "id": parent.id,
                "snapshot_id": parent.snapshot_id,
                "mode": parent.mode,
                "strategy": parent.strategy,
                "strategy_version_id": parent.strategy_version_id,
                "parameters": parent.parameters_json,
                "metrics": changed,
            }
        )
    assert module.collect_report(runtime, batch_id=batch_id)["status"] == "blocked"
    with database.session_factory.begin() as session:
        parent = session.get(BacktestORM, backtest_id)
        assert parent is not None
        parent.metrics_json = original_metrics
        parent.checksum = original_checksum

    with database.session_factory.begin() as session:
        row = session.query(BacktestScenarioPartitionORM).first()
        assert row is not None
        saved = {
            column.name: getattr(row, column.name)
            for column in BacktestScenarioPartitionORM.__table__.columns
        }
        session.delete(row)
    assert module.collect_report(runtime, batch_id=batch_id)["status"] == "blocked"
    with database.session_factory.begin() as session:
        session.execute(BacktestScenarioPartitionORM.__table__.insert().values(**saved))

    with database.session_factory.begin() as session:
        final_row = (
            session.query(BacktestScenarioPartitionORM).filter_by(partition="final_holdout").first()
        )
        assert final_row is not None
        original_axis = list(final_row.axis_json)
        original_end = final_row.end_session
        original_axis_checksum = final_row.axis_checksum
        final_row.axis_json = original_axis[:-1]
        final_row.end_session = date.fromisoformat(original_axis[-2])
        final_row.axis_checksum = canonical_checksum(tuple(final_row.axis_json))
    assert module.collect_report(runtime, batch_id=batch_id)["status"] == "blocked"
    with database.session_factory.begin() as session:
        final_row = (
            session.query(BacktestScenarioPartitionORM).filter_by(partition="final_holdout").first()
        )
        assert final_row is not None
        final_row.axis_json = original_axis
        final_row.end_session = original_end
        final_row.axis_checksum = original_axis_checksum
    database.engine.dispose()


def test_missing_runtime_writes_safe_machine_report(tmp_path: Path) -> None:
    output = tmp_path / "discovery-report.json"
    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--runtime",
            str(tmp_path / "secret-token-does-not-exist"),
            "--output",
            str(output),
        ],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        shell=False,
    )

    assert result.returncode == 2
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["status"] == "failed"
    assert report["failure_code"] == "runtime_unavailable"
    assert "secret-token" not in output.read_text(encoding="utf-8")
    assert set(json.loads(result.stdout)) == {"failure_code", "output", "status"}
