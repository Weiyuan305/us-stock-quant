#!/usr/bin/env python3
"""Audit one durable factor lifecycle without exposing credentials or rerunning evidence."""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "src"))

from us_stock_quant.application.strategy_backtests import PROMOTION_SCENARIOS
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    ActiveStrategyORM,
    BacktestScenarioORM,
    BacktestScenarioPartitionORM,
    DataSnapshotORM,
    FactorEvaluationORM,
    FactorLifecycleEventORM,
    FactorLifecycleJobORM,
    QuantResearchRunORM,
    ResearchContextSnapshotORM,
    StrategyBacktestTrialCompletionORM,
    StrategyBacktestTrialORM,
    TodayDecisionORM,
)

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_BENCHMARK_ALIASES = {
    "SPY": "SPY",
    "equal_weight_universe": "investable_equal_weight",
    "investable_equal_weight": "investable_equal_weight",
}
_TERMINAL_STATES = {
    "qualified_not_active",
    "strategy_candidate",
    "shadow",
    "active",
    "rejected",
    "inconclusive",
    "degraded",
    "suspended",
    "retired",
}


def _active_checksum(active: ActiveStrategyORM | None) -> str | None:
    if active is None:
        return None
    return canonical_checksum(
        {
            "strategy_version_id": active.strategy_version_id,
            "activation_event_id": active.activation_event_id,
            "lock_version": active.lock_version,
        }
    )


def _trial_active_checksum(trial: StrategyBacktestTrialORM | None) -> str | None:
    if trial is None:
        return None
    return canonical_checksum(
        {
            "strategy_version_id": trial.formal_strategy_version_id,
            "activation_event_id": trial.active_strategy_event_id,
            "lock_version": trial.active_strategy_lock_version,
        }
    )


def _benchmark_names(partitions: tuple[BacktestScenarioPartitionORM, ...]) -> list[str]:
    names: set[str] = set()
    for row in partitions:
        for result in (row.candidate_result_json, row.formal_result_json):
            values = result.get("benchmarks") if isinstance(result, dict) else None
            if not isinstance(values, list):
                continue
            for item in values:
                name = item.get("name") if isinstance(item, dict) else None
                if isinstance(name, str) and name in _BENCHMARK_ALIASES:
                    names.add(_BENCHMARK_ALIASES[name])
    return sorted(names)


def _manifest_checksums(value: object, path: str = "manifest") -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    if isinstance(value, dict):
        for key, item in sorted(value.items()):
            child = f"{path}.{key}"
            if isinstance(item, str) and _SHA256.fullmatch(item):
                result.append({"field": child, "checksum": item})
            else:
                result.extend(_manifest_checksums(item, child))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            result.extend(_manifest_checksums(item, f"{path}[{index}]"))
    return result


def classify_failure(code: str | None, detail: str | None = None) -> str:
    value = f"{code or ''} {detail or ''}".casefold()
    if any(
        token in value for token in ("402", "403", "entitlement", "subscription", "sip")
    ):
        return "entitlement"
    if any(token in value for token in ("401", "auth", "credential", "api key")):
        return "authentication"
    if any(token in value for token in ("429", "rate_limit", "rate limit", "quota")):
        return "rate_limit"
    if any(token in value for token in ("stale", "point_in_time", "coverage")):
        return "stale_data"
    if any(
        token in value for token in ("timeout", "provider", "network", "unavailable")
    ):
        return "provider_outage"
    return "product_defect"


