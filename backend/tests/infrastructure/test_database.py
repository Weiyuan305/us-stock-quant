from pathlib import Path

from sqlalchemy import inspect, text

from us_stock_quant.infrastructure.database import Database


def test_database_initialization_enables_sqlite_safety_and_required_tables(tmp_path: Path) -> None:
    database = Database.from_path(tmp_path / "quant.sqlite3")
    database.initialize()

    tables = set(inspect(database.engine).get_table_names())
    assert tables >= {
        "data_snapshots",
        "data_files",
        "runs",
        "screenings",
        "portfolios",
        "positions",
        "backtests",
        "backtest_equity",
        "backtest_trades",
        "factor_studies",
        "experiments",
        "research_notes",
        "signal_batches",
        "signals",
        "signal_outcomes",
        "news_universe_snapshots",
        "news_universe_symbols",
        "news_source_items",
        "news_quarantine_items",
        "news_events",
        "news_event_sources",
        "news_event_symbols",
        "news_ai_analyses",
        "news_event_reviews",
        "news_ingestion_runs",
        "news_provider_run_items",
        "news_provider_cursors",
    }
    with database.engine.connect() as connection:
        assert connection.execute(text("PRAGMA journal_mode")).scalar_one().lower() == "wal"
        assert connection.execute(text("PRAGMA foreign_keys")).scalar_one() == 1
