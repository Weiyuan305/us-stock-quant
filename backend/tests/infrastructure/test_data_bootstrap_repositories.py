from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from us_stock_quant.domain.data_bootstrap import BootstrapTask, SourceReceipt
from us_stock_quant.infrastructure.data_bootstrap_repositories import (
    DataBootstrapRepository,
)
from us_stock_quant.infrastructure.database import Database

NOW = datetime(2026, 8, 28, 12, tzinfo=UTC)
NEXT_DAY = NOW + timedelta(days=1)


def make_task(
    symbol: str,
    *,
    priority: int = 0,
    created_at: datetime = NOW,
) -> BootstrapTask:
    return BootstrapTask.create(
        provider="twelve_data_bars",
        dataset="us_equity_daily_bars",
        symbol=symbol,
        start=date(2016, 8, 28),
        end=date(2026, 8, 27),
        parameters={"adjust": "none", "interval": "1day"},
        priority=priority,
        credit_cost=1,
        created_at=created_at,
    )


def make_receipt(task: BootstrapTask) -> SourceReceipt:
    return SourceReceipt.create(
        task=task,
        received_at=NOW,
        available_at=NOW,
        raw_sha256="a" * 64,
        normalized_sha256="b" * 64,
        parser_version="twelve-daily-v1",
        license_ref="c" * 64,
        row_count=2518,
    )


@pytest.fixture
def database(tmp_path) -> Database:  # type: ignore[no-untyped-def]
    result = Database.from_path(tmp_path / "bootstrap.sqlite3")
    result.initialize()
    return result


def test_bootstrap_queue_resumes_by_request_checksum_after_restart(database: Database) -> None:
    first = DataBootstrapRepository(database)
    task = make_task("INTC")
    assert first.enqueue(task).request_checksum == task.request_checksum
    first.mark_rate_limited(task.id, next_retry_at=NEXT_DAY, observed_at=NOW)

    reopened = DataBootstrapRepository(database)
    assert reopened.claim_next(NOW) is None
    assert reopened.claim_next(NEXT_DAY) == task


def test_reenqueue_is_idempotent_and_promotes_existing_task_priority(database: Database) -> None:
    repository = DataBootstrapRepository(database)
    original = repository.enqueue(make_task("INTC", priority=20))

    restored = repository.enqueue(
        make_task("INTC", priority=0, created_at=NEXT_DAY),
    )

    assert restored.request_checksum == original.request_checksum
    assert restored.created_at == NOW
    assert restored.priority == 0
    assert repository.claim_next(NOW) == restored


def test_receipts_and_credit_entries_are_immutable(database: Database) -> None:
    repository = DataBootstrapRepository(database)
    receipt = make_receipt(make_task("INTC"))
    repository.complete(receipt, observed_at=NOW)
    assert repository.reserve_credits(
        "twelve_data_bars",
        1,
        NOW,
        receipt.request_checksum,
    )

    for table in ("data_source_receipts", "data_credit_usage"):
        with pytest.raises(IntegrityError, match="immutable"):
            with database.session_factory.begin() as session:
                session.execute(text(f"UPDATE {table} SET id=id"))


def test_credit_budget_fails_closed_without_inserting_overage(database: Database) -> None:
    repository = DataBootstrapRepository(database, per_minute=8, per_day=800)
    assert repository.reserve_credits("twelve_data_bars", 8, NOW, "a" * 64)
    assert not repository.reserve_credits("twelve_data_bars", 1, NOW, "b" * 64)
    assert repository.credits_used("twelve_data_bars", NOW) == (8, 8)

    next_minute = NOW + timedelta(minutes=1)
    assert repository.reserve_credits("twelve_data_bars", 1, next_minute, "b" * 64)
    assert repository.credits_used("twelve_data_bars", next_minute) == (1, 9)


def test_claim_next_prefers_lower_priority_then_creation_order(database: Database) -> None:
    repository = DataBootstrapRepository(database)
    repository.enqueue(make_task("AAPL", priority=20))
    expected = repository.enqueue(make_task("INTC", priority=0))

    assert repository.claim_next(NOW) == expected


def test_stale_inflight_task_is_reclaimed_after_process_restart(database: Database) -> None:
    first = DataBootstrapRepository(database)
    task = first.enqueue(make_task("INTC"))
    assert first.claim_next(NOW) == task

    reopened = DataBootstrapRepository(database)

    assert reopened.claim_next(NOW + timedelta(minutes=4)) is None
    assert reopened.claim_next(NOW + timedelta(minutes=5)) == task


def test_receipt_for_requires_exact_symbol_range_and_adjustment(database: Database) -> None:
    repository = DataBootstrapRepository(database)
    task = make_task("INTC")
    receipt = repository.complete(make_receipt(task), observed_at=NOW)

    assert (
        repository.receipt_for(
            provider="twelve_data_bars",
            dataset="us_equity_daily_bars",
            symbol="INTC",
            start=task.start,
            end=task.end,
            parameters={"adjust": "none", "interval": "1day"},
        )
        == receipt
    )
    assert (
        repository.receipt_for(
            provider="twelve_data_bars",
            dataset="us_equity_daily_bars",
            symbol="INTC",
            start=task.start,
            end=task.end,
            parameters={"adjust": "splits", "interval": "1day"},
        )
        is None
    )
