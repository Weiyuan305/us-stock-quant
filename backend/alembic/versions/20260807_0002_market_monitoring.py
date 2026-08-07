"""Add latest quote cache and append-only market alerts.

Revision ID: 20260807_0002
Revises: 20260806_0001
"""

import sqlalchemy as sa

from alembic import op
from us_stock_quant.infrastructure.database import install_market_alert_triggers

revision = "20260807_0002"
down_revision = "20260806_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("latest_quotes"):
        op.create_table(
            "latest_quotes",
            sa.Column("ticker", sa.String(length=16), nullable=False),
            sa.Column("price", sa.Float(), nullable=False),
            sa.Column("bid", sa.Float(), nullable=True),
            sa.Column("ask", sa.Float(), nullable=True),
            sa.Column("last_size", sa.Float(), nullable=True),
            sa.Column("market_timestamp", sa.DateTime(timezone=True), nullable=False),
            sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("provider", sa.String(length=40), nullable=False),
            sa.Column("feed", sa.String(length=40), nullable=False),
            sa.Column("latency_state", sa.String(length=16), nullable=False),
            sa.Column("market_session", sa.String(length=16), nullable=False),
            sa.PrimaryKeyConstraint("ticker"),
        )
        op.create_index("ix_latest_quotes_market_timestamp", "latest_quotes", ["market_timestamp"])
        op.create_index("ix_latest_quotes_provider", "latest_quotes", ["provider"])
    if not inspector.has_table("market_alerts"):
        op.create_table(
            "market_alerts",
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("ticker", sa.String(length=16), nullable=False),
            sa.Column("kind", sa.String(length=40), nullable=False),
            sa.Column("severity", sa.String(length=16), nullable=False),
            sa.Column("message", sa.Text(), nullable=False),
            sa.Column("threshold_json", sa.JSON(), nullable=False),
            sa.Column("quote_json", sa.JSON(), nullable=False),
            sa.Column("provider", sa.String(length=40), nullable=False),
            sa.Column("market_timestamp", sa.DateTime(timezone=True), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_market_alerts_ticker", "market_alerts", ["ticker"])
        op.create_index("ix_market_alerts_kind", "market_alerts", ["kind"])
        op.create_index("ix_market_alerts_created_at", "market_alerts", ["created_at"])
        op.create_index("ix_market_alerts_resolved_at", "market_alerts", ["resolved_at"])
    install_market_alert_triggers(bind)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_market_alerts_semantic_immutable")
    op.execute("DROP TRIGGER IF EXISTS trg_market_alerts_delete_immutable")
    op.drop_table("market_alerts")
    op.drop_table("latest_quotes")
