"""Add-ons: extras on a guest's service (e.g. Ventosa 30 min).

* addons: name, minutes, price, therapist commission, set up by an admin.
* branch_addon_prices: a branch's own price, or not offered there.
* booking_item_addons: an add-on on one guest's service. The same therapist does it right
  after the service, so the item's end (and the bed's cleanup) moves later by its minutes.
  Name, minutes, price and commission are copied when added.

Revision ID: 0019
Revises: 0018
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0019"
down_revision: str | Sequence[str] | None = "0018"
branch_labels = None
depends_on = None

ROLE = "banahaw_app"
TABLES = ("addons", "branch_addon_prices", "booking_item_addons")


def _common() -> list[sa.Column]:
    return [
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column(
            "tenant_id", sa.UUID(), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("attributes", postgresql.JSONB(), server_default="{}", nullable=False),
    ]


def upgrade() -> None:
    op.create_table(
        "addons",
        *_common(),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("description", sa.Text()),
        sa.Column("duration_min", sa.Integer(), nullable=False),
        sa.Column("price", sa.Numeric(10, 2), nullable=False),
        sa.Column("commission", sa.Numeric(10, 2), nullable=False, server_default="0"),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.CheckConstraint("duration_min >= 0", name="addon_duration"),
    )
    op.create_table(
        "branch_addon_prices",
        *_common(),
        sa.Column(
            "branch_id", sa.UUID(), sa.ForeignKey("branches.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "addon_id", sa.UUID(), sa.ForeignKey("addons.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("price", sa.Numeric(10, 2)),
        sa.Column("offered", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.UniqueConstraint("branch_id", "addon_id"),
    )
    op.create_table(
        "booking_item_addons",
        *_common(),
        sa.Column(
            "booking_item_id",
            sa.UUID(),
            sa.ForeignKey("booking_items.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("addon_id", sa.UUID(), sa.ForeignKey("addons.id"), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("duration_min", sa.Integer(), nullable=False),
        sa.Column("price", sa.Numeric(10, 2), nullable=False),
        sa.Column("commission", sa.Numeric(10, 2), nullable=False, server_default="0"),
        sa.Column("added_by", sa.UUID(), sa.ForeignKey("users.id")),
    )
    op.create_index(
        "ix_booking_item_addons_booking_item_id", "booking_item_addons", ["booking_item_id"]
    )
    for table in TABLES:
        op.create_index(f"ix_{table}_tenant_id", table, ["tenant_id"])
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} "
            "USING (tenant_id = current_setting('app.tenant_id', true)::uuid) "
            "WITH CHECK (tenant_id = current_setting('app.tenant_id', true)::uuid)"
        )
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {ROLE}")


def downgrade() -> None:
    for table in reversed(TABLES):
        op.drop_table(table)
