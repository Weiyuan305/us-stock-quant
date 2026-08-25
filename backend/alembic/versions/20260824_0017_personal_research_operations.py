"""Add personal research operations and evidence authority.

Revision ID: 20260824_0017
Revises: 20260821_0016
"""

from alembic import op
from us_stock_quant.infrastructure.personal_runtime_schema_v0017 import (
    assert_personal_runtime_schema_v0017,
    downgrade_personal_runtime_schema_v0017,
    upgrade_personal_runtime_schema_v0017,
)

revision = "20260824_0017"
down_revision = "20260821_0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "sqlite":
        raise RuntimeError("personal research operations require SQLite")
    upgrade_personal_runtime_schema_v0017(bind)
    assert_personal_runtime_schema_v0017(bind, require_triggers=True)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "sqlite":
        raise RuntimeError("personal research operations require SQLite")
    downgrade_personal_runtime_schema_v0017(bind)
