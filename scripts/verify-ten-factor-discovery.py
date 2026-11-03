#!/usr/bin/env python3
"""Verify one durable ten-factor discovery batch without rerunning its evidence."""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections.abc import Mapping
from datetime import UTC, date, datetime
from itertools import pairwise
from pathlib import Path

from sqlalchemy import select

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "src"))

from us_stock_quant.application.factor_lifecycle import FactorLifecycleService
from us_stock_quant.application.factor_research import (
    AgentTrialLedger,
)
from us_stock_quant.application.strategy_backtests import (
    PROMOTION_SCENARIOS,
    StrategyBacktestService,
    StrategyPromotionMetrics,
    _gates_checksum,
    _scenario_outcomes_checksum,
    evaluate_strategy_gates,
)
from us_stock_quant.application.strategy_promotion import PromotionService
from us_stock_quant.domain.calendar import TradingCalendar
from us_stock_quant.domain.factor_discovery import public_evidence_ten_v1
from us_stock_quant.domain.factor_lifecycle import FactorLifecycleState
from us_stock_quant.domain.research_protocol import FACTOR_PROMOTION_V1
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.domain.strategy_trials import StrategyDsrEvidence
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    ActiveStrategyORM,
    AgentTrialAttemptORM,
    BacktestORM,
    BacktestScenarioORM,
    BacktestScenarioPartitionORM,
    FactorDevelopmentEvaluationORM,
    FactorDiscoveryBatchORM,
    FactorDiscoveryCandidateORM,
    FactorDiscoveryEventORM,
    FactorEvaluationORM,
    FactorJudgeAttemptCompletionORM,
    FactorJudgeAttemptFailureORM,
    FactorJudgeAttemptORM,
    FactorLifecycleJobORM,
    QuantResearchRunORM,
    ResearchContextSnapshotORM,
    StrategyBacktestTrialCompletionORM,
)
from us_stock_quant.infrastructure.research_artifacts import ResearchArtifactStore
from us_stock_quant.infrastructure.research_repositories import ResearchUnitOfWork

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_TERMINAL = frozenset({"qualified", "rejected", "blocked", "failed"})


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def validate_event_chain(batch_id: str, events: tuple[object, ...]) -> str | None:
    previous: str | None = None
    first: str | None = None
    for sequence, event in enumerate(events, start=1):
        body = {
            "batch_id": batch_id,
            "candidate_id": event.candidate_id,  # type: ignore[attr-defined]
            "sequence": sequence,
            "event_type": event.event_type,  # type: ignore[attr-defined]
            "from_state": event.from_state,  # type: ignore[attr-defined]
            "to_state": event.to_state,  # type: ignore[attr-defined]
            "payload": event.payload_json,  # type: ignore[attr-defined]
            "previous_checksum": previous,
        }
        checksum = canonical_checksum(body)
        if (
            event.batch_id != batch_id  # type: ignore[attr-defined]
            or event.sequence != sequence  # type: ignore[attr-defined]
            or event.previous_checksum != previous  # type: ignore[attr-defined]
            or event.checksum != checksum  # type: ignore[attr-defined]
        ):
            return None
        if first is None:
            first = checksum
        previous = checksum
    return first


def validate_created_blend(
    payload: Mapping[str, object],
    families: Mapping[str, str],
    *,
    qualified_factor_ids: frozenset[str],
) -> bool:
    included = payload.get("included_factor_ids")
    weights = payload.get("weights")
    excluded = payload.get("excluded")
    correlation_checksum = payload.get("correlation_evidence_checksum")
    if (
        payload.get("state") != "created"
        or not isinstance(included, list)
        or len(included) != len(set(included))
        or not isinstance(weights, Mapping)
        or set(weights) != set(included)
        or not isinstance(excluded, Mapping)
        or not isinstance(correlation_checksum, str)
        or _SHA256.fullmatch(correlation_checksum) is None
        or any(item not in families for item in included)
        or not set(included) <= qualified_factor_ids
        or len({families[item] for item in included}) < 3
    ):
        return False
    try:
        numeric = {str(key): float(value) for key, value in weights.items()}
    except (TypeError, ValueError):
        return False
    if any(not math.isfinite(value) or value < 0.0 for value in numeric.values()):
        return False
    family_names = {families[item] for item in included}
    for family in family_names:
        family_weights = [
            numeric[item] for item in included if families[item] == family
        ]
        if any(
            not math.isclose(value, family_weights[0], abs_tol=1e-12)
            for value in family_weights[1:]
        ):
            return False
        if not math.isclose(
            sum(family_weights),
            1.0 / len(family_names),
            abs_tol=1e-12,
        ):
            return False
    body = {
        "authority": "northstar-factor-family-equal-v1",
        "state": "created",
        "included_factor_ids": included,
        "weights": dict(weights),
        "excluded": dict(excluded),
        "correlation_evidence_checksum": correlation_checksum,
    }
    return payload.get("checksum") == canonical_checksum(body)


def _ordered_session_partition(
    value: object,
    *,
    length: int,
) -> tuple[date, ...] | None:
    if not isinstance(value, (list, tuple)) or len(value) != length:
        return None
    try:
        sessions = tuple(date.fromisoformat(item) for item in value)
    except (TypeError, ValueError):
        return None
    if any(
        type(raw) is not str or raw != session.isoformat()
        for raw, session in zip(value, sessions, strict=True)
    ):
        return None
    if any(left >= right for left, right in pairwise(sessions)):
        return None
    return sessions


