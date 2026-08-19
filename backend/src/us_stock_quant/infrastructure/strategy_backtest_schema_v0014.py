from __future__ import annotations

from collections.abc import Mapping

from sqlalchemy import Connection, inspect

TABLES = frozenset(
    {
        "strategy_backtest_trials",
        "strategy_backtest_trial_completions",
        "backtest_scenario_partitions",
    }
)

_COLUMNS: Mapping[str, tuple[tuple[str, str, bool, int], ...]] = {
    "strategy_backtest_trials": (
        ("sequence", "INTEGER", True, 1),
        ("id", "VARCHAR(64)", True, 0),
        ("run_id", "VARCHAR(64)", False, 0),
        ("strategy_version_id", "VARCHAR(64)", True, 0),
        ("formal_strategy_version_id", "VARCHAR(64)", True, 0),
        ("active_strategy_event_id", "VARCHAR(64)", True, 0),
        ("active_strategy_lock_version", "INTEGER", True, 0),
        ("context_snapshot_id", "VARCHAR(64)", True, 0),
        ("protocol", "VARCHAR(16)", True, 0),
        ("semantic_checksum", "VARCHAR(64)", True, 0),
        ("strategy_content_checksum", "VARCHAR(64)", True, 0),
        ("formal_strategy_content_checksum", "VARCHAR(64)", True, 0),
        ("context_checksum", "VARCHAR(64)", True, 0),
        ("input_checksum", "VARCHAR(64)", True, 0),
        ("evidence_checksum", "VARCHAR(64)", True, 0),
        ("formal_evidence_checksum", "VARCHAR(64)", True, 0),
        ("reservation_checksum", "VARCHAR(64)", True, 0),
        ("created_at", "DATETIME", True, 0),
    ),
    "strategy_backtest_trial_completions": (
        ("trial_id", "VARCHAR(64)", True, 1),
        ("status", "VARCHAR(16)", True, 0),
        ("reason_code", "VARCHAR(64)", False, 0),
        ("scenario_results_checksum", "VARCHAR(64)", True, 0),
        ("gates_checksum", "VARCHAR(64)", True, 0),
        ("strategy_content_checksum", "VARCHAR(64)", True, 0),
        ("context_checksum", "VARCHAR(64)", True, 0),
        ("input_checksum", "VARCHAR(64)", True, 0),
        ("evidence_checksum", "VARCHAR(64)", True, 0),
        ("formal_evidence_checksum", "VARCHAR(64)", True, 0),
        ("dsr_evidence_json", "JSON", True, 0),
        ("completion_checksum", "VARCHAR(64)", True, 0),
        ("completed_at", "DATETIME", True, 0),
    ),
    "backtest_scenario_partitions": (
        ("id", "VARCHAR(64)", True, 1),
        ("trial_id", "VARCHAR(64)", True, 0),
        ("scenario_id", "VARCHAR(64)", False, 0),
        ("scenario_code", "VARCHAR(32)", True, 0),
        ("partition", "VARCHAR(32)", True, 0),
        ("start_session", "DATE", True, 0),
        ("end_session", "DATE", True, 0),
        ("axis_json", "JSON", True, 0),
        ("axis_checksum", "VARCHAR(64)", True, 0),
        ("candidate_result_json", "JSON", True, 0),
        ("candidate_result_checksum", "VARCHAR(64)", True, 0),
        ("formal_result_json", "JSON", True, 0),
        ("formal_result_checksum", "VARCHAR(64)", True, 0),
        ("comparison_metrics_json", "JSON", True, 0),
        ("authority_json", "JSON", True, 0),
        ("artifact_manifest_json", "JSON", True, 0),
        ("checksum", "VARCHAR(64)", True, 0),
        ("created_at", "DATETIME", True, 0),
    ),
}

_INDEX_SQL = {
    "ix_strategy_backtest_trials_run_id": (
        "create index ix_strategy_backtest_trials_run_id on strategy_backtest_trials (run_id)"
    ),
    "ix_strategy_backtest_trials_strategy_version_id": (
        "create index ix_strategy_backtest_trials_strategy_version_id "
        "on strategy_backtest_trials (strategy_version_id)"
    ),
    "ix_strategy_backtest_trials_formal_strategy_version_id": (
        "create index ix_strategy_backtest_trials_formal_strategy_version_id "
        "on strategy_backtest_trials (formal_strategy_version_id)"
    ),
    "ix_strategy_backtest_trials_active_strategy_event_id": (
        "create index ix_strategy_backtest_trials_active_strategy_event_id "
        "on strategy_backtest_trials (active_strategy_event_id)"
    ),
    "ix_strategy_backtest_trials_context_snapshot_id": (
        "create index ix_strategy_backtest_trials_context_snapshot_id "
        "on strategy_backtest_trials (context_snapshot_id)"
    ),
    "ix_backtest_scenario_partitions_trial_id": (
        "create index ix_backtest_scenario_partitions_trial_id "
        "on backtest_scenario_partitions (trial_id)"
    ),
    "ix_backtest_scenario_partitions_scenario_id": (
        "create index ix_backtest_scenario_partitions_scenario_id "
        "on backtest_scenario_partitions (scenario_id)"
    ),
}

