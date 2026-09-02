from __future__ import annotations

from collections.abc import Mapping

import sqlalchemy as sa
from sqlalchemy import Connection, inspect, text
from sqlalchemy.dialects import sqlite
from sqlalchemy.schema import CreateIndex, CreateTable

PERSONAL_RUNTIME_TABLES = (
    "market_evidence_receipts",
    "market_evidence_rows",
    "corporate_action_events",
    "corporate_action_matches",
    "operations_runs",
    "operations_steps",
    "runtime_backups",
)
IMMUTABLE_PERSONAL_RUNTIME_TABLES = (
    "market_evidence_receipts",
    "market_evidence_rows",
    "corporate_action_events",
    "corporate_action_matches",
    "runtime_backups",
)


def _metadata() -> sa.MetaData:
    metadata = sa.MetaData()
    receipts = sa.Table(
        "market_evidence_receipts",
        metadata,
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("provider", sa.String(48), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("request_checksum", sa.String(64), nullable=False),
        sa.Column("content_checksum", sa.String(64), nullable=False),
        sa.Column("request_json", sa.JSON(), nullable=False),
        sa.Column("page_checksums_json", sa.JSON(), nullable=False),
        sa.Column("parser_version", sa.String(64), nullable=False),
        sa.Column("relative_path", sa.Text(), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "request_checksum", "content_checksum", name="uq_market_evidence_receipt_content"
        ),
        sa.CheckConstraint(
            "length(request_checksum) = 64", name="ck_market_evidence_receipt_request_checksum"
        ),
        sa.CheckConstraint(
            "length(content_checksum) = 64", name="ck_market_evidence_receipt_content_checksum"
        ),
    )
    for column in ("provider", "kind", "request_checksum", "received_at"):
        sa.Index(f"ix_market_evidence_receipts_{column}", receipts.c[column])
    rows = sa.Table(
        "market_evidence_rows",
        metadata,
        sa.Column("checksum", sa.String(64), primary_key=True),
        sa.Column(
            "receipt_id",
            sa.String(64),
            sa.ForeignKey("market_evidence_receipts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("session", sa.Date(), nullable=False),
        sa.Column("ticker", sa.String(16), nullable=False),
        sa.Column("open", sa.Float(), nullable=False),
        sa.Column("high", sa.Float(), nullable=False),
        sa.Column("low", sa.Float(), nullable=False),
        sa.Column("close", sa.Float(), nullable=False),
        sa.Column("volume", sa.Float(), nullable=False),
        sa.Column("trade_count", sa.Integer(), nullable=False),
        sa.Column("vwap", sa.Float(), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("receipt_id", "ticker", "session", name="uq_market_evidence_row_grid"),
        sa.CheckConstraint("volume >= 0", name="ck_market_evidence_row_volume"),
        sa.CheckConstraint("trade_count >= 0", name="ck_market_evidence_row_trade_count"),
    )
    for column in ("receipt_id", "session", "ticker"):
        sa.Index(f"ix_market_evidence_rows_{column}", rows.c[column])
    events = sa.Table(
        "corporate_action_events",
        metadata,
        sa.Column("checksum", sa.String(64), primary_key=True),
        sa.Column(
            "receipt_id",
            sa.String(64),
            sa.ForeignKey("market_evidence_receipts.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("provider", sa.String(48), nullable=False),
        sa.Column("provider_event_id", sa.String(128), nullable=False),
        sa.Column("ticker", sa.String(16), nullable=False),
        sa.Column("action_type", sa.String(16), nullable=False),
        sa.Column("declaration_date", sa.Date(), nullable=False),
        sa.Column("effective_date", sa.Date(), nullable=False),
        sa.Column("record_date", sa.Date(), nullable=True),
        sa.Column("payable_date", sa.Date(), nullable=True),
        sa.Column("ratio", sa.String(64), nullable=True),
        sa.Column("cash", sa.String(64), nullable=True),
        sa.Column("currency", sa.String(3), nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("action_type IN ('split', 'dividend')", name="ck_corporate_action_type"),
        sa.UniqueConstraint(
            "provider", "provider_event_id", name="uq_corporate_action_provider_event"
        ),
    )
    for column in ("receipt_id", "provider", "ticker", "effective_date"):
        sa.Index(f"ix_corporate_action_events_{column}", events.c[column])
    matches = sa.Table(
        "corporate_action_matches",
        metadata,
        sa.Column("checksum", sa.String(64), primary_key=True),
        sa.Column("ticker", sa.String(16), nullable=False),
        sa.Column("action_type", sa.String(16), nullable=False),
        sa.Column("effective_date", sa.Date(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("ratio", sa.String(64), nullable=True),
        sa.Column("cash", sa.String(64), nullable=True),
        sa.Column("currency", sa.String(3), nullable=True),
        sa.Column("source_event_checksums_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('confirmed', 'confirmed_primary', 'single_source', 'conflict', "
            "'ambiguous', 'late', 'incomplete')",
            name="ck_corporate_action_match_status",
        ),
    )
    for column in ("ticker", "effective_date", "status"):
        sa.Index(f"ix_corporate_action_matches_{column}", matches.c[column])
    runs = sa.Table(
        "operations_runs",
        metadata,
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("target_session", sa.Date(), nullable=False),
        sa.Column("trigger_kind", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("owner", sa.String(64), nullable=True),
        sa.Column("fence", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("input_checksum", sa.String(64), nullable=False),
        sa.Column("output_checksum", sa.String(64), nullable=True),
        sa.Column("failure_code", sa.String(64), nullable=True),
        sa.Column("failure_retryable", sa.Boolean(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint(
            "target_session", "trigger_kind", "input_checksum", name="uq_operations_run_identity"
        ),
        sa.CheckConstraint(
            "trigger_kind IN ('scheduled', 'manual', 'catch_up')", name="ck_operations_run_trigger"
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'partial', 'failed', 'skipped')",
            name="ck_operations_run_status",
        ),
        sa.CheckConstraint("fence >= 0", name="ck_operations_run_fence"),
    )
    for column in ("target_session", "status"):
        sa.Index(f"ix_operations_runs_{column}", runs.c[column])
    steps = sa.Table(
        "operations_steps",
        metadata,
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "run_id",
            sa.String(64),
            sa.ForeignKey("operations_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("phase", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("owner", sa.String(64), nullable=False),
        sa.Column("fence", sa.Integer(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("input_checksum", sa.String(64), nullable=False),
        sa.Column("output_checksum", sa.String(64), nullable=True),
        sa.Column("failure_code", sa.String(64), nullable=True),
        sa.Column("failure_retryable", sa.Boolean(), nullable=True),
        sa.Column("checksum", sa.String(64), nullable=True),
        sa.UniqueConstraint("run_id", "sequence", "attempt", name="uq_operations_step_attempt"),
        sa.CheckConstraint(
            "sequence >= 1 AND attempt >= 1 AND fence >= 1", name="ck_operations_step_sequence"
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'partial', 'failed', 'skipped')",
            name="ck_operations_step_status",
        ),
    )
    for column in ("run_id", "status"):
        sa.Index(f"ix_operations_steps_{column}", steps.c[column])
    backups = sa.Table(
        "runtime_backups",
        metadata,
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("relative_path", sa.Text(), nullable=False),
        sa.Column("manifest_json", sa.JSON(), nullable=False),
        sa.Column("manifest_checksum", sa.String(64), nullable=False),
        sa.Column("schema_revision", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("manifest_checksum", name="uq_runtime_backup_manifest"),
        sa.CheckConstraint("kind IN ('daily', 'weekly', 'monthly')", name="ck_runtime_backup_kind"),
    )
    for column in ("kind", "created_at"):
        sa.Index(f"ix_runtime_backups_{column}", backups.c[column])
    return metadata


V0017_METADATA = _metadata()


def _normalized(value: str) -> str:
    normalized = "".join(value.lower().replace('"', "").split())
    action_check = "constraintck_corporate_action_typecheck(action_typein('split','dividend'))"
    action_unique = "constraintuq_corporate_action_provider_eventunique(provider,provider_event_id)"
    for observed in (
        f"{action_check},{action_unique}",
        f"{action_unique},{action_check}",
    ):
        normalized = normalized.replace(observed, f"{action_check},{action_unique}")
    return normalized


def _immutable_trigger(table: str, operation: str) -> str:
    name = f"trg_{table}_{operation.lower()}_immutable"
    return (
        f"CREATE TRIGGER {name} BEFORE {operation} ON {table} BEGIN "
        f"SELECT RAISE(ABORT, '{table} is immutable'); END"
    )


def personal_runtime_trigger_sql() -> dict[str, str]:
    result = {
        f"trg_{table}_{operation.lower()}_immutable": _immutable_trigger(table, operation)
        for table in IMMUTABLE_PERSONAL_RUNTIME_TABLES
        for operation in ("UPDATE", "DELETE")
    }
    result["trg_operations_runs_delete_immutable"] = (
        "CREATE TRIGGER trg_operations_runs_delete_immutable BEFORE DELETE ON operations_runs "
        "BEGIN SELECT RAISE(ABORT, 'operations_runs is immutable'); END"
    )
    result["trg_operations_steps_delete_immutable"] = (
        "CREATE TRIGGER trg_operations_steps_delete_immutable BEFORE DELETE ON operations_steps "
        "BEGIN SELECT RAISE(ABORT, 'operations_steps is immutable'); END"
    )
    return result


def install_personal_runtime_triggers_v0017(connection: Connection) -> None:
    for name in personal_runtime_trigger_sql():
        connection.exec_driver_sql(f'DROP TRIGGER IF EXISTS "{name}"')
    for sql in personal_runtime_trigger_sql().values():
        connection.exec_driver_sql(sql)


def upgrade_personal_runtime_schema_v0017(connection: Connection) -> None:
    V0017_METADATA.create_all(connection)
    install_personal_runtime_triggers_v0017(connection)


def downgrade_personal_runtime_schema_v0017(connection: Connection) -> None:
    for name in personal_runtime_trigger_sql():
        connection.exec_driver_sql(f'DROP TRIGGER IF EXISTS "{name}"')
    for table in reversed(PERSONAL_RUNTIME_TABLES):
        connection.exec_driver_sql(f'DROP TABLE IF EXISTS "{table}"')


def _expected_indexes() -> Mapping[str, str]:
    return {
        index.name: _normalized(str(CreateIndex(index).compile(dialect=sqlite.dialect())))
        for table in V0017_METADATA.tables.values()
        for index in table.indexes
    }


def assert_personal_runtime_schema_v0017(
    connection: Connection,
    *,
    require_triggers: bool,
    check_data: bool = True,
) -> None:
    actual_tables = set(inspect(connection).get_table_names())
    present = actual_tables.intersection(PERSONAL_RUNTIME_TABLES)
    if not present:
        return
    if present != set(PERSONAL_RUNTIME_TABLES):
        raise RuntimeError("personal runtime schema mismatch: partial tables")
    for name in PERSONAL_RUNTIME_TABLES:
        actual = connection.execute(
            text("SELECT sql FROM sqlite_master WHERE type='table' AND name=:name"),
            {"name": name},
        ).scalar_one()
        expected = str(CreateTable(V0017_METADATA.tables[name]).compile(dialect=sqlite.dialect()))
        if _normalized(actual) != _normalized(expected):
            raise RuntimeError(f"personal runtime schema mismatch: {name} DDL")
    expected_indexes = _expected_indexes()
    actual_indexes = {
        name: _normalized(sql or "")
        for name, sql in connection.execute(
            text(
                "SELECT name, sql FROM sqlite_master WHERE type='index' "
                "AND name NOT LIKE 'sqlite_autoindex_%' "
                "AND tbl_name IN ("
                + ",".join(f"'{name}'" for name in PERSONAL_RUNTIME_TABLES)
                + ")"
            )
        ).tuples()
    }
    if actual_indexes != expected_indexes:
        raise RuntimeError("personal runtime schema mismatch: indexes")
    actual_triggers = {
        name: _normalized(sql or "")
        for name, sql in connection.execute(
            text(
                "SELECT name, sql FROM sqlite_master WHERE type='trigger' "
                "AND tbl_name IN ("
                + ",".join(f"'{name}'" for name in PERSONAL_RUNTIME_TABLES)
                + ")"
            )
        ).tuples()
    }
    expected_triggers = {
        name: _normalized(sql) for name, sql in personal_runtime_trigger_sql().items()
    }
    if actual_triggers not in ({}, expected_triggers) or (
        require_triggers and actual_triggers != expected_triggers
    ):
        raise RuntimeError("personal runtime schema mismatch: triggers")
    if check_data and any(
        connection.exec_driver_sql(f"PRAGMA foreign_key_check('{table}')").first() is not None
        for table in PERSONAL_RUNTIME_TABLES
    ):
        raise RuntimeError("personal runtime schema mismatch: foreign keys")
