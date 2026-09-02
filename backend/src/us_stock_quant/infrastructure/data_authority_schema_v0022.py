from __future__ import annotations

from collections.abc import Mapping

from sqlalchemy import Connection, inspect

TABLES = frozenset(
    {
        "data_usage_authorities",
        "data_authority_manifests",
        "data_authority_sources",
    }
)

_COLUMNS: Mapping[str, tuple[tuple[str, str, bool, int], ...]] = {
    "data_usage_authorities": (
        ("id", "VARCHAR(64)", True, 1),
        ("provider", "VARCHAR(128)", True, 0),
        ("dataset", "VARCHAR(128)", True, 0),
        ("license_attestation_id", "VARCHAR(64)", True, 0),
        ("permissions_json", "JSON", True, 0),
        ("checksum", "VARCHAR(64)", True, 0),
        ("created_at", "DATETIME", True, 0),
    ),
    "data_authority_manifests": (
        ("id", "VARCHAR(64)", True, 1),
        ("snapshot_id", "VARCHAR(64)", True, 0),
        ("purpose", "VARCHAR(32)", True, 0),
        ("as_of", "DATETIME", True, 0),
        ("universe_checksum", "VARCHAR(64)", True, 0),
        ("manifest_json", "JSON", True, 0),
        ("checksum", "VARCHAR(64)", True, 0),
        ("created_at", "DATETIME", True, 0),
    ),
    "data_authority_sources": (
        ("id", "VARCHAR(64)", True, 1),
        ("manifest_id", "VARCHAR(64)", True, 0),
        ("usage_authority_id", "VARCHAR(64)", True, 0),
        ("provider", "VARCHAR(128)", True, 0),
        ("dataset", "VARCHAR(128)", True, 0),
        ("source_json", "JSON", True, 0),
        ("checksum", "VARCHAR(64)", True, 0),
    ),
}

_FOREIGN_KEYS = {
    "data_usage_authorities": {
        (
            "license_attestation_id",
            "data_license_attestations",
            "id",
            "NO ACTION",
            "RESTRICT",
        )
    },
    "data_authority_manifests": {("snapshot_id", "data_snapshots", "id", "NO ACTION", "RESTRICT")},
    "data_authority_sources": {
        (
            "usage_authority_id",
            "data_usage_authorities",
            "id",
            "NO ACTION",
            "RESTRICT",
        ),
        (
            "manifest_id",
            "data_authority_manifests",
            "id",
            "NO ACTION",
            "RESTRICT",
        ),
    },
}

_INDEX_COLUMNS = {
    "ix_data_usage_authorities_provider": ("provider",),
    "ix_data_usage_authorities_dataset": ("dataset",),
    "ix_data_usage_authorities_created_at": ("created_at",),
    "ix_data_authority_manifests_snapshot_id": ("snapshot_id",),
    "ix_data_authority_manifests_as_of": ("as_of",),
    "ix_data_authority_manifests_created_at": ("created_at",),
    "ix_data_authority_sources_manifest_id": ("manifest_id",),
    "ix_data_authority_sources_provider": ("provider",),
}

_UNIQUE_CONSTRAINTS = {
    "data_usage_authorities": {
        "uq_data_usage_authority_checksum": ("checksum",),
        "uq_data_usage_authority_identity": (
            "provider",
            "dataset",
            "license_attestation_id",
            "checksum",
        ),
    },
    "data_authority_manifests": {
        "uq_data_authority_snapshot_purpose": ("snapshot_id", "purpose"),
        "uq_data_authority_manifest_checksum": ("checksum",),
    },
    "data_authority_sources": {
        "uq_data_authority_source": ("manifest_id", "provider", "dataset"),
    },
}


def _unique_constraints(inspector: object, table: str) -> dict[str, tuple[str, ...]]:
    rows = inspector.get_unique_constraints(table)  # type: ignore[attr-defined]
    result: dict[str, tuple[str, ...]] = {}
    for row in rows:
        columns = tuple(row["column_names"])
        name = row["name"]
        if name is None and table == "data_authority_sources":
            if columns == ("manifest_id", "provider", "dataset"):
                name = "uq_data_authority_source"
            elif columns == ("checksum",):
                name = "uq_data_authority_source_checksum"
        if type(name) is not str:
            raise RuntimeError(f"data authority schema mismatch: {table} constraints")
        result[name] = columns
    return result


