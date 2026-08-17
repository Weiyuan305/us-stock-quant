from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from alembic import command

BACKEND_ROOT = Path(__file__).resolve().parents[2]
PREVIOUS_REVISION = "20260813_0007"
HEAD_REVISION = "20260818_0012"


def config(path: Path) -> Config:
    result = Config(str(BACKEND_ROOT / "alembic.ini"))
    result.set_main_option("sqlalchemy.url", f"sqlite:///{path.resolve()}")
    return result


def test_portfolio_cash_upgrade_preserves_existing_portfolio_and_positions(
    tmp_path: Path,
) -> None:
    path = tmp_path / "portfolio-cash.sqlite3"
    migration = config(path)
    command.upgrade(migration, PREVIOUS_REVISION)
    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO portfolios (id, name, mode, created_at, updated_at) "
                "VALUES ('legacy', 'Legacy', 'live', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO positions (portfolio_id, ticker, shares, cost_basis) "
                "VALUES ('legacy', 'AAPL', 1, 200)"
            )
        )
    engine.dispose()

    command.upgrade(migration, "head")

    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
    assert "cash_balance_cents" in {
        column["name"] for column in inspect(engine).get_columns("portfolios")
    }
    with engine.connect() as connection:
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            HEAD_REVISION
        )
        assert (
            connection.execute(
                text("SELECT cash_balance_cents FROM portfolios WHERE id='legacy'")
            ).scalar_one()
            is None
        )
        assert connection.execute(
            text("SELECT ticker, shares FROM positions WHERE portfolio_id='legacy'")
        ).one() == ("AAPL", 1.0)
        assert connection.execute(text("PRAGMA foreign_key_check")).all() == []
    with engine.begin() as connection, pytest.raises(IntegrityError):
        connection.execute(text("UPDATE portfolios SET cash_balance_cents=-1 WHERE id='legacy'"))
    with engine.begin() as connection:
        connection.execute(
            text("UPDATE portfolios SET cash_balance_cents=125050 WHERE id='legacy'")
        )
    engine.dispose()

    command.downgrade(migration, PREVIOUS_REVISION)

    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
    assert "cash_balance_cents" not in {
        column["name"] for column in inspect(engine).get_columns("portfolios")
    }
    with engine.connect() as connection:
        assert connection.execute(
            text("SELECT ticker, shares FROM positions WHERE portfolio_id='legacy'")
        ).one() == ("AAPL", 1.0)
        assert connection.execute(text("PRAGMA foreign_key_check")).all() == []
    engine.dispose()

    command.upgrade(migration, "head")

    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
    with engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT cash_balance_cents FROM portfolios WHERE id='legacy'")
            ).scalar_one()
            is None
        )
        assert connection.execute(text("PRAGMA foreign_key_check")).all() == []
    engine.dispose()
