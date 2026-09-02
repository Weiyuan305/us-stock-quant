from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum
from types import MappingProxyType

from us_stock_quant.domain.signals import canonical_checksum


class FactorLifecycleState(StrEnum):
    PENDING_BACKTEST = "pending_backtest"
    BACKTEST_RUNNING = "backtest_running"
    QUALIFIED_NOT_ACTIVE = "qualified_not_active"
    STRATEGY_CANDIDATE = "strategy_candidate"
    SHADOW = "shadow"
    ACTIVE = "active"
    REJECTED = "rejected"
    INCONCLUSIVE = "inconclusive"
    DEGRADED = "degraded"
    SUSPENDED = "suspended"
    RETIRED = "retired"


SAFE_LIFECYCLE_FAILURES: Mapping[str, bool] = MappingProxyType(
    {
        "provider_rate_limited": True,
        "provider_unavailable": True,
        "data_stale": True,
        "coverage_insufficient": False,
        "statistically_rejected": False,
        "overfit_rejected": False,
        "cost_rejected": False,
        "redundant_rejected": False,
        "final_authority_changed": True,
        "execution_failed": True,
    }
)


_REJECTION_FAILURES = frozenset(
    {
        "statistically_rejected",
        "overfit_rejected",
    }
)
_QUALIFIED_NOT_ACTIVE_FAILURES = frozenset({"cost_rejected", "redundant_rejected"})


@dataclass(frozen=True, slots=True)
class LifecycleFailure:
    code: str
    retryable: bool

    @classmethod
    def from_code(cls, code: str) -> LifecycleFailure:
        if code not in SAFE_LIFECYCLE_FAILURES:
            raise ValueError("lifecycle failure code is invalid")
        return cls(code, SAFE_LIFECYCLE_FAILURES[code])


@dataclass(frozen=True, slots=True)
class FactorLifecycleEvent:
    id: str
    job_id: str
    event_type: str
    from_state: FactorLifecycleState
    to_state: FactorLifecycleState
    payload: Mapping[str, object]
    checksum: str
    created_at: datetime

    def __post_init__(self) -> None:
        object.__setattr__(self, "payload", MappingProxyType(dict(self.payload)))


_TRANSITIONS: Mapping[FactorLifecycleState, frozenset[FactorLifecycleState]] = MappingProxyType(
    {
        FactorLifecycleState.PENDING_BACKTEST: frozenset({FactorLifecycleState.BACKTEST_RUNNING}),
        FactorLifecycleState.BACKTEST_RUNNING: frozenset(
            {
                FactorLifecycleState.PENDING_BACKTEST,
                FactorLifecycleState.QUALIFIED_NOT_ACTIVE,
                FactorLifecycleState.STRATEGY_CANDIDATE,
                FactorLifecycleState.REJECTED,
                FactorLifecycleState.INCONCLUSIVE,
            }
        ),
        FactorLifecycleState.QUALIFIED_NOT_ACTIVE: frozenset({FactorLifecycleState.RETIRED}),
        FactorLifecycleState.STRATEGY_CANDIDATE: frozenset(
            {FactorLifecycleState.SHADOW, FactorLifecycleState.REJECTED}
        ),
        FactorLifecycleState.SHADOW: frozenset(
            {
                FactorLifecycleState.ACTIVE,
                FactorLifecycleState.SUSPENDED,
                FactorLifecycleState.RETIRED,
            }
        ),
        FactorLifecycleState.ACTIVE: frozenset(
            {
                FactorLifecycleState.DEGRADED,
                FactorLifecycleState.SUSPENDED,
                FactorLifecycleState.RETIRED,
            }
        ),
        FactorLifecycleState.DEGRADED: frozenset(
            {
                FactorLifecycleState.ACTIVE,
                FactorLifecycleState.SUSPENDED,
                FactorLifecycleState.RETIRED,
            }
        ),
        FactorLifecycleState.SUSPENDED: frozenset(
            {FactorLifecycleState.ACTIVE, FactorLifecycleState.RETIRED}
        ),
        FactorLifecycleState.REJECTED: frozenset(),
        FactorLifecycleState.INCONCLUSIVE: frozenset(),
        FactorLifecycleState.RETIRED: frozenset(),
    }
)


