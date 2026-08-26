"""Add immutable personal account transaction ledger.

Revision ID: 20260826_0019
Revises: 20260826_0018
"""

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op
from us_stock_quant.infrastructure.personal_account_schema import immutable_trigger_sql

revision = "20260826_0019"
down_revision = "20260826_0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    tables = set(inspect(op.get_bind()).get_table_names())
    if "investment_accounts" not in tables:
        op.create_table(
        "investment_accounts",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column(
            "portfolio_id",
            sa.String(64),
            sa.ForeignKey("portfolios.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("portfolio_id", name="uq_investment_account_portfolio"),
        sa.CheckConstraint("currency = 'USD'", name="ck_investment_account_currency"),
        )
    if "account_transactions" not in tables:
        op.create_table(
        "account_transactions",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "account_id",
            sa.String(64),
            sa.ForeignKey("investment_accounts.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("type", sa.String(32), nullable=False),
        sa.Column("ticker", sa.String(16), nullable=True),
        sa.Column("quantity", sa.String(64), nullable=True),
        sa.Column("price", sa.String(64), nullable=True),
        sa.Column("amount", sa.String(64), nullable=True),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column(
            "reversal_of",
            sa.String(64),
            sa.ForeignKey("account_transactions.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("metadata_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("account_id", "sequence", name="uq_account_transaction_sequence"),
        sa.UniqueConstraint(
            "account_id", "idempotency_key", name="uq_account_transaction_idempotency"
        ),
        sa.CheckConstraint("sequence >= 1", name="ck_account_transaction_sequence"),
        sa.CheckConstraint("currency = 'USD'", name="ck_account_transaction_currency"),
        )
        op.create_index(
            "ix_account_transactions_account_occurred",
            "account_transactions",
            ["account_id", "occurred_at"],
        )
    if "transaction_imports" not in tables:
        op.create_table(
        "transaction_imports",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "account_id",
            sa.String(64),
            sa.ForeignKey("investment_accounts.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("source", sa.String(24), nullable=False),
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=False),
        sa.Column("transaction_ids_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("account_id", "checksum", name="uq_transaction_import_checksum"),
        sa.CheckConstraint("row_count >= 1", name="ck_transaction_import_row_count"),
        )
    if "account_daily_snapshots" not in tables:
        op.create_table(
        "account_daily_snapshots",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column(
            "account_id",
            sa.String(64),
            sa.ForeignKey("investment_accounts.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("session", sa.Date(), nullable=False),
        sa.Column("ledger_sequence", sa.Integer(), nullable=False),
        sa.Column("state_json", sa.JSON(), nullable=False),
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("checksum", name="uq_account_daily_snapshot_checksum"),
        )
    for sql in immutable_trigger_sql(
        ("account_transactions", "transaction_imports", "account_daily_snapshots")
    ).values():
        op.execute(sql)


def downgrade() -> None:
    op.drop_table("account_daily_snapshots")
    op.drop_table("transaction_imports")
    op.drop_index("ix_account_transactions_account_occurred", table_name="account_transactions")
    op.drop_table("account_transactions")
    op.drop_table("investment_accounts")
