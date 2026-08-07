from __future__ import annotations

from pathlib import Path

from sqlalchemy import Connection, Engine, create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from us_stock_quant.infrastructure.orm import Base

IMMUTABLE_TABLES = (
    "experiments",
    "research_notes",
    "signal_batches",
    "signals",
    "signal_outcomes",
)


def _create_immutable_triggers(connection: Connection) -> None:
    for table in IMMUTABLE_TABLES:
        for operation in ("UPDATE", "DELETE"):
            trigger = f"trg_{table}_{operation.lower()}_immutable"
            connection.execute(
                text(
                    f"""
                    CREATE TRIGGER IF NOT EXISTS {trigger}
                    BEFORE {operation} ON {table}
                    BEGIN
                        SELECT RAISE(ABORT, '{table} is immutable');
                    END
                    """
                )
            )


def install_immutable_triggers(bind: Engine | Connection) -> None:
    if isinstance(bind, Engine):
        with bind.begin() as connection:
            _create_immutable_triggers(connection)
    else:
        _create_immutable_triggers(bind)


def install_market_alert_triggers(bind: Engine | Connection) -> None:
    def install(connection: Connection) -> None:
        connection.execute(
            text(
                """
                CREATE TRIGGER IF NOT EXISTS trg_market_alerts_semantic_immutable
                BEFORE UPDATE ON market_alerts
                WHEN NEW.id IS NOT OLD.id
                  OR NEW.ticker IS NOT OLD.ticker
                  OR NEW.kind IS NOT OLD.kind
                  OR NEW.severity IS NOT OLD.severity
                  OR NEW.message IS NOT OLD.message
                  OR NEW.threshold_json IS NOT OLD.threshold_json
                  OR NEW.quote_json IS NOT OLD.quote_json
                  OR NEW.provider IS NOT OLD.provider
                  OR NEW.market_timestamp IS NOT OLD.market_timestamp
                  OR NEW.created_at IS NOT OLD.created_at
                BEGIN
                    SELECT RAISE(ABORT, 'market_alerts payload is immutable');
                END
                """
            )
        )
        connection.execute(
            text(
                """
                CREATE TRIGGER IF NOT EXISTS trg_market_alerts_delete_immutable
                BEFORE DELETE ON market_alerts
                BEGIN
                    SELECT RAISE(ABORT, 'market_alerts is immutable');
                END
                """
            )
        )

    if isinstance(bind, Engine):
        with bind.begin() as connection:
            install(connection)
    else:
        install(bind)


class Database:
    def __init__(self, url: str) -> None:
        self.engine = create_engine(url, future=True, connect_args={"check_same_thread": False})

        @event.listens_for(self.engine, "connect")
        def configure_sqlite(dbapi_connection, _connection_record) -> None:  # type: ignore[no-untyped-def]
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=5000")
            cursor.close()

        self.session_factory = sessionmaker(self.engine, expire_on_commit=False, class_=Session)

    @classmethod
    def from_path(cls, path: Path) -> Database:
        path.parent.mkdir(parents=True, exist_ok=True)
        return cls(f"sqlite:///{path.resolve()}")

    def initialize(self) -> None:
        with self.engine.begin() as connection:
            connection.execute(text("PRAGMA journal_mode=WAL"))
        Base.metadata.create_all(self.engine)
        install_immutable_triggers(self.engine)
        install_market_alert_triggers(self.engine)