def upgrade_legacy_data_authority_source_identity(connection: Connection) -> bool:
    """Remove the invalid global source-checksum uniqueness without losing evidence."""
    inspector = inspect(connection)
    if "data_authority_sources" not in inspector.get_table_names():
        return False
    constraints = _unique_constraints(inspector, "data_authority_sources")
    if constraints == _UNIQUE_CONSTRAINTS["data_authority_sources"]:
        return False
    legacy = {
        "uq_data_authority_source": ("manifest_id", "provider", "dataset"),
        "uq_data_authority_source_checksum": ("checksum",),
    }
    if constraints != legacy:
        raise RuntimeError("data authority schema mismatch: data_authority_sources constraints")

    for operation in ("update", "delete"):
        connection.exec_driver_sql(
            f"DROP TRIGGER IF EXISTS trg_data_authority_sources_{operation}_immutable"
        )
    connection.exec_driver_sql(
        """
        CREATE TABLE data_authority_sources_v0022 (
            id VARCHAR(64) NOT NULL PRIMARY KEY,
            manifest_id VARCHAR(64) NOT NULL,
            usage_authority_id VARCHAR(64) NOT NULL,
            provider VARCHAR(128) NOT NULL,
            dataset VARCHAR(128) NOT NULL,
            source_json JSON NOT NULL,
            checksum VARCHAR(64) NOT NULL,
            CONSTRAINT uq_data_authority_source
                UNIQUE (manifest_id, provider, dataset),
            FOREIGN KEY(manifest_id) REFERENCES data_authority_manifests (id)
                ON DELETE RESTRICT,
            FOREIGN KEY(usage_authority_id) REFERENCES data_usage_authorities (id)
                ON DELETE RESTRICT
        )
        """
    )
    connection.exec_driver_sql(
        """
        INSERT INTO data_authority_sources_v0022
            (id, manifest_id, usage_authority_id, provider, dataset, source_json, checksum)
        SELECT id, manifest_id, usage_authority_id, provider, dataset, source_json, checksum
        FROM data_authority_sources
        """
    )
    connection.exec_driver_sql("DROP TABLE data_authority_sources")
    connection.exec_driver_sql(
        "ALTER TABLE data_authority_sources_v0022 RENAME TO data_authority_sources"
    )
    connection.exec_driver_sql(
        "CREATE INDEX ix_data_authority_sources_manifest_id ON data_authority_sources (manifest_id)"
    )
    connection.exec_driver_sql(
        "CREATE INDEX ix_data_authority_sources_provider ON data_authority_sources (provider)"
    )
    return True


def data_authority_trigger_sql() -> dict[str, str]:
    return {
        f"trg_{table}_{operation.lower()}_immutable": (
            f"CREATE TRIGGER IF NOT EXISTS trg_{table}_{operation.lower()}_immutable "
            f"BEFORE {operation} ON {table} BEGIN "
            f"SELECT RAISE(ABORT, '{table} is immutable'); END"
        )
        for table in TABLES
        for operation in ("UPDATE", "DELETE")
    }


def assert_data_authority_schema_v0022(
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
        raise RuntimeError("partial data authority schema is unsupported")

    for table, expected_columns in _COLUMNS.items():
        actual_columns = tuple(
            (row[1], str(row[2]).upper(), bool(row[3]) or bool(row[5]), int(row[5]))
            for row in connection.exec_driver_sql(f"PRAGMA table_info('{table}')")
        )
        if actual_columns != expected_columns:
            raise RuntimeError(f"data authority schema mismatch: {table} columns")
        foreign_keys = {
            (row[3], row[2], row[4], row[5], row[6])
            for row in connection.exec_driver_sql(f"PRAGMA foreign_key_list('{table}')")
        }
        if foreign_keys != _FOREIGN_KEYS[table]:
            raise RuntimeError(f"data authority schema mismatch: {table} foreign keys")
        unique_constraints = _unique_constraints(inspector, table)
        if unique_constraints != _UNIQUE_CONSTRAINTS[table]:
            raise RuntimeError(f"data authority schema mismatch: {table} constraints")

    actual_indexes = {
        row["name"]: tuple(row["column_names"])
        for table in TABLES
        for row in inspector.get_indexes(table)
        if not row["unique"]
    }
    if actual_indexes != _INDEX_COLUMNS:
        raise RuntimeError("data authority schema mismatch: indexes")

    if require_triggers:
        expected_triggers = data_authority_trigger_sql()
        actual_triggers = {
            row[0]
            for row in connection.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type='trigger'"
            )
            if row[0].startswith("trg_data_authority_")
            or row[0].startswith("trg_data_usage_authorities_")
        }
        if actual_triggers != set(expected_triggers):
            raise RuntimeError("data authority schema mismatch: triggers")

    if check_data and any(
        connection.exec_driver_sql(f"PRAGMA foreign_key_check('{table}')").first() is not None
        for table in TABLES
    ):
        raise RuntimeError("data authority foreign keys are invalid")
    return "current"


__all__ = [
    "TABLES",
    "upgrade_legacy_data_authority_source_identity",
    "assert_data_authority_schema_v0022",
    "data_authority_trigger_sql",
]
