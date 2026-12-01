"""Booking type: single, couple or group.

Adds bookings.booking_type. The desk now says what kind of booking it is instead of the
system guessing from the service:

* single: one guest;
* couple: two guests side by side, only in a couples room or a linked room pair joined
  into one (any service, not only a couples service);
* group: 2 to 12 guests, each with their own therapist and bed, in any rooms.

Data: existing bookings are typed from what they were. A booking of a couples service
(guest_count = 2) is a couple; another booking with more than one guest is a group;
the rest are single.

Revision ID: 0016
Revises: 0015
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0016"
down_revision: str | Sequence[str] | None = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "bookings",
        sa.Column("booking_type", sa.String(10), nullable=False, server_default="single"),
    )
    op.create_check_constraint(
        "booking_type_allowed", "bookings", "booking_type IN ('single', 'couple', 'group')"
    )
    op.execute(
        """
        UPDATE bookings b SET booking_type = CASE
            WHEN EXISTS (
                SELECT 1 FROM booking_items i
                JOIN service_variants v ON v.id = i.service_variant_id
                JOIN services s ON s.id = v.service_id
                WHERE i.booking_id = b.id AND s.guest_count = 2
            ) THEN 'couple'
            WHEN (SELECT count(*) FROM booking_items i WHERE i.booking_id = b.id) > 1
                THEN 'group'
            ELSE 'single'
        END
        """
    )


def downgrade() -> None:
    op.drop_constraint("booking_type_allowed", "bookings", type_="check")
    op.drop_column("bookings", "booking_type")
