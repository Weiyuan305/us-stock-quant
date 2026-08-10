"""Normalize the audited legacy news universe source states.

Revision ID: 20260810_0004
Revises: 20260807_0003
"""

from alembic import op
from us_stock_quant.infrastructure.database import migrate_legacy_news_universe_state

revision = "20260810_0004"
down_revision = "20260807_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    # SQLite cannot change foreign-key enforcement inside a transaction. Alembic treats SQLite
    # DDL as non-transactional, so make the transaction boundary explicit and let the shared
    # helper provide its own rollback-capable savepoint for the rebuild.
    if bind.in_transaction():
        bind.commit()
    bind.execution_options(isolation_level="AUTOCOMMIT")
    try:
        migrate_legacy_news_universe_state(bind)
    finally:
        if bind.in_transaction():
            bind.commit()
        bind.execution_options(isolation_level="SERIALIZABLE")


def downgrade() -> None:
    # The normalized states are the contract already expected by 0003 and the ORM. Reintroducing
    # stale/blocked/partial would lose their meaning, so downgrade only removes this revision mark.
    pass
