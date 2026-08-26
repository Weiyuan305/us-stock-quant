"""Add versioned decision readiness authority.

Revision ID: 20260826_0018
Revises: 20260824_0017
"""

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op
from us_stock_quant.infrastructure.personal_account_schema import immutable_trigger_sql

revision = "20260826_0018"
down_revision = "20260824_0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    tables = set(inspect(op.get_bind()).get_table_names())
    if "decision_readiness_assessments" not in tables:
        op.create_table(
        "decision_readiness_assessments",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("checksum", sa.String(64), nullable=False, unique=True),
        sa.Column("policy_version", sa.String(40), nullable=False),
        sa.Column("state", sa.String(24), nullable=False),
        sa.Column("capital_state", sa.String(32), nullable=False),
        sa.Column("reason_codes_json", sa.JSON(), nullable=False),
        sa.Column("missing_factor_groups_json", sa.JSON(), nullable=False),
        sa.Column("authority_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "state IN ('manual_actionable','research_only','unavailable')",
            name="ck_decision_readiness_state",
        ),
        sa.CheckConstraint("length(checksum) = 64", name="ck_decision_readiness_checksum"),
        )
    if "today_decision_readiness_links" not in tables:
        op.create_table(
        "today_decision_readiness_links",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "decision_id",
            sa.String(64),
            sa.ForeignKey("today_decisions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "assessment_id",
            sa.String(64),
            sa.ForeignKey("decision_readiness_assessments.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "decision_id",
            "assessment_id",
            name="uq_today_decision_readiness_link",
        ),
        )
        op.create_index(
            "ix_today_decision_readiness_created",
            "today_decision_readiness_links",
            ["decision_id", "created_at"],
        )
    for sql in immutable_trigger_sql(
        ("decision_readiness_assessments", "today_decision_readiness_links")
    ).values():
        op.execute(sql)


def downgrade() -> None:
    op.drop_index(
        "ix_today_decision_readiness_created",
        table_name="today_decision_readiness_links",
    )
    op.drop_table("today_decision_readiness_links")
    op.drop_table("decision_readiness_assessments")
