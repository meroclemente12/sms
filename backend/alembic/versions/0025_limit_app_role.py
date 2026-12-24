"""Take away rights the API's database login does not need.

The API now signs in as the limited banahaw_app login (docs/deploy.md, "Separate
database logins"); the owner login is kept for migrations and the command-line tools.
banahaw_app keeps reading and writing spa data under row-level security, but:

* alembic_version: read only (only migrations change it);
* tenants: read only (spas are created with the command-line tool, as the owner).

Revision ID: 0025
Revises: 0024
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0025"
down_revision: str | Sequence[str] | None = "0024"
branch_labels = None
depends_on = None

ROLE = "banahaw_app"


def upgrade() -> None:
    for table in ("alembic_version", "tenants"):
        op.execute(f"REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON {table} FROM {ROLE}")


def downgrade() -> None:
    for table in ("alembic_version", "tenants"):
        op.execute(f"GRANT INSERT, UPDATE, DELETE ON {table} TO {ROLE}")
