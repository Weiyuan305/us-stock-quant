"""Create the local research schema.

Revision ID: 20260806_0001
"""

from alembic import op
from us_stock_quant.infrastructure.database import install_immutable_triggers
from us_stock_quant.infrastructure.orm import Base

revision = "20260806_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    Base.metadata.create_all(bind)
    install_immutable_triggers(bind)


def downgrade() -> None:
    Base.metadata.drop_all(op.get_bind())