_TABLE_DDL = {
    "strategy_backtest_trials": """
        create table strategy_backtest_trials (
        sequence integer not null, id varchar(64) not null, run_id varchar(64),
        strategy_version_id varchar(64) not null,
        formal_strategy_version_id varchar(64) not null,
        active_strategy_event_id varchar(64) not null,
        active_strategy_lock_version integer not null,
        context_snapshot_id varchar(64) not null, protocol varchar(16) not null,
        semantic_checksum varchar(64) not null,
        strategy_content_checksum varchar(64) not null,
        formal_strategy_content_checksum varchar(64) not null,
        context_checksum varchar(64) not null, input_checksum varchar(64) not null,
        evidence_checksum varchar(64) not null,
        formal_evidence_checksum varchar(64) not null,
        reservation_checksum varchar(64) not null, created_at datetime not null,
        primary key (sequence), constraint uq_strategy_backtest_trial_id unique (id),
        constraint uq_strategy_backtest_trial_semantic unique (semantic_checksum),
        constraint ck_strategy_backtest_trial_sequence check (sequence >= 1),
        constraint ck_strategy_backtest_trial_protocol check (protocol = 'promotion'),
        foreign key(run_id) references quant_research_runs (id) on delete restrict,
        foreign key(strategy_version_id) references strategy_versions (id) on delete restrict,
        foreign key(formal_strategy_version_id)
        references strategy_versions (id) on delete restrict,
        foreign key(active_strategy_event_id)
        references strategy_version_events (id) on delete restrict,
        foreign key(context_snapshot_id)
        references research_context_snapshots (id) on delete restrict)
    """,
    "strategy_backtest_trial_completions": """
        create table strategy_backtest_trial_completions (
        trial_id varchar(64) not null, status varchar(16) not null,
        reason_code varchar(64), scenario_results_checksum varchar(64) not null,
        gates_checksum varchar(64) not null, strategy_content_checksum varchar(64) not null,
        context_checksum varchar(64) not null, input_checksum varchar(64) not null,
        evidence_checksum varchar(64) not null,
        formal_evidence_checksum varchar(64) not null, dsr_evidence_json json not null,
        completion_checksum varchar(64) not null, completed_at datetime not null,
        primary key (trial_id),
        constraint uq_strategy_backtest_trial_completion unique (completion_checksum),
        constraint ck_strategy_backtest_trial_completion_status
        check (status in ('completed', 'failed', 'unavailable', 'abandoned')),
        constraint ck_strategy_backtest_trial_completion_reason
        check (reason_code is null or reason_code in
        ('mandatory_scenario_unavailable', 'mandatory_metric_unavailable',
        'final_authority_changed', 'execution_failed', 'abandoned')),
        foreign key(trial_id) references strategy_backtest_trials (id) on delete restrict)
    """,
    "backtest_scenario_partitions": """
        create table backtest_scenario_partitions (
        id varchar(64) not null, trial_id varchar(64) not null, scenario_id varchar(64),
        scenario_code varchar(32) not null, partition varchar(32) not null,
        start_session date not null, end_session date not null, axis_json json not null,
        axis_checksum varchar(64) not null, candidate_result_json json not null,
        candidate_result_checksum varchar(64) not null, formal_result_json json not null,
        formal_result_checksum varchar(64) not null, comparison_metrics_json json not null,
        authority_json json not null, artifact_manifest_json json not null,
        checksum varchar(64) not null, created_at datetime not null, primary key (id),
        constraint uq_backtest_partition_identity unique (trial_id, scenario_code, partition),
        constraint uq_backtest_partition_checksum unique (checksum),
        constraint ck_backtest_partition_name check
        (partition = 'full' or partition = 'final_holdout' or partition like 'walk_forward_%'),
        constraint ck_backtest_partition_sessions check (start_session <= end_session),
        foreign key(trial_id) references strategy_backtest_trials (id) on delete restrict,
        foreign key(scenario_id) references backtest_scenarios (id) on delete restrict)
    """,
}

_FOREIGN_KEYS = {
    "strategy_backtest_trials": {
        ("run_id", "quant_research_runs", "id", "NO ACTION", "RESTRICT"),
        ("strategy_version_id", "strategy_versions", "id", "NO ACTION", "RESTRICT"),
        ("formal_strategy_version_id", "strategy_versions", "id", "NO ACTION", "RESTRICT"),
        ("active_strategy_event_id", "strategy_version_events", "id", "NO ACTION", "RESTRICT"),
        ("context_snapshot_id", "research_context_snapshots", "id", "NO ACTION", "RESTRICT"),
    },
    "strategy_backtest_trial_completions": {
        ("trial_id", "strategy_backtest_trials", "id", "NO ACTION", "RESTRICT"),
    },
    "backtest_scenario_partitions": {
        ("trial_id", "strategy_backtest_trials", "id", "NO ACTION", "RESTRICT"),
        ("scenario_id", "backtest_scenarios", "id", "NO ACTION", "RESTRICT"),
    },
}