def collect_report(
    runtime: Path,
    *,
    hypothesis: str | None,
    run_id: str | None,
    expected_max_rounds: int,
    negative_control_evaluation_id: str | None = None,
    package_manifest: Path | None = None,
) -> dict[str, object]:
    database_path = runtime / "quant.sqlite3"
    if not database_path.is_file():
        raise FileNotFoundError("Northstar runtime database is unavailable")
    database = Database.from_path(database_path)
    try:
        with database.session_factory() as session:
            statement = select(QuantResearchRunORM)
            if run_id is not None:
                statement = statement.where(QuantResearchRunORM.id == run_id)
            elif hypothesis is not None:
                statement = statement.where(QuantResearchRunORM.question == hypothesis)
            run = session.scalar(
                statement.order_by(
                    QuantResearchRunORM.created_at.desc(), QuantResearchRunORM.id.desc()
                ).limit(1)
            )
            if run is None:
                raise LookupError("matching factor research run is unavailable")
            context = (
                None
                if run.context_id is None
                else session.get(ResearchContextSnapshotORM, run.context_id)
            )
            job = session.scalar(
                select(FactorLifecycleJobORM).where(
                    FactorLifecycleJobORM.run_id == run.id
                )
            )
            events = (
                ()
                if job is None
                else tuple(
                    session.scalars(
                        select(FactorLifecycleEventORM)
                        .where(FactorLifecycleEventORM.job_id == job.id)
                        .order_by(FactorLifecycleEventORM.sequence)
                    )
                )
            )
            factor_ids = tuple(run.formal_factor_version_ids_json or ())
            evaluation_ids = tuple(run.formal_evaluation_ids_json or ())
            evaluations = (
                tuple(
                    session.scalars(
                        select(FactorEvaluationORM).where(
                            FactorEvaluationORM.id.in_(evaluation_ids)
                        )
                    )
                )
                if evaluation_ids
                else ()
            )
            negative_control = (
                None
                if negative_control_evaluation_id is None
                else session.get(FactorEvaluationORM, negative_control_evaluation_id)
            )
            trial = (
                None
                if job is None or job.backtest_trial_id is None
                else session.scalar(
                    select(StrategyBacktestTrialORM).where(
                        StrategyBacktestTrialORM.id == job.backtest_trial_id
                    )
                )
            )
            completion = (
                None
                if trial is None
                else session.get(StrategyBacktestTrialCompletionORM, trial.id)
            )
            scenarios = (
                ()
                if job is None or job.backtest_id is None
                else tuple(
                    session.scalars(
                        select(BacktestScenarioORM)
                        .where(BacktestScenarioORM.backtest_id == job.backtest_id)
                        .order_by(BacktestScenarioORM.scenario)
                    )
                )
            )
            partitions = (
                ()
                if trial is None
                else tuple(
                    session.scalars(
                        select(BacktestScenarioPartitionORM).where(
                            BacktestScenarioPartitionORM.trial_id == trial.id
                        )
                    )
                )
            )
            active = session.get(ActiveStrategyORM, "live")
            decision = session.scalar(
                select(TodayDecisionORM)
                .where(TodayDecisionORM.mode == "live")
                .order_by(
                    TodayDecisionORM.created_at.desc(), TodayDecisionORM.id.desc()
                )
                .limit(1)
            )
            snapshot_id = (
                context.manifest_json.get("snapshot_id")
                if context is not None and isinstance(context.manifest_json, dict)
                else None
            )
            snapshot = (
                session.get(DataSnapshotORM, snapshot_id)
                if isinstance(snapshot_id, str)
                else None
            )

        scenario_names = sorted(item.scenario for item in scenarios)
        expected_scenarios = sorted(item.code for item in PROMOTION_SCENARIOS)
        benchmarks = _benchmark_names(partitions)
        before_checksum = _trial_active_checksum(trial)
        after_checksum = _active_checksum(active)
        active_unchanged = (
            before_checksum is not None and before_checksum == after_checksum
        )
        first_hard_failure = next(
            (
                gate.get("code")
                for evaluation in sorted(evaluations, key=lambda item: item.created_at)
                for gate in evaluation.gates_json
                if gate.get("hard") is True and gate.get("state") == "failed"
            ),
            None,
        )
        lifecycle_state = None if job is None else job.state
        complete_backtest = (
            job is not None
            and job.backtest_id is not None
            and trial is not None
            and completion is not None
            and completion.status == "completed"
            and scenario_names == expected_scenarios
            and benchmarks == ["SPY", "investable_equal_weight"]
        )
        factor_terminal = (
            run.state in {"rejected", "failed"}
            and not factor_ids
            and not evaluation_ids
        )
        negative_control_failure = next(
            (
                gate.get("code")
                for gate in (
                    () if negative_control is None else negative_control.gates_json
                )
                if gate.get("hard") is True and gate.get("state") == "failed"
            ),
            None,
        )
        negative_control_passed = (
            None
            if negative_control_evaluation_id is None
            else bool(
                negative_control is not None
                and negative_control.verdict in {"blocked", "failed"}
                and negative_control_failure is not None
                and _SHA256.fullmatch(negative_control.checksum)
            )
        )
        verified = bool(
            context is not None
            and run.max_rounds == expected_max_rounds
            and run.state in {"succeeded", "stopped_early", "rejected"}
            and (
                factor_terminal
                or (
                    factor_ids
                    and evaluation_ids
                    and lifecycle_state in _TERMINAL_STATES
                    and complete_backtest
                    and (lifecycle_state == "active" or active_unchanged)
                )
            )
            and negative_control_passed is not False
        )
        package = None
        if package_manifest is not None:
            payload = json.loads(package_manifest.read_text(encoding="utf-8"))
            package = {
                "artifact": payload.get("artifact"),
                "sha256": payload.get("sha256")
                if _SHA256.fullmatch(str(payload.get("sha256")))
                else None,
            }
        safe_code = None if job is None else job.safe_failure_code
        return {
            "schema_version": 1,
            "generated_at": datetime.now(UTC).isoformat(),
            "mode": run.mode,
            "verified": verified,
            "failure_classification": None
            if verified
            else classify_failure(safe_code, run.state),
            "run": {
                "id": run.id,
                "state": run.state,
                "max_rounds": run.max_rounds,
                "expected_max_rounds": expected_max_rounds,
                "max_rounds_matches": run.max_rounds == expected_max_rounds,
                "completed_rounds": run.completed_rounds,
            },
            "authority": {
                "context_snapshot_id": None if context is None else context.id,
                "context_checksum": None if context is None else context.checksum,
                "data_snapshot_id": snapshot_id,
                "data_snapshot_checksum": None
                if snapshot is None
                else snapshot.checksum,
                "data_receipts": (
                    []
                    if snapshot is None
                    else _manifest_checksums(snapshot.manifest_json)
                ),
            },
            "factor_version_ids": list(factor_ids),
            "evaluation_ids": list(evaluation_ids),
            "strategy_version_id": run.formal_strategy_version_id,
            "lifecycle": {
                "job_id": None if job is None else job.id,
                "state": lifecycle_state,
                "safe_failure_code": safe_code,
                "events": [
                    {
                        "sequence": event.sequence,
                        "event_type": event.event_type,
                        "checksum": event.checksum,
                    }
                    for event in events
                ],
            },
            "backtest": {
                "id": None if job is None else job.backtest_id,
                "trial_id": None if trial is None else trial.id,
                "completion_status": None if completion is None else completion.status,
                "scenarios": scenario_names,
                "benchmarks": benchmarks,
                "first_hard_failure": first_hard_failure,
            },
            "negative_control_gate": {
                "requested": negative_control_evaluation_id is not None,
                "evaluation_id": negative_control_evaluation_id,
                "verdict": None
                if negative_control is None
                else negative_control.verdict,
                "first_hard_failure": negative_control_failure,
                "evaluation_checksum": None
                if negative_control is None
                else negative_control.checksum,
                "passed": negative_control_passed,
            },
            "active_strategy_checksum_before": before_checksum,
            "active_strategy_checksum_after": after_checksum,
            "active_strategy_unchanged": active_unchanged,
            "decision_id": None if decision is None else decision.id,
            "package": package,
        }
    finally:
        database.engine.dispose()


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("offline", "live"), required=True)
    parser.add_argument(
        "--runtime",
        type=Path,
        default=Path.home() / "Library" / "Application Support" / "Northstar",
    )
    parser.add_argument("--hypothesis")
    parser.add_argument("--run-id")
    parser.add_argument("--negative-control-evaluation-id")
    parser.add_argument("--max-rounds", type=int, default=15)
    parser.add_argument("--package-manifest", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    return parser.parse_args()


def main() -> int:
    args = _arguments()
    if not 3 <= args.max_rounds <= 20:
        raise SystemExit("--max-rounds must be between 3 and 20")
    try:
        report = collect_report(
            args.runtime,
            hypothesis=args.hypothesis,
            run_id=args.run_id,
            expected_max_rounds=args.max_rounds,
            negative_control_evaluation_id=args.negative_control_evaluation_id,
            package_manifest=args.package_manifest,
        )
    except (FileNotFoundError, LookupError) as error:
        report = {
            "schema_version": 1,
            "generated_at": datetime.now(UTC).isoformat(),
            "mode": args.mode,
            "verified": False,
            "failure_classification": "runtime_unavailable",
            "safe_error": str(error),
        }
    except Exception:  # noqa: BLE001 - CLI boundary must never expose internal exception text.
        report = {
            "schema_version": 1,
            "generated_at": datetime.now(UTC).isoformat(),
            "mode": args.mode,
            "verified": False,
            "failure_classification": "product_defect",
            "safe_error": "Factor lifecycle evidence failed integrity validation.",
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
                "output": str(args.output),
                "verified": report["verified"],
                "failure_classification": report.get("failure_classification"),
            },
            sort_keys=True,
            separators=(",", ":"),
        )
    )
    return 0 if report["verified"] is True else 2


if __name__ == "__main__":
    raise SystemExit(main())
