"""Memberships: selling one at the front desk, and who counts as a member.

A client is a member while they have a membership number and their membership has not
ended (``member_until``; empty = no end date). Members pay the member price of a service
(see ``app.scheduling.guest_charges``).

Selling a membership records a ``MembershipSale`` with ordinary payments, so the money
goes through the accountant's check and into the accounts like any other sale. A sale to
a client who is already a member renews it: the new year starts the day after the
current one ends.
"""

from __future__ import annotations

import calendar
import re
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.business_day import business_date
from app.models import Branch, Client, MembershipSale
from app.pay import branch_today
from app.payments import PaymentError, PaymentLine, new_payment

# How long a membership is good for, from the day it is sold (or renewed).
MEMBERSHIP_MONTHS = 12


class MembershipError(ValueError):
    pass


def add_months(day: date, months: int) -> date:
    """The same day ``months`` later (the 29th-31st fall back to the month's last day)."""
    y, m = divmod(day.month - 1 + months, 12)
    year, month = day.year + y, m + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def term(starts_on: date) -> date:
    """Last day of a membership that starts on ``starts_on``."""
    return add_months(starts_on, MEMBERSHIP_MONTHS) - timedelta(days=1)


def clean_number(value: str | None) -> str | None:
    value = re.sub(r"\s+", " ", (value or "").strip())
    return value or None


def number_taken(session: Session, number: str, own_client: uuid.UUID | None) -> str | None:
    """Name of another client who has this membership number, if any."""
    q = select(Client.name).where(func.lower(Client.membership_no) == number.lower())
    if own_client is not None:
        q = q.where(Client.id != own_client)
    return session.scalar(q.limit(1))


def next_number(session: Session) -> str:
    """The number after the highest all-digit membership number, e.g. 00042."""
    numbers = session.scalars(
        select(Client.membership_no).where(Client.membership_no.op("~")(r"^[0-9]{1,12}$"))
    ).all()
    top = max((int(n) for n in numbers), default=0)
    width = max([5, *(len(n) for n in numbers)])
    return str(top + 1).zfill(width)


def sell(
    session: Session,
    *,
    branch: Branch,
    client: Client,
    payments: list[PaymentLine],
    user_id: uuid.UUID | None,
    membership_no: str | None = None,
    notes: str | None = None,
    sale_id: uuid.UUID | None = None,
    at: datetime | None = None,
) -> MembershipSale:
    """Sell (or renew) a membership at ``branch`` for the branch's fee.

    ``membership_no``: the number on the card; empty = keep the client's number, or give
    the next free one. The payments must add up to the fee."""
    if branch.membership_fee is None:
        raise MembershipError(
            f"Memberships are not sold at {branch.name} yet. A manager sets the fee in "
            "Setup > Services and prices."
        )
    if sale_id is not None and session.get(MembershipSale, sale_id) is not None:
        raise MembershipError("This membership sale was already logged")
    fee = branch.membership_fee
    paid = sum((p.amount for p in payments), Decimal(0))
    if paid != fee:
        raise MembershipError(
            f"The payments add up to ₱{paid:,.2f}; the membership fee is ₱{fee:,.2f}"
        )

    number = clean_number(membership_no) or client.membership_no or next_number(session)
    if other := number_taken(session, number, client.id):
        raise MembershipError(f"Membership no. {number} already belongs to {other}")

    today = business_date(branch, at) if at else branch_today(branch)
    renewal = client.membership_no is not None and (
        client.member_until is None or client.member_until >= today
    )
    starts_on = today
    if renewal and client.member_until is not None:
        starts_on = client.member_until + timedelta(days=1)
    until = term(starts_on)

    sale = MembershipSale(
        id=sale_id or uuid.uuid4(),
        tenant_id=client.tenant_id,
        branch_id=branch.id,
        client_id=client.id,
        membership_no=number,
        fee=fee,
        renewal=renewal,
        starts_on=starts_on,
        member_until=until,
        business_date=today,
        sold_by=user_id,
        notes=notes,
    )
    if at is not None:
        sale.sold_at = at
    session.add(sale)
    session.flush()
    try:
        for line in payments:
            new_payment(
                session,
                tenant_id=client.tenant_id,
                branch_id=branch.id,
                line=line,
                user_id=user_id,
                recorded_at=at,
                membership_sale_id=sale.id,
            )
    except PaymentError as e:
        raise MembershipError(str(e)) from e
    client.membership_no = number
    client.member_until = until
    session.flush()
    return sale
