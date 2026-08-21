"""Bind Today decisions to exact portfolio and capital evidence.

Revision ID: 20260821_0016
Revises: 20260820_0015
"""

from alembic import op
from us_stock_quant.infrastructure.today_decision_schema_v0016 import (
    assert_today_decision_schema_v0016,
    downgrade_today_decision_schema_v0016,
    upgrade_today_decision_schema_v0016,
)

revision = "20260821_0016"
down_revision = "20260820_0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "sqlite":
        raise RuntimeError("unified company decisions require SQLite")
    upgrade_today_decision_schema_v0016(bind)
    assert_today_decision_schema_v0016(bind, require_triggers=True)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "sqlite":
        raise RuntimeError("unified company decisions require SQLite")
    downgrade_today_decision_schema_v0016(bind)
