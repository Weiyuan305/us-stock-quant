"""Persist Agent attempts, candidate locks, and formal run results.

Revision ID: 20260818_0013
Revises: 20260818_0012
"""

import sqlalchemy as sa
from sqlalchemy import CheckConstraint, UniqueConstraint
from sqlalchemy.schema import CreateIndex, CreateTable

from alembic import op
from us_stock_quant.infrastructure.factor_research_runtime_schema_v0013 import (
    V0013_METADATA,
)
from us_stock_quant.infrastructure.factor_research_runtime_schema_v0013 import (
    assert_current_factor_research_runtime_schema_v0013 as _assert_current_schema,
)

revision = "20260818_0013"
down_revision = "20260818_0012"
branch_labels = None
depends_on = None

_IMMUTABLE_TABLES = (
    "factor_judge_attempt_failures",
    "agent_trial_attempts",
    "agent_trial_proposals",
    "agent_trial_attempt_completions",
    "autoquant_continuations",
    "autoquant_continuation_sessions",
    "autoquant_workspace_publications",
    "factor_development_evaluations",
    "factor_candidate_locks",
    "factor_candidate_lock_completions",
)
_RUN_COLUMNS = (
    "id",
    "mode",
    "question",
    "max_rounds",
    "include_trading_reports",
    "state",
    "current_node",
    "completed_rounds",
    "runtime_round_offset",
    "formal_state",
    "execution_owner_id",
    "execution_fence",
    "context_id",
    "campaign_id",
    "stop_reason",
    "error_json",
    "report_json",
    "formal_factor_version_ids_json",
    "formal_evaluation_ids_json",
    "formal_strategy_version_id",
    "created_at",
    "updated_at",
)

_EXISTING_IMMUTABLE_TABLES = (
    "factor_versions",
    "factor_evaluations",
    "factor_judge_attempts",
    "factor_judge_attempt_completions",
    "strategy_versions",
)
_AUDITED_TABLES = (
    *_IMMUTABLE_TABLES,
    *_EXISTING_IMMUTABLE_TABLES,
    "quant_research_runs",
    "runs",
)
_TRIGGER_AUDITED_TABLES = _AUDITED_TABLES
_RUNS_COLUMNS = (
    "id",
    "kind",
    "state",
    "progress",
    "result_id",
    "error_json",
    "completed_at",
    "created_at",
    "updated_at",
)

_ACTIVE_RUN_INSERT_TRIGGERS = {
    "trg_factor_judge_attempts_require_running": (
        "factor_judge_attempts",
        "NOT EXISTS (SELECT 1 FROM research_context_snapshots c "
        "JOIN quant_research_runs r ON r.id = c.run_id "
        "WHERE c.id = NEW.context_snapshot_id AND r.state = 'running')",
    ),
    "trg_factor_evaluations_require_running": (
        "factor_evaluations",
        "NOT EXISTS (SELECT 1 FROM research_context_snapshots c "
        "JOIN quant_research_runs r ON r.id = c.run_id "
        "WHERE c.id = NEW.context_snapshot_id AND r.state = 'running') "
        "OR EXISTS (SELECT 1 FROM factor_judge_attempt_failures f "
        "WHERE f.attempt_id = NEW.id)",
    ),
    "trg_factor_judge_completions_require_running": (
        "factor_judge_attempt_completions",
        "NOT EXISTS (SELECT 1 FROM factor_judge_attempts a "
        "JOIN research_context_snapshots c ON c.id = a.context_snapshot_id "
        "JOIN quant_research_runs r ON r.id = c.run_id "
        "WHERE a.id = NEW.attempt_id AND r.state = 'running') "
        "OR EXISTS (SELECT 1 FROM factor_judge_attempt_failures f "
        "WHERE f.attempt_id = NEW.attempt_id)",
    ),
    "trg_factor_judge_failures_require_open": (
        "factor_judge_attempt_failures",
        "EXISTS (SELECT 1 FROM factor_judge_attempt_completions c "
        "WHERE c.attempt_id = NEW.attempt_id)",
    ),
    "trg_factor_candidate_locks_require_running": (
        "factor_candidate_locks",
        "NOT EXISTS (SELECT 1 FROM quant_research_runs r "
        "WHERE r.id = NEW.run_id AND r.state = 'running')",
    ),
    "trg_autoquant_workspace_publications_require_running": (
        "autoquant_workspace_publications",
        "NOT EXISTS (SELECT 1 FROM autoquant_continuations c "
        "JOIN quant_research_runs r ON r.id = c.run_id "
        "WHERE c.id = NEW.continuation_id AND r.state = 'running')",
    ),
    "trg_factor_candidate_completions_require_running": (
        "factor_candidate_lock_completions",
        "NOT EXISTS (SELECT 1 FROM factor_candidate_locks l "
        "JOIN quant_research_runs r ON r.id = l.run_id "
        "WHERE l.id = NEW.lock_id AND r.state = 'running')",
    ),
    "trg_strategy_versions_require_running_creator": (
        "strategy_versions",
        "NEW.created_by_run_id IS NOT NULL AND NOT EXISTS "
        "(SELECT 1 FROM quant_research_runs r "
        "WHERE r.id = NEW.created_by_run_id AND r.state = 'running')",
    ),
}


