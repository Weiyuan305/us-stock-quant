"""Add audited news event persistence.

Revision ID: 20260807_0003
Revises: 20260807_0002
"""

import sqlalchemy as sa

from alembic import op
from us_stock_quant.infrastructure.database import (
    install_immutable_triggers,
    install_news_triggers,
)

revision = "20260807_0003"
down_revision = "20260807_0002"
branch_labels = None
depends_on = None


def _missing(table_name: str) -> bool:
    return not sa.inspect(op.get_bind()).has_table(table_name)


def upgrade() -> None:
    if _missing("news_universe_snapshots"):
        op.create_table(
            "news_universe_snapshots",
            sa.Column("id", sa.String(length=64), nullable=False),
            sa.Column("screening_id", sa.String(length=64), nullable=True),
            sa.Column("market_snapshot_id", sa.String(length=64), nullable=True),
            sa.Column("mode", sa.String(length=8), nullable=False),
            sa.Column("source_state", sa.String(length=16), nullable=False),
            sa.Column("symbol_count", sa.Integer(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.CheckConstraint("mode IN ('demo', 'live')", name="ck_news_universe_mode"),
            sa.CheckConstraint(
                "source_state IN ('fresh', 'stale', 'blocked', 'partial')",
                name="ck_news_universe_source_state",
            ),
            sa.CheckConstraint("symbol_count >= 0", name="ck_news_universe_symbol_count"),
            sa.ForeignKeyConstraint(["screening_id"], ["screenings.id"], ondelete="RESTRICT"),
            sa.ForeignKeyConstraint(
                ["market_snapshot_id"], ["data_snapshots.id"], ondelete="RESTRICT"
            ),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(
            "ix_news_universe_snapshots_created_at",
            "news_universe_snapshots",
            ["created_at"],
        )

    if _missing("news_universe_symbols"):
        op.create_table(
            "news_universe_symbols",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("universe_id", sa.String(length=64), nullable=False),
            sa.Column("ticker", sa.String(length=16), nullable=False),
            sa.Column("name", sa.String(length=200), nullable=False),
            sa.Column("sector", sa.String(length=120), nullable=True),
            sa.Column("cik", sa.String(length=10), nullable=True),
            sa.Column("rank", sa.Integer(), nullable=True),
            sa.Column("is_top30", sa.Boolean(), nullable=False),
            sa.Column("is_holding", sa.Boolean(), nullable=False),
            sa.CheckConstraint("rank IS NULL OR rank >= 1", name="ck_news_universe_symbol_rank"),
            sa.ForeignKeyConstraint(
                ["universe_id"], ["news_universe_snapshots.id"], ondelete="RESTRICT"
            ),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("universe_id", "ticker", name="uq_news_universe_symbol"),
        )
        op.create_index(
            "ix_news_universe_symbols_universe_id", "news_universe_symbols", ["universe_id"]
        )
        op.create_index("ix_news_universe_symbols_ticker", "news_universe_symbols", ["ticker"])

    if _missing("news_source_items"):
        op.create_table(
            "news_source_items",
            sa.Column("id", sa.String(length=128), nullable=False),
            sa.Column("provider", sa.String(length=40), nullable=False),
            sa.Column("provider_item_id", sa.String(length=256), nullable=True),
            sa.Column("idempotency_key", sa.String(length=256), nullable=False),
            sa.Column("source_name", sa.String(length=160), nullable=False),
            sa.Column("canonical_url", sa.Text(), nullable=False),
            sa.Column("title", sa.Text(), nullable=False),
            sa.Column("excerpt", sa.Text(), nullable=True),
            sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("event_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("content_hash", sa.String(length=64), nullable=False),
            sa.Column("is_official", sa.Boolean(), nullable=False),
            sa.Column("metadata_json", sa.JSON(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("idempotency_key", name="uq_news_source_idempotency"),
        )
        op.create_index("ix_news_source_items_provider", "news_source_items", ["provider"])
        op.create_index("ix_news_source_items_published_at", "news_source_items", ["published_at"])

    if _missing("news_events"):
        op.create_table(
            "news_events",
            sa.Column("id", sa.String(length=128), nullable=False),
            sa.Column("cluster_id", sa.String(length=128), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.Column("title", sa.Text(), nullable=False),
            sa.Column("summary", sa.Text(), nullable=True),
            sa.Column("event_type", sa.String(length=32), nullable=False),
            sa.Column("importance", sa.String(length=24), nullable=False),
            sa.Column("importance_score", sa.Integer(), nullable=False),
            sa.Column("importance_reasons_json", sa.JSON(), nullable=False),
            sa.Column("official", sa.Boolean(), nullable=False),
            sa.Column("conflicting_sources", sa.Boolean(), nullable=False),
            sa.Column("low_confidence", sa.Boolean(), nullable=False),
            sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("event_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.CheckConstraint("version >= 1", name="ck_news_event_version"),
            sa.CheckConstraint(
                "event_type IN ('sec_filing', 'earnings', 'guidance', 'merger', "
                "'regulatory', 'product', 'management', 'macro', 'recall', 'market', 'other')",
                name="ck_news_event_type",
            ),
            sa.CheckConstraint(
                "importance IN ('critical', 'high', 'normal', 'low_confidence')",
                name="ck_news_event_importance",
            ),
            sa.CheckConstraint(
                "importance_score >= 0 AND importance_score <= 100",
                name="ck_news_event_importance_score",
            ),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("cluster_id", "version", name="uq_news_event_version"),
            sa.UniqueConstraint("id", "version", name="uq_news_event_id_version"),
        )
        op.create_index("ix_news_events_time", "news_events", ["created_at", "id"])
        op.create_index("ix_news_events_importance", "news_events", ["importance"])
        op.create_index("ix_news_events_event_type", "news_events", ["event_type"])
        op.create_index("ix_news_events_published_at", "news_events", ["published_at"])
        op.create_index("ix_news_events_event_at", "news_events", ["event_at"])

    if _missing("news_event_sources"):
        op.create_table(
            "news_event_sources",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("event_id", sa.String(length=128), nullable=False),
            sa.Column("source_item_id", sa.String(length=128), nullable=False),
            sa.ForeignKeyConstraint(["event_id"], ["news_events.id"], ondelete="RESTRICT"),
            sa.ForeignKeyConstraint(
                ["source_item_id"], ["news_source_items.id"], ondelete="RESTRICT"
            ),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("event_id", "source_item_id", name="uq_news_event_source"),
        )
        op.create_index("ix_news_event_sources_event_id", "news_event_sources", ["event_id"])
        op.create_index(
            "ix_news_event_sources_source_item_id",
            "news_event_sources",
            ["source_item_id"],
        )

    if _missing("news_event_symbols"):
        op.create_table(
            "news_event_symbols",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("event_id", sa.String(length=128), nullable=False),
            sa.Column("ticker", sa.String(length=16), nullable=False),
            sa.Column("confidence", sa.Float(), nullable=False),
            sa.Column("match_basis", sa.String(length=80), nullable=False),
            sa.Column("is_holding", sa.Boolean(), nullable=False),
            sa.Column("is_top30", sa.Boolean(), nullable=False),
            sa.CheckConstraint(
                "confidence >= 0 AND confidence <= 1",
                name="ck_news_event_symbol_confidence",
            ),
            sa.ForeignKeyConstraint(["event_id"], ["news_events.id"], ondelete="RESTRICT"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("event_id", "ticker", name="uq_news_event_symbol"),
        )
        op.create_index("ix_news_event_symbols_event_id", "news_event_symbols", ["event_id"])
        op.create_index(
            "ix_news_event_symbols_ticker_event",
            "news_event_symbols",
            ["ticker", "event_id"],
        )

    if _missing("news_ai_analyses"):
        op.create_table(
            "news_ai_analyses",
            sa.Column("id", sa.String(length=128), nullable=False),
            sa.Column("event_id", sa.String(length=128), nullable=False),
            sa.Column("event_version", sa.Integer(), nullable=False),
            sa.Column("prompt_version", sa.String(length=80), nullable=False),
            sa.Column("model", sa.String(length=160), nullable=False),
            sa.Column("state", sa.String(length=16), nullable=False),
            sa.Column("analysis_json", sa.JSON(), nullable=False),
            sa.Column("safe_error_json", sa.JSON(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.CheckConstraint("event_version >= 1", name="ck_news_ai_event_version"),
            sa.CheckConstraint("state IN ('succeeded', 'failed')", name="ck_news_ai_state"),
            sa.ForeignKeyConstraint(
                ["event_id", "event_version"],
                ["news_events.id", "news_events.version"],
                ondelete="RESTRICT",
                name="fk_news_ai_analysis_event_version",
            ),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint(
                "event_id",
                "event_version",
                "prompt_version",
                "model",
                name="uq_news_ai_analysis",
            ),
        )
        op.create_index("ix_news_ai_analyses_event_id", "news_ai_analyses", ["event_id"])
        op.create_index("ix_news_ai_analyses_created_at", "news_ai_analyses", ["created_at"])

    if _missing("news_event_reviews"):
        op.create_table(
            "news_event_reviews",
            sa.Column("id", sa.String(length=128), nullable=False),
            sa.Column("event_id", sa.String(length=128), nullable=False),
            sa.Column("review_kind", sa.String(length=80), nullable=False),
            sa.Column("before_json", sa.JSON(), nullable=False),
            sa.Column("after_json", sa.JSON(), nullable=False),
            sa.Column("reason", sa.Text(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["event_id"], ["news_events.id"], ondelete="RESTRICT"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_news_event_reviews_event_id", "news_event_reviews", ["event_id"])
        op.create_index("ix_news_event_reviews_created_at", "news_event_reviews", ["created_at"])

    if _missing("news_ingestion_runs"):
        op.create_table(
            "news_ingestion_runs",
            sa.Column("id", sa.String(length=128), nullable=False),
            sa.Column("generic_run_id", sa.String(length=64), nullable=True),
            sa.Column("phase", sa.String(length=16), nullable=False),
            sa.Column("mode", sa.String(length=8), nullable=False),
            sa.Column("slot", sa.String(length=80), nullable=False),
            sa.Column("scheduled_for", sa.DateTime(timezone=True), nullable=True),
            sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("status", sa.String(length=16), nullable=False),
            sa.Column("universe_id", sa.String(length=64), nullable=False),
            sa.Column("requested_providers_json", sa.JSON(), nullable=False),
            sa.Column("source_count", sa.Integer(), nullable=False),
            sa.Column("event_count", sa.Integer(), nullable=False),
            sa.Column("symbol_count", sa.Integer(), nullable=False),
            sa.Column("unmatched_count", sa.Integer(), nullable=False),
            sa.Column("report_id", sa.String(length=128), nullable=True),
            sa.Column("error_summary_json", sa.JSON(), nullable=True),
            sa.CheckConstraint("phase IN ('fixed', 'incremental')", name="ck_news_run_phase"),
            sa.CheckConstraint("mode IN ('demo', 'live')", name="ck_news_run_mode"),
            sa.CheckConstraint(
                "status IN ('running', 'succeeded', 'partial', 'failed', 'skipped')",
                name="ck_news_run_status",
            ),
            sa.CheckConstraint(
                "source_count >= 0 AND event_count >= 0 AND symbol_count >= 0 "
                "AND unmatched_count >= 0",
                name="ck_news_run_counts",
            ),
            sa.ForeignKeyConstraint(["generic_run_id"], ["runs.id"], ondelete="RESTRICT"),
            sa.ForeignKeyConstraint(
                ["universe_id"], ["news_universe_snapshots.id"], ondelete="RESTRICT"
            ),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_news_ingestion_runs_started_at", "news_ingestion_runs", ["started_at"])
        op.create_index("ix_news_ingestion_runs_status", "news_ingestion_runs", ["status"])
        op.create_index(
            "ix_news_ingestion_runs_universe_id", "news_ingestion_runs", ["universe_id"]
        )

    if _missing("news_provider_run_items"):
        op.create_table(
            "news_provider_run_items",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("run_id", sa.String(length=128), nullable=False),
            sa.Column("provider", sa.String(length=40), nullable=False),
            sa.Column("status", sa.String(length=24), nullable=False),
            sa.Column("requests_used", sa.Integer(), nullable=False),
            sa.Column("items_received", sa.Integer(), nullable=False),
            sa.Column("items_added", sa.Integer(), nullable=False),
            sa.Column("symbols_polled", sa.Integer(), nullable=False),
            sa.Column("symbols_pending", sa.Integer(), nullable=False),
            sa.Column("cursor_before", sa.Text(), nullable=True),
            sa.Column("cursor_after", sa.Text(), nullable=True),
            sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("retry_after", sa.DateTime(timezone=True), nullable=True),
            sa.Column("error_json", sa.JSON(), nullable=True),
            sa.CheckConstraint(
                "status IN ('succeeded', 'failed', 'skipped', 'unconfigured', 'unavailable', "
                "'rate_limited', 'degraded')",
                name="ck_news_provider_run_status",
            ),
            sa.CheckConstraint(
                "requests_used >= 0 AND items_received >= 0 AND items_added >= 0 "
                "AND symbols_polled >= 0 AND symbols_pending >= 0",
                name="ck_news_provider_run_counts",
            ),
            sa.ForeignKeyConstraint(["run_id"], ["news_ingestion_runs.id"], ondelete="RESTRICT"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("run_id", "provider", name="uq_news_provider_run"),
        )
        op.create_index("ix_news_provider_run_items_run_id", "news_provider_run_items", ["run_id"])

    if _missing("news_provider_cursors"):
        op.create_table(
            "news_provider_cursors",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("provider", sa.String(length=40), nullable=False),
            sa.Column("scope", sa.String(length=120), nullable=False),
            sa.Column("cursor", sa.Text(), nullable=True),
            sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("budget_date", sa.Date(), nullable=True),
            sa.Column("requests_used", sa.Integer(), nullable=False),
            sa.Column("consecutive_failures", sa.Integer(), nullable=False),
            sa.Column("circuit_open_until", sa.DateTime(timezone=True), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.CheckConstraint(
                "requests_used >= 0 AND consecutive_failures >= 0",
                name="ck_news_provider_cursor_counts",
            ),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("provider", "scope", name="uq_news_provider_cursor"),
        )
        op.create_index(
            "ix_news_provider_cursors_provider_scope",
            "news_provider_cursors",
            ["provider", "scope"],
        )

    if _missing("news_quarantine_items"):
        op.create_table(
            "news_quarantine_items",
            sa.Column("id", sa.String(length=128), nullable=False),
            sa.Column("run_id", sa.String(length=128), nullable=False),
            sa.Column("provider", sa.String(length=40), nullable=False),
            sa.Column("reason", sa.Text(), nullable=False),
            sa.Column("safe_payload_json", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["run_id"], ["news_ingestion_runs.id"], ondelete="RESTRICT"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_news_quarantine_items_run_id", "news_quarantine_items", ["run_id"])
        op.create_index("ix_news_quarantine_items_provider", "news_quarantine_items", ["provider"])
        op.create_index(
            "ix_news_quarantine_items_created_at", "news_quarantine_items", ["created_at"]
        )

    bind = op.get_bind()
    install_immutable_triggers(bind)
    install_news_triggers(bind)


def downgrade() -> None:
    for trigger in (
        "trg_news_ingestion_runs_update_transition",
        "trg_news_ingestion_runs_delete_immutable",
        "trg_news_provider_cursors_update_immutable",
        "trg_news_provider_cursors_delete_immutable",
    ):
        op.execute(f"DROP TRIGGER IF EXISTS {trigger}")
    for table in (
        "news_universe_snapshots",
        "news_universe_symbols",
        "news_source_items",
        "news_quarantine_items",
        "news_events",
        "news_event_sources",
        "news_event_symbols",
        "news_ai_analyses",
        "news_event_reviews",
        "news_provider_run_items",
    ):
        for operation in ("update", "delete"):
            op.execute(f"DROP TRIGGER IF EXISTS trg_{table}_{operation}_immutable")

    indexes = (
        ("ix_news_quarantine_items_created_at", "news_quarantine_items"),
        ("ix_news_quarantine_items_provider", "news_quarantine_items"),
        ("ix_news_quarantine_items_run_id", "news_quarantine_items"),
        ("ix_news_provider_cursors_provider_scope", "news_provider_cursors"),
        ("ix_news_provider_run_items_run_id", "news_provider_run_items"),
        ("ix_news_ingestion_runs_universe_id", "news_ingestion_runs"),
        ("ix_news_ingestion_runs_status", "news_ingestion_runs"),
        ("ix_news_ingestion_runs_started_at", "news_ingestion_runs"),
        ("ix_news_event_reviews_created_at", "news_event_reviews"),
        ("ix_news_event_reviews_event_id", "news_event_reviews"),
        ("ix_news_ai_analyses_created_at", "news_ai_analyses"),
        ("ix_news_ai_analyses_event_id", "news_ai_analyses"),
        ("ix_news_event_symbols_ticker_event", "news_event_symbols"),
        ("ix_news_event_symbols_event_id", "news_event_symbols"),
        ("ix_news_event_sources_source_item_id", "news_event_sources"),
        ("ix_news_event_sources_event_id", "news_event_sources"),
        ("ix_news_events_event_at", "news_events"),
        ("ix_news_events_published_at", "news_events"),
        ("ix_news_events_event_type", "news_events"),
        ("ix_news_events_importance", "news_events"),
        ("ix_news_events_time", "news_events"),
        ("ix_news_source_items_published_at", "news_source_items"),
        ("ix_news_source_items_provider", "news_source_items"),
        ("ix_news_universe_symbols_ticker", "news_universe_symbols"),
        ("ix_news_universe_symbols_universe_id", "news_universe_symbols"),
        ("ix_news_universe_snapshots_created_at", "news_universe_snapshots"),
    )
    existing_tables = set(sa.inspect(op.get_bind()).get_table_names())
    for index_name, table_name in indexes:
        if table_name in existing_tables:
            existing_indexes = {
                index["name"] for index in sa.inspect(op.get_bind()).get_indexes(table_name)
            }
            if index_name in existing_indexes:
                op.drop_index(index_name, table_name=table_name)

    for table_name in (
        "news_quarantine_items",
        "news_provider_run_items",
        "news_provider_cursors",
        "news_ingestion_runs",
        "news_event_reviews",
        "news_ai_analyses",
        "news_event_symbols",
        "news_event_sources",
        "news_events",
        "news_source_items",
        "news_universe_symbols",
        "news_universe_snapshots",
    ):
        if sa.inspect(op.get_bind()).has_table(table_name):
            op.drop_table(table_name)
