from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Protocol

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from us_stock_quant.domain.factor_lifecycle import (
    FactorLifecycleEvent,
    FactorLifecycleJob,
    FactorLifecycleState,
    LifecycleFailure,
)
from us_stock_quant.domain.signals import canonical_checksum
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.orm import (
    FactorLifecycleEventORM,
    FactorLifecycleJobORM,
    QuantResearchRunORM,
    ResearchContextSnapshotORM,
)
from us_stock_quant.infrastructure.provider_errors import ProviderError


class BacktestGate(Protocol):
    state: str


class BacktestRun(Protocol):
    id: str
    status: str
    gates: Sequence[BacktestGate]


class StrategyBacktestRunner(Protocol):
    def run(
        self,
        strategy_version_id: str,
        context_snapshot_id: str,
        *,
        protocol: str,
    ) -> BacktestRun: ...

    def trial_id_for_run(self, backtest_id: str) -> str: ...

    def completed_lifecycle_outcome(
        self, strategy_version_id: str, context_snapshot_id: str
    ) -> tuple[str, str, tuple[str, ...]] | None: ...


def _db_time(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class FactorLifecycleService:
    """Durable bridge from successful factor research to fixed promotion backtests."""

    _MAX_ATTEMPTS = 3
    _MONITORING_STATES = frozenset(
        {"blocked", "historically_qualified", "shadow_observing", "capital_reference_ready"}
    )
    _RETIREMENT_REASONS = frozenset({"evidence_invalidated", "strategy_replaced", "user_retired"})

    def __init__(
        self,
        database: Database,
        strategy_backtests: StrategyBacktestRunner,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.database = database
        self.strategy_backtests = strategy_backtests
        self.clock = clock

    @staticmethod
    def _job_checksum(job: FactorLifecycleJob) -> str:
        return canonical_checksum(
            FactorLifecycleJob._payload(
                job_id=job.id,
                run_id=job.run_id,
                context_snapshot_id=job.context_snapshot_id,
                strategy_version_id=job.strategy_version_id,
                input_checksum=job.input_checksum,
                state=job.state,
                attempt_count=job.attempt_count,
                backtest_id=job.backtest_id,
                backtest_trial_id=job.backtest_trial_id,
                safe_failure_code=job.safe_failure_code,
            )
        )

    @classmethod
    def _from_row(cls, row: FactorLifecycleJobORM) -> FactorLifecycleJob:
        try:
            state = FactorLifecycleState(row.state)
            job = FactorLifecycleJob(
                row.id,
                row.run_id,
                row.context_snapshot_id,
                row.strategy_version_id,
                row.input_checksum,
                state,
                row.attempt_count,
                row.backtest_id,
                row.backtest_trial_id,
                row.safe_failure_code,
                _db_time(row.last_heartbeat_at),
                _db_time(row.created_at),
                _db_time(row.updated_at),
                row.checksum,
            )
            expected_id = canonical_checksum(
                {
                    "authority": "northstar-factor-lifecycle-v1",
                    "run_id": job.run_id,
                    "context_snapshot_id": job.context_snapshot_id,
                    "strategy_version_id": job.strategy_version_id,
                    "input_checksum": job.input_checksum,
                }
            )
            if (
                job.id != expected_id
                or cls._job_checksum(job) != job.checksum
                or job.attempt_count < 0
                or (
                    job.safe_failure_code is not None
                    and LifecycleFailure.from_code(job.safe_failure_code).code
                    != job.safe_failure_code
                )
            ):
                raise ValueError
            return job
        except (TypeError, ValueError):
            raise ValueError("factor lifecycle job authority is invalid") from None

    def schedule(
        self,
        *,
        run_id: str,
        context_snapshot_id: str,
        strategy_version_id: str,
        input_checksum: str,
    ) -> FactorLifecycleJob:
        job = FactorLifecycleJob.pending(
            run_id=run_id,
            context_snapshot_id=context_snapshot_id,
            strategy_version_id=strategy_version_id,
            input_checksum=input_checksum,
            now=self.clock(),
        )
        with self.database.session_factory.begin() as session:
            run = session.get(QuantResearchRunORM, run_id)
            context = session.get(ResearchContextSnapshotORM, context_snapshot_id)
            if (
                run is None
                or run.state != "succeeded"
                or run.formal_state != "completed"
                or run.context_id != context_snapshot_id
                or run.formal_strategy_version_id != strategy_version_id
                or context is None
                or context.run_id != run_id
            ):
                raise ValueError("factor lifecycle requires successful formal research authority")
            existing = session.scalar(
                select(FactorLifecycleJobORM).where(FactorLifecycleJobORM.run_id == run_id)
            )
            if existing is not None:
                persisted = self._from_row(existing)
                if persisted.id != job.id:
                    raise ValueError("immutable factor lifecycle schedule conflict")
                return persisted
            session.add(
                FactorLifecycleJobORM(
                    id=job.id,
                    run_id=job.run_id,
                    context_snapshot_id=job.context_snapshot_id,
                    strategy_version_id=job.strategy_version_id,
                    input_checksum=job.input_checksum,
                    state=job.state.value,
                    attempt_count=job.attempt_count,
                    backtest_id=None,
                    backtest_trial_id=None,
                    safe_failure_code=None,
                    last_heartbeat_at=job.last_heartbeat_at,
                    checksum=job.checksum,
                    created_at=job.created_at,
                    updated_at=job.updated_at,
                )
            )
        return job

    def snapshot(self, job_id: str) -> FactorLifecycleJob:
        with self.database.session_factory() as session:
            row = session.get(FactorLifecycleJobORM, job_id)
            if row is None:
                raise KeyError(job_id)
            return self._from_row(row)

    def snapshot_for_run(self, run_id: str) -> FactorLifecycleJob:
        with self.database.session_factory() as session:
            row = session.scalar(
                select(FactorLifecycleJobORM).where(FactorLifecycleJobORM.run_id == run_id)
            )
            if row is None:
                raise KeyError(run_id)
            return self._from_row(row)

    def _persist_transition(
        self,
        previous: FactorLifecycleJob,
        updated: FactorLifecycleJob,
        event: FactorLifecycleEvent,
    ) -> FactorLifecycleJob:
        with self.database.session_factory.begin() as session:
            self._persist_transition_in_session(session, previous, updated, event)
        return updated

    @staticmethod
    def _persist_transition_in_session(
        session: Session,
        previous: FactorLifecycleJob,
        updated: FactorLifecycleJob,
        event: FactorLifecycleEvent,
    ) -> None:
        row = session.get(FactorLifecycleJobORM, previous.id)
        if row is None:
            raise KeyError(previous.id)
        if row.state != previous.state.value or row.checksum != previous.checksum:
            raise ValueError("factor lifecycle transition authority changed")
        sequence = (
            int(
                session.scalar(
                    select(func.count())
                    .select_from(FactorLifecycleEventORM)
                    .where(FactorLifecycleEventORM.job_id == previous.id)
                )
                or 0
            )
            + 1
        )
        persisted_event_checksum = canonical_checksum(
            {"event_checksum": event.checksum, "sequence": sequence}
        )
        row.state = updated.state.value
        row.attempt_count = updated.attempt_count
        row.backtest_id = updated.backtest_id
        row.backtest_trial_id = updated.backtest_trial_id
        row.safe_failure_code = updated.safe_failure_code
        row.last_heartbeat_at = updated.last_heartbeat_at
        row.updated_at = updated.updated_at
        row.checksum = updated.checksum
        session.add(
            FactorLifecycleEventORM(
                id=persisted_event_checksum,
                job_id=previous.id,
                sequence=sequence,
                event_type=event.event_type,
                from_state=event.from_state.value,
                to_state=event.to_state.value,
                payload_json=dict(event.payload),
                checksum=persisted_event_checksum,
                created_at=event.created_at,
            )
        )

    @classmethod
    def transition_strategy_in_session(
        cls,
        session: Session,
        *,
        strategy_version_id: str,
        target: FactorLifecycleState,
        payload: Mapping[str, object],
        now: datetime,
    ) -> FactorLifecycleJob | None:
        row = session.scalar(
            select(FactorLifecycleJobORM).where(
                FactorLifecycleJobORM.strategy_version_id == strategy_version_id
            )
        )
        if row is None:
            return None
        current = cls._from_row(row)
        if current.state is target:
            return current
        required_sources = {
            FactorLifecycleState.SHADOW: frozenset({FactorLifecycleState.STRATEGY_CANDIDATE}),
            FactorLifecycleState.ACTIVE: frozenset(
                {
                    FactorLifecycleState.SHADOW,
                    FactorLifecycleState.DEGRADED,
                    FactorLifecycleState.SUSPENDED,
                }
            ),
        }.get(target)
        if required_sources is not None and current.state not in required_sources:
            return current
        updated, event = current.transition(target, now=now, payload=payload)
        cls._persist_transition_in_session(session, current, updated, event)
        return updated

    @classmethod
    def record_monitoring_in_session(
        cls,
        session: Session,
        *,
        strategy_version_id: str,
        assessment_checksum: str,
        assessment_state: str,
        now: datetime,
    ) -> FactorLifecycleJob | None:
        if (
            len(assessment_checksum) != 64
            or any(character not in "0123456789abcdef" for character in assessment_checksum)
            or assessment_state not in cls._MONITORING_STATES
        ):
            raise ValueError("factor monitoring assessment authority is invalid")
        row = session.scalar(
            select(FactorLifecycleJobORM).where(
                FactorLifecycleJobORM.strategy_version_id == strategy_version_id
            )
        )
        if row is None:
            return None
        current = cls._from_row(row)
        if current.state not in {
            FactorLifecycleState.ACTIVE,
            FactorLifecycleState.DEGRADED,
            FactorLifecycleState.SUSPENDED,
        }:
            return current
        if assessment_state == "capital_reference_ready":
            target = FactorLifecycleState.ACTIVE
        elif assessment_state == "blocked":
            target = FactorLifecycleState.SUSPENDED
        elif current.state is FactorLifecycleState.ACTIVE:
            target = FactorLifecycleState.DEGRADED
        else:
            return current
        return cls.transition_strategy_in_session(
            session,
            strategy_version_id=strategy_version_id,
            target=target,
            payload={
                "assessment_checksum": assessment_checksum,
                "assessment_state": assessment_state,
            },
            now=now,
        )

    def record_monitoring_assessment(
        self,
        strategy_version_id: str,
        *,
        assessment_checksum: str,
        assessment_state: str,
    ) -> FactorLifecycleJob | None:
        with self.database.session_factory.begin() as session:
            return self.record_monitoring_in_session(
                session,
                strategy_version_id=strategy_version_id,
                assessment_checksum=assessment_checksum,
                assessment_state=assessment_state,
                now=self.clock(),
            )

    def retire(
        self,
        strategy_version_id: str,
        *,
        reason_code: str,
    ) -> FactorLifecycleJob | None:
        if reason_code not in self._RETIREMENT_REASONS:
            raise ValueError("factor retirement reason is invalid")
        with self.database.session_factory.begin() as session:
            row = session.scalar(
                select(FactorLifecycleJobORM).where(
                    FactorLifecycleJobORM.strategy_version_id == strategy_version_id
                )
            )
            if row is None:
                return None
            current = self._from_row(row)
            if current.state is FactorLifecycleState.RETIRED:
                return current
            return self.transition_strategy_in_session(
                session,
                strategy_version_id=strategy_version_id,
                target=FactorLifecycleState.RETIRED,
                payload={"reason_code": reason_code},
                now=self.clock(),
            )

    def enter_shadow(
        self,
        strategy_version_id: str,
        *,
        assessment_checksum: str,
    ) -> FactorLifecycleJob | None:
        with self.database.session_factory.begin() as session:
            row = session.scalar(
                select(FactorLifecycleJobORM).where(
                    FactorLifecycleJobORM.strategy_version_id == strategy_version_id
                )
            )
            if row is None:
                return None
            current = self._from_row(row)
            if current.state is FactorLifecycleState.SHADOW:
                return current
            if current.state is not FactorLifecycleState.STRATEGY_CANDIDATE:
                return current
            return self.transition_strategy_in_session(
                session,
                strategy_version_id=strategy_version_id,
                target=FactorLifecycleState.SHADOW,
                payload={"assessment_checksum": assessment_checksum},
                now=self.clock(),
            )

    def _bind_backtest(
        self,
        job: FactorLifecycleJob,
        *,
        backtest_id: str,
        backtest_trial_id: str,
    ) -> FactorLifecycleJob:
        if (
            job.state is not FactorLifecycleState.BACKTEST_RUNNING
            or not backtest_id
            or not backtest_trial_id
        ):
            raise ValueError("factor lifecycle backtest authority is invalid")
        now = self.clock().astimezone(UTC)
        bound = replace(
            job,
            backtest_id=backtest_id,
            backtest_trial_id=backtest_trial_id,
            safe_failure_code=None,
            last_heartbeat_at=now,
            updated_at=now,
        )
        return replace(bound, checksum=self._job_checksum(bound))

    @staticmethod
    def _failure_code(error: Exception) -> str:
        if isinstance(error, ProviderError):
            if error.category == "rate_limited" or error.status_code == 429:
                return "provider_rate_limited"
            if error.category in {"stale", "point_in_time_incomplete"}:
                return "data_stale"
            return "provider_unavailable"
        if "authority" in str(error).casefold():
            return "final_authority_changed"
        return "execution_failed"

    def _finish_failure(
        self,
        running: FactorLifecycleJob,
        failure: LifecycleFailure,
    ) -> FactorLifecycleJob:
        if failure.retryable and running.attempt_count >= self._MAX_ATTEMPTS:
            updated, event = running.transition(
                FactorLifecycleState.INCONCLUSIVE,
                now=self.clock(),
                payload={
                    "safe_failure_code": failure.code,
                    "retryable": False,
                    "attempt_budget_exhausted": True,
                },
            )
            updated = replace(updated, safe_failure_code=failure.code)
            updated = replace(updated, checksum=self._job_checksum(updated))
            return self._persist_transition(running, updated, event)
        updated, event = running.fail(failure, now=self.clock())
        return self._persist_transition(running, updated, event)

    def _finish_outcome(
        self,
        running: FactorLifecycleJob,
        *,
        backtest_id: str,
        backtest_trial_id: str,
        gate_states: Sequence[str],
    ) -> FactorLifecycleJob:
        if not gate_states or any(state not in {"passed", "failed"} for state in gate_states):
            raise ValueError("strategy backtest result is invalid")
        bound = self._bind_backtest(
            running,
            backtest_id=backtest_id,
            backtest_trial_id=backtest_trial_id,
        )
        target = (
            FactorLifecycleState.STRATEGY_CANDIDATE
            if all(state == "passed" for state in gate_states)
            else FactorLifecycleState.QUALIFIED_NOT_ACTIVE
        )
        completed, event = bound.transition(target, now=self.clock())
        return self._persist_transition(running, completed, event)

    def run(self, job_id: str) -> FactorLifecycleJob:
        job = self.snapshot(job_id)
        if job.state is not FactorLifecycleState.PENDING_BACKTEST:
            return job
        running, started = job.transition(FactorLifecycleState.BACKTEST_RUNNING, now=self.clock())
        running = self._persist_transition(job, running, started)
        try:
            result = self.strategy_backtests.run(
                running.strategy_version_id,
                running.context_snapshot_id,
                protocol="promotion",
            )
            if result.status != "completed":
                raise RuntimeError("strategy backtest did not complete")
            if not result.id or any(
                gate.state not in {"passed", "failed"} for gate in result.gates
            ):
                raise ValueError("strategy backtest result is invalid")
            trial_id = self.strategy_backtests.trial_id_for_run(result.id)
            return self._finish_outcome(
                running,
                backtest_id=result.id,
                backtest_trial_id=trial_id,
                gate_states=tuple(gate.state for gate in result.gates),
            )
        except Exception as error:
            return self._finish_failure(
                running,
                LifecycleFailure.from_code(self._failure_code(error)),
            )

    def _recover_running(self, job: FactorLifecycleJob) -> FactorLifecycleJob:
        try:
            outcome = self.strategy_backtests.completed_lifecycle_outcome(
                job.strategy_version_id,
                job.context_snapshot_id,
            )
            if outcome is not None:
                backtest_id, trial_id, gate_states = outcome
                return self._finish_outcome(
                    job,
                    backtest_id=backtest_id,
                    backtest_trial_id=trial_id,
                    gate_states=gate_states,
                )
            pending = self._finish_failure(
                job,
                LifecycleFailure.from_code("execution_failed"),
            )
            if pending.state is FactorLifecycleState.PENDING_BACKTEST:
                return self.run(pending.id)
            return pending
        except Exception as error:
            return self._finish_failure(
                job,
                LifecycleFailure.from_code(self._failure_code(error)),
            )

    def recover_interrupted(self) -> int:
        with self.database.session_factory() as session:
            jobs = tuple(
                session.scalars(
                    select(FactorLifecycleJobORM)
                    .where(
                        FactorLifecycleJobORM.state.in_(("pending_backtest", "backtest_running"))
                    )
                    .order_by(FactorLifecycleJobORM.created_at, FactorLifecycleJobORM.id)
                )
            )
        for row in jobs:
            job = self._from_row(row)
            if job.state is FactorLifecycleState.BACKTEST_RUNNING:
                self._recover_running(job)
            else:
                self.run(job.id)
        return len(jobs)


__all__ = ["FactorLifecycleService", "StrategyBacktestRunner"]