def validate_context_partitions(
    context: ResearchContextSnapshotORM,
) -> dict[str, tuple[date, ...]] | None:
    manifest = context.manifest_json
    if not isinstance(manifest, Mapping):
        return None
    context_checksum = manifest.get("context_checksum")
    identity = dict(manifest)
    identity.pop("context_checksum", None)
    if (
        context_checksum != context.checksum
        or type(context_checksum) is not str
        or _SHA256.fullmatch(context_checksum) is None
        or canonical_checksum(identity) != context_checksum
        or manifest.get("schema_version") != 1
        or manifest.get("mode") != "live"
    ):
        return None
    market_data = manifest.get("market_data")
    if not isinstance(market_data, Mapping) or market_data.get("calendar") != "XNYS":
        return None
    raw_expected = market_data.get("expected_sessions")
    partitions = market_data.get("partitions")
    partition_lengths = {
        "warmup_sessions": None,
        "development_sessions": FACTOR_PROMOTION_V1.minimum_price_market_sessions,
        "factor_holdout_sessions": FACTOR_PROMOTION_V1.holdout_sessions,
        "factor_to_strategy_embargo_sessions": FACTOR_PROMOTION_V1.purge_sessions,
        "strategy_holdout_sessions": FACTOR_PROMOTION_V1.strategy_holdout_sessions,
    }
    if (
        not isinstance(raw_expected, list)
        or not raw_expected
        or not isinstance(partitions, Mapping)
        or set(partitions) != set(partition_lengths)
    ):
        return None
    try:
        expected = tuple(date.fromisoformat(item) for item in raw_expected)
    except (TypeError, ValueError):
        return None
    if any(
        type(raw) is not str or raw != session.isoformat()
        for raw, session in zip(raw_expected, expected, strict=True)
    ) or any(left >= right for left, right in pairwise(expected)):
        return None
    parsed: dict[str, tuple[date, ...]] = {}
    for name, length in partition_lengths.items():
        raw_partition = partitions.get(name)
        if not isinstance(raw_partition, list) or not raw_partition:
            return None
        if length is not None and len(raw_partition) != length:
            return None
        try:
            values = tuple(date.fromisoformat(item) for item in raw_partition)
        except (TypeError, ValueError):
            return None
        if any(
            type(raw) is not str or raw != session.isoformat()
            for raw, session in zip(raw_partition, values, strict=True)
        ):
            return None
        parsed[name] = values
    if len(parsed["warmup_sessions"]) < 252:
        return None
    flattened = tuple(session for name in partition_lengths for session in parsed[name])
    try:
        canonical_axis = TradingCalendar().sessions_in_range(expected[0], expected[-1])
    except ValueError:
        return None
    if (
        flattened != expected
        or expected != canonical_axis
        or market_data.get("first_session") != expected[0].isoformat()
        or market_data.get("last_session") != expected[-1].isoformat()
        or manifest.get("latest_session") != expected[-1].isoformat()
    ):
        return None
    return parsed


def validate_factor_partitions(
    evidence: Mapping[str, object],
    *,
    context_partitions: Mapping[str, tuple[date, ...]] | None = None,
) -> bool:
    development = _ordered_session_partition(
        evidence.get("development_sessions"),
        length=FACTOR_PROMOTION_V1.minimum_price_market_sessions,
    )
    holdout = _ordered_session_partition(
        evidence.get("holdout_sessions"),
        length=FACTOR_PROMOTION_V1.holdout_sessions,
    )
    embargo = _ordered_session_partition(
        evidence.get("factor_to_strategy_embargo_sessions"),
        length=FACTOR_PROMOTION_V1.purge_sessions,
    )
    outer = evidence.get("strategy_holdout_sessions")
    if development is None or holdout is None or embargo is None or outer != []:
        return False
    partitions = (development, holdout, embargo)
    flattened = tuple(session for partition in partitions for session in partition)
    try:
        expected_axis = TradingCalendar().sessions_in_range(flattened[0], flattened[-1])
    except ValueError:
        return False
    context_matches = bool(
        context_partitions is None
        or (
            development == context_partitions.get("development_sessions")
            and holdout == context_partitions.get("factor_holdout_sessions")
            and embargo == context_partitions.get("factor_to_strategy_embargo_sessions")
        )
    )
    return bool(
        len(flattened) == len(set(flattened))
        and max(development) < min(holdout)
        and max(holdout) < min(embargo)
        and flattened == expected_axis
        and context_matches
    )


def validate_outer_holdout_axis(
    value: object,
    *,
    context_partitions: Mapping[str, tuple[date, ...]],
) -> bool:
    axis = _ordered_session_partition(
        value,
        length=FACTOR_PROMOTION_V1.strategy_holdout_sessions,
    )
    return bool(
        axis is not None and axis == context_partitions.get("strategy_holdout_sessions")
    )


