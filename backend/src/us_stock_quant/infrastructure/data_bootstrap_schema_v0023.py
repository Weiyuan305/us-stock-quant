from __future__ import annotations

from collections.abc import Mapping

from sqlalchemy import Connection, inspect

TABLES = frozenset(
    {
        "data_source_receipts",
        "data_bootstrap_tasks",
        "data_credit_usage",
    }
)
IMMUTABLE_TABLES = frozenset({"data_source_receipts", "data_credit_usage"})

_COLUMNS: Mapping[str, tuple[tuple[str, str, bool, int], ...]] = {
    "data_source_receipts": (
        ("id", "VARCHAR(64)", True, 1),
        ("provider", "VARCHAR(128)", True, 0),
        ("dataset", "VARCHAR(128)", True, 0),
        ("symbol", "VARCHAR(32)", True, 0),
        ("request_checksum", "VARCHAR(64)", True, 0),
        ("received_at", "DATETIME", True, 0),
        ("available_at", "DATETIME", True, 0),
        ("coverage_start", "DATE", True, 0),
        ("coverage_end", "DATE", True, 0),
        ("raw_sha256", "VARCHAR(64)", True, 0),
        ("normalized_sha256", "VARCHAR(64)", True, 0),
        ("parser_version", "VARCHAR(128)", True, 0),
        ("license_ref", "VARCHAR(64)", True, 0),
        ("row_count", "INTEGER", True, 0),
        ("receipt_json", "JSON", True, 0),
        ("created_at", "DATETIME", True, 0),
    ),
    "data_bootstrap_tasks": (
        ("id", "VARCHAR(64)", True, 1),
        ("provider", "VARCHAR(128)", True, 0),
        ("dataset", "VARCHAR(128)", True, 0),
        ("symbol", "VARCHAR(32)", True, 0),
        ("start_date", "DATE", True, 0),
        ("end_date", "DATE", True, 0),
        ("parameters_json", "JSON", True, 0),
        ("priority", "INTEGER", True, 0),
        ("credit_cost", "INTEGER", True, 0),
        ("request_checksum", "VARCHAR(64)", True, 0),
        ("state", "VARCHAR(32)", True, 0),
        ("attempts", "INTEGER", True, 0),
        ("next_retry_at", "DATETIME", False, 0),
        ("last_reason_code", "VARCHAR(40)", False, 0),
        ("receipt_id", "VARCHAR(64)", False, 0),
        ("created_at", "DATETIME", True, 0),
        ("updated_at", "DATETIME", True, 0),
    ),
    "data_credit_usage": (
        ("id", "VARCHAR(64)", True, 1),
        ("provider", "VARCHAR(128)", True, 0),
        ("credits", "INTEGER", True, 0),
        ("request_checksum", "VARCHAR(64)", True, 0),
        ("observed_at", "DATETIME", True, 0),
        ("created_at", "DATETIME", True, 0),
    ),
}

_INDEX_COLUMNS = {
    "ix_data_source_receipts_provider": ("provider",),
    "ix_data_source_receipts_symbol": ("symbol",),
    "ix_data_source_receipts_request_checksum": ("request_checksum",),
    "ix_data_source_receipts_received_at": ("received_at",),
    "ix_data_source_receipts_created_at": ("created_at",),
    "ix_data_bootstrap_tasks_provider": ("provider",),
    "ix_data_bootstrap_tasks_symbol": ("symbol",),
    "ix_data_bootstrap_tasks_priority": ("priority",),
    "ix_data_bootstrap_tasks_state": ("state",),
    "ix_data_bootstrap_tasks_next_retry_at": ("next_retry_at",),
    "ix_data_bootstrap_tasks_created_at": ("created_at",),
    "ix_data_credit_usage_provider": ("provider",),
    "ix_data_credit_usage_request_checksum": ("request_checksum",),
    "ix_data_credit_usage_observed_at": ("observed_at",),
    "ix_data_credit_usage_created_at": ("created_at",),
}

_UNIQUE_CONSTRAINTS = {
    "data_source_receipts": {},
    "data_bootstrap_tasks": {
        "uq_data_bootstrap_task_request": ("request_checksum",),
    },
    "data_credit_usage": {},
}

