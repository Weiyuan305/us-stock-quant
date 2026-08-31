"""Persist immutable licensed data-authority manifests.

Revision ID: 20260827_0022
Revises: 20260826_0021
"""

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op
from us_stock_quant.infrastructure.data_authority_schema_v0022 import (
    TABLES,
    assert_data_authority_schema_v0022,
    data_authority_trigger_sql,
    upgrade_legacy_data_authority_source_identity,
)

revision = "20260827_0022"
down_revision = "20260826_0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "sqlite":
        raise RuntimeError("data authority requires SQLite")
    present = TABLES.intersection(inspect(bind).get_table_names())
    if present:
        if present != TABLES:
            raise RuntimeError("partial data authority schema is unsupported")
        upgrade_legacy_data_authority_source_identity(bind)
        assert_data_authority_schema_v0022(bind, require_triggers=False)
        for sql in data_authority_trigger_sql().values():
            op.execute(sa.text(sql))
        assert_data_authority_schema_v0022(bind, require_triggers=True)
        return

    op.create_table(
        "data_usage_authorities",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("provider", sa.String(128), nullable=False),
        sa.Column("dataset", sa.String(128), nullable=False),
        sa.Column("license_attestation_id", sa.String(64), nullable=False),
        sa.Column("permissions_json", sa.JSON(), nullable=False),
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("checksum", name="uq_data_usage_authority_checksum"),
        sa.UniqueConstraint(
            "provider",
            "dataset",
            "license_attestation_id",
            "checksum",
            name="uq_data_usage_authority_identity",
        ),
        sa.ForeignKeyConstraint(
            ["license_attestation_id"],
            ["data_license_attestations.id"],
            ondelete="RESTRICT",
        ),
    )
    for column in ("provider", "dataset", "created_at"):
        op.create_index(
            f"ix_data_usage_authorities_{column}",
            "data_usage_authorities",
            [column],
        )

    op.create_table(
        "data_authority_manifests",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("snapshot_id", sa.String(64), nullable=False),
        sa.Column("purpose", sa.String(32), nullable=False),
        sa.Column("as_of", sa.DateTime(timezone=True), nullable=False),
        sa.Column("universe_checksum", sa.String(64), nullable=False),
        sa.Column("manifest_json", sa.JSON(), nullable=False),
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "snapshot_id",
            "purpose",
            name="uq_data_authority_snapshot_purpose",
        ),
        sa.UniqueConstraint("checksum", name="uq_data_authority_manifest_checksum"),
        sa.ForeignKeyConstraint(
            ["snapshot_id"],
            ["data_snapshots.id"],
            ondelete="RESTRICT",
        ),
    )
    for column in ("snapshot_id", "as_of", "created_at"):
        op.create_index(
            f"ix_data_authority_manifests_{column}",
            "data_authority_manifests",
            [column],
        )

    op.create_table(
        "data_authority_sources",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("manifest_id", sa.String(64), nullable=False),
        sa.Column("usage_authority_id", sa.String(64), nullable=False),
        sa.Column("provider", sa.String(128), nullable=False),
        sa.Column("dataset", sa.String(128), nullable=False),
        sa.Column("source_json", sa.JSON(), nullable=False),
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.UniqueConstraint(
            "manifest_id",
            "provider",
            "dataset",
            name="uq_data_authority_source",
        ),
        sa.ForeignKeyConstraint(
            ["manifest_id"],
            ["data_authority_manifests.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["usage_authority_id"],
            ["data_usage_authorities.id"],
            ondelete="RESTRICT",
        ),
    )
    for column in ("manifest_id", "provider"):
        op.create_index(
            f"ix_data_authority_sources_{column}",
            "data_authority_sources",
            [column],
        )

    for sql in data_authority_trigger_sql().values():
        op.execute(sa.text(sql))
    assert_data_authority_schema_v0022(bind, require_triggers=True)


def downgrade() -> None:
    for name in data_authority_trigger_sql():
        op.execute(sa.text(f"DROP TRIGGER IF EXISTS {name}"))
    for table, columns in (
        ("data_authority_sources", ("manifest_id", "provider")),
        ("data_authority_manifests", ("snapshot_id", "as_of", "created_at")),
        ("data_usage_authorities", ("provider", "dataset", "created_at")),
    ):
        for column in reversed(columns):
            op.drop_index(f"ix_{table}_{column}", table_name=table)
        op.drop_table(table)
