from __future__ import annotations

from collections.abc import Mapping

import sqlalchemy as sa
from sqlalchemy import Connection, inspect
from sqlalchemy.dialects import sqlite
from sqlalchemy.schema import CreateIndex

TABLE = "today_decisions"
TEMP_TABLE = "_today_decisions_v0016"

V1_COLUMNS = (
    "id",
    "snapshot_id",
    "strategy_version_id",
    "mode",
    "session",
    "decision_json",
    "checksum",
    "created_at",
)
V2_COLUMNS = (
    *V1_COLUMNS,
    "schema_version",
    "portfolio_id",
    "portfolio_checksum",
    "capital_evidence_checksum",
)


def _metadata() -> sa.MetaData:
    metadata = sa.MetaData()
    for name in ("data_snapshots", "strategy_versions", "portfolios"):
        sa.Table(name, metadata, sa.Column("id", sa.String(64), primary_key=True))
    table = sa.Table(
        TABLE,
        metadata,
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "snapshot_id",
            sa.String(64),
            sa.ForeignKey("data_snapshots.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "strategy_version_id",
            sa.String(64),
            sa.ForeignKey("strategy_versions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("mode", sa.String(8), nullable=False),
        sa.Column("session", sa.Date(), nullable=False),
        sa.Column("decision_json", sa.JSON(), nullable=False),
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("schema_version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "portfolio_id",
            sa.String(64),
            sa.ForeignKey("portfolios.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("portfolio_checksum", sa.String(64), nullable=True),
        sa.Column("capital_evidence_checksum", sa.String(64), nullable=True),
        sa.CheckConstraint("mode = 'live'", name="ck_today_decision_live"),
        sa.CheckConstraint(
            "(schema_version = 1 AND portfolio_id IS NULL "
            "AND portfolio_checksum IS NULL AND capital_evidence_checksum IS NULL) OR "
            "(schema_version = 2 AND portfolio_id IS NOT NULL "
            "AND length(portfolio_checksum) = 64 "
            "AND length(capital_evidence_checksum) = 64)",
            name="ck_today_decision_version_identity",
        ),
        sa.UniqueConstraint("checksum", name="uq_today_decision_checksum"),
    )
    for column in ("snapshot_id", "strategy_version_id", "created_at", "portfolio_id"):
        sa.Index(f"ix_today_decisions_{column}", table.c[column])
    sa.Index(
        "uq_today_decision_v1_identity",
        table.c.snapshot_id,
        table.c.strategy_version_id,
        unique=True,
        sqlite_where=sa.text("schema_version = 1"),
    )
    sa.Index(
        "uq_today_decision_v2_identity",
        table.c.snapshot_id,
        table.c.strategy_version_id,
        table.c.portfolio_id,
        table.c.portfolio_checksum,
        table.c.capital_evidence_checksum,
        unique=True,
        sqlite_where=sa.text("schema_version = 2"),
    )
    return metadata


V0016_METADATA = _metadata()


def _normalized(value: str) -> str:
    return " ".join(value.lower().replace('"', "").split()).replace(" )", ")")


def _ddl_signature(value: str) -> tuple[tuple[str, ...], frozenset[str]]:
    normalized = _normalized(value)
    start = normalized.find("(")
    end = normalized.rfind(")")
    if start < 0 or end <= start or normalized[end + 1 :].strip():
        raise RuntimeError("unified company decision schema mismatch: malformed DDL")
    clauses: list[str] = []
    depth = 0
    clause_start = start + 1
    for index, character in enumerate(normalized[start + 1 : end], start + 1):
        if character == "(":
            depth += 1
        elif character == ")":
            depth -= 1
        elif character == "," and depth == 0:
            clauses.append(normalized[clause_start:index].strip())
            clause_start = index + 1
    clauses.append(normalized[clause_start:end].strip())
    if len(clauses) < len(V2_COLUMNS):
        raise RuntimeError("unified company decision schema mismatch: incomplete DDL")
    return tuple(clauses[: len(V2_COLUMNS)]), frozenset(clauses[len(V2_COLUMNS) :])


def _table_sql(name: str = TABLE) -> str:
    sql = str(sa.schema.CreateTable(V0016_METADATA.tables[TABLE]).compile(dialect=sqlite.dialect()))
    if name != TABLE:
        sql = sql.replace(f"CREATE TABLE {TABLE}", f"CREATE TABLE {name}", 1)
    return sql


def _index_sql() -> Mapping[str, str]:
    return {
        index.name: str(CreateIndex(index).compile(dialect=sqlite.dialect()))
        for index in V0016_METADATA.tables[TABLE].indexes
    }


def today_decision_trigger_sql() -> dict[str, str]:
    result = {
        f"trg_{TABLE}_{operation.lower()}_immutable": (
            f"CREATE TRIGGER trg_{TABLE}_{operation.lower()}_immutable "
            f"BEFORE {operation} ON {TABLE} BEGIN "
            f"SELECT RAISE(ABORT, '{TABLE} is immutable'); END"
        )
        for operation in ("UPDATE", "DELETE")
    }
    result["trg_today_decisions_insert_consistency"] = """
        CREATE TRIGGER trg_today_decisions_insert_consistency
        BEFORE INSERT ON today_decisions
        WHEN NOT EXISTS (
            SELECT 1 FROM data_snapshots AS snapshot
            WHERE snapshot.id = NEW.snapshot_id AND snapshot.mode = 'live'
        ) OR NOT EXISTS (
            SELECT 1 FROM active_strategy AS active
            WHERE active.mode = 'live'
              AND active.strategy_version_id = NEW.strategy_version_id
        ) OR (
            NEW.schema_version = 2 AND NOT EXISTS (
                SELECT 1 FROM portfolios AS portfolio
                WHERE portfolio.id = NEW.portfolio_id AND portfolio.mode = 'live'
            )
        )
        BEGIN
            SELECT RAISE(
                ABORT,
                'today decision requires live snapshot, active strategy, and live portfolio'
            );
        END
    """
    return result


def _legacy_today_decision_trigger_sql() -> dict[str, str]:
    result = {
        f"trg_{TABLE}_{operation.lower()}_immutable": (
            f"CREATE TRIGGER trg_{TABLE}_{operation.lower()}_immutable "
            f"BEFORE {operation} ON {TABLE} BEGIN "
            f"SELECT RAISE(ABORT, '{TABLE} is immutable'); END"
        )
        for operation in ("UPDATE", "DELETE")
    }
    result["trg_today_decisions_insert_consistency"] = """
        CREATE TRIGGER trg_today_decisions_insert_consistency
        BEFORE INSERT ON today_decisions
        WHEN NOT EXISTS (
            SELECT 1 FROM data_snapshots AS snapshot
            WHERE snapshot.id = NEW.snapshot_id AND snapshot.mode = 'live'
        ) OR NOT EXISTS (
            SELECT 1 FROM active_strategy AS active
            WHERE active.mode = 'live'
              AND active.strategy_version_id = NEW.strategy_version_id
        )
        BEGIN
            SELECT RAISE(ABORT, 'today decision requires live snapshot and active strategy');
        END
    """
    return result


def _drop_triggers(connection: Connection) -> None:
    for name in today_decision_trigger_sql():
        connection.exec_driver_sql(f'DROP TRIGGER IF EXISTS "{name}"')


def install_today_decision_triggers_v0016(connection: Connection) -> None:
    _drop_triggers(connection)
    for sql in today_decision_trigger_sql().values():
        connection.exec_driver_sql(sql)


def _columns(connection: Connection) -> tuple[str, ...]:
    return tuple(row[1] for row in connection.exec_driver_sql(f"PRAGMA table_info('{TABLE}')"))


def is_today_decision_schema_v0016(connection: Connection) -> bool:
    if TABLE not in inspect(connection).get_table_names() or _columns(connection) != V2_COLUMNS:
        return False
    actual_ddl = connection.exec_driver_sql(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (TABLE,)
    ).scalar_one()
    return _ddl_signature(actual_ddl) == _ddl_signature(_table_sql())


def assert_today_decision_orm_parity_v0016(metadata: sa.MetaData) -> None:
    actual = metadata.tables.get(TABLE)
    if actual is None:
        raise RuntimeError("unified company decision ORM is missing")
    expected = V0016_METADATA.tables[TABLE]
    dialect = sqlite.dialect()

    def signature(table: sa.Table) -> tuple[object, ...]:
        columns = tuple(
            (
                column.name,
                _normalized(column.type.compile(dialect=dialect)),
                column.nullable,
                (
                    None
                    if column.server_default is None
                    else _normalized(str(column.server_default.arg))
                ),
            )
            for column in table.columns
        )
        checks = frozenset(
            (constraint.name, _normalized(str(constraint.sqltext)))
            for constraint in table.constraints
            if isinstance(constraint, sa.CheckConstraint)
        )
        uniques = frozenset(
            (constraint.name, tuple(column.name for column in constraint.columns))
            for constraint in table.constraints
            if isinstance(constraint, sa.UniqueConstraint)
        )
        foreign_keys = frozenset(
            (
                tuple(element.parent.name for element in constraint.elements),
                constraint.elements[0].column.table.name,
                tuple(element.column.name for element in constraint.elements),
                constraint.ondelete,
            )
            for constraint in table.constraints
            if isinstance(constraint, sa.ForeignKeyConstraint)
        )
        indexes = frozenset(
            _normalized(str(CreateIndex(index).compile(dialect=dialect))) for index in table.indexes
        )
        return columns, checks, uniques, foreign_keys, indexes

    if signature(actual) != signature(expected):
        raise RuntimeError("unified company decision ORM parity mismatch")


def assert_today_decision_schema_v0016(connection: Connection, *, require_triggers: bool) -> str:
    if TABLE not in inspect(connection).get_table_names():
        return "absent"
    if not is_today_decision_schema_v0016(connection):
        raise RuntimeError("unified company decision schema mismatch: table")
    expected_indexes = {name: _normalized(sql) for name, sql in _index_sql().items()}
    actual_indexes = {
        name: _normalized(sql)
        for name, sql in connection.exec_driver_sql(
            "SELECT name,sql FROM sqlite_master WHERE type='index' "
            "AND tbl_name=? AND sql IS NOT NULL",
            (TABLE,),
        )
    }
    if actual_indexes != expected_indexes:
        raise RuntimeError("unified company decision schema mismatch: indexes")
    expected_foreign_keys = {
        ("snapshot_id", "data_snapshots", "id", "NO ACTION", "RESTRICT"),
        ("strategy_version_id", "strategy_versions", "id", "NO ACTION", "RESTRICT"),
        ("portfolio_id", "portfolios", "id", "NO ACTION", "RESTRICT"),
    }
    actual_foreign_keys = {
        (row[3], row[2], row[4], row[5], row[6])
        for row in connection.exec_driver_sql(f"PRAGMA foreign_key_list('{TABLE}')")
    }
    if actual_foreign_keys != expected_foreign_keys:
        raise RuntimeError("unified company decision schema mismatch: foreign keys")
    expected_triggers = {
        name: _normalized(sql) for name, sql in today_decision_trigger_sql().items()
    }
    actual_triggers = {
        name: _normalized(sql)
        for name, sql in connection.exec_driver_sql(
            "SELECT name,sql FROM sqlite_master WHERE type='trigger' AND tbl_name=?",
            (TABLE,),
        )
    }
    if require_triggers and actual_triggers != expected_triggers:
        raise RuntimeError("unified company decision schema mismatch: triggers")
    if not require_triggers and actual_triggers and actual_triggers != expected_triggers:
        raise RuntimeError("unified company decision schema mismatch: triggers")
    if connection.exec_driver_sql(f"PRAGMA foreign_key_check('{TABLE}')").first() is not None:
        raise RuntimeError("unified company decision schema mismatch: foreign keys invalid")
    return "current"


def upgrade_today_decision_schema_v0016(connection: Connection) -> str:
    if TABLE not in inspect(connection).get_table_names():
        return "absent"
    columns = _columns(connection)
    if columns == V2_COLUMNS:
        actual_triggers = {
            name: _normalized(sql)
            for name, sql in connection.exec_driver_sql(
                "SELECT name,sql FROM sqlite_master WHERE type='trigger' AND tbl_name=?",
                (TABLE,),
            )
        }
        allowed_triggers = (
            {name: _normalized(sql) for name, sql in today_decision_trigger_sql().items()},
            {name: _normalized(sql) for name, sql in _legacy_today_decision_trigger_sql().items()},
            {},
        )
        if actual_triggers not in allowed_triggers:
            raise RuntimeError("unified company decision schema mismatch: legacy triggers")
        _drop_triggers(connection)
        for sql in today_decision_trigger_sql().values():
            connection.exec_driver_sql(sql)
        assert_today_decision_schema_v0016(connection, require_triggers=True)
        return "current"
    if columns != V1_COLUMNS:
        raise RuntimeError("unsupported today decision schema")
    _drop_triggers(connection)
    connection.exec_driver_sql(_table_sql(TEMP_TABLE))
    connection.exec_driver_sql(
        f"INSERT INTO {TEMP_TABLE} ({','.join(V1_COLUMNS)},schema_version) "
        f"SELECT {','.join(V1_COLUMNS)},1 FROM {TABLE}"
    )
    connection.exec_driver_sql(f"DROP TABLE {TABLE}")
    connection.exec_driver_sql(f"ALTER TABLE {TEMP_TABLE} RENAME TO {TABLE}")
    for sql in _index_sql().values():
        connection.exec_driver_sql(sql)
    install_today_decision_triggers_v0016(connection)
    assert_today_decision_schema_v0016(connection, require_triggers=True)
    return "upgraded"


def downgrade_today_decision_schema_v0016(connection: Connection) -> None:
    assert_today_decision_schema_v0016(connection, require_triggers=True)
    if (
        connection.exec_driver_sql(f"SELECT 1 FROM {TABLE} WHERE schema_version=2 LIMIT 1").first()
        is not None
    ):
        raise RuntimeError("cannot downgrade while v2 today decisions exist")
    _drop_triggers(connection)
    connection.exec_driver_sql(
        """
        CREATE TABLE _today_decisions_v0011 (
            id VARCHAR(64) NOT NULL,
            snapshot_id VARCHAR(64) NOT NULL,
            strategy_version_id VARCHAR(64) NOT NULL,
            mode VARCHAR(8) NOT NULL,
            session DATE NOT NULL,
            decision_json JSON NOT NULL,
            checksum VARCHAR(64) NOT NULL,
            created_at DATETIME NOT NULL,
            PRIMARY KEY (id),
            CONSTRAINT ck_today_decision_live CHECK (mode = 'live'),
            CONSTRAINT uq_today_decision_identity UNIQUE (snapshot_id, strategy_version_id),
            CONSTRAINT uq_today_decision_checksum UNIQUE (checksum),
            FOREIGN KEY(snapshot_id) REFERENCES data_snapshots (id) ON DELETE RESTRICT,
            FOREIGN KEY(strategy_version_id) REFERENCES strategy_versions (id) ON DELETE RESTRICT
        )
        """
    )
    connection.exec_driver_sql(
        f"INSERT INTO _today_decisions_v0011 ({','.join(V1_COLUMNS)}) "
        f"SELECT {','.join(V1_COLUMNS)} FROM {TABLE}"
    )
    connection.exec_driver_sql(f"DROP TABLE {TABLE}")
    connection.exec_driver_sql("ALTER TABLE _today_decisions_v0011 RENAME TO today_decisions")
    for column in ("snapshot_id", "strategy_version_id", "created_at"):
        connection.exec_driver_sql(
            f"CREATE INDEX ix_today_decisions_{column} ON today_decisions ({column})"
        )
    for sql in _legacy_today_decision_trigger_sql().values():
        connection.exec_driver_sql(sql)
