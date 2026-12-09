"""Home service: the therapist goes to the client.

* services.home_service + travel_min: a service done at the client's place. It holds a
  therapist only (no room or bed). The therapist is also away travel_min before and
  after (default 60).
* bookings.address, bookings.transport_fee: where to go, and an optional fee added to
  the bill (no commission on it). clients.address keeps the last address used.
* booking_items.bed_id may be empty (home service), booking_items.travel_min.
* booking_items.serving (the therapist's busy time, guarded against double booking) was
  generated from starts_at/ends_at. It is now kept by a trigger so it can include the
  travel time: tstzrange(starts_at - travel, ends_at + travel).

Revision ID: 0022
Revises: 0021
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0022"
down_revision: str | Sequence[str] | None = "0021"
branch_labels = None
depends_on = None

ACTIVE = "'booked', 'confirmed', 'checked_in', 'in_service', 'completed'"


def upgrade() -> None:
    op.add_column(
        "services",
        sa.Column("home_service", sa.Boolean(), nullable=False, server_default="false"),
    )
    op.add_column(
        "services", sa.Column("travel_min", sa.Integer(), nullable=False, server_default="60")
    )
    op.add_column("clients", sa.Column("address", sa.Text()))
    op.add_column("bookings", sa.Column("address", sa.Text()))
    op.add_column(
        "bookings",
        sa.Column("transport_fee", sa.Numeric(10, 2), nullable=False, server_default="0"),
    )
    op.alter_column("booking_items", "bed_id", nullable=True)
    op.add_column(
        "booking_items",
        sa.Column("travel_min", sa.Integer(), nullable=False, server_default="0"),
    )

    op.execute("ALTER TABLE booking_items DROP CONSTRAINT no_overlap_therapist_id")
    op.execute("ALTER TABLE booking_items DROP COLUMN serving")
    op.execute("ALTER TABLE booking_items ADD COLUMN serving tstzrange")
    op.execute(
        """
        CREATE FUNCTION booking_item_serving() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          NEW.serving := tstzrange(
            NEW.starts_at - make_interval(mins => NEW.travel_min),
            NEW.ends_at + make_interval(mins => NEW.travel_min),
            '[)'
          );
          RETURN NEW;
        END $$
        """
    )
    op.execute(
        "CREATE TRIGGER booking_item_serving BEFORE INSERT OR UPDATE OF starts_at, ends_at, "
        "travel_min ON booking_items FOR EACH ROW EXECUTE FUNCTION booking_item_serving()"
    )
    op.execute("UPDATE booking_items SET serving = tstzrange(starts_at, ends_at, '[)')")
    op.execute("ALTER TABLE booking_items ALTER COLUMN serving SET NOT NULL")
    op.execute(
        "ALTER TABLE booking_items ADD CONSTRAINT no_overlap_therapist_id "
        f"EXCLUDE USING gist (therapist_id WITH =, serving WITH &&) WHERE (status IN ({ACTIVE}))"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE booking_items DROP CONSTRAINT no_overlap_therapist_id")
    op.execute("DROP TRIGGER booking_item_serving ON booking_items")
    op.execute("DROP FUNCTION booking_item_serving()")
    op.execute("ALTER TABLE booking_items DROP COLUMN serving")
    op.execute(
        "ALTER TABLE booking_items ADD COLUMN serving tstzrange "
        "GENERATED ALWAYS AS (tstzrange(starts_at, ends_at, '[)')) STORED"
    )
    op.execute(
        "ALTER TABLE booking_items ADD CONSTRAINT no_overlap_therapist_id "
        f"EXCLUDE USING gist (therapist_id WITH =, serving WITH &&) WHERE (status IN ({ACTIVE}))"
    )
    op.drop_column("booking_items", "travel_min")
    op.execute("DELETE FROM booking_items WHERE bed_id IS NULL")
    op.alter_column("booking_items", "bed_id", nullable=False)
    op.drop_column("bookings", "transport_fee")
    op.drop_column("bookings", "address")
    op.drop_column("clients", "address")
    op.drop_column("services", "travel_min")
    op.drop_column("services", "home_service")
