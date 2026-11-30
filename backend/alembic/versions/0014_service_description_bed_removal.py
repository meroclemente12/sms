"""Service descriptions and removable beds.

Adds services.description (shown when the desk picks a service) and beds.removed_at
(a bed removed in Setup that still has past bookings is kept for history, hidden from
Setup and never offered again). No data changes.

Revision ID: 0014
Revises: 0013
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0014"
down_revision: str | Sequence[str] | None = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("services", sa.Column("description", sa.Text(), nullable=True))
    op.add_column("beds", sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("beds", "removed_at")
    op.drop_column("services", "description")