def validate_blocked_blend(
    payload: Mapping[str, object],
    *,
    batch_id: str,
    qualified_families: frozenset[str],
    families: Mapping[str, str] | None = None,
    qualified_factor_ids: frozenset[str] | None = None,
) -> str | None:
    state = payload.get("state")
    if state == "blocked_insufficient_families":
        correlation_checksum = payload.get("correlation_evidence_checksum")
        core = {
            "authority": "northstar-factor-family-equal-v1",
            "state": state,
            "included_factor_ids": payload.get("included_factor_ids"),
            "weights": payload.get("weights"),
            "excluded": payload.get("excluded"),
            "correlation_evidence_checksum": correlation_checksum,
        }
        if (
            len(qualified_families) >= 3
            or payload.get("included_factor_ids") != []
            or payload.get("weights") != {}
            or not isinstance(payload.get("excluded"), Mapping)
            or not isinstance(correlation_checksum, str)
            or _SHA256.fullmatch(correlation_checksum) is None
            or payload.get("checksum") != canonical_checksum(core)
        ):
            return None
        return "insufficient_qualified_families"
    if state == "blocked_evidence_incomplete":
        checksum = canonical_checksum(
            {
                "authority": "northstar-factor-family-equal-v1",
                "batch_id": batch_id,
                "state": state,
            }
        )
        if (
            len(qualified_families) < 3
            or payload.get("safe_failure_code") != "development_evidence_incomplete"
            or payload.get("included_factor_ids") != []
            or payload.get("weights") != {}
            or payload.get("excluded") != {}
            or payload.get("checksum") != checksum
        ):
            return None
        return "development_evidence_incomplete"
    if state == "blocked_strategy_validation_failed":
        if families is None or qualified_factor_ids is None:
            return None
        created = dict(payload)
        created["state"] = "created"
        created.pop("safe_failure_code", None)
        if payload.get(
            "safe_failure_code"
        ) != "strategy_validation_failed" or not validate_created_blend(
            created,
            families,
            qualified_factor_ids=qualified_factor_ids,
        ):
            return None
        return "strategy_validation_failed"
    return None


def _batch_checksum(batch: FactorDiscoveryBatchORM) -> str:
    return canonical_checksum(
        {
            "id": batch.id,
            "template_id": batch.template_id,
            "template_checksum": batch.template_checksum,
            "context_snapshot_id": batch.context_snapshot_id,
            "candidate_spec_checksum": batch.candidate_spec_checksum,
            "data_checksum": batch.data_checksum,
            "code_checksum": batch.code_checksum,
            "judge_policy_checksum": batch.judge_policy_checksum,
            "dependency_checksum": batch.dependency_checksum,
            "environment_checksum": batch.environment_checksum,
            "preregistered_trial_count": batch.preregistered_trial_count,
            "idempotency_key": batch.idempotency_key,
            "created_at": _aware(batch.created_at),
        }
    )


def _candidate_checksum(candidate: FactorDiscoveryCandidateORM) -> str:
    body = {
        "batch_id": candidate.batch_id,
        "sequence": candidate.sequence,
        "template_candidate_id": candidate.template_candidate_id,
        "family": candidate.family,
        "factor_version_id": candidate.factor_version_id,
        "recipe_checksum": candidate.recipe_checksum,
        "trial_attempt_id": candidate.trial_attempt_id,
    }
    identity = canonical_checksum(
        {"authority": "northstar-factor-discovery-candidate-v1", **body}
    )
    return (
        "" if identity != candidate.id else canonical_checksum({"id": identity, **body})
    )


def _event_projection(
    candidates: tuple[FactorDiscoveryCandidateORM, ...],
    events: tuple[FactorDiscoveryEventORM, ...],
) -> tuple[dict[str, str], dict[str, dict[str, object]]]:
    states: dict[str, str] = {}
    payloads: dict[str, dict[str, object]] = {}
    candidate_ids = {item.id for item in candidates}
    for event in events:
        if event.candidate_id is None:
            continue
        if event.candidate_id not in candidate_ids:
            raise ValueError("event candidate is outside the frozen batch")
        current = states.get(event.candidate_id)
        if current != event.from_state:
            raise ValueError("candidate state transition is stale")
        states[event.candidate_id] = event.to_state
        payloads.setdefault(event.candidate_id, {}).update(event.payload_json)
    return states, payloads


def _strategy_gate_json(gates: tuple[object, ...]) -> list[dict[str, object]]:
    return [
        {
            "code": gate.code,  # type: ignore[attr-defined]
            "state": gate.state,  # type: ignore[attr-defined]
            "actual": gate.actual,  # type: ignore[attr-defined]
            "threshold": gate.threshold,  # type: ignore[attr-defined]
            "reason": gate.reason,  # type: ignore[attr-defined]
        }
        for gate in gates
    ]


