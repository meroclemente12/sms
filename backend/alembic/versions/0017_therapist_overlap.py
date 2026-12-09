"""Therapists are busy only while they work, not during the bed's cleanup time.

The double-booking guard for therapists used the item's blocked range, which includes
the bed's cleanup buffer (20 min by default). The slot search (server and offline) treats
a therapist as free right after a service ends, so a back-to-back slot could be offered
and then refused, for example when the desk changed therapist at check-in.

This adds ``booking_items.serving`` (the service time, generated from starts_at/ends_at)
and guards therapists on it. Beds keep the guard on the blocked range (``during``).

Revision ID: 0017
Revises: 0016
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0017"
down_revision: str | Sequence[str] | None = "0016"
branch_labels = None
depends_on = None

ACTIVE = "'booked', 'confirmed', 'checked_in', 'in_service', 'completed'"


def upgrade() -> None:
    op.execute(
        "ALTER TABLE booking_items ADD COLUMN serving tstzrange "
        "GENERATED ALWAYS AS (tstzrange(starts_at, ends_at, '[)')) STORED"
    )
    op.execute("ALTER TABLE booking_items DROP CONSTRAINT no_overlap_therapist_id")
    op.execute(
        "ALTER TABLE booking_items ADD CONSTRAINT no_overlap_therapist_id "
        f"EXCLUDE USING gist (therapist_id WITH =, serving WITH &&) WHERE (status IN ({ACTIVE}))"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE booking_items DROP CONSTRAINT no_overlap_therapist_id")
    op.execute("ALTER TABLE booking_items DROP COLUMN serving")
    op.execute(
        "ALTER TABLE booking_items ADD CONSTRAINT no_overlap_therapist_id "
        f"EXCLUDE USING gist (therapist_id WITH =, during WITH &&) WHERE (status IN ({ACTIVE}))"
    )