def _install_immutable_triggers(table: str) -> None:
    for operation in ("UPDATE", "DELETE"):
        op.execute(
            sa.text(
                f"""
                CREATE TRIGGER IF NOT EXISTS trg_{table}_{operation.lower()}_immutable
                BEFORE {operation} ON {table}
                BEGIN
                    SELECT RAISE(ABORT, '{table} is immutable');
                END
                """
            )
        )


def _install_active_run_insert_triggers() -> None:
    for name, (table, predicate) in _ACTIVE_RUN_INSERT_TRIGGERS.items():
        op.execute(
            sa.text(
                f"""
                CREATE TRIGGER IF NOT EXISTS {name}
                BEFORE INSERT ON {table}
                WHEN {predicate}
                BEGIN
                    SELECT RAISE(ABORT, 'research run is not active');
                END
                """
            )
        )


def _normalize(value: object) -> str:
    return " ".join(str(value).replace('"', "").split()).lower()


def _canonical_table_ddl(value: object) -> tuple[str, ...]:
    normalized = _normalize(value)
    start = normalized.find("(")
    end = normalized.rfind(")")
    if start < 0 or end <= start or normalized[end + 1 :].strip():
        raise RuntimeError("factor research runtime current ORM parity failed for table SQL")
    body = normalized[start + 1 : end]
    clauses: list[str] = []
    clause_start = 0
    depth = 0
    in_string = False
    index = 0
    while index < len(body):
        character = body[index]
        if character == "'":
            if in_string and index + 1 < len(body) and body[index + 1] == "'":
                index += 2
                continue
            in_string = not in_string
        elif not in_string:
            if character == "(":
                depth += 1
            elif character == ")":
                depth -= 1
                if depth < 0:
                    raise RuntimeError(
                        "factor research runtime current ORM parity failed for table SQL"
                    )
            elif character == "," and depth == 0:
                clauses.append(body[clause_start:index].strip())
                clause_start = index + 1
        index += 1
    if in_string or depth != 0:
        raise RuntimeError("factor research runtime current ORM parity failed for table SQL")
    clauses.append(body[clause_start:].strip())
    if any(not clause for clause in clauses):
        raise RuntimeError("factor research runtime current ORM parity failed for table SQL")
    return tuple(sorted(clauses))


def _metadata_signature(table: sa.Table, dialect: sa.engine.Dialect) -> tuple[object, ...]:
    columns = tuple(
        (
            column.name,
            str(column.type.compile(dialect=dialect)).upper(),
            column.nullable,
            column.primary_key,
            None if column.server_default is None else _normalize(column.server_default.arg),
            None
            if column.computed is None
            else (
                _normalize(column.computed.sqltext),
                column.computed.persisted,
            ),
        )
        for column in table.columns
    )
    foreign_keys = {
        (
            tuple(element.parent.name for element in constraint.elements),
            constraint.referred_table.name,
            tuple(element.column.name for element in constraint.elements),
            (constraint.onupdate or "NO ACTION").upper(),
            (constraint.ondelete or "NO ACTION").upper(),
            (constraint.match or "NONE").upper(),
            constraint.deferrable,
            None if constraint.initially is None else constraint.initially.upper(),
        )
        for constraint in table.foreign_key_constraints
    }
    uniques = {
        (constraint.name, tuple(column.name for column in constraint.columns))
        for constraint in table.constraints
        if isinstance(constraint, UniqueConstraint)
    }
    checks = {
        (constraint.name, _normalize(constraint.sqltext))
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
    }
    indexes = {
        (
            index.name,
            tuple(column.name for column in index.columns),
            index.unique,
            _normalize(CreateIndex(index).compile(dialect=dialect)),
        )
        for index in table.indexes
    }
    primary_key = (
        table.primary_key.name,
        tuple(column.name for column in table.primary_key.columns),
    )
    return columns, primary_key, foreign_keys, uniques, checks, indexes


