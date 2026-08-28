from datetime import UTC, date, datetime

import pytest

from us_stock_quant.domain.data_bootstrap import (
    AuthorityReadiness,
    BootstrapProgress,
    BootstrapTask,
    ReconciliationEvidence,
    SourceReceipt,
    UniverseSnapshotEvidence,
)

NOW = datetime(2026, 8, 28, 12, tzinfo=UTC)


def test_receipt_and_task_are_content_addressed_and_do_not_expose_secrets() -> None:
    task = BootstrapTask.create(
        provider="twelve_data_bars",
        dataset="us_equity_daily_bars",
        symbol="INTC",
        start=date(2016, 8, 28),
        end=date(2026, 8, 27),
        parameters={"adjust": "none", "interval": "1day"},
        priority=0,
        credit_cost=1,
        created_at=NOW,
    )
    receipt = SourceReceipt.create(
        task=task,
        received_at=NOW,
        available_at=NOW,
        raw_sha256="a" * 64,
        normalized_sha256="b" * 64,
        parser_version="twelve-daily-v1",
        license_ref="c" * 64,
        row_count=2518,
    )

    assert len(task.request_checksum) == 64
    assert receipt.request_checksum == task.request_checksum
    assert "apikey" not in repr(task).lower()
    assert receipt.coverage_start == date(2016, 8, 28)


def test_readiness_rejects_ready_with_blocking_reasons() -> None:
    with pytest.raises(ValueError, match="readiness"):
        AuthorityReadiness.create(
            state="ready",
            eligible_symbols=("INTC",),
            blocked_symbols=(("AAPL", "evidence_mismatch"),),
            completed=1,
            total=2,
            next_retry_at=None,
        )


def test_reconciliation_is_canonical_and_fails_closed_on_unknown_outcome() -> None:
    evidence = ReconciliationEvidence.create(
        primary_receipt_id="a" * 64,
        secondary_receipt_id="b" * 64,
        fields=("close", "volume"),
        tolerance={"close": 0.005, "volume": 0.05},
        maxima={"close": 0.001, "volume": 0.01},
        outcome="passed",
    )

    assert evidence.fields == ("close", "volume")
    assert len(evidence.checksum) == 64

    with pytest.raises(ValueError, match="reconciliation"):
        ReconciliationEvidence.create(
            primary_receipt_id="a" * 64,
            secondary_receipt_id="b" * 64,
            fields=("close",),
            tolerance={"close": 0.005},
            maxima={"close": 0.001},
            outcome="unknown",  # type: ignore[arg-type]
        )


def test_universe_evidence_binds_revision_license_and_attribution() -> None:
    evidence = UniverseSnapshotEvidence.create(
        as_of=date(2026, 8, 27),
        source_revision="123456789",
        revision_timestamp=NOW,
        members_sha256="d" * 64,
        attribution="Wikipedia contributors",
        license_url="https://creativecommons.org/licenses/by-sa/4.0/",
        reconstruction_version="wikimedia-sp500-v1",
    )

    assert evidence.source_revision == "123456789"
    assert evidence.revision_timestamp == NOW
    assert len(evidence.checksum) == 64


def test_progress_requires_a_retry_time_when_rate_limited() -> None:
    with pytest.raises(ValueError, match="progress"):
        BootstrapProgress.create(
            completed=3,
            total=10,
            next_retry_at=None,
            blocking_reasons=("rate_limited",),
        )


def test_task_rejects_secret_parameters_and_naive_times() -> None:
    with pytest.raises(ValueError, match="task"):
        BootstrapTask.create(
            provider="twelve_data_bars",
            dataset="us_equity_daily_bars",
            symbol="INTC",
            start=date(2016, 8, 28),
            end=date(2026, 8, 27),
            parameters={"apikey": "secret"},
            priority=0,
            credit_cost=1,
            created_at=NOW,
        )

    with pytest.raises(ValueError, match="task"):
        BootstrapTask.create(
            provider="twelve_data_bars",
            dataset="us_equity_daily_bars",
            symbol="INTC",
            start=date(2016, 8, 28),
            end=date(2026, 8, 27),
            parameters={"adjust": "none"},
            priority=0,
            credit_cost=1,
            created_at=datetime(2026, 8, 28, 12),
        )
