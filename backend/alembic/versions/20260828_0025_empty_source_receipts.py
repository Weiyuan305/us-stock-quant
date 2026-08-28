"""Allow zero-row receipts for valid empty datasets.

Revision ID: 20260828_0025
Revises: 20260828_0024
"""

from sqlalchemy import text

from alembic import op
from us_stock_quant.infrastructure.data_bootstrap_schema_v0023 import (
    data_bootstrap_trigger_sql,
)

revision = "20260828_0025"
down_revision = "20260828_0024"
branch_labels = None
depends_on = None


def _replace_constraint(expression: str) -> None:
    for operation in ("update", "delete"):
        op.execute(
            text(f"DROP TRIGGER IF EXISTS trg_data_source_receipts_{operation}_immutable")
        )
    with op.batch_alter_table("data_source_receipts", recreate="always") as batch:
        batch.drop_constraint("ck_data_source_receipt_row_count", type_="check")
        batch.create_check_constraint("ck_data_source_receipt_row_count", expression)
    for statement in data_bootstrap_trigger_sql().values():
        op.execute(text(statement))


def upgrade() -> None:
    _replace_constraint("row_count >= 0")


def downgrade() -> None:
    count = op.get_bind().execute(
        text("SELECT COUNT(*) FROM data_source_receipts WHERE row_count = 0")
    ).scalar_one()
    if count:
        raise RuntimeError("zero-row source receipts prevent a lossless downgrade")
    _replace_constraint("row_count > 0")