def validate_outer_backtest(
    database: Database,
    runtime: Path,
    *,
    batch: FactorDiscoveryBatchORM,
    run: QuantResearchRunORM,
    context: ResearchContextSnapshotORM,
    candidates: tuple[FactorDiscoveryCandidateORM, ...],
    states: Mapping[str, str],
    global_events: tuple[FactorDiscoveryEventORM, ...],
    blend_payload: Mapping[str, object],
    active: ActiveStrategyORM | None,
    context_partitions: Mapping[str, tuple[date, ...]],
) -> dict[str, object]:
    result: dict[str, object] = {
        "valid": False,
        "strategy_version_id": None,
        "backtest_id": None,
        "trial_id": None,
        "scenario_count": 0,
        "outer_holdout_sessions": 0,
        "gates_passed": False,
        "lifecycle_state": None,
    }
    try:
        compiled = tuple(
            event for event in global_events if event.event_type == "strategy_compiled"
        )
        started = tuple(
            event
            for event in global_events
            if event.event_type == "strategy_backtest_started"
        )
        completed = tuple(
            event
            for event in global_events
            if event.event_type == "strategy_backtest_completed"
        )
        if len(compiled) != 1 or len(started) != 1 or len(completed) != 1:
            return result
        compiled_event, started_event, completed_event = (
            compiled[0],
            started[0],
            completed[0],
        )
        if not (
            compiled_event.sequence < started_event.sequence < completed_event.sequence
        ):
            return result
        challenger_id = completed_event.payload_json.get("strategy_version_id")
        lifecycle_job_id = completed_event.payload_json.get("lifecycle_job_id")
        backtest_id = completed_event.payload_json.get("backtest_id")
        lifecycle_state = completed_event.payload_json.get("strategy_lifecycle_state")
        failure_code = completed_event.payload_json.get("strategy_failure_code")
        result.update(
            {
                "strategy_version_id": challenger_id,
                "backtest_id": backtest_id,
                "lifecycle_state": lifecycle_state,
            }
        )
        if (
            type(challenger_id) is not str
            or not challenger_id
            or type(lifecycle_job_id) is not str
            or not lifecycle_job_id
            or type(backtest_id) is not str
            or not backtest_id
            or lifecycle_state
            not in {
                FactorLifecycleState.QUALIFIED_NOT_ACTIVE.value,
                FactorLifecycleState.STRATEGY_CANDIDATE.value,
            }
            or failure_code is not None
            or compiled_event.payload_json.get("strategy_version_id") != challenger_id
            or started_event.payload_json.get("strategy_version_id") != challenger_id
            or started_event.payload_json.get("lifecycle_job_id") != lifecycle_job_id
        ):
            return result

        included = blend_payload.get("included_factor_ids")
        weights = blend_payload.get("weights")
        source_evaluations = blend_payload.get("source_evaluations")
        if (
            not isinstance(included, list)
            or not isinstance(weights, Mapping)
            or not isinstance(source_evaluations, Mapping)
        ):
            return result
        qualified_ids = {
            candidate.factor_version_id
            for candidate in candidates
            if states.get(candidate.id) == "qualified"
        }
        if (
            not set(included) <= qualified_ids
            or set(source_evaluations) != set(included)
            or run.id != context.run_id
            or run.context_id != context.id
            or run.formal_state != "completed"
            or run.formal_strategy_version_id != challenger_id
            or set(run.formal_factor_version_ids_json or []) != set(included)
            or set(run.formal_evaluation_ids_json or [])
            != {str(source_evaluations[item]) for item in included}
            or context.id != batch.context_snapshot_id
            or context.checksum != batch.data_checksum
        ):
            return result

        with database.session_factory() as session:
            lifecycle_row = session.get(FactorLifecycleJobORM, lifecycle_job_id)
            parent = session.get(BacktestORM, backtest_id)
            scenario_rows = tuple(
                session.scalars(
                    select(BacktestScenarioORM)
                    .where(BacktestScenarioORM.backtest_id == backtest_id)
                    .order_by(BacktestScenarioORM.scenario)
                )
            )
            partition_rows = tuple(
                session.scalars(
                    select(BacktestScenarioPartitionORM)
                    .join(
                        BacktestScenarioORM,
                        BacktestScenarioORM.id
                        == BacktestScenarioPartitionORM.scenario_id,
                    )
                    .where(BacktestScenarioORM.backtest_id == backtest_id)
                    .order_by(
                        BacktestScenarioPartitionORM.scenario_code,
                        BacktestScenarioPartitionORM.partition,
                    )
                )
            )
        if lifecycle_row is None or parent is None:
            return result
        lifecycle = FactorLifecycleService._from_row(lifecycle_row)
        if (
            lifecycle.run_id != run.id
            or lifecycle.context_snapshot_id != context.id
            or lifecycle.strategy_version_id != challenger_id
            or lifecycle.state.value != lifecycle_state
            or lifecycle.backtest_id != backtest_id
            or lifecycle.safe_failure_code is not None
        ):
            return result

        backtests = StrategyBacktestService(
            database,
            object(),  # type: ignore[arg-type]
            object(),  # type: ignore[arg-type]
            artifact_root=runtime / "strategy-backtest-artifacts",
        )
        lifecycle_outcome = backtests.completed_lifecycle_outcome(
            challenger_id,
            context.id,
        )
        if lifecycle_outcome is None:
            return result
        observed_backtest_id, trial_id, gate_states = lifecycle_outcome
        result["trial_id"] = trial_id
        if (
            observed_backtest_id != backtest_id
            or lifecycle.backtest_trial_id != trial_id
            or not gate_states
            or any(state not in {"passed", "failed"} for state in gate_states)
        ):
            return result

        with ResearchUnitOfWork(database) as unit:
            strategy = unit.strategies.get_detail(challenger_id)
            trial = unit.backtests.get_strategy_trial(trial_id)
            scenarios = tuple(
                unit.backtests.get_detail(row.id) for row in scenario_rows
            )
        if strategy is None or trial is None or any(item is None for item in scenarios):
            return result
        actual_factors = {
            item.factor_version_id: item.weight for item in strategy.factors
        }
        if (
            strategy.version.created_by_run_id != run.id
            or strategy.version.parent_version_id
            != (None if active is None else active.strategy_version_id)
            or set(actual_factors) != set(included)
            or any(
                not math.isclose(
                    actual_factors[item],
                    float(weights[item]),
                    rel_tol=0.0,
                    abs_tol=1e-12,
                )
                for item in included
            )
            or active is None
            or trial.run_id != run.id
            or trial.strategy_version_id != challenger_id
            or trial.formal_strategy_version_id != active.strategy_version_id
            or trial.active_strategy_event_id != active.activation_event_id
            or trial.active_strategy_lock_version != active.lock_version
            or trial.context_snapshot_id != context.id
            or trial.strategy_content_checksum != strategy.version.content_checksum
            or trial.context_checksum != context.checksum
        ):
            return result

        expected_scenarios = {item.code for item in PROMOTION_SCENARIOS}
        if (
            len(scenario_rows) != len(expected_scenarios)
            or {item.scenario for item in scenario_rows} != expected_scenarios
            or any(item.strategy_version_id != challenger_id for item in scenario_rows)
        ):
            return result
        result["scenario_count"] = len(scenario_rows)
        promotion = PromotionService(database)
        expected_partitions = {
            "full",
            "final_holdout",
            *(f"walk_forward_{index}" for index in range(1, 6)),
        }
        rows = {(row.scenario_code, row.partition): row for row in partition_rows}
        if len(rows) != len(expected_scenarios) * len(expected_partitions) or set(
            rows
        ) != {
            (scenario, partition)
            for scenario in expected_scenarios
            for partition in expected_partitions
        }:
            return result
        for row in partition_rows:
            promotion._validate_partition(row, trial, backtest_id)
            axis = _ordered_session_partition(row.axis_json, length=len(row.axis_json))
            if (
                axis is None
                or not axis
                or axis[0] != row.start_session
                or axis[-1] != row.end_session
            ):
                return result

        final_axes = {
            tuple(rows[(scenario, "final_holdout")].axis_json)
            for scenario in expected_scenarios
        }
        if len(final_axes) != 1:
            return result
        final_axis = next(iter(final_axes))
        if not validate_outer_holdout_axis(
            final_axis,
            context_partitions=context_partitions,
        ):
            return result
        for scenario in scenarios:
            assert scenario is not None
            folds = scenario.scenario.folds_json
            if (
                not isinstance(folds, Mapping)
                or tuple(folds.get("final_holdout_sessions", ())) != final_axis
            ):
                return result
        result["outer_holdout_sessions"] = len(final_axis)

        promotion_metrics = parent.metrics_json.get("promotion_metrics")
        raw_gates = parent.metrics_json.get("gates")
        if not isinstance(promotion_metrics, Mapping) or not isinstance(
            raw_gates, list
        ):
            return result
        metrics = StrategyPromotionMetrics(**dict(promotion_metrics))
        expected_gates = evaluate_strategy_gates(metrics)
        if raw_gates != _strategy_gate_json(expected_gates):
            return result
        gates_passed = all(gate.state == "passed" for gate in expected_gates)
        expected_lifecycle_state = (
            FactorLifecycleState.STRATEGY_CANDIDATE
            if gates_passed
            else FactorLifecycleState.QUALIFIED_NOT_ACTIVE
        )
        if (
            tuple(gate.state for gate in expected_gates) != gate_states
            or lifecycle.state is not expected_lifecycle_state
            or lifecycle_state != expected_lifecycle_state.value
        ):
            return result
        outcomes = PromotionService._outcomes(
            parent.metrics_json.get("scenario_results")
        )
        if any(
            not PromotionService._outcome_matches_partitions(outcome, rows)
            for outcome in outcomes
        ):
            return result
        with database.session_factory() as session:
            completion = session.get(StrategyBacktestTrialCompletionORM, trial_id)
        if completion is None:
            return result
        dsr = StrategyDsrEvidence.from_json(completion.dsr_evidence_json)
        expected_completion = canonical_checksum(
            {
                "authority": "northstar-strategy-backtest-trial-completion-v1",
                "trial_id": trial.id,
                "reservation_checksum": trial.reservation_checksum,
                "status": completion.status,
                "reason_code": completion.reason_code,
                "scenario_results_checksum": completion.scenario_results_checksum,
                "gates_checksum": completion.gates_checksum,
                "strategy_content_checksum": completion.strategy_content_checksum,
                "context_checksum": completion.context_checksum,
                "input_checksum": completion.input_checksum,
                "evidence_checksum": completion.evidence_checksum,
                "formal_evidence_checksum": completion.formal_evidence_checksum,
                "dsr_evidence": dsr.to_json(),
            }
        )
        if (
            completion.status != "completed"
            or completion.reason_code is not None
            or completion.scenario_results_checksum
            != _scenario_outcomes_checksum(outcomes)
            or completion.gates_checksum != _gates_checksum(expected_gates)
            or completion.strategy_content_checksum != trial.strategy_content_checksum
            or completion.context_checksum != trial.context_checksum
            or completion.formal_evidence_checksum != trial.formal_evidence_checksum
            or dsr.trial_count != trial.sequence
            or completion.completion_checksum != expected_completion
        ):
            return result
        result["gates_passed"] = gates_passed
        result["valid"] = True
        return result
    except (KeyError, TypeError, ValueError, RuntimeError, OSError):
        return result


