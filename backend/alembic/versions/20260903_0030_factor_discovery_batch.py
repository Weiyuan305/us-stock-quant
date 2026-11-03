"""Persist immutable factor-discovery batches and event chains.

Revision ID: 20260903_0030
Revises: 20260902_0029
"""

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op
from us_stock_quant.infrastructure.factor_discovery_schema_v0030 import (
    TABLES,
    assert_factor_discovery_schema_v0030,
    install_factor_discovery_triggers_v0030,
)


revision = "20260903_0030"
down_revision = "20260902_0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    present = TABLES.intersection(inspect(op.get_bind()).get_table_names())
    if present:
        if present != TABLES:
            raise RuntimeError("partial factor discovery authority is unsupported")
        install_factor_discovery_triggers_v0030(op.get_bind())
        assert_factor_discovery_schema_v0030(op.get_bind(), require_triggers=True)
        return
    op.create_table(
        "factor_discovery_batches",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("template_id", sa.String(length=96), nullable=False),
        sa.Column("template_checksum", sa.String(length=64), nullable=False),
        sa.Column(
            "context_snapshot_id",
            sa.String(length=64),
            sa.ForeignKey("research_context_snapshots.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("candidate_spec_json", sa.JSON(), nullable=False),
        sa.Column("candidate_spec_checksum", sa.String(length=64), nullable=False),
        sa.Column("data_checksum", sa.String(length=64), nullable=False),
        sa.Column("code_checksum", sa.String(length=64), nullable=False),
        sa.Column("judge_policy_checksum", sa.String(length=64), nullable=False),
        sa.Column("dependency_checksum", sa.String(length=64), nullable=False),
        sa.Column("environment_checksum", sa.String(length=64), nullable=False),
        sa.Column("preregistered_trial_count", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("checksum", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "idempotency_key", name="uq_factor_discovery_batch_idempotency"
        ),
        sa.UniqueConstraint("checksum", name="uq_factor_discovery_batch_checksum"),
        sa.CheckConstraint(
            "preregistered_trial_count = 10",
            name="ck_factor_discovery_batch_trial_count",
        ),
    )
    op.create_index(
        "ix_factor_discovery_batches_template_id",
        "factor_discovery_batches",
        ["template_id"],
    )
    op.create_index(
        "ix_factor_discovery_batches_context_snapshot_id",
        "factor_discovery_batches",
        ["context_snapshot_id"],
    )
    op.create_index(
        "ix_factor_discovery_batches_created_at",
        "factor_discovery_batches",
        ["created_at"],
    )
    op.create_table(
        "factor_discovery_candidates",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column(
            "batch_id",
            sa.String(length=64),
            sa.ForeignKey("factor_discovery_batches.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("template_candidate_id", sa.String(length=96), nullable=False),
        sa.Column("family", sa.String(length=80), nullable=False),
        sa.Column(
            "factor_version_id",
            sa.String(length=64),
            sa.ForeignKey("factor_versions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("recipe_checksum", sa.String(length=64), nullable=False),
        sa.Column(
            "trial_attempt_id",
            sa.String(length=64),
            sa.ForeignKey("agent_trial_attempts.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("checksum", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "batch_id", "sequence", name="uq_factor_discovery_candidate_sequence"
        ),
        sa.UniqueConstraint(
            "batch_id",
            "template_candidate_id",
            name="uq_factor_discovery_candidate_template",
        ),
        sa.UniqueConstraint(
            "trial_attempt_id", name="uq_factor_discovery_candidate_trial"
        ),
        sa.UniqueConstraint("checksum", name="uq_factor_discovery_candidate_checksum"),
        sa.CheckConstraint(
            "sequence >= 1 AND sequence <= 10",
            name="ck_factor_discovery_candidate_sequence",
        ),
    )
    for name, columns in (
        ("ix_factor_discovery_candidates_batch_id", ["batch_id"]),
        ("ix_factor_discovery_candidates_family", ["family"]),
        ("ix_factor_discovery_candidates_factor_version_id", ["factor_version_id"]),
        ("ix_factor_discovery_candidates_trial_attempt_id", ["trial_attempt_id"]),
    ):
        op.create_index(name, "factor_discovery_candidates", columns)
    op.create_table(
        "factor_discovery_events",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column(
            "batch_id",
            sa.String(length=64),
            sa.ForeignKey("factor_discovery_batches.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "candidate_id",
            sa.String(length=64),
            sa.ForeignKey("factor_discovery_candidates.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(length=48), nullable=False),
        sa.Column("from_state", sa.String(length=32), nullable=True),
        sa.Column("to_state", sa.String(length=32), nullable=False),
        sa.Column("payload_json", sa.JSON(), nullable=False),
        sa.Column("previous_checksum", sa.String(length=64), nullable=True),
        sa.Column("checksum", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "batch_id", "sequence", name="uq_factor_discovery_event_sequence"
        ),
        sa.UniqueConstraint("checksum", name="uq_factor_discovery_event_checksum"),
        sa.CheckConstraint("sequence >= 1", name="ck_factor_discovery_event_sequence"),
        sa.CheckConstraint(
            "event_type IN ('registered', 'development_running', "
            "'development_completed', 'judge_locked', 'qualified', 'rejected', "
            "'blocked', 'failed', 'blend_blocked', 'blend_created', "
            "'strategy_compiled', 'strategy_backtest_started', 'strategy_backtest_completed', "
            "'strategy_candidate_created')",
            name="ck_factor_discovery_event_type",
        ),
        sa.CheckConstraint(
            "from_state IS NULL OR from_state IN ('registered', 'development_running', "
            "'development_completed', 'judge_locked', 'qualified', 'rejected', "
            "'blocked', 'failed')",
            name="ck_factor_discovery_event_from_state",
        ),
        sa.CheckConstraint(
            "to_state IN ('registered', 'development_running', 'development_completed', "
            "'judge_locked', 'qualified', 'rejected', 'blocked', 'failed')",
            name="ck_factor_discovery_event_to_state",
        ),
    )
    for name, columns in (
        ("ix_factor_discovery_events_batch_id", ["batch_id"]),
        ("ix_factor_discovery_events_candidate_id", ["candidate_id"]),
        ("ix_factor_discovery_events_event_type", ["event_type"]),
        ("ix_factor_discovery_events_created_at", ["created_at"]),
    ):
        op.create_index(name, "factor_discovery_events", columns)
    install_factor_discovery_triggers_v0030(op.get_bind())


def downgrade() -> None:
    for table in (
        "factor_discovery_events",
        "factor_discovery_candidates",
        "factor_discovery_batches",
    ):
        op.drop_table(table)
