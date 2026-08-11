from pathlib import Path

from alembic.config import Config
from sqlalchemy import create_engine, inspect

from alembic import command

BACKEND_ROOT = Path(__file__).resolve().parents[2]


def test_head_adds_persistent_run_requests_and_downgrades_cleanly(tmp_path: Path) -> None:
    path = tmp_path / "run-request-migration.sqlite3"
    config = Config(str(BACKEND_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{path.resolve()}")

    command.upgrade(config, "head")

    engine = create_engine(f"sqlite:///{path.resolve()}", future=True)
    inspector = inspect(engine)
    assert inspector.has_table("run_requests")
    assert [column["name"] for column in inspector.get_columns("run_requests")] == [
        "run_id",
        "request_json",
    ]
    assert inspector.get_foreign_keys("run_requests")[0]["referred_table"] == "runs"
    engine.dispose()

    command.downgrade(config, "20260810_0004")

    downgraded = create_engine(f"sqlite:///{path.resolve()}", future=True)
    assert not inspect(downgraded).has_table("run_requests")
    downgraded.dispose()
