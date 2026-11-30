"""Memberships: the fee per branch (Setup), selling one at the desk, and a client's
membership number.

Who may do what:
  * the front desk sells and renews memberships (with payments, like a check-out);
  * a manager sets the fee at their branch, and can enter or correct a client's
    membership number and end date by hand (for cards given out before the system).
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.api.deps import DeskSession, ManagerSession, StaffSession, ensure_branch
from app.api.payments import PaymentIn, PaymentOut, payments_for_sale
from app.discounts import refresh as refresh_discount
from app.memberships import (
    MEMBERSHIP_MONTHS,
    MembershipError,
    clean_number,
    next_number,
    number_taken,
    sell,
)
from app.models import Booking, BookingItem, Branch, Client, MembershipSale, User
from app.scheduling import REPRICEABLE, reprice_for_client

router = APIRouter(tags=["memberships"])


def reprice_open_bookings(session: Session, client_id: uuid.UUID) -> None:
    """The client's bookings not yet checked out switch to member (or normal) prices."""
    for booking in session.scalars(
        select(Booking).where(
            or_(
                Booking.client_id == client_id,
                Booking.id.in_(
                    select(BookingItem.booking_id).where(BookingItem.guest_client_id == client_id)
                ),
            ),
            Booking.status.in_(REPRICEABLE),
        )
    ):
        if reprice_for_client(session, booking):
            refresh_discount(session, booking)


# --- Fee per branch (Setup) -------------------------------------------------------------


class MembershipSettings(BaseModel):
    branch_id: uuid.UUID
    fee: Decimal | None = Field(description="Empty = memberships are not sold at this branch")
    months: int = Field(description="How long a membership is good for")
    next_number: str = Field(description="The number a new member gets if none is typed")


class FeeIn(BaseModel):
    fee: Decimal | None = Field(default=None, ge=0, description="Empty = not sold here")


def _settings(session: Session, branch: Branch) -> MembershipSettings:
    return MembershipSettings(
        branch_id=branch.id,
        fee=branch.membership_fee,
        months=MEMBERSHIP_MONTHS,
        next_number=next_number(session),
    )


@router.get("/branches/{branch_id}/membership", response_model=MembershipSettings)
def get_settings(ctx: StaffSession, branch_id: uuid.UUID) -> MembershipSettings:
    session, staff = ctx
    ensure_branch(session, staff, branch_id)
    return _settings(session, session.get(Branch, branch_id))


@router.put("/branches/{branch_id}/membership", response_model=MembershipSettings)
def set_fee(ctx: ManagerSession, branch_id: uuid.UUID, body: FeeIn) -> MembershipSettings:
    session, staff = ctx
    ensure_branch(session, staff, branch_id)
    branch = session.get(Branch, branch_id)
    branch.membership_fee = body.fee
    session.flush()
    return _settings(session, branch)


# --- Sales ------------------------------------------------------------------------------


class SaleIn(BaseModel):
    id: uuid.UUID | None = Field(
        default=None, description="Chosen by the desk, so a sale sent twice is made once"
    )
    branch_id: uuid.UUID
    membership_no: str | None = Field(
        default=None, max_length=30, description="On the card. Empty = keep / next number"
    )
    payments: list[PaymentIn] = Field(default=[], description="Must add up to the fee")
    notes: str | None = Field(default=None, max_length=500)


class SaleOut(BaseModel):
    id: uuid.UUID
    branch_id: uuid.UUID
    branch_name: str
    client_id: uuid.UUID
    membership_no: str
    fee: Decimal
    renewal: bool
    starts_on: date
    member_until: date
    business_date: date
    sold_by_name: str | None
    sold_at: datetime
    notes: str | None
    payments: list[PaymentOut]


def _sale_out(session: Session, sale: MembershipSale) -> SaleOut:
    branch = session.get(Branch, sale.branch_id)
    seller = session.get(User, sale.sold_by) if sale.sold_by else None
    return SaleOut(
        id=sale.id,
        branch_id=sale.branch_id,
        branch_name=branch.name,
        client_id=sale.client_id,
        membership_no=sale.membership_no,
        fee=sale.fee,
        renewal=sale.renewal,
        starts_on=sale.starts_on,
        member_until=sale.member_until,
        business_date=sale.business_date,
        sold_by_name=seller.name if seller else None,
        sold_at=sale.sold_at,
        notes=sale.notes,
        payments=payments_for_sale(session, sale.id),
    )


def _client(session: Session, client_id: uuid.UUID) -> Client:
    client = session.get(Client, client_id)
    if client is None:
        raise HTTPException(404, "Client not found")
    return client


@router.post("/clients/{client_id}/memberships", response_model=SaleOut, status_code=201)
def sell_membership(ctx: DeskSession, client_id: uuid.UUID, body: SaleIn) -> SaleOut:
    """Sell a membership to the client (or renew theirs) at the branch's fee."""
    session, staff = ctx
    ensure_branch(session, staff, body.branch_id)
    client = _client(session, client_id)
    if body.id is not None and (existing := session.get(MembershipSale, body.id)) is not None:
        if existing.client_id != client.id:
            raise HTTPException(409, "That sale id is already used")
        return _sale_out(session, existing)
    try:
        sale = sell(
            session,
            branch=session.get(Branch, body.branch_id),
            client=client,
            payments=[p.line() for p in body.payments],
            user_id=staff.user.id,
            membership_no=body.membership_no,
            notes=(body.notes or "").strip() or None,
            sale_id=body.id,
        )
    except MembershipError as e:
        raise HTTPException(422, str(e)) from e
    reprice_open_bookings(session, client.id)
    return _sale_out(session, sale)


@router.get("/clients/{client_id}/memberships", response_model=list[SaleOut])
def client_sales(ctx: StaffSession, client_id: uuid.UUID) -> list[SaleOut]:
    """Memberships sold to the client, newest first."""
    session, _ = ctx
    _client(session, client_id)
    sales = session.scalars(
        select(MembershipSale)
        .where(MembershipSale.client_id == client_id)
        .order_by(MembershipSale.sold_at.desc())
    )
    return [_sale_out(session, s) for s in sales]


# --- Correcting a client's membership by hand ------------------------------------------


class MembershipIn(BaseModel):
    membership_no: str | None = Field(
        default=None, max_length=30, description="Empty = not a member"
    )
    member_until: date | None = Field(default=None, description="Empty = no end date")


class MembershipOut(BaseModel):
    client_id: uuid.UUID
    membership_no: str | None
    member_until: date | None


@router.put("/clients/{client_id}/membership", response_model=MembershipOut)
def set_membership(ctx: ManagerSession, client_id: uuid.UUID, body: MembershipIn) -> MembershipOut:
    """Enter or fix a client's membership number and end date without a sale."""
    session, _ = ctx
    client = _client(session, client_id)
    number = clean_number(body.membership_no)
    if number and (other := number_taken(session, number, client.id)):
        raise HTTPException(409, f"Membership no. {number} already belongs to {other}")
    client.membership_no = number
    client.member_until = body.member_until if number else None
    session.flush()
    reprice_open_bookings(session, client.id)
    return MembershipOut(
        client_id=client.id, membership_no=client.membership_no, member_until=client.member_until
    )