def _normalized(value: str) -> str:
    return " ".join(value.lower().replace('"', "").split()).replace(" )", ")")


def strategy_backtest_trigger_sql() -> dict[str, str]:
    result: dict[str, str] = {}
    for table in TABLES:
        for operation in ("UPDATE", "DELETE"):
            name = f"trg_{table}_{operation.lower()}_immutable"
            result[name] = (
                f"CREATE TRIGGER IF NOT EXISTS {name} BEFORE {operation} ON {table} "
                f"BEGIN SELECT RAISE(ABORT, '{table} is immutable'); END"
            )
    for operation in ("UPDATE", "DELETE"):
        name = f"trg_backtests_{operation.lower()}_versioned_immutable"
        result[name] = (
            f"CREATE TRIGGER IF NOT EXISTS {name} BEFORE {operation} ON backtests "
            "WHEN OLD.strategy_version_id IS NOT NULL BEGIN "
            "SELECT RAISE(ABORT, 'versioned backtests are immutable'); END"
        )
        for table in ("backtest_equity", "backtest_trades"):
            name = f"trg_{table}_{operation.lower()}_versioned_immutable"
            result[name] = (
                f"CREATE TRIGGER IF NOT EXISTS {name} BEFORE {operation} ON {table} "
                "WHEN EXISTS (SELECT 1 FROM backtests b WHERE b.id = OLD.backtest_id "
                "AND b.strategy_version_id IS NOT NULL) BEGIN "
                f"SELECT RAISE(ABORT, 'versioned {table} is immutable'); END"
            )
    return result


def assert_strategy_backtest_schema_v0014(connection: Connection, *, require_triggers: bool) -> str:
    present = TABLES.intersection(inspect(connection).get_table_names())
    if not present:
        return "absent"
    if present != TABLES:
        raise RuntimeError("partial strategy backtest authority schema is unsupported")
    for table, expected in _COLUMNS.items():
        actual = tuple(
            (row[1], str(row[2]).upper(), bool(row[3]) or bool(row[5]), int(row[5]))
            for row in connection.exec_driver_sql(f"PRAGMA table_info('{table}')")
        )
        if actual != expected:
            raise RuntimeError(f"strategy backtest authority schema mismatch: {table} columns")
        ddl = _normalized(
            connection.exec_driver_sql(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).scalar_one()
        )
        if ddl != _normalized(_TABLE_DDL[table]):
            raise RuntimeError(f"strategy backtest authority schema mismatch: {table} DDL")
        foreign_keys = {
            (row[3], row[2], row[4], row[5], row[6])
            for row in connection.exec_driver_sql(f"PRAGMA foreign_key_list('{table}')")
        }
        if foreign_keys != _FOREIGN_KEYS[table]:
            raise RuntimeError(f"strategy backtest authority schema mismatch: {table} foreign keys")
    indexes = {
        row[0]: _normalized(row[1])
        for row in connection.exec_driver_sql(
            "SELECT name, sql FROM sqlite_master WHERE type='index' AND sql IS NOT NULL"
        )
        if row[0] in _INDEX_SQL
    }
    if indexes != _INDEX_SQL:
        raise RuntimeError("strategy backtest authority schema mismatch: indexes")
    if require_triggers:
        expected_triggers = strategy_backtest_trigger_sql()
        relevant_tables = TABLES | {"backtests", "backtest_equity", "backtest_trades"}
        trigger_rows = tuple(
            connection.exec_driver_sql(
                "SELECT name, sql, tbl_name FROM sqlite_master WHERE type='trigger'"
            )
        )
        names = {row[0] for row in trigger_rows if row[2] in relevant_tables}
        allowed_legacy = {
            "trg_backtests_insert_live_version",
            "trg_backtests_update_live_version",
        }
        if names != set(expected_triggers) | allowed_legacy:
            raise RuntimeError("strategy backtest authority schema mismatch: trigger set")
        actual = {
            row[0]: _normalized(row[1]) for row in trigger_rows if row[0] in expected_triggers
        }
        normalized_expected = {
            name: _normalized(sql.replace(" IF NOT EXISTS", ""))
            for name, sql in expected_triggers.items()
        }
        if actual != normalized_expected:
            raise RuntimeError("strategy backtest authority schema mismatch: triggers")
    return "current"


__all__ = [
    "TABLES",
    "assert_strategy_backtest_schema_v0014",
    "strategy_backtest_trigger_sql",
]
