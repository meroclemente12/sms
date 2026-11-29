"""Attachments: photos and PDFs on guest payments and ledger entries.

The files are in storage (Cloudflare R2 in production, see app.storage); each row says
which payment or ledger entry a file belongs to, who added it, and whether it was
removed or replaced. Exactly one of payment_id / fund_transaction_id is set.

Revision ID: 0012
Revises: 0011
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0012"
down_revision: str | Sequence[str] | None = "0011"
branch_labels = None
depends_on = None

ROLE = "banahaw_app"


def upgrade() -> None:
    op.create_table(
        "attachments",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.UUID(),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("branch_id", sa.UUID(), sa.ForeignKey("branches.id"), nullable=False),
        sa.Column("payment_id", sa.UUID(), sa.ForeignKey("payments.id", ondelete="CASCADE")),
        sa.Column(
            "fund_transaction_id",
            sa.UUID(),
            sa.ForeignKey("fund_transactions.id", ondelete="CASCADE"),
        ),
        sa.Column("object_key", sa.String(300), nullable=False, unique=True),
        sa.Column("content_type", sa.String(100), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("filename", sa.String(200)),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("uploaded_by", sa.UUID(), sa.ForeignKey("users.id")),
        sa.Column("uploaded_at", sa.DateTime(timezone=True)),
        sa.Column("replaces_id", sa.UUID(), sa.ForeignKey("attachments.id")),
        sa.Column("removed_at", sa.DateTime(timezone=True)),
        sa.Column("removed_by", sa.UUID(), sa.ForeignKey("users.id")),
        sa.Column("remove_note", sa.Text()),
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
        sa.CheckConstraint(
            "num_nonnulls(payment_id, fund_transaction_id) = 1", name="attachment_one_owner"
        ),
        sa.CheckConstraint("size_bytes > 0", name="attachment_size_positive"),
        sa.CheckConstraint("status IN ('uploading', 'ready')", name="status_allowed"),
    )
    for col in ("tenant_id", "branch_id", "payment_id", "fund_transaction_id"):
        op.create_index(f"ix_attachments_{col}", "attachments", [col])
    op.execute("ALTER TABLE attachments ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON attachments "
        "USING (tenant_id = current_setting('app.tenant_id', true)::uuid) "
        "WITH CHECK (tenant_id = current_setting('app.tenant_id', true)::uuid)"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON attachments TO {ROLE}")


def downgrade() -> None:
    op.drop_table("attachments")
