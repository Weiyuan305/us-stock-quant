"""Persist desktop provider metadata and onboarding state.

Revision ID: 20260831_0026
Revises: 20260828_0025
"""

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision = "20260831_0026"
down_revision = "20260828_0025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    expected = {
        "provider_configurations",
        "desktop_settings",
        "onboarding_checkpoints",
    }
    present = expected.intersection(inspect(op.get_bind()).get_table_names())
    if present:
        if present != expected:
            raise RuntimeError("partial desktop configuration schema is unsupported")
        return
    op.create_table(
        "provider_configurations",
        sa.Column("provider_id", sa.String(length=64), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("non_secret_json", sa.JSON(), nullable=False),
        sa.Column("secret_present_json", sa.JSON(), nullable=False),
        sa.Column("secret_suffix_json", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("enabled IN (0, 1)", name="ck_provider_configuration_enabled"),
    )
    op.create_table(
        "desktop_settings",
        sa.Column("setting_key", sa.String(length=64), primary_key=True),
        sa.Column("value_json", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "onboarding_checkpoints",
        sa.Column("checkpoint_key", sa.String(length=64), primary_key=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('pending', 'verified', 'blocked')",
            name="ck_onboarding_checkpoint_status",
        ),
    )


def downgrade() -> None:
    inspector = inspect(op.get_bind())
    for table in (
        "onboarding_checkpoints",
        "desktop_settings",
        "provider_configurations",
    ):
        if inspector.has_table(table):
            op.drop_table(table)
