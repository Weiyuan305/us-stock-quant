"""Preserve an unavailable corporate-action declaration date without fabrication.

Revision ID: 20260905_0031
Revises: 20260903_0030
"""

import sqlalchemy as sa
from sqlalchemy import text

from alembic import op
from us_stock_quant.infrastructure.personal_runtime_schema_v0017 import (
    install_personal_runtime_triggers_v0017,
)

revision = "20260905_0031"
down_revision = "20260903_0030"
branch_labels = None
depends_on = None


def _set_nullable(nullable: bool) -> None:
    for operation in ("update", "delete"):
        op.execute(
            text(
                f"DROP TRIGGER IF EXISTS "
                f"trg_corporate_action_events_{operation}_immutable"
            )
        )
    with op.batch_alter_table("corporate_action_events", recreate="always") as batch:
        batch.alter_column(
            "declaration_date",
            existing_type=sa.Date(),
            nullable=nullable,
        )
    install_personal_runtime_triggers_v0017(op.get_bind())


def upgrade() -> None:
    _set_nullable(True)


def downgrade() -> None:
    count = op.get_bind().execute(
        text(
            "SELECT COUNT(*) FROM corporate_action_events "
            "WHERE declaration_date IS NULL"
        )
    ).scalar_one()
    if count:
        raise RuntimeError("unknown declaration dates prevent a lossless downgrade")
    _set_nullable(False)
