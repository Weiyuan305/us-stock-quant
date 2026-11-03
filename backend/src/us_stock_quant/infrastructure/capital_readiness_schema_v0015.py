from __future__ import annotations

from collections.abc import Mapping

from sqlalchemy import Connection, inspect

TABLES = frozenset(
    {
        "qlib_validation_runs",
        "data_license_attestations",
        "execution_observations",
        "capital_readiness_assessments",
    }
)

_COLUMNS: Mapping[str, tuple[tuple[str, str, bool, int], ...]] = {
    "qlib_validation_runs": (
        ("id", "VARCHAR(64)", True, 1),
        ("strategy_version_id", "VARCHAR(64)", True, 0),
        ("context_snapshot_id", "VARCHAR(64)", True, 0),
        ("feature_family", "VARCHAR(32)", True, 0),
        ("request_checksum", "VARCHAR(64)", True, 0),
        ("status", "VARCHAR(16)", True, 0),
        ("reason_code", "VARCHAR(64)", False, 0),
        ("qlib_version", "VARCHAR(32)", False, 0),
        ("seed_count", "INTEGER", True, 0),
        ("result_json", "JSON", True, 0),
        ("artifact_manifest_json", "JSON", True, 0),
        ("result_checksum", "VARCHAR(64)", True, 0),
        ("created_at", "DATETIME", True, 0),
    ),
    "execution_observations": (
        ("id", "VARCHAR(64)", True, 1),
        ("strategy_version_id", "VARCHAR(64)", True, 0),
        ("signal_id", "VARCHAR(64)", True, 0),
        ("executed_at", "DATETIME", True, 0),
        ("shares", "FLOAT", True, 0),
        ("reference_price", "FLOAT", True, 0),
        ("fill_price", "FLOAT", True, 0),
        ("fees", "FLOAT", True, 0),
        ("source", "VARCHAR(24)", True, 0),
        ("checksum", "VARCHAR(64)", True, 0),
        ("created_at", "DATETIME", True, 0),
    ),
    "data_license_attestations": (
        ("id", "VARCHAR(64)", True, 1),
        ("provider", "VARCHAR(128)", True, 0),
        ("usage_scope", "VARCHAR(32)", True, 0),
        ("terms_url", "VARCHAR(2048)", True, 0),
        ("document_checksum", "VARCHAR(64)", True, 0),
        ("private_research_permitted", "BOOLEAN", True, 0),
        ("source", "VARCHAR(24)", True, 0),
        ("checksum", "VARCHAR(64)", True, 0),
        ("expires_at", "DATETIME", True, 0),
        ("created_at", "DATETIME", True, 0),
    ),
    "capital_readiness_assessments": (
        ("id", "VARCHAR(64)", True, 1),
        ("strategy_version_id", "VARCHAR(64)", True, 0),
        ("context_snapshot_id", "VARCHAR(64)", True, 0),
        ("qlib_run_id", "VARCHAR(64)", False, 0),
        ("policy_version", "VARCHAR(32)", True, 0),
        ("state", "VARCHAR(32)", True, 0),
        ("ready", "BOOLEAN", True, 0),
        ("inputs_json", "JSON", True, 0),
        ("gates_json", "JSON", True, 0),
        ("checksum", "VARCHAR(64)", True, 0),
        ("created_at", "DATETIME", True, 0),
    ),
}

