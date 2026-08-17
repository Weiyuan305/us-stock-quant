"""Persist durable FactorJudge attempt reservations and completions.

Revision ID: 20260818_0012
Revises: 20260817_0011
"""

import sqlalchemy as sa

from alembic import op

revision = "20260818_0012"
down_revision = "20260817_0011"
branch_labels = None
depends_on = None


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


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "sqlite":
        raise RuntimeError("factor Judge authority requires SQLite")
    tables = {"factor_judge_attempts", "factor_judge_attempt_completions"}
    present = tables & set(sa.inspect(bind).get_table_names())
    if present and present != tables:
        raise RuntimeError("partial factor Judge authority schema")
    if present:
        expected_columns = {
            "factor_judge_attempts": {
                "id",
                "context_snapshot_id",
                "factor_version_id",
                "sequence",
                "idempotency_key",
                "panel_manifest_checksum",
                "panel_manifest_json",
                "panel_evidence_json",
                "panel_evidence_checksum",
                "factor_recipe_checksum",
                "factor_code_checksum",
                "judge_policy_version",
                "judge_policy_checksum",
                "context_checksum",
                "context_manifest_checksum",
                "existing_factors_json",
                "existing_factor_registry_checksum",
                "completed_trials_json",
                "completed_trial_registry_checksum",
                "authority_parent_checksum",
                "penalty_floor",
                "dispersion_floor",
                "reservation_checksum",
                "issued_at",
            },
            "factor_judge_attempt_completions": {
                "attempt_id",
                "evaluation_id",
                "evaluation_checksum",
                "observed_oos_sharpe",
                "metrics_checksum",
                "gates_checksum",
                "holdout_checksum",
                "factor_values_json",
                "factor_values_checksum",
                "completion_checksum",
                "completed_at",
            },
        }
        inspector = sa.inspect(bind)
        for table, columns in expected_columns.items():
            if {item["name"] for item in inspector.get_columns(table)} != columns:
                raise RuntimeError("unsupported factor Judge authority schema")
    else:
        _create_tables()
    _install_immutable_triggers("factor_judge_attempts")
    _install_immutable_triggers("factor_judge_attempt_completions")


def _create_tables() -> None:
    op.create_table(
        "factor_judge_attempts",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("context_snapshot_id", sa.String(length=64), nullable=False),
        sa.Column("factor_version_id", sa.String(length=64), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=64), nullable=False),
        sa.Column("panel_manifest_checksum", sa.String(length=64), nullable=False),
        sa.Column("panel_manifest_json", sa.JSON(), nullable=False),
        sa.Column("panel_evidence_json", sa.JSON(), nullable=False),
        sa.Column("panel_evidence_checksum", sa.String(length=64), nullable=False),
        sa.Column("factor_recipe_checksum", sa.String(length=64), nullable=False),
        sa.Column("factor_code_checksum", sa.String(length=64), nullable=False),
        sa.Column("judge_policy_version", sa.String(length=64), nullable=False),
        sa.Column("judge_policy_checksum", sa.String(length=64), nullable=False),
        sa.Column("context_checksum", sa.String(length=64), nullable=False),
        sa.Column("context_manifest_checksum", sa.String(length=64), nullable=False),
        sa.Column("existing_factors_json", sa.JSON(), nullable=False),
        sa.Column("existing_factor_registry_checksum", sa.String(length=64), nullable=False),
        sa.Column("completed_trials_json", sa.JSON(), nullable=False),
        sa.Column("completed_trial_registry_checksum", sa.String(length=64), nullable=False),
        sa.Column("authority_parent_checksum", sa.String(length=64), nullable=False),
        sa.Column("penalty_floor", sa.Float(), nullable=False),
        sa.Column("dispersion_floor", sa.Float(), nullable=False),
        sa.Column("reservation_checksum", sa.String(length=64), nullable=False),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("sequence >= 1", name="ck_factor_judge_attempt_sequence"),
        sa.CheckConstraint(
            "penalty_floor >= 0 AND dispersion_floor >= 0",
            name="ck_factor_judge_attempt_floors",
        ),
        sa.ForeignKeyConstraint(
            ["context_snapshot_id"], ["research_context_snapshots.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(["factor_version_id"], ["factor_versions.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "context_snapshot_id", "sequence", name="uq_factor_judge_attempt_sequence"
        ),
        sa.UniqueConstraint("idempotency_key", name="uq_factor_judge_attempt_idempotency"),
        sa.UniqueConstraint("reservation_checksum", name="uq_factor_judge_attempt_checksum"),
    )
    op.create_index(
        "ix_factor_judge_attempts_context_snapshot_id",
        "factor_judge_attempts",
        ["context_snapshot_id"],
    )
    op.create_index(
        "ix_factor_judge_attempts_factor_version_id",
        "factor_judge_attempts",
        ["factor_version_id"],
    )
    op.create_table(
        "factor_judge_attempt_completions",
        sa.Column("attempt_id", sa.String(length=64), nullable=False),
        sa.Column("evaluation_id", sa.String(length=64), nullable=False),
        sa.Column("evaluation_checksum", sa.String(length=64), nullable=False),
        sa.Column("observed_oos_sharpe", sa.Float(), nullable=True),
        sa.Column("metrics_checksum", sa.String(length=64), nullable=False),
        sa.Column("gates_checksum", sa.String(length=64), nullable=False),
        sa.Column("holdout_checksum", sa.String(length=64), nullable=False),
        sa.Column("factor_values_json", sa.JSON(), nullable=False),
        sa.Column("factor_values_checksum", sa.String(length=64), nullable=False),
        sa.Column("completion_checksum", sa.String(length=64), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["attempt_id"], ["factor_judge_attempts.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["evaluation_id"], ["factor_evaluations.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("attempt_id"),
        sa.UniqueConstraint("evaluation_id", name="uq_factor_judge_completion_evaluation"),
        sa.UniqueConstraint("completion_checksum", name="uq_factor_judge_completion_checksum"),
    )
    op.create_index(
        "ix_factor_judge_attempt_completions_evaluation_id",
        "factor_judge_attempt_completions",
        ["evaluation_id"],
    )


def downgrade() -> None:
    op.drop_table("factor_judge_attempt_completions")
    op.drop_table("factor_judge_attempts")
