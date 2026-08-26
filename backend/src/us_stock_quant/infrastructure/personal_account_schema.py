from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import Connection, inspect, text

PERSONAL_ACCOUNT_TABLES = (
    "decision_readiness_assessments",
    "today_decision_readiness_links",
    "investment_accounts",
    "account_transactions",
    "transaction_imports",
    "account_daily_snapshots",
    "execution_profiles",
    "account_active_execution_profiles",
    "today_decision_execution_plans",
)

PERSONAL_ACCOUNT_TABLES_V0020 = PERSONAL_ACCOUNT_TABLES[:-1]

IMMUTABLE_PERSONAL_ACCOUNT_TABLES = (
    "decision_readiness_assessments",
    "today_decision_readiness_links",
    "account_transactions",
    "transaction_imports",
    "account_daily_snapshots",
    "execution_profiles",
    "today_decision_execution_plans",
)


def _trigger_name(table: str, operation: str) -> str:
    return f"trg_{table}_{operation.lower()}_immutable"


def immutable_trigger_sql(tables: Iterable[str]) -> dict[str, str]:
    return {
        _trigger_name(table, operation): (
            f"CREATE TRIGGER {_trigger_name(table, operation)} BEFORE {operation} ON {table} "
            f"BEGIN SELECT RAISE(ABORT, '{table} is immutable'); END"
        )
        for table in tables
        for operation in ("UPDATE", "DELETE")
    }


def install_personal_account_triggers(connection: Connection) -> None:
    tables = set(inspect(connection).get_table_names())
    present = tuple(table for table in IMMUTABLE_PERSONAL_ACCOUNT_TABLES if table in tables)
    for name in immutable_trigger_sql(present):
        connection.exec_driver_sql(f'DROP TRIGGER IF EXISTS "{name}"')
    for sql in immutable_trigger_sql(present).values():
        connection.exec_driver_sql(sql)


def assert_personal_account_schema(connection: Connection, *, require_triggers: bool) -> None:
    tables = set(inspect(connection).get_table_names())
    present = tables.intersection(PERSONAL_ACCOUNT_TABLES)
    supported = {frozenset(PERSONAL_ACCOUNT_TABLES_V0020), frozenset(PERSONAL_ACCOUNT_TABLES)}
    if present and frozenset(present) not in supported:
        raise RuntimeError("partial personal account schema is unsupported")
    if not present or not require_triggers:
        return
    triggers = {
        row[0]
        for row in connection.execute(
            text("SELECT name FROM sqlite_master WHERE type='trigger' ORDER BY name")
        )
    }
    expected = set(immutable_trigger_sql(IMMUTABLE_PERSONAL_ACCOUNT_TABLES))
    if not expected <= triggers:
        raise RuntimeError("personal account schema triggers are incomplete")