def _database_signature(
    inspector: sa.Inspector, table: str, dialect: sa.engine.Dialect
) -> tuple[object, ...]:
    primary_key = set(inspector.get_pk_constraint(table).get("constrained_columns") or ())
    columns = tuple(
        (
            column["name"],
            str(column["type"].compile(dialect=dialect)).upper(),
            column["nullable"],
            column["name"] in primary_key,
            None if column.get("default") is None else _normalize(column["default"]),
            None
            if column.get("computed") is None
            else (
                _normalize(column["computed"]["sqltext"]),
                column["computed"].get("persisted"),
            ),
        )
        for column in inspector.get_columns(table)
    )
    foreign_keys = {
        (
            tuple(item["constrained_columns"]),
            item["referred_table"],
            tuple(item["referred_columns"]),
            (item.get("options", {}).get("onupdate") or "NO ACTION").upper(),
            (item.get("options", {}).get("ondelete") or "NO ACTION").upper(),
            (item.get("options", {}).get("match") or "NONE").upper(),
            item.get("options", {}).get("deferrable"),
            None
            if item.get("options", {}).get("initially") is None
            else str(item["options"]["initially"]).upper(),
        )
        for item in inspector.get_foreign_keys(table)
    }
    uniques = {
        (item["name"], tuple(item["column_names"]))
        for item in inspector.get_unique_constraints(table)
    }
    checks = {
        (item["name"], _normalize(item["sqltext"]))
        for item in inspector.get_check_constraints(table)
    }
    index_sql = {
        name: _normalize(sql)
        for name, sql in inspector.bind.execute(
            sa.text(
                "SELECT name,sql FROM sqlite_master WHERE type='index' "
                "AND tbl_name=:table AND sql IS NOT NULL"
            ),
            {"table": table},
        ).all()
    }
    indexes = {
        (
            item["name"],
            tuple(item["column_names"]),
            bool(item["unique"]),
            index_sql[item["name"]],
        )
        for item in inspector.get_indexes(table)
    }
    pk = inspector.get_pk_constraint(table)
    primary_key_signature = (pk.get("name"), tuple(pk.get("constrained_columns") or ()))
    return columns, primary_key_signature, foreign_keys, uniques, checks, indexes


def _expected_trigger_sql(table: str, operation: str) -> str:
    return _normalize(
        f"""
        CREATE TRIGGER trg_{table}_{operation.lower()}_immutable
        BEFORE {operation} ON {table}
        BEGIN
            SELECT RAISE(ABORT, '{table} is immutable');
        END
        """
    )


def _expected_active_trigger_sql(name: str, table: str, predicate: str) -> str:
    return _normalize(
        f"""
        CREATE TRIGGER {name}
        BEFORE INSERT ON {table}
        WHEN {predicate}
        BEGIN
            SELECT RAISE(ABORT, 'research run is not active');
        END
        """
    )


def _expected_table(name: str) -> sa.Table:
    return V0013_METADATA.tables[name]


def _allowed_table_ddl(name: str, expected_sql: object) -> set[tuple[str, ...]]:
    canonical = _canonical_table_ddl(expected_sql)
    allowed = {canonical}
    if name == "quant_research_runs":
        unnamed = (
            "foreign key(formal_strategy_version_id) references strategy_versions (id) "
            "on delete restrict"
        )
        named = f"constraint fk_quant_research_run_formal_strategy {unnamed}"
        if unnamed in canonical:
            allowed.add(
                tuple(sorted(named if clause == unnamed else clause for clause in canonical))
            )
    return allowed