_EVENT_TYPES: Mapping[tuple[FactorLifecycleState, FactorLifecycleState], str] = MappingProxyType(
    {
        (FactorLifecycleState.PENDING_BACKTEST, FactorLifecycleState.BACKTEST_RUNNING): (
            "backtest_started"
        ),
        (FactorLifecycleState.BACKTEST_RUNNING, FactorLifecycleState.PENDING_BACKTEST): (
            "backtest_retry_scheduled"
        ),
        (
            FactorLifecycleState.BACKTEST_RUNNING,
            FactorLifecycleState.QUALIFIED_NOT_ACTIVE,
        ): "factor_qualified_not_active",
        (
            FactorLifecycleState.BACKTEST_RUNNING,
            FactorLifecycleState.STRATEGY_CANDIDATE,
        ): "strategy_candidate_created",
        (FactorLifecycleState.BACKTEST_RUNNING, FactorLifecycleState.REJECTED): (
            "backtest_rejected"
        ),
        (FactorLifecycleState.BACKTEST_RUNNING, FactorLifecycleState.INCONCLUSIVE): (
            "backtest_inconclusive"
        ),
        (FactorLifecycleState.STRATEGY_CANDIDATE, FactorLifecycleState.SHADOW): ("shadow_started"),
        (FactorLifecycleState.STRATEGY_CANDIDATE, FactorLifecycleState.REJECTED): (
            "candidate_rejected"
        ),
        (FactorLifecycleState.SHADOW, FactorLifecycleState.ACTIVE): "strategy_activated",
        (FactorLifecycleState.SHADOW, FactorLifecycleState.SUSPENDED): "shadow_suspended",
        (FactorLifecycleState.SHADOW, FactorLifecycleState.RETIRED): "factor_retired",
        (FactorLifecycleState.ACTIVE, FactorLifecycleState.DEGRADED): "strategy_degraded",
        (FactorLifecycleState.ACTIVE, FactorLifecycleState.SUSPENDED): "strategy_suspended",
        (FactorLifecycleState.ACTIVE, FactorLifecycleState.RETIRED): "factor_retired",
        (FactorLifecycleState.DEGRADED, FactorLifecycleState.ACTIVE): "strategy_recovered",
        (FactorLifecycleState.DEGRADED, FactorLifecycleState.SUSPENDED): ("strategy_suspended"),
        (FactorLifecycleState.DEGRADED, FactorLifecycleState.RETIRED): "factor_retired",
        (FactorLifecycleState.SUSPENDED, FactorLifecycleState.ACTIVE): "strategy_reactivated",
        (FactorLifecycleState.SUSPENDED, FactorLifecycleState.RETIRED): "factor_retired",
        (
            FactorLifecycleState.QUALIFIED_NOT_ACTIVE,
            FactorLifecycleState.RETIRED,
        ): "factor_retired",
    }
)


def _aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("lifecycle time must include a timezone")
    return value.astimezone(UTC)


def _checksum(value: str) -> str:
    if len(value) != 64 or any(character not in "0123456789abcdef" for character in value):
        raise ValueError("lifecycle input checksum is invalid")
    return value


