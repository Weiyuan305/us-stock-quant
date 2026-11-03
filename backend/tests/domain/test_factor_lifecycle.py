from __future__ import annotations

from datetime import UTC, datetime

import pytest

from us_stock_quant.domain.factor_lifecycle import (
    FactorLifecycleJob,
    FactorLifecycleState,
    LifecycleFailure,
)

NOW = datetime(2026, 9, 2, 4, tzinfo=UTC)


def pending_job() -> FactorLifecycleJob:
    return FactorLifecycleJob.pending(
        run_id="quant-run-1",
        context_snapshot_id="context-1",
        strategy_version_id="strategy-1",
        input_checksum="a" * 64,
        now=NOW,
    )


def test_lifecycle_can_only_follow_the_fixed_order() -> None:
    job = pending_job()

    running, event = job.transition(FactorLifecycleState.BACKTEST_RUNNING, now=NOW)

    assert running.state is FactorLifecycleState.BACKTEST_RUNNING
    assert running.attempt_count == 1
    assert event.event_type == "backtest_started"
    assert event.from_state is FactorLifecycleState.PENDING_BACKTEST
    assert event.to_state is FactorLifecycleState.BACKTEST_RUNNING
    with pytest.raises(ValueError, match="transition"):
        running.transition(FactorLifecycleState.SHADOW, now=NOW)


def test_lifecycle_failure_codes_are_fixed_and_retryability_is_derived() -> None:
    failure = LifecycleFailure.from_code("provider_rate_limited")

    assert failure.retryable is True
    assert failure.code == "provider_rate_limited"
    with pytest.raises(ValueError, match="failure code"):
        LifecycleFailure.from_code("raw-provider-exception")


def test_lifecycle_rejects_invalid_checksums_and_naive_times() -> None:
    with pytest.raises(ValueError, match="checksum"):
        FactorLifecycleJob.pending(
            run_id="quant-run-1",
            context_snapshot_id="context-1",
            strategy_version_id="strategy-1",
            input_checksum="not-a-checksum",
            now=NOW,
        )
    with pytest.raises(ValueError, match="timezone"):
        FactorLifecycleJob.pending(
            run_id="quant-run-1",
            context_snapshot_id="context-1",
            strategy_version_id="strategy-1",
            input_checksum="a" * 64,
            now=datetime(2026, 9, 2, 4),
        )


def test_retryable_failure_returns_to_pending_without_leaking_raw_error() -> None:
    running, _ = pending_job().transition(FactorLifecycleState.BACKTEST_RUNNING, now=NOW)

    pending, event = running.fail(
        LifecycleFailure.from_code("provider_unavailable"),
        now=NOW,
    )

    assert pending.state is FactorLifecycleState.PENDING_BACKTEST
    assert pending.safe_failure_code == "provider_unavailable"
    assert event.event_type == "backtest_retry_scheduled"
    assert "exception" not in event.payload


def test_non_retryable_failure_is_inconclusive_or_rejected_by_fixed_code() -> None:
    running, _ = pending_job().transition(FactorLifecycleState.BACKTEST_RUNNING, now=NOW)

    inconclusive, inconclusive_event = running.fail(
        LifecycleFailure.from_code("coverage_insufficient"),
        now=NOW,
    )
    rejected, rejected_event = running.fail(
        LifecycleFailure.from_code("overfit_rejected"),
        now=NOW,
    )

    assert inconclusive.state is FactorLifecycleState.INCONCLUSIVE
    assert inconclusive_event.event_type == "backtest_inconclusive"
    assert rejected.state is FactorLifecycleState.REJECTED
    assert rejected_event.event_type == "backtest_rejected"