_FOREIGN_KEYS = {
    "data_source_receipts": set(),
    "data_bootstrap_tasks": {("receipt_id", "data_source_receipts", "id", "NO ACTION", "RESTRICT")},
    "data_credit_usage": set(),
}

_CHECK_NAMES = {
    "data_source_receipts": {"ck_data_source_receipt_row_count"},
    "data_bootstrap_tasks": {
        "ck_data_bootstrap_task_priority",
        "ck_data_bootstrap_task_credit_cost",
        "ck_data_bootstrap_task_attempts",
        "ck_data_bootstrap_task_state",
        "ck_data_bootstrap_task_reason",
        "ck_data_bootstrap_task_ready_receipt",
    },
    "data_credit_usage": {"ck_data_credit_usage_credits"},
}


def data_bootstrap_trigger_sql() -> dict[str, str]:
    return {
        f"trg_{table}_{operation.lower()}_immutable": (
            f"CREATE TRIGGER IF NOT EXISTS trg_{table}_{operation.lower()}_immutable "
            f"BEFORE {operation} ON {table} BEGIN "
            f"SELECT RAISE(ABORT, '{table} is immutable'); END"
        )
        for table in IMMUTABLE_TABLES
        for operation in ("UPDATE", "DELETE")
    }


def _unique_constraints(inspector: object, table: str) -> dict[str, tuple[str, ...]]:
    result: dict[str, tuple[str, ...]] = {}
    for row in inspector.get_unique_constraints(table):  # type: ignore[attr-defined]
        name = row["name"]
        if type(name) is not str:
            raise RuntimeError(f"data bootstrap schema mismatch: {table} constraints")
        result[name] = tuple(row["column_names"])
    return result


def assert_data_bootstrap_schema_v0023(
    connection: Connection,
    *,
    require_triggers: bool,
    check_data: bool = True,
) -> str:
    inspector = inspect(connection)
    present = TABLES.intersection(inspector.get_table_names())
    if not present:
        return "absent"
    if present != TABLES:
        raise RuntimeError("partial data bootstrap schema is unsupported")

    for table, expected_columns in _COLUMNS.items():
        actual_columns = tuple(
            (row[1], str(row[2]).upper(), bool(row[3]) or bool(row[5]), int(row[5]))
            for row in connection.exec_driver_sql(f"PRAGMA table_info('{table}')")
        )
        if actual_columns != expected_columns:
            raise RuntimeError(f"data bootstrap schema mismatch: {table} columns")
        foreign_keys = {
            (row[3], row[2], row[4], row[5], row[6])
            for row in connection.exec_driver_sql(f"PRAGMA foreign_key_list('{table}')")
        }
        if foreign_keys != _FOREIGN_KEYS[table]:
            raise RuntimeError(f"data bootstrap schema mismatch: {table} foreign keys")
        if _unique_constraints(inspector, table) != _UNIQUE_CONSTRAINTS[table]:
            raise RuntimeError(f"data bootstrap schema mismatch: {table} constraints")
        check_names = {row["name"] for row in inspector.get_check_constraints(table)}
        if check_names != _CHECK_NAMES[table]:
            raise RuntimeError(f"data bootstrap schema mismatch: {table} checks")

    actual_indexes = {
        row["name"]: tuple(row["column_names"])
        for table in TABLES
        for row in inspector.get_indexes(table)
        if not row["unique"]
    }
    if actual_indexes != _INDEX_COLUMNS:
        raise RuntimeError("data bootstrap schema mismatch: indexes")

    if require_triggers:
        expected = data_bootstrap_trigger_sql()
        actual = {
            row[0]
            for row in connection.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type='trigger'"
            )
            if row[0].startswith("trg_data_source_receipts_")
            or row[0].startswith("trg_data_credit_usage_")
        }
        if actual != set(expected):
            raise RuntimeError("data bootstrap schema mismatch: triggers")

    if check_data and any(
        connection.exec_driver_sql(f"PRAGMA foreign_key_check('{table}')").first() is not None
        for table in TABLES
    ):
        raise RuntimeError("data bootstrap foreign keys are invalid")
    return "current"


__all__ = [
    "IMMUTABLE_TABLES",
    "TABLES",
    "assert_data_bootstrap_schema_v0023",
    "data_bootstrap_trigger_sql",
]
