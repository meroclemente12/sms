"""How far ahead a branch takes bookings.

* branches.book_ahead_days: the desk can book from today (the business date) up to this
  many days ahead. Default 7. Bookings already made further out are kept.

Revision ID: 0023
Revises: 0022
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0023"
down_revision: str | Sequence[str] | None = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "branches",
        sa.Column("book_ahead_days", sa.Integer(), nullable=False, server_default="7"),
    )
    op.create_check_constraint(
        "book_ahead_days_range", "branches", "book_ahead_days BETWEEN 0 AND 365"
    )


def downgrade() -> None:
    op.drop_constraint("book_ahead_days_range", "branches", type_="check")
    op.drop_column("branches", "book_ahead_days")
