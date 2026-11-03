from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from sqlalchemy import select

from us_stock_quant.application.factor_lifecycle import FactorLifecycleService
from us_stock_quant.application.factor_research import AgentTrialLedger
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    ActiveStrategyORM,
    BacktestScenarioORM,
    BacktestScenarioPartitionORM,
    FactorLifecycleJobORM,
    StrategyBacktestTrialCompletionORM,
    StrategyBacktestTrialORM,
    StrategyVersionFactorORM,
    StrategyVersionORM,
)
from us_stock_quant.infrastructure.research_artifacts import ResearchArtifactStore
from us_stock_quant.infrastructure.research_repositories import ResearchUnitOfWork


@dataclass(frozen=True, slots=True)
class FactorEvidenceView:
    factor_version_id: str
    lifecycle_state: str
    semantic_trial_count: int
    first_hard_failure: str | None
    analytics: Mapping[str, object]
    equity: tuple[Mapping[str, object], ...]
    partitions: tuple[Mapping[str, object], ...]
    benchmarks: tuple[str, str]
    strategy_version_id: str | None
    backtest_id: str | None
    backtest_trial_id: str | None


class FactorEvidenceService:
    """Build a verified read model without recalculating research conclusions."""

    _BENCHMARKS = ("SPY", "investable_equal_weight")

    def __init__(
        self,
        database: Database,
        artifact_store: ResearchArtifactStore,
        trial_ledger: AgentTrialLedger,
    ) -> None:
        self.database = database
        self.artifact_store = artifact_store
        self.trial_ledger = trial_ledger

    def read(self, factor_version_id: str) -> FactorEvidenceView | None:
        with ResearchUnitOfWork(self.database) as unit:
            detail = unit.factors.get_detail(factor_version_id)
        if detail is None:
            return None
        latest = detail.evaluations[-1] if detail.evaluations else None
        analytics: Mapping[str, object] = {}
        if latest is not None:
            analytics = self.artifact_store.read_verified(
                latest.id,
                expected_manifest=latest.artifacts_manifest_json,
            )
        strategy_id = self._strategy_for_run(detail.version.created_by_run_id)
        lifecycle = self._lifecycle_for_run(detail.version.created_by_run_id)
        state = self._state(latest.verdict if latest is not None else None, lifecycle)
        if self._is_active_factor(factor_version_id):
            state = "active"
        backtest_id = None if lifecycle is None else lifecycle.backtest_id
        trial_id = None if lifecycle is None else lifecycle.backtest_trial_id
        equity: tuple[Mapping[str, object], ...] = ()
        partitions: tuple[Mapping[str, object], ...] = ()
        strategy_failure: str | None = None
        if backtest_id is not None and trial_id is not None:
            equity, partitions, strategy_failure = self._backtest_evidence(
                strategy_id=strategy_id,
                context_snapshot_id=latest.context_snapshot_id if latest is not None else None,
                backtest_id=backtest_id,
                trial_id=trial_id,
            )
        first_failure = self._first_hard_failure(latest)
        if first_failure is None and lifecycle is not None:
            first_failure = lifecycle.safe_failure_code
        if first_failure is None:
            first_failure = strategy_failure
        return FactorEvidenceView(
            factor_version_id=factor_version_id,
            lifecycle_state=state,
            semantic_trial_count=self.trial_ledger.family_trial_count(detail.version.family),
            first_hard_failure=first_failure,
            analytics=analytics,
            equity=equity,
            partitions=partitions,
            benchmarks=self._BENCHMARKS,
            strategy_version_id=strategy_id,
            backtest_id=backtest_id,
            backtest_trial_id=trial_id,
        )

    def _strategy_for_run(self, run_id: str | None) -> str | None:
        if run_id is None:
            return None
        with self.database.session_factory() as session:
            rows = tuple(
                session.scalars(
                    select(StrategyVersionORM)
                    .where(StrategyVersionORM.created_by_run_id == run_id)
                    .order_by(StrategyVersionORM.created_at, StrategyVersionORM.id)
                )
            )
        if len(rows) > 1:
            raise ValueError("factor strategy authority is ambiguous")
        return rows[0].id if rows else None

    def _lifecycle_for_run(self, run_id: str | None):  # type: ignore[no-untyped-def]
        if run_id is None:
            return None
        with self.database.session_factory() as session:
            row = session.scalar(
                select(FactorLifecycleJobORM).where(FactorLifecycleJobORM.run_id == run_id)
            )
            return None if row is None else FactorLifecycleService._from_row(row)

    def _is_active_factor(self, factor_version_id: str) -> bool:
        with self.database.session_factory() as session:
            active = session.get(ActiveStrategyORM, "live")
            if active is None:
                return False
            return (
                session.scalar(
                    select(StrategyVersionFactorORM.factor_version_id).where(
                        StrategyVersionFactorORM.strategy_version_id == active.strategy_version_id,
                        StrategyVersionFactorORM.factor_version_id == factor_version_id,
                    )
                )
                is not None
            )

    @staticmethod
    def _state(verdict: str | None, lifecycle: object | None) -> str:
        lifecycle_state = getattr(getattr(lifecycle, "state", None), "value", None)
        if type(lifecycle_state) is str:
            return lifecycle_state
        return {
            "qualified": "qualified_not_active",
            "limited": "inconclusive",
            "blocked": "blocked",
            # A persisted Judge verdict is a completed statistical rejection;
            # retryable execution failures come from lifecycle jobs instead.
            "failed": "rejected",
            None: "inconclusive",
        }[verdict]

    @staticmethod
    def _first_hard_failure(evaluation: object | None) -> str | None:
        if evaluation is None:
            return None
        for gate in evaluation.gates_json:
            if gate.get("hard") is True and gate.get("state") == "failed":
                code = gate.get("code")
                if type(code) is str:
                    return code
        return None

    def _backtest_evidence(
        self,
        *,
        strategy_id: str | None,
        context_snapshot_id: str | None,
        backtest_id: str,
        trial_id: str,
    ) -> tuple[
        tuple[Mapping[str, object], ...],
        tuple[Mapping[str, object], ...],
        str | None,
    ]:
        if strategy_id is None or context_snapshot_id is None:
            raise ValueError("factor backtest authority is incomplete")
        with self.database.session_factory() as session:
            trial = session.scalar(
                select(StrategyBacktestTrialORM).where(StrategyBacktestTrialORM.id == trial_id)
            )
            completion = session.get(StrategyBacktestTrialCompletionORM, trial_id)
            rows = tuple(
                session.scalars(
                    select(BacktestScenarioPartitionORM)
                    .join(
                        BacktestScenarioORM,
                        BacktestScenarioORM.id == BacktestScenarioPartitionORM.scenario_id,
                    )
                    .where(
                        BacktestScenarioORM.backtest_id == backtest_id,
                        BacktestScenarioPartitionORM.trial_id == trial_id,
                        BacktestScenarioPartitionORM.scenario_code == "base_open",
                    )
                    .order_by(BacktestScenarioPartitionORM.partition)
                )
            )
        if (
            trial is None
            or completion is None
            or completion.status != "completed"
            or trial.strategy_version_id != strategy_id
            or trial.context_snapshot_id != context_snapshot_id
            or len(rows) != 7
        ):
            raise ValueError("factor backtest evidence authority is incomplete")
        for row in rows:
            self._verify_partition(row, backtest_id=backtest_id)
        full = next((row for row in rows if row.partition == "full"), None)
        if full is None:
            raise ValueError("factor backtest full partition is missing")
        candidate = full.candidate_result_json
        equity = self._equity(candidate)
        partitions = tuple(
            {
                "partition": row.partition,
                "start_session": row.start_session,
                "end_session": row.end_session,
                "metrics": row.comparison_metrics_json,
                "checksum": row.checksum,
            }
            for row in rows
        )
        first_failed = None
        return equity, partitions, first_failed

    def _verify_partition(self, row: BacktestScenarioPartitionORM, *, backtest_id: str) -> None:
        payload = {
            "schema_version": 1,
            "backtest_id": backtest_id,
            "trial_id": row.trial_id,
            "scenario_id": row.scenario_id,
            "scenario": row.scenario_code,
            "partition": row.partition,
            "axis": row.axis_json,
            "axis_checksum": row.axis_checksum,
            "candidate": row.candidate_result_json,
            "formal": row.formal_result_json,
            "metrics": row.comparison_metrics_json,
            "authority": row.authority_json,
            "artifact_manifest": row.artifact_manifest_json,
        }
        if canonical_checksum(payload) != row.checksum:
            raise ValueError("factor backtest partition checksum changed")
        manifest = row.artifact_manifest_json
        relative = manifest.get("relative_path")
        expected_bytes = manifest.get("bytes")
        expected_checksum = manifest.get("checksum")
        database_path = self.database.engine.url.database
        if (
            type(relative) is not str
            or type(expected_bytes) is not int
            or type(expected_checksum) is not str
            or not database_path
        ):
            raise ValueError("factor backtest artifact manifest is invalid")
        root = Path(database_path).resolve().parent / "strategy-backtest-artifacts"
        unresolved = root / relative
        path = unresolved.resolve()
        if (
            (root != path and root not in path.parents)
            or unresolved.is_symlink()
            or not path.is_file()
        ):
            raise ValueError("factor backtest artifact is missing or unsafe")
        content = path.read_bytes()
        if (
            len(content) != expected_bytes
            or hashlib.sha256(content).hexdigest() != expected_checksum
        ):
            raise ValueError("factor backtest artifact checksum changed")

    @staticmethod
    def _equity(result: Mapping[str, object]) -> tuple[Mapping[str, object], ...]:
        daily = result.get("daily")
        benchmarks = result.get("benchmarks")
        if not isinstance(daily, list) or not isinstance(benchmarks, list) or not daily:
            raise ValueError("factor backtest equity evidence is invalid")
        paths: dict[str, dict[str, object]] = {}
        for item in benchmarks:
            if not isinstance(item, dict) or type(item.get("name")) is not str:
                raise ValueError("factor backtest benchmark evidence is invalid")
            points = item.get("points")
            if not isinstance(points, list):
                raise ValueError("factor backtest benchmark evidence is invalid")
            paths[item["name"]] = {
                str(point.get("session")): point.get("value")
                for point in points
                if isinstance(point, dict) and point.get("status") == "valued"
            }
        if not {"SPY", "equal_weight_universe"} <= set(paths):
            raise ValueError("factor backtest dual benchmarks are missing")
        first_nav = daily[0].get("nav") if isinstance(daily[0], dict) else None
        if type(first_nav) not in {int, float} or float(first_nav) <= 0:
            raise ValueError("factor backtest candidate equity is invalid")
        result_rows: list[Mapping[str, object]] = []
        for point in daily:
            if not isinstance(point, dict):
                raise ValueError("factor backtest candidate equity is invalid")
            session = str(point.get("session"))
            nav = point.get("nav")
            if type(nav) not in {int, float}:
                raise ValueError("factor backtest candidate equity is invalid")
            result_rows.append(
                {
                    "session": date.fromisoformat(session),
                    "candidate": float(nav) / float(first_nav),
                    "SPY": paths["SPY"].get(session),
                    "investable_equal_weight": paths["equal_weight_universe"].get(session),
                }
            )
        return tuple(result_rows)


__all__ = ["FactorEvidenceService", "FactorEvidenceView"]
