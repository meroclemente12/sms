"""Reservations with a time slot but no service yet.

``services.placeholder`` marks one hidden service per spa, "Service to be chosen", with
60, 90 and 120 min options at ₱0. The desk books it to hold a therapist (any skills) and a
bed; the real service is chosen at check-in, which re-prices the guest and may make the
booking longer. Its bed type is the one most services use.

Revision ID: 0020
Revises: 0019
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0020"
down_revision: str | Sequence[str] | None = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "services",
        sa.Column("placeholder", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_index(
        "uq_services_placeholder",
        "services",
        ["tenant_id"],
        unique=True,
        postgresql_where=sa.text("placeholder"),
    )
    conn = op.get_bind()
    for (tenant_id,) in conn.execute(sa.text("SELECT id FROM tenants")).all():
        bed_type = conn.scalar(
            sa.text(
                "SELECT bt.id FROM bed_types bt LEFT JOIN services s ON s.bed_type_id = bt.id "
                "WHERE bt.tenant_id = :t GROUP BY bt.id ORDER BY count(s.id) DESC, bt.id LIMIT 1"
            ),
            {"t": tenant_id},
        )
        if bed_type is None:
            continue  # created when the spa adds its first bed type
        service_id = conn.scalar(
            sa.text(
                "INSERT INTO services (id, tenant_id, name, bed_type_id, buffer_before_min, "
                "buffer_after_min, guest_count, active, placeholder) VALUES "
                "(gen_random_uuid(), :t, 'Service to be chosen', :b, 0, 20, 1, true, true) "
                "RETURNING id"
            ),
            {"t": tenant_id, "b": bed_type},
        )
        for minutes in (60, 90, 120):
            conn.execute(
                sa.text(
                    "INSERT INTO service_variants (id, tenant_id, service_id, label, "
                    "duration_min, default_price, commission, active) VALUES "
                    "(gen_random_uuid(), :t, :s, :l, :m, 0, 0, true)"
                ),
                {"t": tenant_id, "s": service_id, "l": f"{minutes} min", "m": minutes},
            )


def downgrade() -> None:
    op.execute(
        "DELETE FROM service_variants WHERE service_id IN "
        "(SELECT id FROM services WHERE placeholder)"
    )
    op.execute("DELETE FROM services WHERE placeholder")
    op.drop_index("uq_services_placeholder", table_name="services")
    op.drop_column("services", "placeholder")