_TABLE_DDL = {
    "qlib_validation_runs": """
        create table qlib_validation_runs (
        id varchar(64) not null, strategy_version_id varchar(64) not null,
        context_snapshot_id varchar(64) not null, feature_family varchar(32) not null,
        request_checksum varchar(64) not null, status varchar(16) not null,
        reason_code varchar(64), qlib_version varchar(32), seed_count integer not null,
        result_json json not null, artifact_manifest_json json not null,
        result_checksum varchar(64) not null, created_at datetime not null,
        primary key (id), constraint uq_qlib_validation_request unique (request_checksum),
        constraint uq_qlib_validation_result unique (result_checksum),
        constraint ck_qlib_validation_status
        check (status in ('completed', 'unavailable', 'failed')),
        constraint ck_qlib_validation_reason check
        (reason_code is null or reason_code in
        ('qlib_not_installed', 'qlib_worker_failed', 'qlib_worker_timeout',
        'qlib_result_invalid', 'authoritative_vwap_unavailable',
        'corporate_action_evidence_unavailable', 'insufficient_qlib_history')),
        constraint ck_qlib_validation_seed_count check (seed_count >= 0),
        foreign key(strategy_version_id) references strategy_versions (id) on delete restrict,
        foreign key(context_snapshot_id)
        references research_context_snapshots (id) on delete restrict)
    """,
    "execution_observations": """
        create table execution_observations (
        id varchar(64) not null, strategy_version_id varchar(64) not null,
        signal_id varchar(64) not null, executed_at datetime not null,
        shares float not null, reference_price float not null, fill_price float not null,
        fees float not null, source varchar(24) not null, checksum varchar(64) not null,
        created_at datetime not null, primary key (id),
        constraint uq_execution_observation_checksum unique (checksum),
        constraint ck_execution_observation_shares check (shares > 0),
        constraint ck_execution_observation_reference_price check (reference_price > 0),
        constraint ck_execution_observation_fill_price check (fill_price > 0),
        constraint ck_execution_observation_fees check (fees >= 0),
        constraint ck_execution_observation_source check (source = 'user_confirmed'),
        foreign key(strategy_version_id) references strategy_versions (id) on delete restrict,
        foreign key(signal_id) references signals (id) on delete restrict)
    """,
    "data_license_attestations": """
        create table data_license_attestations (
        id varchar(64) not null, provider varchar(128) not null,
        usage_scope varchar(32) not null, terms_url varchar(2048) not null,
        document_checksum varchar(64) not null,
        private_research_permitted boolean not null, source varchar(24) not null,
        checksum varchar(64) not null, expires_at datetime not null,
        created_at datetime not null, primary key (id),
        constraint uq_data_license_attestation_checksum unique (checksum),
        constraint ck_data_license_attestation_scope
        check (usage_scope = 'private_research'),
        constraint ck_data_license_attestation_source check (source = 'user_attested'),
        constraint ck_data_license_attestation_permitted
        check (private_research_permitted in (0, 1)),
        constraint ck_data_license_attestation_positive_claim
        check (private_research_permitted = 1),
        constraint ck_data_license_attestation_expiry check (expires_at > created_at))
    """,
    "capital_readiness_assessments": """
        create table capital_readiness_assessments (
        id varchar(64) not null, strategy_version_id varchar(64) not null,
        context_snapshot_id varchar(64) not null, qlib_run_id varchar(64),
        policy_version varchar(32) not null, state varchar(32) not null,
        ready boolean not null, inputs_json json not null, gates_json json not null,
        checksum varchar(64) not null, created_at datetime not null, primary key (id),
        constraint uq_capital_readiness_checksum unique (checksum),
        constraint ck_capital_readiness_state check
        (state in ('blocked', 'historically_qualified', 'shadow_observing',
        'capital_reference_ready')),
        constraint ck_capital_readiness_ready check (ready in (0, 1)),
        constraint ck_capital_readiness_policy
        check (policy_version = 'capital-reference-v1'),
        foreign key(strategy_version_id) references strategy_versions (id) on delete restrict,
        foreign key(context_snapshot_id)
        references research_context_snapshots (id) on delete restrict,
        foreign key(qlib_run_id) references qlib_validation_runs (id) on delete restrict)
    """,
}

_INDEX_SQL = {
    f"ix_{table}_{column}": f"create index ix_{table}_{column} on {table} ({column})"
    for table, columns in (
        ("qlib_validation_runs", ("strategy_version_id", "context_snapshot_id", "created_at")),
        ("execution_observations", ("strategy_version_id", "signal_id", "created_at")),
        ("data_license_attestations", ("provider", "expires_at", "created_at")),
        (
            "capital_readiness_assessments",
            ("strategy_version_id", "context_snapshot_id", "qlib_run_id", "created_at"),
        ),
    )
    for column in columns
}