@dataclass(frozen=True, slots=True)
class FactorLifecycleJob:
    id: str
    run_id: str
    context_snapshot_id: str
    strategy_version_id: str
    input_checksum: str
    state: FactorLifecycleState
    attempt_count: int
    backtest_id: str | None
    backtest_trial_id: str | None
    safe_failure_code: str | None
    last_heartbeat_at: datetime
    created_at: datetime
    updated_at: datetime
    checksum: str

    @staticmethod
    def _payload(
        *,
        job_id: str,
        run_id: str,
        context_snapshot_id: str,
        strategy_version_id: str,
        input_checksum: str,
        state: FactorLifecycleState,
        attempt_count: int,
        backtest_id: str | None,
        backtest_trial_id: str | None,
        safe_failure_code: str | None,
    ) -> dict[str, object]:
        return {
            "authority": "northstar-factor-lifecycle-job-v1",
            "job_id": job_id,
            "run_id": run_id,
            "context_snapshot_id": context_snapshot_id,
            "strategy_version_id": strategy_version_id,
            "input_checksum": input_checksum,
            "state": state.value,
            "attempt_count": attempt_count,
            "backtest_id": backtest_id,
            "backtest_trial_id": backtest_trial_id,
            "safe_failure_code": safe_failure_code,
        }

    @classmethod
    def pending(
        cls,
        *,
        run_id: str,
        context_snapshot_id: str,
        strategy_version_id: str,
        input_checksum: str,
        now: datetime,
    ) -> FactorLifecycleJob:
        if not run_id or not context_snapshot_id or not strategy_version_id:
            raise ValueError("lifecycle authority identifiers are required")
        checked_checksum = _checksum(input_checksum)
        checked_now = _aware_utc(now)
        job_id = canonical_checksum(
            {
                "authority": "northstar-factor-lifecycle-v1",
                "run_id": run_id,
                "context_snapshot_id": context_snapshot_id,
                "strategy_version_id": strategy_version_id,
                "input_checksum": checked_checksum,
            }
        )
        payload = cls._payload(
            job_id=job_id,
            run_id=run_id,
            context_snapshot_id=context_snapshot_id,
            strategy_version_id=strategy_version_id,
            input_checksum=checked_checksum,
            state=FactorLifecycleState.PENDING_BACKTEST,
            attempt_count=0,
            backtest_id=None,
            backtest_trial_id=None,
            safe_failure_code=None,
        )
        return cls(
            job_id,
            run_id,
            context_snapshot_id,
            strategy_version_id,
            checked_checksum,
            FactorLifecycleState.PENDING_BACKTEST,
            0,
            None,
            None,
            None,
            checked_now,
            checked_now,
            checked_now,
            canonical_checksum(payload),
        )

    def transition(
        self,
        state: FactorLifecycleState,
        *,
        now: datetime,
        payload: Mapping[str, object] | None = None,
    ) -> tuple[FactorLifecycleJob, FactorLifecycleEvent]:
        checked_now = _aware_utc(now)
        if state not in _TRANSITIONS[self.state]:
            raise ValueError(f"invalid lifecycle transition: {self.state.value} -> {state.value}")
        attempt_count = self.attempt_count + (
            1 if state is FactorLifecycleState.BACKTEST_RUNNING else 0
        )
        job_payload = self._payload(
            job_id=self.id,
            run_id=self.run_id,
            context_snapshot_id=self.context_snapshot_id,
            strategy_version_id=self.strategy_version_id,
            input_checksum=self.input_checksum,
            state=state,
            attempt_count=attempt_count,
            backtest_id=self.backtest_id,
            backtest_trial_id=self.backtest_trial_id,
            safe_failure_code=self.safe_failure_code,
        )
        updated = replace(
            self,
            state=state,
            attempt_count=attempt_count,
            last_heartbeat_at=checked_now,
            updated_at=checked_now,
            checksum=canonical_checksum(job_payload),
        )
        event_payload = dict(payload or {})
        event_type = _EVENT_TYPES[(self.state, state)]
        event_authority = {
            "authority": "northstar-factor-lifecycle-event-v1",
            "job_id": self.id,
            "event_type": event_type,
            "from_state": self.state.value,
            "to_state": state.value,
            "payload": event_payload,
            "created_at": checked_now.isoformat(),
        }
        event_checksum = canonical_checksum(event_authority)
        return updated, FactorLifecycleEvent(
            event_checksum,
            self.id,
            event_type,
            self.state,
            state,
            event_payload,
            event_checksum,
            checked_now,
        )

    def fail(
        self,
        failure: LifecycleFailure,
        *,
        now: datetime,
    ) -> tuple[FactorLifecycleJob, FactorLifecycleEvent]:
        if self.state is not FactorLifecycleState.BACKTEST_RUNNING:
            raise ValueError("lifecycle failure requires a running backtest")
        if failure.retryable:
            state = FactorLifecycleState.PENDING_BACKTEST
        elif failure.code in _REJECTION_FAILURES:
            state = FactorLifecycleState.REJECTED
        elif failure.code in _QUALIFIED_NOT_ACTIVE_FAILURES:
            state = FactorLifecycleState.QUALIFIED_NOT_ACTIVE
        else:
            state = FactorLifecycleState.INCONCLUSIVE
        updated, event = self.transition(
            state,
            now=now,
            payload={"safe_failure_code": failure.code, "retryable": failure.retryable},
        )
        job_payload = self._payload(
            job_id=updated.id,
            run_id=updated.run_id,
            context_snapshot_id=updated.context_snapshot_id,
            strategy_version_id=updated.strategy_version_id,
            input_checksum=updated.input_checksum,
            state=updated.state,
            attempt_count=updated.attempt_count,
            backtest_id=updated.backtest_id,
            backtest_trial_id=updated.backtest_trial_id,
            safe_failure_code=failure.code,
        )
        return replace(
            updated,
            safe_failure_code=failure.code,
            checksum=canonical_checksum(job_payload),
        ), event


__all__ = [
    "FactorLifecycleEvent",
    "FactorLifecycleJob",
    "FactorLifecycleState",
    "LifecycleFailure",
    "SAFE_LIFECYCLE_FAILURES",
]
