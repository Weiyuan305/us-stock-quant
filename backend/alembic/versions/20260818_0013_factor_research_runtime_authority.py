"""Persist Agent attempts, candidate locks, and formal run results.

Revision ID: 20260818_0013
Revises: 20260818_0012
"""

from collections.abc import Iterator
from contextlib import contextmanager

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from alembic import op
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


@contextmanager
def _foreign_keys_disabled(bind: Connection) -> Iterator[Connection]:
    """Provide the transaction-free SQLite boundary required for parent rebuilds."""
    # SQLite applies ON DELETE actions while DROP TABLE rebuilds a referenced
    # parent.  The 0010 runtime intentionally has CASCADE children protected by
    # immutable DELETE triggers, so a normal Alembic batch either fails on the
    # trigger or destroys the evidence.  PRAGMA foreign_keys must be changed
    # outside a transaction; Alembic's autocommit block provides that boundary.
    if bind.in_transaction():
        bind.commit()
    with op.get_context().autocommit_block():
        active_bind = op.get_bind()
        active_bind.exec_driver_sql("PRAGMA foreign_keys=OFF")
        if int(active_bind.exec_driver_sql("PRAGMA foreign_keys").scalar_one()) != 0:
            raise RuntimeError("0013 parent rebuild requires disabled SQLite foreign keys")
        try:
            yield active_bind
            violation = active_bind.exec_driver_sql("PRAGMA foreign_key_check").first()
            if violation is not None:
                raise RuntimeError("0013 parent rebuild produced invalid foreign keys")
        finally:
            active_bind.exec_driver_sql("PRAGMA foreign_keys=ON")
        if int(active_bind.exec_driver_sql("PRAGMA foreign_keys").scalar_one()) != 1:
            raise RuntimeError("0013 parent rebuild did not restore SQLite foreign keys")


def _upgrade_legacy_run_tables(bind: Connection) -> None:
    """Rebuild parent tables without cascading away immutable child evidence."""
    with _foreign_keys_disabled(bind):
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
                "'cancel_requested', 'stopped_early', 'succeeded', 'rejected', "
                "'cancelled', 'failed')",
            )
            batch.create_check_constraint(
                "ck_quant_research_run_runtime_offset",
                "runtime_round_offset >= 0 AND runtime_round_offset <= max_rounds",
            )
            batch.create_check_constraint(
                "ck_quant_research_run_formal_state",
                "formal_state IN ('pending', 'agent_running', 'agent_completed', "
                "'formalizing', 'candidate_completed', 'strategy_compiled', 'completed')",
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


def _downgrade_legacy_run_tables(bind: Connection) -> None:
    """Remove 0013 run columns while preserving 0010 child evidence."""
    with _foreign_keys_disabled(bind):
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
    _upgrade_legacy_run_tables(bind)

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
    bind = op.get_bind()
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
    _downgrade_legacy_run_tables(bind)
