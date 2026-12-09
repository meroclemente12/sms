"""Guests keep their order in a booking: booking_items.position.

Guests now can have their own service and start time, so "guest 2" must always mean
the same item. Items had no order (the API sorted them by bed label, which changes when a
guest moves). ``position`` is 0 for the client who booked, then 1, 2... Existing items are
numbered in the order the API used to show them.

Revision ID: 0018
Revises: 0017
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0018"
down_revision: str | Sequence[str] | None = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "booking_items", sa.Column("position", sa.Integer(), server_default="0", nullable=False)
    )
    op.execute(
        """
        UPDATE booking_items AS i SET position = n.rn - 1
        FROM (
            SELECT bi.id, row_number() OVER (
                PARTITION BY bi.booking_id ORDER BY b.label, bi.id::text
            ) AS rn
            FROM booking_items bi JOIN beds b ON b.id = bi.bed_id
        ) AS n
        WHERE n.id = i.id
        """
    )


def downgrade() -> None:
    op.drop_column("booking_items", "position")
