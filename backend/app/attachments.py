"""Counting the files attached to payments and ledger entries (see app.api.attachments)."""

from __future__ import annotations

import uuid
from collections.abc import Iterable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Attachment, AttachmentStatus

# Enough for a receipt, its back, and a few replacements.
MAX_PER_OWNER = 10


def counts(
    session: Session,
    *,
    payment_ids: Iterable[uuid.UUID] = (),
    transaction_ids: Iterable[uuid.UUID] = (),
) -> dict[uuid.UUID, int]:
    """How many files (not removed) each payment / ledger entry has."""
    out: dict[uuid.UUID, int] = {}
    for col, ids in (
        (Attachment.payment_id, list(payment_ids)),
        (Attachment.fund_transaction_id, list(transaction_ids)),
    ):
        if not ids:
            continue
        q = (
            select(col, func.count())
            .where(
                col.in_(ids),
                Attachment.status == AttachmentStatus.ready,
                Attachment.removed_at.is_(None),
            )
            .group_by(col)
        )
        out |= dict(session.execute(q).all())
    return out
