"""Persist immutable data overlays for live portfolio holdings.

Revision ID: 20260814_0009
Revises: 20260813_0008
"""

import sqlalchemy as sa

from alembic import op
from us_stock_quant.infrastructure.database import install_immutable_triggers

revision = "20260814_0009"
down_revision = "20260813_0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    expected_tables = {
        "holding_instruments",
        "holding_data_snapshots",
        "holding_bars",
        "holding_fundamentals",
        "portfolio_holding_syncs",
        "holding_factor_snapshots",
    }
    existing_tables = expected_tables.intersection(sa.inspect(op.get_bind()).get_table_names())
    if existing_tables:
        if existing_tables != expected_tables:
            raise RuntimeError("partial holding overlay schema is unsupported")
        install_immutable_triggers(op.get_bind())
        return
    op.create_table(
        "holding_instruments",
        sa.Column("ticker", sa.String(length=16), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("exchange", sa.String(length=120), nullable=False),
        sa.Column("sector", sa.String(length=120), nullable=False),
        sa.Column("cik", sa.String(length=10), nullable=True),
        sa.Column("listing_state", sa.String(length=16), nullable=False),
        sa.Column("identity_source", sa.String(length=40), nullable=False),
        sa.Column("validated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "listing_state IN ('active', 'inactive', 'unknown')",
            name="ck_holding_instrument_listing_state",
        ),
        sa.PrimaryKeyConstraint("ticker"),
    )
    op.create_table(
        "holding_data_snapshots",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("ticker", sa.String(length=16), nullable=False),
        sa.Column("checksum", sa.String(length=64), nullable=False),
        sa.Column("first_session", sa.Date(), nullable=False),
        sa.Column("last_session", sa.Date(), nullable=False),
        sa.Column("sources_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.CheckConstraint(
            "first_session <= last_session", name="ck_holding_snapshot_session_order"
        ),
        sa.ForeignKeyConstraint(["ticker"], ["holding_instruments.ticker"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("ticker", "checksum", name="uq_holding_snapshot_ticker_checksum"),
    )
    op.create_index(
        "ix_holding_data_snapshots_ticker",
        "holding_data_snapshots",
        ["ticker"],
        unique=False,
    )
    op.create_index(
        "uq_holding_snapshot_active_ticker",
        "holding_data_snapshots",
        ["ticker"],
        unique=True,
        sqlite_where=sa.text("active = 1"),
    )
    op.create_table(
        "holding_bars",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("snapshot_id", sa.String(length=64), nullable=False),
        sa.Column("ticker", sa.String(length=16), nullable=False),
        sa.Column("session", sa.Date(), nullable=False),
        sa.Column("open", sa.Float(), nullable=False),
        sa.Column("high", sa.Float(), nullable=False),
        sa.Column("low", sa.Float(), nullable=False),
        sa.Column("close", sa.Float(), nullable=False),
        sa.Column("adjustment_factor", sa.Float(), nullable=False),
        sa.Column("adjusted_open", sa.Float(), nullable=False),
        sa.Column("adjusted_high", sa.Float(), nullable=False),
        sa.Column("adjusted_low", sa.Float(), nullable=False),
        sa.Column("adjusted_close", sa.Float(), nullable=False),
        sa.Column("volume", sa.Float(), nullable=False),
        sa.Column("source", sa.String(length=40), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "open > 0 AND high > 0 AND low > 0 AND close > 0 "
            "AND adjustment_factor > 0 AND adjusted_open > 0 "
            "AND adjusted_high > 0 AND adjusted_low > 0 AND adjusted_close > 0 "
            "AND volume >= 0",
            name="ck_holding_bar_values",
        ),
        sa.ForeignKeyConstraint(["snapshot_id"], ["holding_data_snapshots.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("snapshot_id", "ticker", "session", name="uq_holding_bar_session"),
    )
    op.create_index("ix_holding_bars_snapshot_id", "holding_bars", ["snapshot_id"])
    op.create_index("ix_holding_bars_ticker", "holding_bars", ["ticker"])
    op.create_table(
        "holding_fundamentals",
        sa.Column("snapshot_id", sa.String(length=64), nullable=False),
        sa.Column("ticker", sa.String(length=16), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("return_on_equity", sa.Float(), nullable=True),
        sa.Column("net_margin", sa.Float(), nullable=True),
        sa.Column("free_cash_flow_margin", sa.Float(), nullable=True),
        sa.Column("debt_to_equity", sa.Float(), nullable=True),
        sa.Column("earnings_yield", sa.Float(), nullable=True),
        sa.Column("free_cash_flow_yield", sa.Float(), nullable=True),
        sa.Column("factor_coverage", sa.Float(), nullable=False),
        sa.Column("provider", sa.String(length=40), nullable=False),
        sa.CheckConstraint(
            "factor_coverage >= 0 AND factor_coverage <= 1",
            name="ck_holding_fundamental_coverage",
        ),
        sa.ForeignKeyConstraint(["snapshot_id"], ["holding_data_snapshots.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("snapshot_id"),
    )
    op.create_index("ix_holding_fundamentals_ticker", "holding_fundamentals", ["ticker"])
    op.create_table(
        "portfolio_holding_syncs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("portfolio_id", sa.String(length=64), nullable=False),
        sa.Column("ticker", sa.String(length=16), nullable=False),
        sa.Column("run_id", sa.String(length=64), nullable=True),
        sa.Column("stage", sa.String(length=24), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("role_status_json", sa.JSON(), nullable=False),
        sa.Column("safe_error_json", sa.JSON(), nullable=True),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "stage IN ('validating', 'prices', 'fundamentals', 'news', 'decision', 'complete')",
            name="ck_portfolio_holding_sync_stage",
        ),
        sa.CheckConstraint(
            "state IN ('queued', 'running', 'ready', 'partial', 'failed')",
            name="ck_portfolio_holding_sync_state",
        ),
        sa.ForeignKeyConstraint(["portfolio_id"], ["portfolios.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("portfolio_id", "ticker", name="uq_portfolio_holding_sync"),
    )
    op.create_index(
        "ix_portfolio_holding_syncs_portfolio_id",
        "portfolio_holding_syncs",
        ["portfolio_id"],
    )
    op.create_index("ix_portfolio_holding_syncs_ticker", "portfolio_holding_syncs", ["ticker"])
    op.create_table(
        "holding_factor_snapshots",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("base_snapshot_id", sa.String(length=64), nullable=False),
        sa.Column("ticker", sa.String(length=16), nullable=False),
        sa.Column("holding_checksum", sa.String(length=64), nullable=False),
        sa.Column("evidence_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["base_snapshot_id"], ["data_snapshots.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["ticker"], ["holding_instruments.ticker"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "base_snapshot_id",
            "ticker",
            "holding_checksum",
            name="uq_holding_factor_evidence",
        ),
    )
    op.create_index(
        "ix_holding_factor_snapshots_base_snapshot_id",
        "holding_factor_snapshots",
        ["base_snapshot_id"],
    )
    op.create_index("ix_holding_factor_snapshots_ticker", "holding_factor_snapshots", ["ticker"])
    install_immutable_triggers(op.get_bind())


def downgrade() -> None:
    op.drop_index("ix_holding_factor_snapshots_ticker", table_name="holding_factor_snapshots")
    op.drop_index(
        "ix_holding_factor_snapshots_base_snapshot_id", table_name="holding_factor_snapshots"
    )
    op.drop_table("holding_factor_snapshots")
    op.drop_index("ix_portfolio_holding_syncs_ticker", table_name="portfolio_holding_syncs")
    op.drop_index("ix_portfolio_holding_syncs_portfolio_id", table_name="portfolio_holding_syncs")
    op.drop_table("portfolio_holding_syncs")
    op.drop_index("ix_holding_fundamentals_ticker", table_name="holding_fundamentals")
    op.drop_table("holding_fundamentals")
    op.drop_index("ix_holding_bars_ticker", table_name="holding_bars")
    op.drop_index("ix_holding_bars_snapshot_id", table_name="holding_bars")
    op.drop_table("holding_bars")
    op.drop_index("uq_holding_snapshot_active_ticker", table_name="holding_data_snapshots")
    op.drop_index("ix_holding_data_snapshots_ticker", table_name="holding_data_snapshots")
    op.drop_table("holding_data_snapshots")
    op.drop_table("holding_instruments")
