from __future__ import annotations

from collections.abc import Mapping

from sqlalchemy import Connection, inspect, text

TABLES = frozenset(
    {
        "factor_discovery_batches",
        "factor_discovery_candidates",
        "factor_discovery_events",
    }
)

_COLUMNS: Mapping[str, tuple[str, ...]] = {
    "factor_discovery_batches": (
        "id",
        "template_id",
        "template_checksum",
        "context_snapshot_id",
        "candidate_spec_json",
        "candidate_spec_checksum",
        "data_checksum",
        "code_checksum",
        "judge_policy_checksum",
        "dependency_checksum",
        "environment_checksum",
        "preregistered_trial_count",
        "idempotency_key",
        "checksum",
        "created_at",
    ),
    "factor_discovery_candidates": (
        "id",
        "batch_id",
        "sequence",
        "template_candidate_id",
        "family",
        "factor_version_id",
        "recipe_checksum",
        "trial_attempt_id",
        "checksum",
        "created_at",
    ),
    "factor_discovery_events": (
        "id",
        "batch_id",
        "candidate_id",
        "sequence",
        "event_type",
        "from_state",
        "to_state",
        "payload_json",
        "previous_checksum",
        "checksum",
        "created_at",
    ),
}

_INDEXES: Mapping[str, Mapping[str, tuple[str, ...]]] = {
    "factor_discovery_batches": {
        "ix_factor_discovery_batches_template_id": ("template_id",),
        "ix_factor_discovery_batches_context_snapshot_id": ("context_snapshot_id",),
        "ix_factor_discovery_batches_created_at": ("created_at",),
    },
    "factor_discovery_candidates": {
        "ix_factor_discovery_candidates_batch_id": ("batch_id",),
        "ix_factor_discovery_candidates_family": ("family",),
        "ix_factor_discovery_candidates_factor_version_id": ("factor_version_id",),
        "ix_factor_discovery_candidates_trial_attempt_id": ("trial_attempt_id",),
    },
    "factor_discovery_events": {
        "ix_factor_discovery_events_batch_id": ("batch_id",),
        "ix_factor_discovery_events_candidate_id": ("candidate_id",),
        "ix_factor_discovery_events_event_type": ("event_type",),
        "ix_factor_discovery_events_created_at": ("created_at",),
    },
}


def _normalize(value: str) -> str:
    return (
        " ".join(value.lower().replace('"', "").split())
        .replace("if not exists ", "")
        .replace(" )", ")")
    )


def factor_discovery_trigger_sql() -> dict[str, str]:
    return {
        f"trg_{table}_{operation.lower()}_immutable": (
            f"CREATE TRIGGER IF NOT EXISTS trg_{table}_{operation.lower()}_immutable "
            f"BEFORE {operation} ON {table} BEGIN "
            f"SELECT RAISE(ABORT, '{table} is immutable'); END"
        )
        for table in sorted(TABLES)
        for operation in ("UPDATE", "DELETE")
    }


def install_factor_discovery_triggers_v0030(connection: Connection) -> None:
    if not TABLES <= set(inspect(connection).get_table_names()):
        return
    for sql in factor_discovery_trigger_sql().values():
        connection.execute(text(sql))


def assert_factor_discovery_schema_v0030(
    connection: Connection,
    *,
    require_triggers: bool,
) -> str:
    inspector = inspect(connection)
    present = TABLES.intersection(inspector.get_table_names())
    if not present:
        return "absent"
    if present != TABLES:
        raise RuntimeError("partial factor discovery authority is unsupported")
    for table, expected_columns in _COLUMNS.items():
        actual_columns = tuple(column["name"] for column in inspector.get_columns(table))
        if actual_columns != expected_columns:
            raise RuntimeError(f"factor discovery schema mismatch: {table} columns")
        actual_indexes = {
            str(index["name"]): tuple(index["column_names"])
            for index in inspector.get_indexes(table)
            if index.get("name") in _INDEXES[table]
        }
        if actual_indexes != dict(_INDEXES[table]):
            raise RuntimeError(f"factor discovery schema mismatch: {table} indexes")
    if require_triggers:
        expected = {name: _normalize(sql) for name, sql in factor_discovery_trigger_sql().items()}
        rows = connection.execute(
            text(
                "SELECT name, sql FROM sqlite_master WHERE type='trigger' "
                "AND tbl_name IN ('factor_discovery_batches', "
                "'factor_discovery_candidates', 'factor_discovery_events')"
            )
        ).tuples()
        actual = {name: _normalize(sql or "") for name, sql in rows}
        if actual != expected:
            raise RuntimeError("factor discovery schema mismatch: trigger set")
    return "current"


__all__ = [
    "TABLES",
    "assert_factor_discovery_schema_v0030",
    "factor_discovery_trigger_sql",
    "install_factor_discovery_triggers_v0030",
]
