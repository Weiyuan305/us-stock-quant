from __future__ import annotations

from collections.abc import Mapping

from sqlalchemy import Connection, inspect, text

TABLES = frozenset(
    {
        "factor_trial_families",
        "factor_lifecycle_jobs",
        "factor_lifecycle_events",
    }
)

_COLUMNS: Mapping[str, tuple[str, ...]] = {
    "factor_trial_families": (
        "id",
        "attempt_id",
        "family",
        "parent_factor_version_id",
        "semantic_checksum",
        "recorded_at",
    ),
    "factor_lifecycle_jobs": (
        "id",
        "run_id",
        "context_snapshot_id",
        "strategy_version_id",
        "input_checksum",
        "state",
        "attempt_count",
        "backtest_id",
        "backtest_trial_id",
        "safe_failure_code",
        "last_heartbeat_at",
        "checksum",
        "created_at",
        "updated_at",
    ),
    "factor_lifecycle_events": (
        "id",
        "job_id",
        "sequence",
        "event_type",
        "from_state",
        "to_state",
        "payload_json",
        "checksum",
        "created_at",
    ),
}

_INDEXES: Mapping[str, Mapping[str, tuple[str, ...]]] = {
    "factor_trial_families": {
        "ix_factor_trial_families_attempt_id": ("attempt_id",),
        "ix_factor_trial_families_family": ("family",),
    },
    "factor_lifecycle_jobs": {
        "ix_factor_lifecycle_jobs_run_id": ("run_id",),
        "ix_factor_lifecycle_jobs_context_snapshot_id": ("context_snapshot_id",),
        "ix_factor_lifecycle_jobs_strategy_version_id": ("strategy_version_id",),
        "ix_factor_lifecycle_jobs_state": ("state",),
    },
    "factor_lifecycle_events": {
        "ix_factor_lifecycle_events_job_id": ("job_id",),
        "ix_factor_lifecycle_events_event_type": ("event_type",),
        "ix_factor_lifecycle_events_created_at": ("created_at",),
    },
}


def _normalize(value: str) -> str:
    return (
        " ".join(value.lower().replace('"', "").split())
        .replace("if not exists ", "")
        .replace(" )", ")")
    )


def factor_lifecycle_trigger_sql() -> dict[str, str]:
    result = {
        f"trg_{table}_{operation.lower()}_immutable": (
            f"CREATE TRIGGER IF NOT EXISTS trg_{table}_{operation.lower()}_immutable "
            f"BEFORE {operation} ON {table} BEGIN "
            f"SELECT RAISE(ABORT, '{table} is immutable'); END"
        )
        for table in ("factor_trial_families", "factor_lifecycle_events")
        for operation in ("UPDATE", "DELETE")
    }
    result["trg_factor_lifecycle_jobs_delete_immutable"] = (
        "CREATE TRIGGER IF NOT EXISTS trg_factor_lifecycle_jobs_delete_immutable "
        "BEFORE DELETE ON factor_lifecycle_jobs BEGIN "
        "SELECT RAISE(ABORT, 'factor_lifecycle_jobs is immutable'); END"
    )
    result["trg_factor_lifecycle_jobs_update_transition"] = (
        "CREATE TRIGGER IF NOT EXISTS trg_factor_lifecycle_jobs_update_transition "
        "BEFORE UPDATE ON factor_lifecycle_jobs WHEN "
        "NEW.id IS NOT OLD.id OR NEW.run_id IS NOT OLD.run_id OR "
        "NEW.context_snapshot_id IS NOT OLD.context_snapshot_id OR "
        "NEW.strategy_version_id IS NOT OLD.strategy_version_id OR "
        "NEW.input_checksum IS NOT OLD.input_checksum OR NEW.created_at IS NOT OLD.created_at OR "
        "NEW.attempt_count < OLD.attempt_count OR NEW.updated_at < OLD.updated_at OR "
        "(NEW.state != OLD.state AND NOT ("
        "(OLD.state = 'pending_backtest' AND NEW.state = 'backtest_running') OR "
        "(OLD.state = 'backtest_running' AND NEW.state IN "
        "('pending_backtest', 'qualified_not_active', 'strategy_candidate', 'rejected', "
        "'inconclusive')) OR "
        "(OLD.state = 'qualified_not_active' AND NEW.state = 'retired') OR "
        "(OLD.state = 'strategy_candidate' AND NEW.state IN ('shadow', 'rejected')) OR "
        "(OLD.state = 'shadow' AND NEW.state IN ('active', 'suspended', 'retired')) OR "
        "(OLD.state = 'active' AND NEW.state IN ('degraded', 'suspended', 'retired')) OR "
        "(OLD.state = 'degraded' AND NEW.state IN ('active', 'suspended', 'retired')) OR "
        "(OLD.state = 'suspended' AND NEW.state IN ('active', 'retired')))) "
        "BEGIN SELECT RAISE(ABORT, 'factor lifecycle transition is invalid'); END"
    )
    return result


def install_factor_lifecycle_triggers_v0028(connection: Connection) -> None:
    tables = set(inspect(connection).get_table_names())
    if not TABLES <= tables:
        return
    for sql in factor_lifecycle_trigger_sql().values():
        connection.execute(text(sql))


def assert_factor_lifecycle_schema_v0028(
    connection: Connection,
    *,
    require_triggers: bool,
) -> str:
    inspector = inspect(connection)
    present = TABLES.intersection(inspector.get_table_names())
    if not present:
        return "absent"
    if present != TABLES:
        raise RuntimeError("partial factor lifecycle authority is unsupported")
    for table, expected_columns in _COLUMNS.items():
        actual_columns = tuple(column["name"] for column in inspector.get_columns(table))
        if actual_columns != expected_columns:
            raise RuntimeError(f"factor lifecycle schema mismatch: {table} columns")
        actual_indexes = {
            str(index["name"]): tuple(index["column_names"])
            for index in inspector.get_indexes(table)
            if index.get("name") in _INDEXES[table]
        }
        if actual_indexes != dict(_INDEXES[table]):
            raise RuntimeError(f"factor lifecycle schema mismatch: {table} indexes")
    if require_triggers:
        expected = {name: _normalize(sql) for name, sql in factor_lifecycle_trigger_sql().items()}
        rows = connection.execute(
            text(
                "SELECT name, sql FROM sqlite_master WHERE type='trigger' "
                "AND tbl_name IN ('factor_trial_families', 'factor_lifecycle_jobs', "
                "'factor_lifecycle_events')"
            )
        ).tuples()
        actual = {name: _normalize(sql or "") for name, sql in rows}
        if actual != expected:
            raise RuntimeError("factor lifecycle schema mismatch: trigger set")
    return "current"


__all__ = [
    "TABLES",
    "assert_factor_lifecycle_schema_v0028",
    "factor_lifecycle_trigger_sql",
    "install_factor_lifecycle_triggers_v0028",
]
