"""Offline front desk: booking clashes, the auto-fix switch, and synced changes.

- bookings / booking_items status 'conflict': a booking made offline whose therapist or
  bed was taken by the time it synced. It is kept, but holds nothing, until the desk
  fixes it (the double-booking guards only look at active statuses).
- branches.auto_fix_clashes: per branch, move such a booking to another free therapist
  or bed at the same time by itself when the guest did not ask for a therapist.
- sync_ops: changes made offline that the server has applied, so a change sent twice
  is applied once.

Revision ID: 0011
Revises: 0010
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0011"
down_revision: str | Sequence[str] | None = "0010"
branch_labels = None
depends_on = None

ROLE = "banahaw_app"
OLD = "'booked', 'confirmed', 'checked_in', 'in_service', 'completed', 'cancelled', 'no_show'"
NEW = OLD + ", 'conflict'"


def _status_check(values: str) -> None:
    for table in ("bookings", "booking_items"):
        op.drop_constraint("status_allowed", table, type_="check")
        op.create_check_constraint("status_allowed", table, f"status IN ({values})")


def upgrade() -> None:
    _status_check(NEW)
    op.add_column(
        "branches",
        sa.Column("auto_fix_clashes", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.create_table(
        "sync_ops",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.UUID(),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("user_id", sa.UUID(), sa.ForeignKey("users.id")),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("outcome", sa.String(20), nullable=False),
        sa.Column(
            "result", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False
        ),
        sa.Column("happened_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "synced_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("ix_sync_ops_tenant_id", "sync_ops", ["tenant_id"])
    op.execute("ALTER TABLE sync_ops ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON sync_ops "
        "USING (tenant_id = current_setting('app.tenant_id', true)::uuid) "
        "WITH CHECK (tenant_id = current_setting('app.tenant_id', true)::uuid)"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON sync_ops TO {ROLE}")


def downgrade() -> None:
    op.drop_table("sync_ops")
    op.drop_column("branches", "auto_fix_clashes")
    op.execute("UPDATE booking_items SET status = 'cancelled' WHERE status = 'conflict'")
    op.execute("UPDATE bookings SET status = 'cancelled' WHERE status = 'conflict'")
    _status_check(OLD)
