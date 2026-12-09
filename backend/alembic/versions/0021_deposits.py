"""Deposits: payments taken before the visit, and their refunds.

* payments.deposit: logged while the booking was still booked or confirmed. It is taken
  off the bill at check-out. On a no-show it is simply kept.
* payments.refunded_at / refunded_by: the deposit was given back when the booking was
  cancelled. The money going out is a fund transaction (category "Deposit refund")
  pointing back at the payment through fund_transactions.payment_id.

Revision ID: 0021
Revises: 0020
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0021"
down_revision: str | Sequence[str] | None = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "payments", sa.Column("deposit", sa.Boolean(), nullable=False, server_default="false")
    )
    op.add_column("payments", sa.Column("refunded_at", sa.DateTime(timezone=True)))
    op.add_column(
        "payments",
        sa.Column("refunded_by", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id")),
    )
    op.add_column(
        "fund_transactions",
        sa.Column(
            "payment_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("payments.id", ondelete="SET NULL"),
        ),
    )
    op.create_index("ix_fund_transactions_payment_id", "fund_transactions", ["payment_id"])


def downgrade() -> None:
    op.drop_index("ix_fund_transactions_payment_id", table_name="fund_transactions")
    op.drop_column("fund_transactions", "payment_id")
    op.drop_column("payments", "refunded_by")
    op.drop_column("payments", "refunded_at")
    op.drop_column("payments", "deposit")