_FOREIGN_KEYS = {
    "qlib_validation_runs": {
        ("strategy_version_id", "strategy_versions", "id", "NO ACTION", "RESTRICT"),
        (
            "context_snapshot_id",
            "research_context_snapshots",
            "id",
            "NO ACTION",
            "RESTRICT",
        ),
    },
    "execution_observations": {
        ("strategy_version_id", "strategy_versions", "id", "NO ACTION", "RESTRICT"),
        ("signal_id", "signals", "id", "NO ACTION", "RESTRICT"),
    },
    "data_license_attestations": set(),
    "capital_readiness_assessments": {
        ("strategy_version_id", "strategy_versions", "id", "NO ACTION", "RESTRICT"),
        (
            "context_snapshot_id",
            "research_context_snapshots",
            "id",
            "NO ACTION",
            "RESTRICT",
        ),
        ("qlib_run_id", "qlib_validation_runs", "id", "NO ACTION", "RESTRICT"),
    },
}


def _normalized(value: str) -> str:
    return " ".join(value.lower().replace('"', "").split()).replace(" )", ")")


def capital_readiness_trigger_sql() -> dict[str, str]:
    return {
        f"trg_{table}_{operation.lower()}_immutable": (
            f"CREATE TRIGGER IF NOT EXISTS trg_{table}_{operation.lower()}_immutable "
            f"BEFORE {operation} ON {table} BEGIN "
            f"SELECT RAISE(ABORT, '{table} is immutable'); END"
        )
        for table in TABLES
        for operation in ("UPDATE", "DELETE")
    }


def assert_capital_readiness_schema_v0015(
    connection: Connection,
    *,
    require_triggers: bool,
    check_data: bool = True,
) -> str:
    present = TABLES.intersection(inspect(connection).get_table_names())
    if not present:
        return "absent"
    if present != TABLES:
        raise RuntimeError("partial capital readiness authority schema is unsupported")
    for table, expected in _COLUMNS.items():
        actual = tuple(
            (row[1], str(row[2]).upper(), bool(row[3]) or bool(row[5]), int(row[5]))
            for row in connection.exec_driver_sql(f"PRAGMA table_info('{table}')")
        )
        if actual != expected:
            raise RuntimeError(f"capital readiness authority schema mismatch: {table} columns")
        ddl = _normalized(
            connection.exec_driver_sql(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).scalar_one()
        )
        if ddl != _normalized(_TABLE_DDL[table]):
            raise RuntimeError(f"capital readiness authority schema mismatch: {table} DDL")
        foreign_keys = {
            (row[3], row[2], row[4], row[5], row[6])
            for row in connection.exec_driver_sql(f"PRAGMA foreign_key_list('{table}')")
        }
        if foreign_keys != _FOREIGN_KEYS[table]:
            raise RuntimeError(f"capital readiness authority schema mismatch: {table} foreign keys")
    actual_indexes = {
        row[0]: _normalized(row[1])
        for row in connection.exec_driver_sql(
            "SELECT name, sql, tbl_name FROM sqlite_master WHERE type='index' AND sql IS NOT NULL"
        )
        if row[2] in TABLES
    }
    expected_indexes = {name: _normalized(sql) for name, sql in _INDEX_SQL.items()}
    if actual_indexes != expected_indexes:
        raise RuntimeError("capital readiness authority schema mismatch: indexes")
    if require_triggers:
        expected_triggers = capital_readiness_trigger_sql()
        rows = tuple(
            connection.exec_driver_sql(
                "SELECT name, sql, tbl_name FROM sqlite_master WHERE type='trigger'"
            )
        )
        relevant = {row[0] for row in rows if row[2] in TABLES}
        if relevant != set(expected_triggers):
            raise RuntimeError("capital readiness authority schema mismatch: trigger set")
        actual_triggers = {
            row[0]: _normalized(row[1]) for row in rows if row[0] in expected_triggers
        }
        normalized_expected = {
            name: _normalized(sql.replace(" IF NOT EXISTS", ""))
            for name, sql in expected_triggers.items()
        }
        if actual_triggers != normalized_expected:
            raise RuntimeError("capital readiness authority schema mismatch: triggers")
    if check_data and any(
        connection.exec_driver_sql(f"PRAGMA foreign_key_check('{table}')").first() is not None
        for table in TABLES
    ):
        raise RuntimeError("capital readiness authority foreign keys are invalid")
    return "current"


__all__ = [
    "TABLES",
    "assert_capital_readiness_schema_v0015",
    "capital_readiness_trigger_sql",
]
