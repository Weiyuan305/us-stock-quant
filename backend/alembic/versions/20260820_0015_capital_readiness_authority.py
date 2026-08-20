"""Persist Qlib, execution calibration, and capital-readiness authority.

Revision ID: 20260820_0015
Revises: 20260819_0014
"""

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op
from us_stock_quant.infrastructure.capital_readiness_schema_v0015 import (
    TABLES,
    assert_capital_readiness_schema_v0015,
    capital_readiness_trigger_sql,
)

revision = "20260820_0015"
down_revision = "20260819_0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "sqlite":
        raise RuntimeError("capital readiness authority requires SQLite")
    present = TABLES.intersection(inspect(bind).get_table_names())
    if present:
        if present != TABLES:
            raise RuntimeError("partial capital readiness authority schema is unsupported")
        assert_capital_readiness_schema_v0015(bind, require_triggers=False)
        for sql in capital_readiness_trigger_sql().values():
            op.execute(sa.text(sql))
        assert_capital_readiness_schema_v0015(bind, require_triggers=True)
        return
    op.create_table(
        "qlib_validation_runs",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("strategy_version_id", sa.String(64), nullable=False),
        sa.Column("context_snapshot_id", sa.String(64), nullable=False),
        sa.Column("feature_family", sa.String(32), nullable=False),
        sa.Column("request_checksum", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("reason_code", sa.String(64), nullable=True),
        sa.Column("qlib_version", sa.String(32), nullable=True),
        sa.Column("seed_count", sa.Integer(), nullable=False),
        sa.Column("result_json", sa.JSON(), nullable=False),
        sa.Column("artifact_manifest_json", sa.JSON(), nullable=False),
        sa.Column("result_checksum", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("request_checksum", name="uq_qlib_validation_request"),
        sa.UniqueConstraint("result_checksum", name="uq_qlib_validation_result"),
        sa.CheckConstraint(
            "status IN ('completed', 'unavailable', 'failed')",
            name="ck_qlib_validation_status",
        ),
        sa.CheckConstraint(
            "reason_code IS NULL OR reason_code IN "
            "('qlib_not_installed', 'qlib_worker_failed', 'qlib_worker_timeout', "
            "'qlib_result_invalid', 'authoritative_vwap_unavailable', "
            "'corporate_action_evidence_unavailable', 'insufficient_qlib_history')",
            name="ck_qlib_validation_reason",
        ),
        sa.CheckConstraint("seed_count >= 0", name="ck_qlib_validation_seed_count"),
        sa.ForeignKeyConstraint(
            ["strategy_version_id"], ["strategy_versions.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["context_snapshot_id"], ["research_context_snapshots.id"], ondelete="RESTRICT"
        ),
    )
    for column in ("strategy_version_id", "context_snapshot_id", "created_at"):
        op.create_index(f"ix_qlib_validation_runs_{column}", "qlib_validation_runs", [column])
    op.create_table(
        "data_license_attestations",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("provider", sa.String(128), nullable=False),
        sa.Column("usage_scope", sa.String(32), nullable=False),
        sa.Column("terms_url", sa.String(2048), nullable=False),
        sa.Column("document_checksum", sa.String(64), nullable=False),
        sa.Column("private_research_permitted", sa.Boolean(), nullable=False),
        sa.Column("source", sa.String(24), nullable=False),
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("checksum", name="uq_data_license_attestation_checksum"),
        sa.CheckConstraint(
            "usage_scope = 'private_research'", name="ck_data_license_attestation_scope"
        ),
        sa.CheckConstraint("source = 'user_attested'", name="ck_data_license_attestation_source"),
        sa.CheckConstraint(
            "private_research_permitted IN (0, 1)",
            name="ck_data_license_attestation_permitted",
        ),
        sa.CheckConstraint(
            "private_research_permitted = 1",
            name="ck_data_license_attestation_positive_claim",
        ),
        sa.CheckConstraint("expires_at > created_at", name="ck_data_license_attestation_expiry"),
    )
    for column in ("provider", "expires_at", "created_at"):
        op.create_index(
            f"ix_data_license_attestations_{column}",
            "data_license_attestations",
            [column],
        )
    op.create_table(
        "execution_observations",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("strategy_version_id", sa.String(64), nullable=False),
        sa.Column("signal_id", sa.String(64), nullable=False),
        sa.Column("executed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("shares", sa.Float(), nullable=False),
        sa.Column("reference_price", sa.Float(), nullable=False),
        sa.Column("fill_price", sa.Float(), nullable=False),
        sa.Column("fees", sa.Float(), nullable=False),
        sa.Column("source", sa.String(24), nullable=False),
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("checksum", name="uq_execution_observation_checksum"),
        sa.CheckConstraint("shares > 0", name="ck_execution_observation_shares"),
        sa.CheckConstraint("reference_price > 0", name="ck_execution_observation_reference_price"),
        sa.CheckConstraint("fill_price > 0", name="ck_execution_observation_fill_price"),
        sa.CheckConstraint("fees >= 0", name="ck_execution_observation_fees"),
        sa.CheckConstraint("source = 'user_confirmed'", name="ck_execution_observation_source"),
        sa.ForeignKeyConstraint(
            ["strategy_version_id"], ["strategy_versions.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(["signal_id"], ["signals.id"], ondelete="RESTRICT"),
    )
    for column in ("strategy_version_id", "signal_id", "created_at"):
        op.create_index(f"ix_execution_observations_{column}", "execution_observations", [column])
    op.create_table(
        "capital_readiness_assessments",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("strategy_version_id", sa.String(64), nullable=False),
        sa.Column("context_snapshot_id", sa.String(64), nullable=False),
        sa.Column("qlib_run_id", sa.String(64), nullable=True),
        sa.Column("policy_version", sa.String(32), nullable=False),
        sa.Column("state", sa.String(32), nullable=False),
        sa.Column("ready", sa.Boolean(), nullable=False),
        sa.Column("inputs_json", sa.JSON(), nullable=False),
        sa.Column("gates_json", sa.JSON(), nullable=False),
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("checksum", name="uq_capital_readiness_checksum"),
        sa.CheckConstraint(
            "state IN ('blocked', 'historically_qualified', 'shadow_observing', "
            "'capital_reference_ready')",
            name="ck_capital_readiness_state",
        ),
        sa.CheckConstraint("ready IN (0, 1)", name="ck_capital_readiness_ready"),
        sa.CheckConstraint(
            "policy_version = 'capital-reference-v1'", name="ck_capital_readiness_policy"
        ),
        sa.ForeignKeyConstraint(
            ["strategy_version_id"], ["strategy_versions.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["context_snapshot_id"], ["research_context_snapshots.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(["qlib_run_id"], ["qlib_validation_runs.id"], ondelete="RESTRICT"),
    )
    for column in ("strategy_version_id", "context_snapshot_id", "qlib_run_id", "created_at"):
        op.create_index(
            f"ix_capital_readiness_assessments_{column}",
            "capital_readiness_assessments",
            [column],
        )
    for sql in capital_readiness_trigger_sql().values():
        op.execute(sa.text(sql))
    assert_capital_readiness_schema_v0015(bind, require_triggers=True)


def downgrade() -> None:
    for name in capital_readiness_trigger_sql():
        op.execute(sa.text(f"DROP TRIGGER IF EXISTS {name}"))
    for table, columns in (
        (
            "capital_readiness_assessments",
            ("strategy_version_id", "context_snapshot_id", "qlib_run_id", "created_at"),
        ),
        ("execution_observations", ("strategy_version_id", "signal_id", "created_at")),
        ("data_license_attestations", ("provider", "expires_at", "created_at")),
        ("qlib_validation_runs", ("strategy_version_id", "context_snapshot_id", "created_at")),
    ):
        for column in reversed(columns):
            op.drop_index(f"ix_{table}_{column}", table_name=table)
        op.drop_table(table)
