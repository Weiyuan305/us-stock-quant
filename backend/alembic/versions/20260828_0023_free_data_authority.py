"""Persist resumable free data-authority bootstrap evidence.

Revision ID: 20260828_0023
Revises: 20260827_0022
"""

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op
from us_stock_quant.infrastructure.data_bootstrap_schema_v0023 import (
    TABLES,
    assert_data_bootstrap_schema_v0023,
    data_bootstrap_trigger_sql,
)

revision = "20260828_0023"
down_revision = "20260827_0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "sqlite":
        raise RuntimeError("data bootstrap requires SQLite")
    present = TABLES.intersection(inspect(bind).get_table_names())
    if present:
        if present != TABLES:
            raise RuntimeError("partial data bootstrap schema is unsupported")
        assert_data_bootstrap_schema_v0023(bind, require_triggers=False)
        for sql in data_bootstrap_trigger_sql().values():
            op.execute(sa.text(sql))
        assert_data_bootstrap_schema_v0023(bind, require_triggers=True)
        return

    op.create_table(
        "data_source_receipts",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("provider", sa.String(128), nullable=False),
        sa.Column("dataset", sa.String(128), nullable=False),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("request_checksum", sa.String(64), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("coverage_start", sa.Date(), nullable=False),
        sa.Column("coverage_end", sa.Date(), nullable=False),
        sa.Column("raw_sha256", sa.String(64), nullable=False),
        sa.Column("normalized_sha256", sa.String(64), nullable=False),
        sa.Column("parser_version", sa.String(128), nullable=False),
        sa.Column("license_ref", sa.String(64), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=False),
        sa.Column("receipt_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("row_count > 0", name="ck_data_source_receipt_row_count"),
    )
    for column in ("provider", "symbol", "request_checksum", "received_at", "created_at"):
        op.create_index(
            f"ix_data_source_receipts_{column}",
            "data_source_receipts",
            [column],
        )

    op.create_table(
        "data_bootstrap_tasks",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("provider", sa.String(128), nullable=False),
        sa.Column("dataset", sa.String(128), nullable=False),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("parameters_json", sa.JSON(), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("credit_cost", sa.Integer(), nullable=False),
        sa.Column("request_checksum", sa.String(64), nullable=False),
        sa.Column("state", sa.String(32), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_reason_code", sa.String(40), nullable=True),
        sa.Column("receipt_id", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("request_checksum", name="uq_data_bootstrap_task_request"),
        sa.CheckConstraint("priority >= 0", name="ck_data_bootstrap_task_priority"),
        sa.CheckConstraint("credit_cost > 0", name="ck_data_bootstrap_task_credit_cost"),
        sa.CheckConstraint("attempts >= 0", name="ck_data_bootstrap_task_attempts"),
        sa.CheckConstraint(
            "state IN ('queued', 'fetching_primary', 'fetching_secondary', 'reconciling', "
            "'ready', 'rate_limited', 'retryable_failed', 'blocked')",
            name="ck_data_bootstrap_task_state",
        ),
        sa.CheckConstraint(
            "last_reason_code IS NULL OR last_reason_code IN ("
            "'license_missing', 'reauthorization_required', 'rate_limited', "
            "'bootstrap_in_progress', 'provider_unavailable', 'schema_changed', "
            "'evidence_mismatch', 'point_in_time_incomplete')",
            name="ck_data_bootstrap_task_reason",
        ),
        sa.CheckConstraint(
            "state != 'ready' OR receipt_id IS NOT NULL",
            name="ck_data_bootstrap_task_ready_receipt",
        ),
        sa.ForeignKeyConstraint(
            ["receipt_id"],
            ["data_source_receipts.id"],
            ondelete="RESTRICT",
        ),
    )
    for column in ("provider", "symbol", "priority", "state", "next_retry_at", "created_at"):
        op.create_index(
            f"ix_data_bootstrap_tasks_{column}",
            "data_bootstrap_tasks",
            [column],
        )

    op.create_table(
        "data_credit_usage",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("provider", sa.String(128), nullable=False),
        sa.Column("credits", sa.Integer(), nullable=False),
        sa.Column("request_checksum", sa.String(64), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("credits > 0", name="ck_data_credit_usage_credits"),
    )
    for column in ("provider", "request_checksum", "observed_at", "created_at"):
        op.create_index(
            f"ix_data_credit_usage_{column}",
            "data_credit_usage",
            [column],
        )

    for sql in data_bootstrap_trigger_sql().values():
        op.execute(sa.text(sql))
    assert_data_bootstrap_schema_v0023(bind, require_triggers=True)


def downgrade() -> None:
    for name in data_bootstrap_trigger_sql():
        op.execute(sa.text(f"DROP TRIGGER IF EXISTS {name}"))
    for table, columns in (
        (
            "data_credit_usage",
            ("provider", "request_checksum", "observed_at", "created_at"),
        ),
        (
            "data_bootstrap_tasks",
            ("provider", "symbol", "priority", "state", "next_retry_at", "created_at"),
        ),
        (
            "data_source_receipts",
            ("provider", "symbol", "request_checksum", "received_at", "created_at"),
        ),
    ):
        for column in reversed(columns):
            op.drop_index(f"ix_{table}_{column}", table_name=table)
        op.drop_table(table)
