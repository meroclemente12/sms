"""Sign-in attempt limits.

* login_throttle: failed sign-ins counted per account and per network address, so
  repeated guessing is slowed down and then paused (app.login_limits). Keys are keyed
  hashes, never the email or address itself. The table holds no spa data, so it has no
  row-level security; only the API reads it.

Revision ID: 0024
Revises: 0023
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0024"
down_revision: str | Sequence[str] | None = "0023"
branch_labels = None
depends_on = None

ROLE = "banahaw_app"


def upgrade() -> None:
    op.create_table(
        "login_throttle",
        sa.Column("key", sa.String(80), primary_key=True),
        sa.Column("failures", sa.Integer(), nullable=False),
        sa.Column("first_failed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON login_throttle TO {ROLE}")


def downgrade() -> None:
    op.drop_table("login_throttle")