def _unused_local_assert_current_schema(
    bind: sa.engine.Connection,
    *,
    require_active_triggers: bool = True,
) -> None:
    inspector = sa.inspect(bind)
    if not set(_AUDITED_TABLES) <= set(inspector.get_table_names()):
        raise RuntimeError("factor research runtime current ORM parity failed")
    for name in _AUDITED_TABLES:
        expected = _expected_table(name)
        actual_signature = _database_signature(inspector, name, bind.dialect)
        expected_signature = _metadata_signature(expected, bind.dialect)
        for part, actual, wanted in zip(
            (
                "columns",
                "primary key",
                "foreign keys",
                "unique constraints",
                "checks",
                "indexes",
            ),
            actual_signature,
            expected_signature,
            strict=True,
        ):
            if actual != wanted:
                raise RuntimeError(
                    f"factor research runtime current ORM parity failed for {name} {part}"
                )
        actual_table_sql = bind.execute(
            sa.text("SELECT sql FROM sqlite_master WHERE type='table' AND name=:table"),
            {"table": name},
        ).scalar_one()
        expected_table_sql = CreateTable(expected).compile(dialect=bind.dialect)
        if _canonical_table_ddl(actual_table_sql) not in _allowed_table_ddl(
            name, expected_table_sql
        ):
            raise RuntimeError(
                f"factor research runtime current ORM parity failed for {name} table SQL"
            )
    trigger_rows = bind.execute(
        sa.text("SELECT tbl_name,name,sql FROM sqlite_master WHERE type='trigger'")
    ).all()
    audited_tables = set(_TRIGGER_AUDITED_TABLES)
    actual_triggers = {
        name: _normalize(sql) for table, name, sql in trigger_rows if table in audited_tables
    }
    expected_triggers = {}
    for table in (*_IMMUTABLE_TABLES, *_EXISTING_IMMUTABLE_TABLES):
        for operation in ("UPDATE", "DELETE"):
            name = f"trg_{table}_{operation.lower()}_immutable"
            expected_triggers[name] = _expected_trigger_sql(table, operation)
    with_active = dict(expected_triggers)
    for name, (table, predicate) in _ACTIVE_RUN_INSERT_TRIGGERS.items():
        with_active[name] = _expected_active_trigger_sql(name, table, predicate)
    allowed_trigger_sets = (
        (with_active,)
        if require_active_triggers
        else (
            expected_triggers,
            with_active,
        )
    )
    if actual_triggers not in allowed_trigger_sets:
        raise RuntimeError("factor research runtime current ORM parity failed for triggers")
    if bind.exec_driver_sql("PRAGMA foreign_key_check").first() is not None:
        raise RuntimeError("factor research runtime current ORM parity failed for foreign keys")


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "sqlite":
        raise RuntimeError("factor research runtime authority requires SQLite")
    inspector = sa.inspect(bind)
    existing = set(_IMMUTABLE_TABLES).intersection(inspector.get_table_names())
    formal_columns = {
        "formal_factor_version_ids_json",
        "formal_evaluation_ids_json",
        "formal_strategy_version_id",
    }
    run_columns = {item["name"] for item in inspector.get_columns("quant_research_runs")}
    if existing:
        if existing != set(_IMMUTABLE_TABLES) or not formal_columns <= run_columns:
            raise RuntimeError("partial factor research runtime authority is unsupported")
        _assert_current_schema(bind, require_active_triggers=False)
        _install_active_run_insert_triggers()
        _assert_current_schema(bind)
        return
    with op.batch_alter_table(
        "quant_research_runs",
        recreate="always",
        partial_reordering=(_RUN_COLUMNS,),
    ) as batch:
        batch.drop_constraint("ck_quant_research_run_state", type_="check")
        batch.add_column(sa.Column("formal_factor_version_ids_json", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("formal_evaluation_ids_json", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("formal_strategy_version_id", sa.String(64), nullable=True))
        batch.add_column(
            sa.Column("runtime_round_offset", sa.Integer(), nullable=False, server_default="0")
        )
        batch.add_column(
            sa.Column("formal_state", sa.String(32), nullable=False, server_default="pending")
        )
        batch.add_column(sa.Column("execution_owner_id", sa.String(64), nullable=True))
        batch.add_column(
            sa.Column("execution_fence", sa.Integer(), nullable=False, server_default="0")
        )
        batch.create_check_constraint(
            "ck_quant_research_run_state",
            "state IN ('queued', 'running', 'awaiting_approval', 'paused', "
            "'cancel_requested', 'stopped_early', 'succeeded', 'rejected', 'cancelled', 'failed')",
        )
        batch.create_check_constraint(
            "ck_quant_research_run_runtime_offset",
            "runtime_round_offset >= 0 AND runtime_round_offset <= max_rounds",
        )
        batch.create_check_constraint(
            "ck_quant_research_run_formal_state",
            "formal_state IN ('pending', 'agent_running', 'agent_completed', 'formalizing', "
            "'candidate_completed', 'strategy_compiled', 'completed')",
        )
        batch.create_check_constraint(
            "ck_quant_research_run_execution_fence",
            "execution_fence >= 0",
        )
        batch.create_foreign_key(
            "fk_quant_research_run_formal_strategy",
            "strategy_versions",
            ["formal_strategy_version_id"],
            ["id"],
            ondelete="RESTRICT",
        )
    with op.batch_alter_table("quant_research_runs", recreate="always") as batch:
        batch.alter_column("runtime_round_offset", server_default=None)
        batch.alter_column("formal_state", server_default=None)
        batch.alter_column("execution_fence", server_default=None)
    with op.batch_alter_table(
        "runs", recreate="always", partial_reordering=(_RUNS_COLUMNS,)
    ) as batch:
        batch.add_column(sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True))

    op.create_table(
        "factor_judge_attempt_failures",
        sa.Column("attempt_id", sa.String(64), primary_key=True),
        sa.Column("terminal_state", sa.String(16), nullable=False),
        sa.Column("safe_error_code", sa.String(64), nullable=False),
        sa.Column("failure_checksum", sa.String(64), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "terminal_state IN ('cancelled', 'failed')",
            name="ck_factor_judge_failure_terminal_state",
        ),
        sa.CheckConstraint(
            "safe_error_code IN ('run_cancelled', 'judge_panel_failed', "
            "'judge_execution_failed', 'judge_artifact_failed', "
            "'judge_serialization_failed')",
            name="ck_factor_judge_failure_safe_error",
        ),
        sa.UniqueConstraint("failure_checksum", name="uq_factor_judge_failure_checksum"),
        sa.ForeignKeyConstraint(["attempt_id"], ["factor_judge_attempts.id"], ondelete="RESTRICT"),
    )

    op.create_table(
        "agent_trial_attempts",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("run_id", sa.String(64), nullable=False),
        sa.Column("context_snapshot_id", sa.String(64), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("reservation_checksum", sa.String(64), nullable=False),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("sequence >= 1", name="ck_agent_trial_sequence"),
        sa.ForeignKeyConstraint(["run_id"], ["quant_research_runs.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["context_snapshot_id"], ["research_context_snapshots.id"], ondelete="RESTRICT"
        ),
        sa.UniqueConstraint("run_id", "sequence", name="uq_agent_trial_run_sequence"),
        sa.UniqueConstraint(
            "context_snapshot_id", "sequence", name="uq_agent_trial_context_sequence"
        ),
        sa.UniqueConstraint("reservation_checksum", name="uq_agent_trial_reservation_checksum"),
    )
    op.create_index("ix_agent_trial_attempts_run_id", "agent_trial_attempts", ["run_id"])
    op.create_index(
        "ix_agent_trial_attempts_context_snapshot_id",
        "agent_trial_attempts",
        ["context_snapshot_id"],
    )
    op.create_table(
        "agent_trial_proposals",
        sa.Column("attempt_id", sa.String(64), primary_key=True),
        sa.Column("proposal_json", sa.JSON(), nullable=False),
        sa.Column("proposal_checksum", sa.String(64), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["attempt_id"], ["agent_trial_attempts.id"], ondelete="RESTRICT"),
    )
    op.create_table(
        "agent_trial_attempt_completions",
        sa.Column("attempt_id", sa.String(64), primary_key=True),
        sa.Column("verdict", sa.String(16), nullable=False),
        sa.Column("safe_error_code", sa.String(64), nullable=True),
        sa.Column("evaluation_checksum", sa.String(64), nullable=False),
        sa.Column("completion_checksum", sa.String(64), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "verdict IN ('KEEP', 'REVERT', 'CRASH', 'INVALID', 'FAILED')",
            name="ck_agent_trial_completion_verdict",
        ),
        sa.ForeignKeyConstraint(["attempt_id"], ["agent_trial_attempts.id"], ondelete="RESTRICT"),
        sa.UniqueConstraint("completion_checksum", name="uq_agent_trial_completion_checksum"),
    )
    op.create_table(
        "autoquant_continuations",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("run_id", sa.String(64), nullable=False),
        sa.Column("context_snapshot_id", sa.String(64), nullable=False),
        sa.Column("round_offset", sa.Integer(), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("workspace_relative", sa.String(512), nullable=False),
        sa.Column("staging_relative", sa.String(512), nullable=False),
        sa.Column("boundary_checksum", sa.String(64), nullable=False),
        sa.Column("prepared_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("round_offset >= 0", name="ck_autoquant_continuation_offset"),
        sa.CheckConstraint("generation >= 1", name="ck_autoquant_continuation_generation"),
        sa.ForeignKeyConstraint(["run_id"], ["quant_research_runs.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["context_snapshot_id"], ["research_context_snapshots.id"], ondelete="RESTRICT"
        ),
        sa.UniqueConstraint("run_id", "round_offset", name="uq_autoquant_continuation_round"),
        sa.UniqueConstraint("boundary_checksum", name="uq_autoquant_continuation_checksum"),
    )
    op.create_index("ix_autoquant_continuations_run_id", "autoquant_continuations", ["run_id"])
    op.create_index(
        "ix_autoquant_continuations_context_snapshot_id",
        "autoquant_continuations",
        ["context_snapshot_id"],
    )
    op.create_table(
        "autoquant_continuation_sessions",
        sa.Column("continuation_id", sa.String(64), primary_key=True),
        sa.Column("session_id", sa.String(128), nullable=False),
        sa.Column("session_checksum", sa.String(64), nullable=False),
        sa.Column("bound_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["continuation_id"], ["autoquant_continuations.id"], ondelete="RESTRICT"
        ),
        sa.UniqueConstraint("session_id", name="uq_autoquant_continuation_session_id"),
        sa.UniqueConstraint("session_checksum", name="uq_autoquant_continuation_session_checksum"),
    )
    op.create_table(
        "autoquant_workspace_publications",
        sa.Column("continuation_id", sa.String(64), primary_key=True),
        sa.Column("canonical_relative", sa.String(512), nullable=False),
        sa.Column("staging_relative", sa.String(512), nullable=False),
        sa.Column("tree_checksum", sa.String(64), nullable=False),
        sa.Column("publication_checksum", sa.String(64), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["continuation_id"], ["autoquant_continuations.id"], ondelete="RESTRICT"
        ),
        sa.UniqueConstraint(
            "publication_checksum", name="uq_autoquant_workspace_publication_checksum"
        ),
    )
    op.create_table(
        "factor_development_evaluations",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("factor_version_id", sa.String(64), nullable=False),
        sa.Column("context_snapshot_id", sa.String(64), nullable=False),
        sa.Column("run_id", sa.String(64), nullable=False),
        sa.Column("agent_attempt_id", sa.String(64), nullable=True),
        sa.Column("protocol", sa.String(16), nullable=False),
        sa.Column("data_manifest_checksum", sa.String(64), nullable=False),
        sa.Column("metrics_json", sa.JSON(), nullable=False),
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("protocol = 'development'", name="ck_factor_development_protocol"),
        sa.ForeignKeyConstraint(["factor_version_id"], ["factor_versions.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["context_snapshot_id"], ["research_context_snapshots.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(["run_id"], ["quant_research_runs.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["agent_attempt_id"], ["agent_trial_attempts.id"], ondelete="RESTRICT"
        ),
        sa.UniqueConstraint(
            "agent_attempt_id",
            "factor_version_id",
            name="uq_factor_development_attempt_factor",
        ),
        sa.UniqueConstraint("checksum", name="uq_factor_development_checksum"),
    )
    for column in ("factor_version_id", "context_snapshot_id", "run_id", "agent_attempt_id"):
        op.create_index(
            f"ix_factor_development_evaluations_{column}",
            "factor_development_evaluations",
            [column],
        )
    op.create_index(
        "ix_factor_development_evaluations_created_at",
        "factor_development_evaluations",
        ["created_at"],
    )
    op.create_table(
        "factor_candidate_locks",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("run_id", sa.String(64), nullable=False),
        sa.Column("context_snapshot_id", sa.String(64), nullable=False),
        sa.Column("context_checksum", sa.String(64), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("proposal_checksum", sa.String(64), nullable=False),
        sa.Column("proposal_json", sa.JSON(), nullable=False),
        sa.Column("factor_version_ids_json", sa.JSON(), nullable=False),
        sa.Column("lock_checksum", sa.String(64), nullable=False),
        sa.Column("locked_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("generation >= 1", name="ck_factor_candidate_lock_generation"),
        sa.ForeignKeyConstraint(["run_id"], ["quant_research_runs.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["context_snapshot_id"], ["research_context_snapshots.id"], ondelete="RESTRICT"
        ),
        sa.UniqueConstraint("run_id", name="uq_factor_candidate_lock_run"),
        sa.UniqueConstraint("lock_checksum", name="uq_factor_candidate_lock_checksum"),
    )
    op.create_index("ix_factor_candidate_locks_run_id", "factor_candidate_locks", ["run_id"])
    op.create_index(
        "ix_factor_candidate_locks_context_snapshot_id",
        "factor_candidate_locks",
        ["context_snapshot_id"],
    )
    op.create_table(
        "factor_candidate_lock_completions",
        sa.Column("lock_id", sa.String(64), primary_key=True),
        sa.Column("evaluation_ids_json", sa.JSON(), nullable=False),
        sa.Column("completion_checksum", sa.String(64), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["lock_id"], ["factor_candidate_locks.id"], ondelete="RESTRICT"),
        sa.UniqueConstraint("completion_checksum", name="uq_factor_candidate_completion_checksum"),
    )
    for table in _IMMUTABLE_TABLES:
        _install_immutable_triggers(table)
    _install_active_run_insert_triggers()
    _assert_current_schema(bind)


def downgrade() -> None:
    for name in _ACTIVE_RUN_INSERT_TRIGGERS:
        op.execute(sa.text(f"DROP TRIGGER IF EXISTS {name}"))
    op.drop_table("autoquant_workspace_publications")
    op.drop_table("autoquant_continuation_sessions")
    op.drop_table("autoquant_continuations")
    op.drop_table("factor_candidate_lock_completions")
    op.drop_table("factor_candidate_locks")
    op.drop_table("factor_development_evaluations")
    op.drop_table("agent_trial_attempt_completions")
    op.drop_table("agent_trial_proposals")
    op.drop_table("agent_trial_attempts")
    op.drop_table("factor_judge_attempt_failures")
    with op.batch_alter_table(
        "quant_research_runs",
        recreate="always",
        partial_reordering=(_RUN_COLUMNS,),
    ) as batch:
        batch.drop_constraint("ck_quant_research_run_formal_state", type_="check")
        batch.drop_constraint("ck_quant_research_run_runtime_offset", type_="check")
        batch.drop_constraint("ck_quant_research_run_state", type_="check")
        batch.drop_constraint("ck_quant_research_run_execution_fence", type_="check")
        batch.drop_column("execution_fence")
        batch.drop_column("execution_owner_id")
        batch.drop_column("formal_strategy_version_id")
        batch.drop_column("formal_evaluation_ids_json")
        batch.drop_column("formal_factor_version_ids_json")
        batch.drop_column("formal_state")
        batch.drop_column("runtime_round_offset")
        batch.create_check_constraint(
            "ck_quant_research_run_state",
            "state IN ('queued', 'running', 'awaiting_approval', 'paused', "
            "'stopped_early', 'succeeded', 'rejected', 'cancelled', 'failed')",
        )
    with op.batch_alter_table(
        "runs", recreate="always", partial_reordering=(_RUNS_COLUMNS,)
    ) as batch:
        batch.drop_column("completed_at")
