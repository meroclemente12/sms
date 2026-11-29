"""Allocations: several source accounts, reopening, and recurring set-asides.

- fund_allocation_moves.account_id: each amount set aside (or released) now says which
  account it sits in, so one allocation can hold money from several accounts. Existing
  moves get their allocation's account.
- fund_allocation_moves.schedule_id / due_date: a move posted from a recurring entry,
  with one live move per occurrence.
- fund_schedules.allocation_id and the new kind 'allocation': a recurring entry that sets
  money aside every week or month.

Revision ID: 0010
Revises: 0009
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0010"
down_revision: str | Sequence[str] | None = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "fund_allocation_moves",
        sa.Column("account_id", sa.UUID(), sa.ForeignKey("fund_accounts.id")),
    )
    op.execute(
        "UPDATE fund_allocation_moves m SET account_id = a.account_id "
        "FROM fund_allocations a WHERE a.id = m.allocation_id"
    )
    op.alter_column("fund_allocation_moves", "account_id", nullable=False)
    op.create_index("ix_fund_allocation_moves_account_id", "fund_allocation_moves", ["account_id"])
    op.add_column(
        "fund_allocation_moves",
        sa.Column(
            "schedule_id", sa.UUID(), sa.ForeignKey("fund_schedules.id", ondelete="SET NULL")
        ),
    )
    op.add_column("fund_allocation_moves", sa.Column("due_date", sa.Date()))
    op.create_index(
        "uq_fund_allocation_moves_occurrence",
        "fund_allocation_moves",
        ["schedule_id", "due_date"],
        unique=True,
        postgresql_where=sa.text("schedule_id IS NOT NULL"),
    )

    op.add_column(
        "fund_schedules",
        sa.Column("allocation_id", sa.UUID(), sa.ForeignKey("fund_allocations.id")),
    )
    op.drop_constraint("kind_allowed", "fund_schedules", type_="check")
    op.create_check_constraint(
        "kind_allowed", "fund_schedules", "kind IN ('expense', 'income', 'transfer', 'allocation')"
    )


def downgrade() -> None:
    op.execute("DELETE FROM fund_schedules WHERE kind = 'allocation'")
    op.drop_constraint("kind_allowed", "fund_schedules", type_="check")
    op.create_check_constraint(
        "kind_allowed", "fund_schedules", "kind IN ('expense', 'income', 'transfer')"
    )
    op.drop_column("fund_schedules", "allocation_id")
    op.drop_index("uq_fund_allocation_moves_occurrence", "fund_allocation_moves")
    op.drop_column("fund_allocation_moves", "due_date")
    op.drop_column("fund_allocation_moves", "schedule_id")
    op.drop_index("ix_fund_allocation_moves_account_id", "fund_allocation_moves")
    op.drop_column("fund_allocation_moves", "account_id")
