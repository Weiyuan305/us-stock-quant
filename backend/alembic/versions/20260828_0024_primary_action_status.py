"""Allow primary-confirmed corporate action evidence.

Revision ID: 20260828_0024
Revises: 20260828_0023
"""

from sqlalchemy import text

from alembic import op
from us_stock_quant.infrastructure.personal_runtime_schema_v0017 import (
    install_personal_runtime_triggers_v0017,
)

revision = "20260828_0024"
down_revision = "20260828_0023"
branch_labels = None
depends_on = None

_CONSTRAINT = (
    "status IN ('confirmed', 'confirmed_primary', 'single_source', 'conflict', "
    "'ambiguous', 'late', 'incomplete')"
)
_LEGACY_CONSTRAINT = (
    "status IN ('confirmed', 'single_source', 'conflict', "
    "'ambiguous', 'late', 'incomplete')"
)


def _replace_constraint(expression: str) -> None:
    for operation in ("update", "delete"):
        op.execute(
            text(
                f"DROP TRIGGER IF EXISTS "
                f"trg_corporate_action_matches_{operation}_immutable"
            )
        )
    with op.batch_alter_table("corporate_action_matches", recreate="always") as batch:
        batch.drop_constraint("ck_corporate_action_match_status", type_="check")
        batch.create_check_constraint("ck_corporate_action_match_status", expression)
    install_personal_runtime_triggers_v0017(op.get_bind())


def upgrade() -> None:
    _replace_constraint(_CONSTRAINT)


def downgrade() -> None:
    count = op.get_bind().execute(
        text(
            "SELECT COUNT(*) FROM corporate_action_matches "
            "WHERE status = 'confirmed_primary'"
        )
    ).scalar_one()
    if count:
        raise RuntimeError("confirmed_primary evidence prevents a lossless downgrade")
    _replace_constraint(_LEGACY_CONSTRAINT)