def collect_report(runtime: Path, *, batch_id: str | None) -> dict[str, object]:
    database_path = runtime / "quant.sqlite3"
    if not database_path.is_file():
        raise FileNotFoundError("Northstar runtime database is unavailable")
    database = Database.from_path(database_path)
    artifacts = ResearchArtifactStore(runtime / "factor-research")
    try:
        with database.session_factory() as session:
            statement = select(FactorDiscoveryBatchORM)
            if batch_id is not None:
                statement = statement.where(FactorDiscoveryBatchORM.id == batch_id)
            batch = session.scalar(
                statement.order_by(
                    FactorDiscoveryBatchORM.created_at.desc(),
                    FactorDiscoveryBatchORM.id.desc(),
                ).limit(1)
            )
            if batch is None:
                raise LookupError("matching factor discovery batch is unavailable")
            candidates = tuple(
                session.scalars(
                    select(FactorDiscoveryCandidateORM)
                    .where(FactorDiscoveryCandidateORM.batch_id == batch.id)
                    .order_by(FactorDiscoveryCandidateORM.sequence)
                )
            )
            events = tuple(
                session.scalars(
                    select(FactorDiscoveryEventORM)
                    .where(FactorDiscoveryEventORM.batch_id == batch.id)
                    .order_by(FactorDiscoveryEventORM.sequence)
                )
            )
            context = session.get(ResearchContextSnapshotORM, batch.context_snapshot_id)
            context_partitions = (
                None if context is None else validate_context_partitions(context)
            )
            run = (
                None
                if context is None
                else session.get(QuantResearchRunORM, context.run_id)
            )
            trials = tuple(
                session.scalars(
                    select(AgentTrialAttemptORM)
                    .where(
                        AgentTrialAttemptORM.context_snapshot_id
                        == batch.context_snapshot_id
                    )
                    .order_by(AgentTrialAttemptORM.sequence)
                )
            )
            judge_attempts = tuple(
                session.scalars(
                    select(FactorJudgeAttemptORM)
                    .where(
                        FactorJudgeAttemptORM.context_snapshot_id
                        == batch.context_snapshot_id
                    )
                    .order_by(FactorJudgeAttemptORM.sequence)
                )
            )
            active = session.get(ActiveStrategyORM, "live")

            template = public_evidence_ten_v1()
            try:
                authoritative_trials = (
                    ()
                    if run is None
                    else AgentTrialLedger(database).trial_states(run.id, context.id)  # type: ignore[union-attr]
                )
            except (KeyError, TypeError, ValueError):
                authoritative_trials = ()
            integrity = bool(
                batch.template_id == template.id
                and batch.template_checksum == template.checksum
                and batch.candidate_spec_json
                == [item.to_json() for item in template.candidates]
                and batch.candidate_spec_checksum
                == canonical_checksum(batch.candidate_spec_json)
                and batch.preregistered_trial_count == 10
                and batch.checksum == _batch_checksum(batch)
                and context is not None
                and context_partitions is not None
                and context.checksum == batch.data_checksum
                and run is not None
                and run.context_id == context.id
                and len(candidates) == 10
                and tuple(item.sequence for item in candidates) == tuple(range(1, 11))
                and all(
                    item.checksum == _candidate_checksum(item) for item in candidates
                )
                and len({item.trial_attempt_id for item in candidates}) == 10
                and len(trials) == 10
                and {item.trial_attempt_id for item in candidates}
                == {item.id for item in trials}
                and len(authoritative_trials) == 10
                and tuple(item.reservation.sequence for item in authoritative_trials)
                == tuple(range(1, 11))
                and all(item.completion is not None for item in authoritative_trials)
                and {item.reservation.id for item in authoritative_trials}
                == {item.trial_attempt_id for item in candidates}
                and validate_event_chain(batch.id, events) is not None
            )
            states, payloads = _event_projection(candidates, events)
            expected_judge_factors = {
                candidate.factor_version_id
                for candidate in candidates
                if isinstance(payloads.get(candidate.id, {}).get("evaluation_id"), str)
            }
            integrity = integrity and expected_judge_factors == {
                item.factor_version_id for item in judge_attempts
            }
            artifact_checks: list[dict[str, object]] = []
            for candidate in candidates:
                payload = payloads.get(candidate.id, {})
                development_id = payload.get("development_evaluation_id")
                development = (
                    None
                    if not isinstance(development_id, str)
                    else session.get(FactorDevelopmentEvaluationORM, development_id)
                )
                development_ok = (
                    development_id is None and states.get(candidate.id) == "failed"
                )
                if development is not None:
                    development_body = {
                        "id": development.id,
                        "factor_version_id": development.factor_version_id,
                        "context_snapshot_id": development.context_snapshot_id,
                        "run_id": development.run_id,
                        "agent_attempt_id": development.agent_attempt_id,
                        "protocol": development.protocol,
                        "data_manifest_checksum": development.data_manifest_checksum,
                        "metrics": development.metrics_json,
                        "created_at": _aware(development.created_at),
                    }
                    development_ok = bool(
                        development.id == development_id
                        and development.factor_version_id == candidate.factor_version_id
                        and development.context_snapshot_id == batch.context_snapshot_id
                        and run is not None
                        and development.run_id == run.id
                        and development.agent_attempt_id == candidate.trial_attempt_id
                        and development.protocol == "development"
                        and development.checksum == canonical_checksum(development_body)
                    )
                artifact_checks.append(
                    {
                        "candidate_sequence": candidate.sequence,
                        "kind": "development",
                        "ok": development_ok,
                    }
                )
                integrity = integrity and development_ok
                evaluation_id = payload.get("evaluation_id")
                if not isinstance(evaluation_id, str):
                    integrity = integrity and states.get(candidate.id) == "failed"
                    continue
                evaluation = session.get(FactorEvaluationORM, evaluation_id)
                artifact_ok = False
                if evaluation is not None:
                    attempt = session.get(FactorJudgeAttemptORM, evaluation_id)
                    completion = session.get(
                        FactorJudgeAttemptCompletionORM,
                        evaluation_id,
                    )
                    evaluation_body = {
                        "id": evaluation.id,
                        "factor_version_id": evaluation.factor_version_id,
                        "context_snapshot_id": evaluation.context_snapshot_id,
                        "data_manifest_checksum": evaluation.data_manifest_checksum,
                        "judge_policy_version": evaluation.judge_policy_version,
                        "metrics": evaluation.metrics_json,
                        "gates": evaluation.gates_json,
                        "artifacts": evaluation.artifacts_manifest_json,
                        "verdict": evaluation.verdict,
                        "created_at": _aware(evaluation.created_at),
                    }
                    expected_metadata = {
                        "schema_version": 1,
                        "mode": "live",
                        "evaluation_id": evaluation.id,
                        "factor_version_id": evaluation.factor_version_id,
                        "context_snapshot_id": evaluation.context_snapshot_id,
                        "data_manifest_checksum": evaluation.data_manifest_checksum,
                        "judge_policy_version": evaluation.judge_policy_version,
                        "verdict": evaluation.verdict,
                        "created_at": _aware(evaluation.created_at).isoformat(),
                    }
                    try:
                        artifacts.read_evaluation(
                            evaluation_id,
                            expected_manifest=evaluation.artifacts_manifest_json,
                            expected_metadata=expected_metadata,
                        )
                        artifact_ok = bool(
                            evaluation.factor_version_id == candidate.factor_version_id
                            and evaluation.context_snapshot_id
                            == batch.context_snapshot_id
                            and evaluation.judge_policy_version
                            == FACTOR_PROMOTION_V1.version
                            and evaluation.checksum
                            == canonical_checksum(evaluation_body)
                            and (
                                (states.get(candidate.id) == "qualified")
                                == (evaluation.verdict == "qualified")
                            )
                            and attempt is not None
                            and attempt.id == evaluation.id
                            and attempt.factor_version_id == candidate.factor_version_id
                            and attempt.context_snapshot_id == batch.context_snapshot_id
                            and attempt.panel_manifest_checksum
                            == evaluation.data_manifest_checksum
                            and completion is not None
                            and completion.evaluation_id == evaluation.id
                            and completion.evaluation_checksum == evaluation.checksum
                            and completion.metrics_checksum
                            == canonical_checksum(evaluation.metrics_json)
                            and completion.gates_checksum
                            == canonical_checksum(evaluation.gates_json)
                            and completion.completion_checksum
                            == canonical_checksum(
                                {
                                    "attempt_id": attempt.id,
                                    "reservation_checksum": attempt.reservation_checksum,
                                    "evaluation_id": evaluation.id,
                                    "evaluation_checksum": evaluation.checksum,
                                    "observed_oos_sharpe": completion.observed_oos_sharpe,
                                    "metrics_checksum": completion.metrics_checksum,
                                    "gates_checksum": completion.gates_checksum,
                                    "holdout_checksum": completion.holdout_checksum,
                                    "factor_values_checksum": completion.factor_values_checksum,
                                    "completed_at": _aware(completion.completed_at),
                                }
                            )
                        )
                    except (OSError, ValueError):
                        artifact_ok = False
                artifact_checks.append(
                    {
                        "candidate_sequence": candidate.sequence,
                        "kind": "judge",
                        "ok": artifact_ok,
                    }
                )
                integrity = integrity and artifact_ok
            partition_checks: list[dict[str, object]] = []
            for attempt in judge_attempts:
                evidence = attempt.panel_evidence_json
                completion = session.get(FactorJudgeAttemptCompletionORM, attempt.id)
                failure = session.get(FactorJudgeAttemptFailureORM, attempt.id)
                valid = bool(
                    attempt.panel_evidence_checksum == canonical_checksum(evidence)
                    and validate_factor_partitions(
                        evidence,
                        context_partitions=context_partitions,
                    )
                    and ((completion is None) != (failure is None))
                )
                partition_checks.append(
                    {"attempt_sequence": attempt.sequence, "valid": valid}
                )
                integrity = integrity and valid

            global_events = [item for item in events if item.candidate_id is None]
            blend_event = next(
                (
                    item
                    for item in reversed(global_events)
                    if item.event_type in {"blend_created", "blend_blocked"}
                ),
                None,
            )
            families = {item.factor_version_id: item.family for item in candidates}
            qualified_factor_ids = frozenset(
                item.factor_version_id
                for item in candidates
                if states.get(item.id) == "qualified"
            )
            qualified_families = frozenset(
                families[item] for item in qualified_factor_ids
            )
            blend_failure_code = (
                None
                if blend_event is None or blend_event.event_type != "blend_blocked"
                else validate_blocked_blend(
                    blend_event.payload_json,
                    batch_id=batch.id,
                    qualified_families=qualified_families,
                    families=families,
                    qualified_factor_ids=qualified_factor_ids,
                )
            )
            blend_valid = bool(
                blend_event is not None
                and (
                    (
                        blend_event.event_type == "blend_blocked"
                        and blend_failure_code is not None
                    )
                    or (
                        blend_event.event_type == "blend_created"
                        and validate_created_blend(
                            blend_event.payload_json,
                            families,
                            qualified_factor_ids=qualified_factor_ids,
                        )
                    )
                )
            )
            integrity = integrity and blend_valid
            outer = {
                "valid": False,
                "strategy_version_id": None,
                "backtest_id": None,
                "trial_id": None,
                "scenario_count": 0,
                "outer_holdout_sessions": 0,
                "gates_passed": False,
                "lifecycle_state": None,
            }
            if (
                blend_event is not None
                and blend_event.event_type == "blend_created"
                and blend_valid
                and run is not None
                and context is not None
                and context_partitions is not None
            ):
                outer = validate_outer_backtest(
                    database,
                    runtime,
                    batch=batch,
                    run=run,
                    context=context,
                    candidates=candidates,
                    states=states,
                    global_events=tuple(global_events),
                    blend_payload=blend_event.payload_json,
                    active=active,
                    context_partitions=context_partitions,
                )
            challenger_id = outer["strategy_version_id"]
            backtest_id = outer["backtest_id"]
            outer_backtest_valid = bool(outer["valid"])
            # The outer trial binds the original active event and lock. If no
            # blend was created, that comparison was never performed: unknown
            # must not be reported as evidence of an active-strategy change.
            active_unchanged = (
                outer_backtest_valid
                if blend_event is not None and blend_event.event_type == "blend_created"
                else None
            )

        counts = {
            state: sum(value == state for value in states.values())
            for state in _TERMINAL
        }
        terminal = len(states) == 10 and all(
            value in _TERMINAL for value in states.values()
        )
        operational_failure = counts["failed"] > 0
        if not integrity or not terminal or operational_failure:
            status = "failed"
            failure_code = (
                "integrity_failed" if not integrity else "execution_incomplete"
            )
        elif blend_event is None or blend_event.event_type == "blend_blocked":
            status = "blocked"
            failure_code = blend_failure_code or "integrity_failed"
        elif not outer_backtest_valid:
            status = "blocked"
            failure_code = "outer_holdout_incomplete"
        elif not outer["gates_passed"]:
            status = "blocked"
            failure_code = "judge_gate_failed"
        else:
            status = "passed"
            failure_code = None
        return {
            "schema_version": 1,
            "generated_at": datetime.now(UTC).isoformat(),
            "status": status,
            "failure_code": failure_code,
            "batch": {
                "id": batch.id,
                "template_id": batch.template_id,
                "candidate_count": len(candidates),
                "counts": counts,
                "event_count": len(events),
                "checksum": batch.checksum,
            },
            "authority": {
                "context_snapshot_id": batch.context_snapshot_id,
                "context_checksum": None if context is None else context.checksum,
                "event_chain_valid": validate_event_chain(batch.id, events) is not None,
                "artifacts": artifact_checks,
                "judge_partitions": partition_checks,
            },
            "blend": None
            if blend_event is None
            else {
                "state": blend_event.payload_json.get("state"),
                "valid": blend_valid,
                "included_factor_ids": blend_event.payload_json.get(
                    "included_factor_ids", []
                ),
                "weights": blend_event.payload_json.get("weights", {}),
            },
            "challenger": {
                "strategy_version_id": challenger_id,
                "backtest_id": backtest_id,
                "trial_id": outer["trial_id"],
                "strategy_lifecycle_state": outer["lifecycle_state"],
                "scenario_count": outer["scenario_count"],
                "outer_holdout_sessions": outer["outer_holdout_sessions"],
                "gates_passed": outer["gates_passed"],
                "outer_holdout_valid": outer_backtest_valid,
                "active_strategy_unchanged": active_unchanged,
            },
        }
    finally:
        database.engine.dispose()


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--runtime",
        type=Path,
        default=Path.home() / "Library" / "Application Support" / "Northstar",
    )
    parser.add_argument("--batch-id")
    parser.add_argument("--output", type=Path, required=True)
    return parser.parse_args()


def main() -> int:
    args = _arguments()
    try:
        report = collect_report(args.runtime, batch_id=args.batch_id)
    except (FileNotFoundError, LookupError):
        report = {
            "schema_version": 1,
            "generated_at": datetime.now(UTC).isoformat(),
            "status": "failed",
            "failure_code": "runtime_unavailable",
        }
    except Exception:  # noqa: BLE001 - CLI boundary must not expose local details.
        report = {
            "schema_version": 1,
            "generated_at": datetime.now(UTC).isoformat(),
            "status": "failed",
            "failure_code": "integrity_failed",
        }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + "\n",
        encoding="utf-8",
    )
    print(
        json.dumps(
            {
                "output": args.output.name,
                "status": report["status"],
                "failure_code": report.get("failure_code"),
            },
            sort_keys=True,
            separators=(",", ":"),
        )
    )
    return 0 if report["status"] == "passed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
