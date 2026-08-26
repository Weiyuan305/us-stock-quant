"""Add immutable execution profile versions.

Revision ID: 20260826_0020
Revises: 20260826_0019
"""

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op
from us_stock_quant.infrastructure.personal_account_schema import immutable_trigger_sql

revision = "20260826_0020"
down_revision = "20260826_0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    tables = set(inspect(op.get_bind()).get_table_names())
    if "execution_profiles" not in tables:
        op.create_table(
        "execution_profiles",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "account_id",
            sa.String(64),
            sa.ForeignKey("investment_accounts.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("share_mode", sa.String(16), nullable=False),
        sa.Column("quantity_increment", sa.String(64), nullable=False),
        sa.Column("minimum_order_notional", sa.String(64), nullable=False),
        sa.Column("cash_buffer_ratio", sa.String(64), nullable=False),
        sa.Column("rebalance_band_ratio", sa.String(64), nullable=False),
        sa.Column("fee_fixed", sa.String(64), nullable=False),
        sa.Column("fee_rate", sa.String(64), nullable=False),
        sa.Column("allow_unsettled_sale_proceeds", sa.Boolean(), nullable=False),
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("account_id", "version", name="uq_execution_profile_version"),
        sa.UniqueConstraint("account_id", "checksum", name="uq_execution_profile_checksum"),
        sa.CheckConstraint("version >= 1", name="ck_execution_profile_version"),
        sa.CheckConstraint(
            "share_mode IN ('whole','fractional')", name="ck_execution_profile_share_mode"
        ),
        )
    if "account_active_execution_profiles" not in tables:
        op.create_table(
        "account_active_execution_profiles",
        sa.Column(
            "account_id",
            sa.String(64),
            sa.ForeignKey("investment_accounts.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "profile_id",
            sa.String(64),
            sa.ForeignKey("execution_profiles.id", ondelete="RESTRICT"),
            nullable=False,
            unique=True,
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
    for sql in immutable_trigger_sql(("execution_profiles",)).values():
        op.execute(sql)


def downgrade() -> None:
    op.drop_table("account_active_execution_profiles")
    op.drop_table("execution_profiles")
