"""Persist Agent attempts, candidate locks, and formal run results.

Revision ID: 20260818_0013
Revises: 20260818_0012
"""

import json

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from alembic import op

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
    "context_id",
    "campaign_id",
    "stop_reason",
    "error_json",
    "report_json",
    "created_at",
    "updated_at",
    "formal_factor_version_ids_json",
    "formal_evaluation_ids_json",
    "formal_strategy_version_id",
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


def _migrate_legacy_reports(bind: Connection) -> None:
    rows = bind.execute(
        sa.text("SELECT id, report_json FROM quant_research_runs WHERE report_json IS NOT NULL")
    ).mappings()
    for row in rows:
        raw = row["report_json"]
        try:
            value = json.loads(raw) if isinstance(raw, str) else raw
        except json.JSONDecodeError:
            raise RuntimeError("invalid legacy quantitative research report") from None
        if not isinstance(value, dict):
            raise RuntimeError("invalid legacy quantitative research report")
        if set(value) == {
            "conclusion",
            "factor_version_ids",
            "evaluation_ids",
            "strategy_version_id",
        }:
            continue
        if (
            set(value) != {"conclusion", "shadow_strategy_id"}
            or not isinstance(value["conclusion"], str)
            or (
                value["shadow_strategy_id"] is not None
                and not isinstance(value["shadow_strategy_id"], str)
            )
        ):
            raise RuntimeError("invalid legacy quantitative research report")
        migrated = {
            "conclusion": value["conclusion"],
            "factor_version_ids": [],
            "evaluation_ids": [],
            "strategy_version_id": None,
        }
        bind.execute(
            sa.text("UPDATE quant_research_runs SET report_json=:report WHERE id=:id"),
            {
                "id": row["id"],
                "report": json.dumps(
                    migrated,
                    ensure_ascii=False,
                    allow_nan=False,
                    separators=(",", ":"),
                    sort_keys=True,
                ),
            },
        )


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
        _migrate_legacy_reports(bind)
        for table in _IMMUTABLE_TABLES:
            _install_immutable_triggers(table)
        return
    with op.batch_alter_table(
        "quant_research_runs",
        recreate="always",
        partial_reordering=(_RUN_COLUMNS,),
    ) as batch:
        batch.add_column(sa.Column("formal_factor_version_ids_json", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("formal_evaluation_ids_json", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("formal_strategy_version_id", sa.String(64), nullable=True))
        batch.create_foreign_key(
            "fk_quant_research_run_formal_strategy",
            "strategy_versions",
            ["formal_strategy_version_id"],
            ["id"],
            ondelete="RESTRICT",
        )
    _migrate_legacy_reports(bind)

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
        batch.drop_column("formal_strategy_version_id")
        batch.drop_column("formal_evaluation_ids_json")
        batch.drop_column("formal_factor_version_ids_json")
