"""Persist an optional USD cash balance with each portfolio.

Revision ID: 20260813_0008
Revises: 20260813_0007
"""

import sqlalchemy as sa

from alembic import op

revision = "20260813_0008"
down_revision = "20260813_0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("portfolios")}
    if "cash_balance_cents" not in columns:
        op.add_column(
            "portfolios",
            sa.Column(
                "cash_balance_cents",
                sa.BigInteger(),
                sa.CheckConstraint(
                    "cash_balance_cents >= 0",
                    name="ck_portfolio_cash_balance_nonnegative",
                ),
                nullable=True,
            ),
        )


def downgrade() -> None:
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("portfolios")}
    if "cash_balance_cents" in columns:
        bind = op.get_bind()
        positions = (
            bind.execute(
                sa.text(
                    "SELECT id, portfolio_id, ticker, shares, cost_basis FROM positions ORDER BY id"
                )
            )
            .mappings()
            .all()
        )
        bind.exec_driver_sql("PRAGMA foreign_keys=OFF")
        try:
            with op.batch_alter_table("portfolios", recreate="always") as batch:
                batch.drop_constraint(
                    "ck_portfolio_cash_balance_nonnegative",
                    type_="check",
                )
                batch.drop_column("cash_balance_cents")
            for position in positions:
                bind.execute(
                    sa.text(
                        "INSERT OR IGNORE INTO positions "
                        "(id, portfolio_id, ticker, shares, cost_basis) "
                        "VALUES (:id, :portfolio_id, :ticker, :shares, :cost_basis)"
                    ),
                    dict(position),
                )
        finally:
            bind.exec_driver_sql("PRAGMA foreign_keys=ON")
