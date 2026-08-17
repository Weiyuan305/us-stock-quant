from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import IntegrityError

from alembic import command
from us_stock_quant.domain.models import DataMode, DataState, SnapshotRef
from us_stock_quant.domain.news import NewsRunPhase, NewsRunStatus
from us_stock_quant.domain.signals import ExperimentManifest
from us_stock_quant.infrastructure.database import Database
from us_stock_quant.infrastructure.news_repositories import (
    EventSymbolRecord,
    EventVersionRecord,
    NewsRepository,
    NewsRunRecord,
    NewsRunResult,
    NewsUniverseSnapshotRecord,
    ProviderCursorRecord,
    SourceItemRecord,
)
from us_stock_quant.infrastructure.repositories import (
    MarketAlertRecord,
    MarketAlertRepository,
    UnitOfWork,
)

BACKEND_ROOT = Path(__file__).resolve().parents[2]


def test_experiment_and_signal_tables_reject_update_and_delete(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    manifest = ExperimentManifest.create(
        id="exp-1",
        name="Baseline",
        git_commit="abc123",
        snapshot_id="snapshot-1",
        mode=DataMode.DEMO,
        parameters={"cost_bps": 15},
        metrics={"cagr": 0.1},
        created_at=datetime(2026, 8, 5, 21, tzinfo=UTC),
    )

    with UnitOfWork(database) as unit:
        unit.snapshots.add(
            SnapshotRef("snapshot-1", DataMode.DEMO, date(2026, 8, 5), DataState.FRESH),
            {},
            "checksum",
            active=True,
        )
        unit.research.add_experiment(manifest)
        unit.commit()

    with pytest.raises(IntegrityError, match="immutable"):
        with database.engine.begin() as connection:
            connection.execute(text("UPDATE experiments SET name = 'Changed' WHERE id = 'exp-1'"))

    with pytest.raises(IntegrityError, match="immutable"):
        with database.engine.begin() as connection:
            connection.execute(text("DELETE FROM experiments WHERE id = 'exp-1'"))


def test_signal_outcome_is_unique_per_signal_and_horizon(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    now = datetime(2026, 8, 5, 21, tzinfo=UTC)

    with database.engine.begin() as connection:
        connection.execute(
            text(
                """INSERT INTO data_snapshots
                (id, mode, state, latest_session, manifest_json, checksum, active, created_at)
                VALUES ('snap', 'demo', 'fresh', '2026-08-05', '{}', 'c', 1, :now)"""
            ),
            {"now": now},
        )
        connection.execute(
            text(
                """INSERT INTO signal_batches
                (id, batch_key, strategy, session, snapshot_id, mode,
                 parameters_checksum, created_at)
                VALUES ('b1', 'k1', 's', '2026-08-05', 'snap', 'demo', 'c', :now)"""
            ),
            {"now": now},
        )
        connection.execute(
            text(
                """INSERT INTO signals
                (id, batch_id, ticker, rank, score, action, reasons_json, reference_price)
                VALUES ('s1', 'b1', 'AAPL', 1, 90, 'add', '[]', 200.0)"""
            )
        )
        connection.execute(
            text(
                """INSERT INTO signal_outcomes
                (id, signal_id, horizon, outcome_session, return_value, benchmark_return,
                 created_at)
                VALUES ('o1', 's1', 5, '2026-08-12', 0.03, 0.01, :now)"""
            ),
            {"now": now},
        )

    with pytest.raises(IntegrityError):
        with database.engine.begin() as connection:
            connection.execute(
                text(
                    """INSERT INTO signal_outcomes
                    (id, signal_id, horizon, outcome_session, return_value, benchmark_return,
                     created_at)
                    VALUES ('o2', 's1', 5, '2026-08-13', 0.04, 0.02, :now)"""
                ),
                {"now": now},
            )


def test_market_alert_payload_is_append_only_but_may_be_resolved(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    created_at = datetime(2026, 8, 7, 14, 30, tzinfo=UTC)
    repository = MarketAlertRepository(database)
    repository.add(
        MarketAlertRecord(
            id="alert-1",
            ticker="AAPL",
            kind="daily_drop",
            severity="warning",
            message="AAPL crossed the configured daily-drop threshold.",
            threshold={"daily_return_lte": -0.05},
            quote={"price": 190.0},
            provider="alpaca",
            market_timestamp=created_at,
            created_at=created_at,
        )
    )
    repository.resolve("alert-1", created_at)

    with pytest.raises(IntegrityError, match="immutable"):
        with database.engine.begin() as connection:
            connection.execute(
                text("UPDATE market_alerts SET message='changed' WHERE id='alert-1'")
            )

    with pytest.raises(IntegrityError, match="immutable"):
        with database.engine.begin() as connection:
            connection.execute(text("DELETE FROM market_alerts WHERE id='alert-1'"))


def test_terminal_event_payload_is_append_only(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    repository = NewsRepository(database)
    now = datetime(2026, 8, 7, 16, tzinfo=UTC)
    repository.add_source_item(
        SourceItemRecord(
            id="source-1",
            provider="sec",
            provider_item_id="1",
            idempotency_key="sec:1",
            source_name="SEC",
            canonical_url="https://sec.test/1",
            title="Filing",
            excerpt=None,
            published_at=now,
            event_at=None,
            fetched_at=now,
            content_hash="hash",
            is_official=True,
            metadata={},
        )
    )
    event = EventVersionRecord(
        id="event-1",
        cluster_id="cluster-1",
        version=1,
        title="Filing",
        summary=None,
        event_type="sec_filing",
        importance="high",
        importance_score=70,
        importance_reasons=(),
        official=True,
        conflicting_sources=False,
        low_confidence=False,
        published_at=now,
        event_at=None,
        first_seen_at=now,
        last_seen_at=now,
        created_at=now,
        source_ids=("source-1",),
        symbols=(EventSymbolRecord("AAPL", 1.0, "cik", False, True),),
    )
    repository.add_event_version(event)

    with database.engine.begin() as connection, pytest.raises(IntegrityError, match="immutable"):
        connection.execute(
            text("UPDATE news_events SET title='changed' WHERE id=:id"), {"id": event.id}
        )
    with database.engine.begin() as connection, pytest.raises(IntegrityError, match="immutable"):
        connection.execute(text("DELETE FROM news_events WHERE id=:id"), {"id": event.id})


def test_terminal_news_run_rejects_all_mutation_and_delete(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    repository = NewsRepository(database)
    now = datetime(2026, 8, 7, 16, tzinfo=UTC)
    universe = NewsUniverseSnapshotRecord(
        id="universe-1",
        screening_id=None,
        market_snapshot_id=None,
        mode=DataMode.LIVE,
        source_state="latest_screening",
        identities=(),
        created_at=now,
    )
    repository.add_universe_snapshot(universe)
    repository.create_run(
        NewsRunRecord(
            id="news-run-1",
            generic_run_id=None,
            phase=NewsRunPhase.FIXED,
            mode=DataMode.LIVE,
            slot="fixed",
            scheduled_for=None,
            started_at=now,
            completed_at=None,
            status=NewsRunStatus.RUNNING,
            universe_id=universe.id,
            requested_providers=(),
            source_count=0,
            event_count=0,
            symbol_count=0,
            unmatched_count=0,
            report_id=None,
            error_summary=None,
        )
    )
    repository.finish_run(
        "news-run-1",
        NewsRunResult(
            status=NewsRunStatus.SUCCEEDED,
            completed_at=now,
            source_count=0,
            event_count=0,
            symbol_count=0,
            unmatched_count=0,
            report_id=None,
            error_summary=None,
        ),
    )

    for statement in (
        "UPDATE news_ingestion_runs SET status='failed' WHERE id='news-run-1'",
        "UPDATE news_ingestion_runs SET slot='changed' WHERE id='news-run-1'",
        "UPDATE news_ingestion_runs SET source_count=1 WHERE id='news-run-1'",
        "DELETE FROM news_ingestion_runs WHERE id='news-run-1'",
    ):
        with (
            database.engine.begin() as connection,
            pytest.raises(IntegrityError, match="immutable"),
        ):
            connection.execute(text(statement))


def test_news_cursors_allow_only_operational_progress_updates(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()
    repository = NewsRepository(database)
    now = datetime(2026, 8, 7, 16, tzinfo=UTC)
    repository.upsert_cursor(
        ProviderCursorRecord(
            provider="sec",
            scope="market",
            cursor=None,
            last_success_at=None,
            budget_date=None,
            requests_used=0,
            consecutive_failures=0,
            circuit_open_until=None,
            updated_at=now,
        )
    )
    advanced = ProviderCursorRecord(
        provider="sec",
        scope="market",
        cursor="cursor-1",
        last_success_at=now,
        budget_date=date(2026, 8, 7),
        requests_used=1,
        consecutive_failures=0,
        circuit_open_until=None,
        updated_at=now,
    )
    repository.upsert_cursor(advanced)
    assert repository.get_cursor("sec", "market") == advanced

    with database.engine.begin() as connection, pytest.raises(IntegrityError, match="immutable"):
        connection.execute(
            text("UPDATE news_provider_cursors SET provider='other' WHERE provider='sec'")
        )
    with database.engine.begin() as connection, pytest.raises(IntegrityError, match="immutable"):
        connection.execute(text("DELETE FROM news_provider_cursors WHERE provider='sec'"))


def test_seeded_factor_and_strategy_versions_reject_update_and_delete(tmp_path: Path) -> None:
    path = tmp_path / "factor-research.sqlite3"
    config = Config(str(BACKEND_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{path.resolve()}")
    command.upgrade(config, "head")
    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)

    @event.listens_for(engine, "connect")
    def _enable_foreign_keys(dbapi_connection, _connection_record) -> None:  # type: ignore[no-untyped-def]
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    for statement in (
        "UPDATE factor_versions SET name='changed'",
        "DELETE FROM factor_versions",
        "UPDATE strategy_versions SET target_size=10",
        "DELETE FROM strategy_versions",
    ):
        with engine.begin() as connection, pytest.raises(IntegrityError, match="immutable"):
            connection.execute(text(statement))
    engine.dispose()
