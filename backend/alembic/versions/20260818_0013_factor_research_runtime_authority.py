"""Persist Agent attempts, candidate locks, and formal run results.

Revision ID: 20260818_0013
Revises: 20260818_0012
"""

import sqlalchemy as sa
from sqlalchemy import CheckConstraint, UniqueConstraint

from alembic import op
from us_stock_quant.infrastructure.orm import Base

revision = "20260818_0013"
down_revision = "20260818_0012"
branch_labels = None
depends_on = None

_IMMUTABLE_TABLES = (
    "agent_trial_attempts",
    "agent_trial_proposals",
    "agent_trial_attempt_completions",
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

_AUDITED_TABLES = (*_IMMUTABLE_TABLES, "quant_research_runs", "runs")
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


def _normalize(value: object) -> str:
    return " ".join(str(value).replace('"', "").split()).lower()


def _metadata_signature(table: sa.Table, dialect: sa.engine.Dialect) -> tuple[object, ...]:
    columns = tuple(
        (
            column.name,
            str(column.type.compile(dialect=dialect)).upper(),
            column.nullable,
            column.primary_key,
        )
        for column in table.columns
    )
    foreign_keys = {
        (
            tuple(element.parent.name for element in constraint.elements),
            constraint.referred_table.name,
            tuple(element.column.name for element in constraint.elements),
            (constraint.ondelete or "NO ACTION").upper(),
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
        (index.name, tuple(column.name for column in index.columns), index.unique)
        for index in table.indexes
    }
    return columns, foreign_keys, uniques, checks, indexes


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
        )
        for column in inspector.get_columns(table)
    )
    foreign_keys = {
        (
            tuple(item["constrained_columns"]),
            item["referred_table"],
            tuple(item["referred_columns"]),
            (item.get("options", {}).get("ondelete") or "NO ACTION").upper(),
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
    indexes = {
        (item["name"], tuple(item["column_names"]), bool(item["unique"]))
        for item in inspector.get_indexes(table)
    }
    return columns, foreign_keys, uniques, checks, indexes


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


def _assert_current_schema(bind: sa.engine.Connection) -> None:
    inspector = sa.inspect(bind)
    if not set(_AUDITED_TABLES) <= set(inspector.get_table_names()):
        raise RuntimeError("factor research runtime current ORM parity failed")
    for name in _AUDITED_TABLES:
        expected = Base.metadata.tables[name]
        actual_signature = _database_signature(inspector, name, bind.dialect)
        expected_signature = _metadata_signature(expected, bind.dialect)
        for part, actual, wanted in zip(
            ("columns", "foreign keys", "unique constraints", "checks", "indexes"),
            actual_signature,
            expected_signature,
            strict=True,
        ):
            if actual != wanted:
                raise RuntimeError(
                    f"factor research runtime current ORM parity failed for {name} {part}"
                )
    trigger_rows = bind.execute(
        sa.text(
            "SELECT name, sql FROM sqlite_master WHERE type='trigger' "
            "AND name LIKE 'trg_%_immutable'"
        )
    ).all()
    actual_triggers = {name: _normalize(sql) for name, sql in trigger_rows}
    for table in _IMMUTABLE_TABLES:
        for operation in ("UPDATE", "DELETE"):
            name = f"trg_{table}_{operation.lower()}_immutable"
            if actual_triggers.get(name) != _expected_trigger_sql(table, operation):
                raise RuntimeError("factor research runtime current ORM parity failed")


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
    with op.batch_alter_table(
        "runs", recreate="always", partial_reordering=(_RUNS_COLUMNS,)
    ) as batch:
        batch.add_column(sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True))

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
    _assert_current_schema(bind)


def downgrade() -> None:
    op.drop_table("factor_candidate_lock_completions")
    op.drop_table("factor_candidate_locks")
    op.drop_table("factor_development_evaluations")
    op.drop_table("agent_trial_attempt_completions")
    op.drop_table("agent_trial_proposals")
    op.drop_table("agent_trial_attempts")
    with op.batch_alter_table(
        "quant_research_runs",
        recreate="always",
        partial_reordering=(_RUN_COLUMNS,),
    ) as batch:
        batch.drop_constraint("ck_quant_research_run_formal_state", type_="check")
        batch.drop_constraint("ck_quant_research_run_runtime_offset", type_="check")
        batch.drop_constraint("ck_quant_research_run_state", type_="check")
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
