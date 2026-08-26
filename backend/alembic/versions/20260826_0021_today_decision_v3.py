"""Persist immutable account-aware Today execution plans.

Revision ID: 20260826_0021
Revises: 20260826_0020
"""

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op
from us_stock_quant.infrastructure.personal_account_schema import immutable_trigger_sql

revision = "20260826_0021"
down_revision = "20260826_0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    tables = set(inspect(op.get_bind()).get_table_names())
    if "today_decision_execution_plans" not in tables:
        op.create_table(
            "today_decision_execution_plans",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column(
                "decision_id",
                sa.String(64),
                sa.ForeignKey("today_decisions.id", ondelete="RESTRICT"),
                nullable=False,
            ),
            sa.Column(
                "readiness_assessment_id",
                sa.String(64),
                sa.ForeignKey("decision_readiness_assessments.id", ondelete="RESTRICT"),
                nullable=False,
            ),
            sa.Column(
                "account_id",
                sa.String(64),
                sa.ForeignKey("investment_accounts.id", ondelete="RESTRICT"),
                nullable=True,
            ),
            sa.Column(
                "account_snapshot_id",
                sa.String(64),
                sa.ForeignKey("account_daily_snapshots.id", ondelete="RESTRICT"),
                nullable=True,
            ),
            sa.Column(
                "execution_profile_id",
                sa.String(64),
                sa.ForeignKey("execution_profiles.id", ondelete="RESTRICT"),
                nullable=True,
            ),
            sa.Column(
                "price_snapshot_id",
                sa.String(64),
                sa.ForeignKey("data_snapshots.id", ondelete="RESTRICT"),
                nullable=False,
            ),
            sa.Column("recommendations_json", sa.JSON(), nullable=False),
            sa.Column("checksum", sa.String(64), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint("checksum", name="uq_today_execution_plan_checksum"),
            sa.CheckConstraint("length(checksum) = 64", name="ck_today_execution_plan_checksum"),
        )
        op.create_index(
            "ix_today_execution_plan_decision_created",
            "today_decision_execution_plans",
            ["decision_id", "created_at"],
        )
    for sql in immutable_trigger_sql(("today_decision_execution_plans",)).values():
        op.execute(sql)


def downgrade() -> None:
    op.drop_index(
        "ix_today_execution_plan_decision_created",
        table_name="today_decision_execution_plans",
    )
    op.drop_table("today_decision_execution_plans")
