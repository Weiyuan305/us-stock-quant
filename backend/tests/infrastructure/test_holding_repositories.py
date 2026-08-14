from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from sqlalchemy.exc import IntegrityError

from us_stock_quant.domain.holding_overlay import HoldingSyncStage, HoldingSyncState
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.holding_repositories import (
    HoldingBarRecord,
    HoldingFundamentalRecord,
    HoldingIdentityRecord,
    HoldingRepository,
    HoldingTickerSnapshotRecord,
    SafeHoldingError,
)
from us_stock_quant.infrastructure.orm import PortfolioORM, PositionORM

NOW = datetime(2026, 8, 14, 12, tzinfo=UTC)


@pytest.fixture
def database(tmp_path: Path) -> Database:
    result = Database.from_path(tmp_path / "holding.sqlite3")
    result.initialize()
    with result.session_factory.begin() as session:
        session.add(
            PortfolioORM(
                id="portfolio-intc",
                name="INTC portfolio",
                mode="live",
                cash_balance_cents=None,
                created_at=NOW,
                updated_at=NOW,
            )
        )
        session.add(
            PositionORM(
                portfolio_id="portfolio-intc",
                ticker="INTC",
                shares=10,
                cost_basis=22,
            )
        )
    return result


@pytest.fixture
def repository(database: Database) -> HoldingRepository:
    result = HoldingRepository(database)
    result.upsert_identity(
        HoldingIdentityRecord(
            ticker="INTC",
            name="Intel Corporation",
            exchange="Nasdaq Global Select",
            sector="Technology",
            cik="0000050863",
            listing_state="active",
            identity_source="nasdaq_trader",
            validated_at=NOW,
        )
    )
    return result


def _bar(session: date, close: float) -> HoldingBarRecord:
    return HoldingBarRecord(
        ticker="INTC",
        session=session,
        open=close - 0.5,
        high=close + 1,
        low=close - 1,
        close=close,
        adjustment_factor=1.0,
        adjusted_open=close - 0.5,
        adjusted_high=close + 1,
        adjusted_low=close - 1,
        adjusted_close=close,
        volume=20_000_000,
        source="yahoo",
        fetched_at=NOW,
    )


def _snapshot(snapshot_id: str, checksum: str, close: float) -> HoldingTickerSnapshotRecord:
    return HoldingTickerSnapshotRecord(
        id=snapshot_id,
        ticker="INTC",
        checksum=checksum,
        bars=(
            _bar(date(2026, 8, 12), close - 1),
            _bar(date(2026, 8, 13), close),
        ),
        fundamentals=HoldingFundamentalRecord(
            ticker="INTC",
            observed_at=NOW,
            available_at=NOW,
            return_on_equity=0.08,
            net_margin=0.12,
            free_cash_flow_margin=0.10,
            debt_to_equity=0.45,
            earnings_yield=0.06,
            free_cash_flow_yield=0.05,
            factor_coverage=1.0,
            provider="sec",
        ),
        sources={"history": "yahoo", "fundamentals": "sec"},
        created_at=NOW,
    )


def test_identity_and_snapshot_round_trip(repository: HoldingRepository) -> None:
    repository.upsert_identity(
        HoldingIdentityRecord(
            ticker="intc",
            name="Intel Corporation",
            exchange="Nasdaq Global Select",
            sector="Technology",
            cik="0000050863",
            listing_state="active",
            identity_source="nasdaq_trader",
            validated_at=NOW,
        )
    )

    committed = repository.commit_ticker_snapshot(_snapshot("holding-intc-one", "one", 22))
    stored = repository.latest_ticker_snapshot("intc")

    assert committed.id == "holding-intc-one"
    assert stored is not None
    assert stored.ticker == "INTC"
    assert [bar.session for bar in stored.bars] == [date(2026, 8, 12), date(2026, 8, 13)]
    assert stored.fundamentals is not None
    assert stored.fundamentals.provider == "sec"
    assert repository.identity("INTC").name == "Intel Corporation"


def test_same_ticker_checksum_returns_committed_winner(repository: HoldingRepository) -> None:
    first = repository.commit_ticker_snapshot(_snapshot("holding-intc-first", "same", 22))
    second = repository.commit_ticker_snapshot(_snapshot("holding-intc-racer", "same", 999))

    assert second.id == first.id
    assert repository.latest_ticker_snapshot("INTC").id == first.id
    assert repository.latest_ticker_snapshot("INTC").bars[-1].adjusted_close == 22


def test_new_snapshot_activates_without_deleting_previous(repository: HoldingRepository) -> None:
    first = repository.commit_ticker_snapshot(_snapshot("holding-intc-one", "one", 22))
    second = repository.commit_ticker_snapshot(
        replace(_snapshot("holding-intc-two", "two", 24), created_at=NOW.replace(hour=13))
    )

    assert repository.latest_ticker_snapshot("INTC").id == second.id
    assert repository.ticker_snapshot(first.id).id == first.id
    assert repository.ticker_snapshot(first.id).bars[-1].adjusted_close == 22


def test_invalid_replacement_does_not_advance_active_snapshot(
    repository: HoldingRepository,
) -> None:
    first = repository.commit_ticker_snapshot(_snapshot("holding-intc-one", "one", 22))
    conflicting = _snapshot(first.id, "different-checksum", 24)

    with pytest.raises(IntegrityError):
        repository.commit_ticker_snapshot(conflicting)

    assert repository.latest_ticker_snapshot("INTC").id == first.id


def test_sync_status_tracks_real_stage_and_safe_failure(repository: HoldingRepository) -> None:
    repository.queue_portfolio("portfolio-intc", ("INTC",), run_id="run-intc", now=NOW)
    repository.mark_stage(
        "portfolio-intc",
        "INTC",
        stage=HoldingSyncStage.PRICES,
        state=HoldingSyncState.RUNNING,
        now=NOW,
    )
    repository.mark_failure(
        "portfolio-intc",
        "INTC",
        stage=HoldingSyncStage.PRICES,
        error=SafeHoldingError("history_unavailable", True),
        now=NOW,
    )

    status = repository.sync_status("portfolio-intc")

    assert status is not None
    assert status.run_id == "run-intc"
    assert status.state is HoldingSyncState.FAILED
    assert status.items[0].stage is HoldingSyncStage.PRICES
    assert status.items[0].safe_error == SafeHoldingError("history_unavailable", True)


def test_recover_interrupted_marks_only_running_rows(repository: HoldingRepository) -> None:
    repository.queue_portfolio("portfolio-intc", ("INTC",), run_id="run-dead", now=NOW)
    repository.mark_stage(
        "portfolio-intc",
        "INTC",
        stage=HoldingSyncStage.FUNDAMENTALS,
        state=HoldingSyncState.RUNNING,
        now=NOW,
    )

    assert repository.recover_interrupted(NOW) == 1

    item = repository.sync_status("portfolio-intc").items[0]
    assert item.state is HoldingSyncState.FAILED
    assert item.safe_error == SafeHoldingError("sync_interrupted", True)


def test_safe_holding_error_rejects_arbitrary_or_secret_codes() -> None:
    with pytest.raises(ValueError, match="invalid safe holding error"):
        SafeHoldingError("api_key=secret", False)
    with pytest.raises(ValueError, match="invalid safe holding error"):
        SafeHoldingError("history_unavailable", False)
