"""Memberships: member numbers on clients, member prices on services, membership sales.

* clients.membership_no (unique per spa) marks a client enrolled in the membership
  program; clients.member_until is the last day the membership is good for (empty = no
  end date, for cards given out before the system).
* service_variants.member_price is the member price of an option; a branch can set its
  own in branch_service_prices.member_price. Empty = members pay the normal price.
* booking_items.at_member_price notes that a guest was charged the member price.
* branches.membership_fee: what a membership costs at that branch (empty = not sold there).
* membership_sales: a membership sold at the desk. Its payments are ordinary rows in
  ``payments``, so they reach the accountant's check and the accounts like any sale:
  payments.booking_id becomes optional and payments.membership_sale_id is added, with
  exactly one of the two set.

Data: menus loaded with ``import-menu`` had two options per item for member and
non-member prices ("Member · 75 min" and "Non-member · 75 min"). Each such pair becomes
one option: the non-member option is renamed "75 min" and gets the member option's
price (and each branch's member price) as its member price. The member option is
switched off; past bookings keep pointing at it, so their history is unchanged.

Revision ID: 0015
Revises: 0014
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0015"
down_revision: str | Sequence[str] | None = "0014"
branch_labels = None
depends_on = None

ROLE = "banahaw_app"
MEMBER = "Member · "
NON_MEMBER = "Non-member · "


def _merge_member_options() -> None:
    conn = op.get_bind()
    rows = conn.execute(
        sa.text(
            "SELECT id, tenant_id, service_id, label, default_price FROM service_variants "
            "WHERE label LIKE :m OR label LIKE :n"
        ),
        {"m": MEMBER + "%", "n": NON_MEMBER + "%"},
    ).all()
    member = {(r.service_id, r.label[len(MEMBER) :]): r for r in rows if r.label.startswith(MEMBER)}
    normal = {
        (r.service_id, r.label[len(NON_MEMBER) :]): r
        for r in rows
        if r.label.startswith(NON_MEMBER)
    }
    for key, n in normal.items():
        mem = member.get(key)
        if mem is None:
            continue
        service_id, length = key
        taken = conn.scalar(
            sa.text("SELECT count(*) FROM service_variants WHERE service_id = :s AND label = :l"),
            {"s": service_id, "l": length},
        )
        conn.execute(
            sa.text(
                "UPDATE service_variants SET label = :label, member_price = :price, "
                "updated_at = now() WHERE id = :id"
            ),
            {"label": n.label if taken else length, "price": mem.default_price, "id": n.id},
        )
        # Each branch's member price: the member option's price there, if it set one.
        for b in conn.execute(
            sa.text(
                "SELECT branch_id, price, offered FROM branch_service_prices "
                "WHERE service_variant_id = :v"
            ),
            {"v": mem.id},
        ).all():
            if b.price is None or not b.offered:
                continue
            updated = conn.execute(
                sa.text(
                    "UPDATE branch_service_prices SET member_price = :p, updated_at = now() "
                    "WHERE branch_id = :b AND service_variant_id = :v"
                ),
                {"p": b.price, "b": b.branch_id, "v": n.id},
            ).rowcount
            if not updated:
                conn.execute(
                    sa.text(
                        "INSERT INTO branch_service_prices "
                        "(id, tenant_id, branch_id, service_variant_id, price, member_price, "
                        "offered) VALUES (gen_random_uuid(), :t, :b, :v, NULL, :p, true)"
                    ),
                    {"t": n.tenant_id, "b": b.branch_id, "v": n.id, "p": b.price},
                )
        conn.execute(
            sa.text(
                "UPDATE service_variants SET active = false, updated_at = now() WHERE id = :id"
            ),
            {"id": mem.id},
        )


def upgrade() -> None:
    op.add_column("clients", sa.Column("membership_no", sa.String(30)))
    op.add_column("clients", sa.Column("member_until", sa.Date()))
    op.create_index(
        "uq_clients_membership_no",
        "clients",
        ["tenant_id", sa.text("lower(membership_no)")],
        unique=True,
        postgresql_where=sa.text("membership_no IS NOT NULL"),
    )
    op.add_column("service_variants", sa.Column("member_price", sa.Numeric(10, 2)))
    op.add_column("branch_service_prices", sa.Column("member_price", sa.Numeric(10, 2)))
    op.add_column(
        "booking_items",
        sa.Column("at_member_price", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("branches", sa.Column("membership_fee", sa.Numeric(10, 2)))

    op.create_table(
        "membership_sales",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column(
            "tenant_id", sa.UUID(), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("branch_id", sa.UUID(), sa.ForeignKey("branches.id"), nullable=False),
        sa.Column("client_id", sa.UUID(), sa.ForeignKey("clients.id"), nullable=False),
        sa.Column("membership_no", sa.String(30), nullable=False),
        sa.Column("fee", sa.Numeric(10, 2), nullable=False),
        sa.Column("renewal", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("starts_on", sa.Date(), nullable=False),
        sa.Column("member_until", sa.Date(), nullable=False),
        sa.Column("business_date", sa.Date(), nullable=False),
        sa.Column("sold_by", sa.UUID(), sa.ForeignKey("users.id")),
        sa.Column("sold_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("notes", sa.Text()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "attributes",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="{}",
            nullable=False,
        ),
        sa.CheckConstraint("fee >= 0", name="membership_fee_not_negative"),
    )
    for col in ("tenant_id", "branch_id", "client_id", "business_date"):
        op.create_index(f"ix_membership_sales_{col}", "membership_sales", [col])
    op.execute("ALTER TABLE membership_sales ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON membership_sales "
        "USING (tenant_id = current_setting('app.tenant_id', true)::uuid) "
        "WITH CHECK (tenant_id = current_setting('app.tenant_id', true)::uuid)"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON membership_sales TO {ROLE}")

    op.alter_column("payments", "booking_id", existing_type=sa.UUID(), nullable=True)
    op.add_column(
        "payments",
        sa.Column(
            "membership_sale_id",
            sa.UUID(),
            sa.ForeignKey("membership_sales.id", ondelete="CASCADE"),
        ),
    )
    op.create_index("ix_payments_membership_sale_id", "payments", ["membership_sale_id"])
    op.create_check_constraint(
        "payment_one_owner", "payments", "num_nonnulls(booking_id, membership_sale_id) = 1"
    )

    _merge_member_options()


def downgrade() -> None:
    op.execute("DELETE FROM payments WHERE membership_sale_id IS NOT NULL")
    op.drop_constraint("payment_one_owner", "payments", type_="check")
    op.drop_index("ix_payments_membership_sale_id", table_name="payments")
    op.drop_column("payments", "membership_sale_id")
    op.alter_column("payments", "booking_id", existing_type=sa.UUID(), nullable=False)
    op.drop_table("membership_sales")
    op.drop_column("branches", "membership_fee")
    op.drop_column("booking_items", "at_member_price")
    op.drop_column("branch_service_prices", "member_price")
    op.drop_column("service_variants", "member_price")
    op.drop_index("uq_clients_membership_no", table_name="clients")
    op.drop_column("clients", "member_until")
    op.drop_column("clients", "membership_no")
