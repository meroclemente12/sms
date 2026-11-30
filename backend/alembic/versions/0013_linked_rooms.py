"""Linked rooms: two rooms that can be joined into one couples room.

Adds rooms.linked_room_id. Both rooms of a pair point at each other; a room has at most
one partner. No data changes.

Revision ID: 0013
Revises: 0012
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0013"
down_revision: str | Sequence[str] | None = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "rooms",
        sa.Column(
            "linked_room_id",
            sa.UUID(),
            sa.ForeignKey("rooms.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_unique_constraint("uq_rooms_linked_room_id", "rooms", ["linked_room_id"])
    op.create_check_constraint(
        "room_not_linked_to_itself", "rooms", "linked_room_id IS NULL OR linked_room_id <> id"
    )


def downgrade() -> None:
    op.drop_constraint("room_not_linked_to_itself", "rooms", type_="check")
    op.drop_constraint("uq_rooms_linked_room_id", "rooms", type_="unique")
    op.drop_column("rooms", "linked_room_id")
