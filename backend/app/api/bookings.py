"""Availability, bookings and the day board for the front desk."""

from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import replace
from datetime import date, datetime, time
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.addons import addon_minutes
from app.api.deps import DeskSession, Staff, StaffSession, ensure_branch
from app.api.payments import PaymentIn, PaymentOut, payments_for_booking
from app.business_day import business_date, day_bounds, opening_hours
from app.discounts import redemption_for
from app.discounts import refresh as refresh_discount
from app.lifecycle import InvalidTransition, transition
from app.models import (
    Bed,
    Booking,
    BookingChannel,
    BookingEvent,
    BookingItem,
    BookingStatus,
    BookingType,
    Branch,
    Client,
    Room,
    Service,
    ServiceVariant,
    Shift,
    Therapist,
    TimeBlock,
    User,
)
from app.pay import branch_today, clocked_in_today
from app.payments import PaymentError, held_deposits, record_payment, refund_deposits
from app.scheduling import (
    MAX_GROUP,
    GuestRequest,
    GuestWish,
    NotAvailable,
    Pair,
    SlotTaken,
    check_book_ahead,
    create_booking,
    find_pairs,
    find_slots,
    has_placeholder,
    pick_pairs,
    reprice_for_client,
    reschedule,
    without_booking,
)

router = APIRouter(tags=["bookings"])

Gender = Literal["female", "male"]
Kind = Literal["single", "couple", "group"]
KIND_HELP = (
    "single: one guest. couple: two guests in one couples room or a joined linked pair. "
    "group: 2 to 12 guests, each with their own therapist and bed. Left out: worked out "
    "from the guests and service"
)


class PairOut(BaseModel):
    therapist_id: uuid.UUID
    # Empty for a home service (no room or bed).
    bed_id: uuid.UUID | None
    room_id: uuid.UUID | None


def _branch(session: Session, staff: Staff, branch_id: uuid.UUID) -> Branch:
    ensure_branch(session, staff, branch_id)
    return session.get(Branch, branch_id)


def _booking(session: Session, staff: Staff, booking_id: uuid.UUID) -> Booking:
    booking = session.get(Booking, booking_id)
    if booking is None or not staff.can_access_branch(booking.branch_id):
        raise HTTPException(404, "Booking not found")
    return booking


@router.get("/branches/{branch_id}/availability", response_model=list[PairOut])
def availability(
    ctx: StaffSession,
    branch_id: uuid.UUID,
    variant_id: uuid.UUID,
    starts_at: datetime,
    therapist_id: uuid.UUID | None = None,
    gender: Gender | None = None,
) -> list[Pair]:
    db, staff = ctx
    ensure_branch(db, staff, branch_id)
    try:
        return find_pairs(
            db, branch_id, variant_id, starts_at, therapist_id=therapist_id, gender=gender
        )
    except NotAvailable as e:
        raise HTTPException(404, str(e)) from e


# --- Finding free times ----------------------------------------------------------------


class WishIn(BaseModel):
    therapist_id: uuid.UUID | None = None
    preferred_gender: Gender | None = None
    bed_id: uuid.UUID | None = None
    room_id: uuid.UUID | None = Field(default=None, description="Any free bed in this room")
    variant_id: uuid.UUID | None = Field(
        default=None, description="This guest's own service option (default: the booking's)"
    )
    offset_min: int | None = Field(
        default=None,
        ge=0,
        le=720,
        description="Starts this many minutes after the booking (moving: empty = unchanged)",
    )
    extra_min: int = Field(
        default=0, ge=0, le=600, description="Add-on minutes after the service (searching)"
    )

    def wish(self) -> GuestWish:
        return GuestWish(
            self.therapist_id,
            self.preferred_gender,
            self.bed_id,
            self.room_id,
            variant_id=self.variant_id,
            offset_min=self.offset_min,
            extra_min=self.extra_min,
        )


class SlotsIn(BaseModel):
    variant_id: uuid.UUID
    date: dt.date | None = Field(default=None, description="Search this day (branch calendar)")
    after: datetime | None = Field(default=None, description="Or search from this moment")
    guests: list[WishIn] = Field(min_length=1, max_length=MAX_GROUP)
    exclude_booking_id: uuid.UUID | None = Field(
        default=None, description="Treat this booking's own slots as free (when moving it)"
    )
    limit: int = Field(default=12, ge=1, le=60)
    booking_type: Kind | None = Field(default=None, description=KIND_HELP)


class SlotOut(BaseModel):
    starts_at: datetime
    pairs: list[PairOut]


@router.post("/branches/{branch_id}/slots", response_model=list[SlotOut])
def slots(ctx: StaffSession, branch_id: uuid.UUID, body: SlotsIn) -> list[SlotOut]:
    """Free start times, earliest first, each with the best therapist + bed per guest.

    Searches one business day from opening (or from ``after``) until closing time,
    which may be after midnight.
    """
    db, staff = ctx
    branch = _branch(db, staff, branch_id)
    if body.after is not None:
        day = business_date(branch, body.after)
    elif body.date is not None:
        day = body.date
    else:
        raise HTTPException(422, "Give a date or a start moment")
    moving = _booking(db, staff, body.exclude_booking_id) if body.exclude_booking_id else None
    # A booking already further out can still look for another time on its own day.
    if moving is None or business_date(branch, min(i.starts_at for i in moving.items)) != day:
        try:
            check_book_ahead(branch, opening_hours(branch, day)[0])
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
    opens, closes = opening_hours(branch, day)
    after = max(opens, body.after) if body.after else opens
    wishes = [g.wish() for g in body.guests]

    def search():
        return find_slots(
            db,
            branch_id,
            body.variant_id,
            wishes,
            after=after,
            until=closes,
            limit=body.limit,
            booking_type=body.booking_type,
        )

    try:
        if body.exclude_booking_id:
            with without_booking(db, moving):
                found = search()
        else:
            found = search()
    except (NotAvailable, ValueError) as e:
        raise HTTPException(422, str(e)) from e
    return [
        SlotOut(starts_at=s.starts_at, pairs=[PairOut(**p.__dict__) for p in s.pairs])
        for s in found
    ]


# --- Bookings --------------------------------------------------------------------------


class GuestIn(WishIn):
    guest_client_id: uuid.UUID | None = None
    guest_name: str | None = Field(default=None, max_length=200)
    therapist_requested: bool = False
    addon_ids: list[uuid.UUID] = Field(
        default=[], max_length=10, description="Add-ons right after this guest's service"
    )


class BookingIn(BaseModel):
    id: uuid.UUID | None = Field(
        default=None, description="Chosen by the desk, so a booking sent twice is made once"
    )
    branch_id: uuid.UUID
    client_id: uuid.UUID
    channel_id: uuid.UUID
    variant_id: uuid.UUID
    starts_at: datetime
    guests: list[GuestIn] = Field(min_length=1, max_length=MAX_GROUP)
    notes: str | None = None
    check_in_now: bool = False
    booking_type: Kind | None = Field(default=None, description=KIND_HELP)
    address: str | None = Field(
        default=None, max_length=500, description="Home service: where the therapist goes"
    )
    transport_fee: Decimal = Field(
        default=Decimal(0), ge=0, le=100000, description="Home service: added to the bill"
    )


class AddonLineOut(BaseModel):
    id: uuid.UUID
    addon_id: uuid.UUID
    name: str
    duration_min: int
    price: Decimal


class ItemOut(BaseModel):
    id: uuid.UUID
    service_id: uuid.UUID
    service_name: str
    variant_id: uuid.UUID
    variant_label: str
    therapist_id: uuid.UUID
    therapist_name: str
    # Empty for a home service (no room or bed).
    bed_id: uuid.UUID | None
    bed_label: str | None
    room_id: uuid.UUID | None
    room_name: str | None
    travel_min: int = Field(default=0, description="Home service: away before and after")
    guest_name: str | None
    starts_at: datetime
    ends_at: datetime
    blocked_until: datetime
    price: Decimal
    at_member_price: bool = False
    therapist_requested: bool
    preferred_gender: str | None
    addons: list[AddonLineOut] = []


class EventOut(BaseModel):
    event_type: str
    payload: dict
    user_name: str | None
    occurred_at: datetime


class ClientRef(BaseModel):
    id: uuid.UUID
    name: str
    mobile: str | None
    notes: str | None
    allergies: str | None
    membership_no: str | None = None
    member_until: dt.date | None = None


class DiscountOut(BaseModel):
    code_id: uuid.UUID
    code: str
    description: str | None
    amount: Decimal


class BookingOut(BaseModel):
    id: uuid.UUID
    branch_id: uuid.UUID
    status: str
    client: ClientRef
    channel_id: uuid.UUID
    channel_name: str
    service_id: uuid.UUID = Field(description="The first guest's service")
    service_name: str = Field(description="Every guest's service, e.g. 'Swedish, Hilot'")
    variant_id: uuid.UUID = Field(description="The first guest's option")
    variant_label: str = Field(description="The option's label, or '' when guests differ")
    booking_type: Kind
    guest_count: int
    starts_at: datetime
    ends_at: datetime
    subtotal: Decimal = Field(description="Menu prices of all items")
    discount: DiscountOut | None = None
    total: Decimal = Field(description="What the guest pays: subtotal minus the discount")
    notes: str | None
    home_service: bool = Field(default=False, description="At the client's place, no room")
    address: str | None = None
    transport_fee: Decimal = Field(default=Decimal(0), description="Part of the total")
    amount_paid: Decimal | None
    deposit_held: Decimal = Field(
        default=Decimal(0), description="Deposits taken before the visit, off the bill"
    )
    cancel_reason: str | None
    created_at: datetime
    items: list[ItemOut]
    payments: list[PaymentOut] = []
    events: list[EventOut] = []


def _out(db: Session, b: Booking, *, with_events: bool = False) -> BookingOut:
    items = list(b.items)
    variants = {i.service_variant_id: db.get(ServiceVariant, i.service_variant_id) for i in items}
    variant = variants[items[0].service_variant_id]
    names = list(dict.fromkeys(v.service.name for v in variants.values()))
    client = db.get(Client, b.client_id)
    channel = db.get(BookingChannel, b.channel_id)
    therapists = {
        t.id: t.name
        for t in db.scalars(
            select(Therapist).where(Therapist.id.in_([i.therapist_id for i in items]))
        )
    }
    events: list[EventOut] = []
    if with_events:
        rows = db.execute(
            select(BookingEvent, User.name)
            .outerjoin(User, User.id == BookingEvent.user_id)
            .where(BookingEvent.booking_id == b.id)
            .order_by(BookingEvent.occurred_at, BookingEvent.id)
        )
        events = [
            EventOut(
                event_type=e.event_type,
                payload=e.payload,
                user_name=name,
                occurred_at=e.occurred_at,
            )
            for e, name in rows
        ]
    payments = payments_for_booking(db, b.id)
    # Bookings checked out before payments were logged only noted the amount.
    paid = (b.attributes or {}).get("amount_paid")
    if payments:
        paid = sum((p.amount for p in payments if p.refunded_at is None), Decimal("0.00"))
    deposit_held = sum(
        (p.amount for p in payments if p.deposit and p.refunded_at is None), Decimal("0.00")
    )
    subtotal = sum((i.price + i.addon_total for i in items), Decimal(0))
    r = redemption_for(db, b.id)
    discount = (
        DiscountOut(
            code_id=r.code_id, code=r.code.code, description=r.code.description, amount=r.amount
        )
        if r
        else None
    )
    return BookingOut(
        id=b.id,
        branch_id=b.branch_id,
        status=b.status,
        client=ClientRef(
            id=client.id,
            name=client.name,
            mobile=client.mobile,
            notes=client.notes,
            allergies=client.allergies,
            membership_no=client.membership_no,
            member_until=client.member_until,
        ),
        channel_id=channel.id,
        channel_name=channel.name,
        service_id=variant.service_id,
        service_name=", ".join(names),
        variant_id=variant.id,
        variant_label=variant.label if len(variants) == 1 else "",
        booking_type=b.booking_type,
        guest_count=len(items),
        starts_at=min(i.starts_at for i in items),
        ends_at=max(i.ends_at for i in items),
        subtotal=subtotal,
        discount=discount,
        total=subtotal - (discount.amount if discount else 0) + b.transport_fee,
        notes=b.notes,
        home_service=any(i.bed_id is None for i in items),
        address=b.address,
        transport_fee=b.transport_fee,
        amount_paid=Decimal(paid) if paid is not None else None,
        deposit_held=deposit_held,
        cancel_reason=(b.attributes or {}).get("cancel_reason"),
        created_at=b.created_at,
        items=[
            ItemOut(
                id=i.id,
                service_id=variants[i.service_variant_id].service_id,
                service_name=variants[i.service_variant_id].service.name,
                variant_id=i.service_variant_id,
                variant_label=variants[i.service_variant_id].label,
                therapist_id=i.therapist_id,
                therapist_name=therapists.get(i.therapist_id, "?"),
                bed_id=i.bed_id,
                bed_label=i.bed.label if i.bed else None,
                room_id=i.bed.room_id if i.bed else None,
                room_name=i.bed.room.name if i.bed else None,
                travel_min=i.travel_min,
                guest_name=i.guest_name,
                starts_at=i.starts_at,
                ends_at=i.ends_at,
                blocked_until=i.blocked_until,
                price=i.price,
                at_member_price=i.at_member_price,
                therapist_requested=i.therapist_requested,
                preferred_gender=i.preferred_gender,
                addons=[
                    AddonLineOut(
                        id=a.id,
                        addon_id=a.addon_id,
                        name=a.name,
                        duration_min=a.duration_min,
                        price=a.price,
                    )
                    for a in i.addons
                ],
            )
            for i in items
        ],
        payments=payments,
        events=events,
    )


def _check_refs(db: Session, client_id: uuid.UUID | None, channel_id: uuid.UUID | None) -> None:
    # Row-level security already hides other spas' rows, so a foreign id is "not found".
    if client_id is not None and db.get(Client, client_id) is None:
        raise HTTPException(422, "Client not found")
    if channel_id is not None:
        channel = db.get(BookingChannel, channel_id)
        if channel is None or not channel.active:
            raise HTTPException(422, "Choose an active booking channel")


@router.post("/bookings", response_model=BookingOut, status_code=201)
def post_booking(ctx: DeskSession, body: BookingIn) -> BookingOut:
    """Book the given therapist + bed per guest, or auto-pick the best pair if omitted."""
    db, staff = ctx
    ensure_branch(db, staff, body.branch_id)
    if body.id is not None:
        existing = db.get(Booking, body.id)
        if existing is not None:
            if existing.branch_id != body.branch_id:
                raise HTTPException(409, "That booking id is already used")
            return _out(db, existing)
    _check_refs(db, body.client_id, body.channel_id)
    chosen = {g.variant_id or body.variant_id for g in body.guests}
    if body.check_in_now and any(
        (v := db.get(ServiceVariant, vid)) is not None and v.service.placeholder for vid in chosen
    ):
        raise HTTPException(422, "Choose the service for a walk-in")
    if body.check_in_now and any(
        (v := db.get(ServiceVariant, vid)) is not None and v.service.home_service for vid in chosen
    ):
        raise HTTPException(422, "A home service is booked ahead, not as a walk-in")
    try:
        pairs = pick_pairs(
            db,
            body.branch_id,
            body.variant_id,
            body.starts_at,
            [replace(g.wish(), extra_min=addon_minutes(db, g.addon_ids)) for g in body.guests],
            booking_type=body.booking_type,
        )
        booking = create_booking(
            db,
            tenant_id=staff.tenant_id,
            branch_id=body.branch_id,
            client_id=body.client_id,
            channel_id=body.channel_id,
            variant_id=body.variant_id,
            starts_at=body.starts_at,
            guests=[
                GuestRequest(
                    pair=p,
                    guest_client_id=g.guest_client_id,
                    guest_name=g.guest_name,
                    therapist_requested=g.therapist_requested,
                    preferred_gender=g.preferred_gender,
                    variant_id=g.variant_id,
                    offset_min=g.offset_min or 0,
                    addon_ids=tuple(g.addon_ids),
                )
                for p, g in zip(pairs, body.guests, strict=True)
            ],
            user_id=staff.user.id,
            notes=body.notes,
            status=BookingStatus.checked_in if body.check_in_now else BookingStatus.booked,
            booking_id=body.id,
            booking_type=body.booking_type,
            address=body.address,
            transport_fee=body.transport_fee,
        )
    except SlotTaken as e:
        raise HTTPException(409, str(e)) from e
    except (NotAvailable, ValueError) as e:
        raise HTTPException(422, str(e)) from e
    return _out(db, booking)


@router.get("/bookings/{booking_id}", response_model=BookingOut)
def get_booking(ctx: StaffSession, booking_id: uuid.UUID) -> BookingOut:
    db, staff = ctx
    return _out(db, _booking(db, staff, booking_id), with_events=True)


class BookingEdit(BaseModel):
    client_id: uuid.UUID | None = None
    channel_id: uuid.UUID | None = None
    notes: str | None = None
    address: str | None = Field(default=None, max_length=500, description="Home service only")
    transport_fee: Decimal | None = Field(default=None, ge=0, le=100000)


@router.patch("/bookings/{booking_id}", response_model=BookingOut)
def edit_booking(ctx: DeskSession, booking_id: uuid.UUID, body: BookingEdit) -> BookingOut:
    """Change the booking's client, channel or notes. Only the fields sent are changed."""
    db, staff = ctx
    booking = _booking(db, staff, booking_id)
    changes = body.model_dump(exclude_unset=True)
    _check_refs(db, changes.get("client_id"), changes.get("channel_id"))
    if changes.get("client_id") is None:
        changes.pop("client_id", None)
    if changes.get("channel_id") is None:
        changes.pop("channel_id", None)
    if "transport_fee" in changes and changes["transport_fee"] is None:
        changes.pop("transport_fee")
    if "address" in changes:
        changes["address"] = (changes["address"] or "").strip() or None
    if {"address", "transport_fee"} & changes.keys():
        if not any(i.bed_id is None for i in booking.items):
            raise HTTPException(422, "Address and transport fee are for a home service")
        if "address" in changes and not changes["address"]:
            raise HTTPException(422, "A home service needs the client's address")
    before = {k: getattr(booking, k) for k in changes}
    for k, v in changes.items():
        setattr(booking, k, v)
    if changes:
        db.add(
            BookingEvent(
                tenant_id=booking.tenant_id,
                booking_id=booking.id,
                event_type="booking.edited",
                payload={
                    "from": {k: str(v) if v is not None else None for k, v in before.items()},
                    "to": {k: str(v) if v is not None else None for k, v in changes.items()},
                },
                user_id=staff.user.id,
            )
        )
        db.flush()
        if "client_id" in changes:
            # A member gets member prices; another client may not.
            reprice_for_client(db, booking)
        refresh_discount(db, booking)
    return _out(db, booking, with_events=True)


class RescheduleIn(BaseModel):
    starts_at: datetime
    variant_id: uuid.UUID | None = Field(default=None, description="Change the length/service")
    guests: list[WishIn] | None = Field(
        default=None, description="Per guest: a therapist, gender or bed. Empty = any"
    )


@router.post("/bookings/{booking_id}/reschedule", response_model=BookingOut)
def post_reschedule(ctx: DeskSession, booking_id: uuid.UUID, body: RescheduleIn) -> BookingOut:
    """Move a booking. Every guest moves together; a couple stays in couple space."""
    db, staff = ctx
    booking = _booking(db, staff, booking_id)
    try:
        reschedule(
            db,
            booking,
            starts_at=body.starts_at,
            variant_id=body.variant_id,
            wishes=[g.wish() for g in body.guests] if body.guests else None,
            user_id=staff.user.id,
        )
    except SlotTaken as e:
        raise HTTPException(409, str(e)) from e
    except (NotAvailable, ValueError) as e:
        raise HTTPException(422, str(e)) from e
    db.refresh(booking)
    refresh_discount(db, booking)
    return _out(db, booking, with_events=True)


class StatusIn(BaseModel):
    reason: str | None = Field(default=None, max_length=500, description="Why it was cancelled")
    amount_paid: Decimal | None = Field(
        default=None, ge=0, description="Noted at check-out (older clients; prefer payments)"
    )
    payments: list[PaymentIn] = Field(
        default=[], description="Logged at check-out: one line per method (split payments)"
    )
    deposit: Literal["refund", "keep"] | None = Field(
        default=None, description="Cancelling a booking with a deposit: give it back or keep it"
    )


@router.post("/bookings/{booking_id}/status/{to}", response_model=BookingOut)
def post_status(
    ctx: DeskSession,
    booking_id: uuid.UUID,
    to: BookingStatus,
    body: StatusIn | None = None,
) -> BookingOut:
    db, staff = ctx
    booking = _booking(db, staff, booking_id)
    change_status(db, staff, booking, to, body or StatusIn())
    return _out(db, booking, with_events=True)


# A booking that only holds a time slot needs its real service before these.
SERVICE_NEEDED = (BookingStatus.checked_in, BookingStatus.in_service, BookingStatus.completed)


def change_status(
    db: Session,
    staff: Staff,
    booking: Booking,
    to: BookingStatus,
    body: StatusIn,
    *,
    at: datetime | None = None,
) -> None:
    """Move the booking on (check in, start, complete with payments, cancel...).

    ``at``: when the desk did it, if it was offline then (payments keep that time)."""
    note: dict[str, str] = {}
    if body.reason and to in (BookingStatus.cancelled, BookingStatus.no_show):
        note["cancel_reason"] = body.reason
    if body.payments and to != BookingStatus.completed:
        raise HTTPException(422, "Payments are logged when the booking is completed")
    if to in SERVICE_NEEDED and has_placeholder(db, booking):
        raise HTTPException(422, "Choose the service first: this booking only holds a time slot")
    if body.payments:
        body.amount_paid = sum((p.amount for p in body.payments), Decimal(0))
    if body.amount_paid is not None and to == BookingStatus.completed:
        note["amount_paid"] = str(body.amount_paid)
    if at is not None:
        note["offline_at"] = at.isoformat()
    held = (
        held_deposits(db, booking.id)
        if to in (BookingStatus.cancelled, BookingStatus.no_show)
        else []
    )
    if held and to == BookingStatus.cancelled and body.deposit is None:
        total = sum((p.amount for p in held), Decimal(0))
        raise HTTPException(
            422, f"This booking has a deposit of ₱{total:,.2f}: choose to refund it or keep it"
        )
    try:
        transition(db, booking, to, user_id=staff.user.id, note=note)
    except InvalidTransition as e:
        raise HTTPException(409, str(e)) from e
    try:
        for line in body.payments:
            record_payment(db, booking, line.line(), user_id=staff.user.id, recorded_at=at)
        if held and to == BookingStatus.cancelled and body.deposit == "refund":
            refund_deposits(db, booking, user_id=staff.user.id, at=at)
        elif held:
            # Kept: a no-show, or the desk chose to keep it on a cancel. It stays income.
            db.add(
                BookingEvent(
                    tenant_id=booking.tenant_id,
                    booking_id=booking.id,
                    event_type="deposit.kept",
                    payload={"amount": str(sum((p.amount for p in held), Decimal(0)))},
                    user_id=staff.user.id,
                )
            )
            db.flush()
    except PaymentError as e:
        # The whole request is one transaction, so the status change is undone too.
        raise HTTPException(422, str(e)) from e
    note.pop("offline_at", None)
    if note:
        booking.attributes = {**(booking.attributes or {}), **note}
        db.flush()


# --- Day board -------------------------------------------------------------------------


class Span(BaseModel):
    starts_at: datetime
    ends_at: datetime


class BoardTherapist(BaseModel):
    id: uuid.UUID
    name: str
    gender: str
    colour: str | None
    shifts: list[Span]
    clocked_in_at: datetime | None = Field(
        default=None, description="When they clocked in, if clocked in right now"
    )


class BoardBed(BaseModel):
    id: uuid.UUID
    label: str
    room_id: uuid.UUID
    room_name: str
    room_type: str
    linked_room_id: uuid.UUID | None = Field(
        default=None, description="The room this one can be joined with into a couples room"
    )


class BoardBlock(BaseModel):
    id: uuid.UUID
    therapist_id: uuid.UUID | None
    bed_id: uuid.UUID | None
    starts_at: datetime
    ends_at: datetime
    reason: str


class BoardItem(BaseModel):
    id: uuid.UUID
    booking_id: uuid.UUID
    therapist_id: uuid.UUID
    bed_id: uuid.UUID | None = Field(description="Empty for a home service")
    travel_min: int = Field(default=0, description="Home service: therapist away before/after")
    address: str | None = Field(default=None, description="Home service: where to go")
    starts_at: datetime
    ends_at: datetime
    blocked_from: datetime
    blocked_until: datetime
    status: str
    client_name: str
    guest_name: str | None
    service_name: str
    variant_label: str
    channel_name: str
    therapist_requested: bool
    preferred_gender: str | None
    addons: list[str] = Field(default=[], description="Add-on names on this guest")
    guest_count: int = Field(description="Guests in the whole booking")
    booking_type: Kind
    couples: bool = Field(description="A couple booking: its rooms are joined for it")
    has_notes: bool


class BoardOut(BaseModel):
    date: dt.date
    timezone: str
    opens_at: time
    closes_at: time
    day_starts_at: time = Field(
        description="The board runs from this time to the same time next day"
    )
    therapists: list[BoardTherapist]
    beds: list[BoardBed]
    blocks: list[BoardBlock]
    items: list[BoardItem]


@router.get("/branches/{branch_id}/board", response_model=BoardOut)
def board(
    ctx: StaffSession,
    branch_id: uuid.UUID,
    day: Annotated[date, Query(alias="date")],
    include_cancelled: bool = False,
) -> BoardOut:
    """Everything the day board shows for one branch and one day."""
    db, staff = ctx
    branch = _branch(db, staff, branch_id)
    start, end = day_bounds(branch, day)

    shifts: dict[uuid.UUID, list[Span]] = {}
    for s in db.scalars(
        select(Shift)
        .where(Shift.branch_id == branch_id, Shift.starts_at < end, Shift.ends_at > start)
        .order_by(Shift.starts_at)
    ):
        shifts.setdefault(s.therapist_id, []).append(Span(starts_at=s.starts_at, ends_at=s.ends_at))
    clocked = clocked_in_today(db, branch) if day == branch_today(branch) else {}
    therapists = [
        BoardTherapist(
            id=t.id,
            name=t.name,
            gender=t.gender,
            colour=t.display_colour,
            shifts=shifts.get(t.id, []),
            clocked_in_at=clocked.get(t.id),
        )
        for t in db.scalars(
            select(Therapist)
            .where(Therapist.branch_id == branch_id, Therapist.active.is_(True))
            .order_by(Therapist.name)
        )
    ]
    beds = [
        BoardBed(
            id=b.id,
            label=b.label,
            room_id=r.id,
            room_name=r.name,
            room_type=r.room_type,
            linked_room_id=r.linked_room_id,
        )
        for b, r in db.execute(
            select(Bed, Room)
            .join(Room, Room.id == Bed.room_id)
            .where(Room.branch_id == branch_id, Room.active.is_(True), Bed.active.is_(True))
            .order_by(Room.name, Bed.label)
        )
    ]
    t_ids = [t.id for t in therapists]
    b_ids = [b.id for b in beds]
    blocks = [
        BoardBlock(
            id=tb.id,
            therapist_id=tb.therapist_id,
            bed_id=tb.bed_id,
            starts_at=tb.starts_at,
            ends_at=tb.ends_at,
            reason=tb.reason,
        )
        for tb in db.scalars(
            select(TimeBlock).where(
                (TimeBlock.therapist_id.in_(t_ids)) | (TimeBlock.bed_id.in_(b_ids)),
                TimeBlock.starts_at < end,
                TimeBlock.ends_at > start,
            )
        )
    ]

    q = (
        select(BookingItem, Booking, Client.name, Service, ServiceVariant, BookingChannel.name)
        .join(Booking, Booking.id == BookingItem.booking_id)
        .join(Client, Client.id == Booking.client_id)
        .join(ServiceVariant, ServiceVariant.id == BookingItem.service_variant_id)
        .join(Service, Service.id == ServiceVariant.service_id)
        .join(BookingChannel, BookingChannel.id == Booking.channel_id)
        .where(
            Booking.branch_id == branch_id,
            BookingItem.starts_at < end,
            BookingItem.ends_at > start,
        )
        .order_by(BookingItem.starts_at)
    )
    if not include_cancelled:
        q = q.where(BookingItem.status.notin_([BookingStatus.cancelled, BookingStatus.no_show]))
    rows = list(db.execute(q))
    sizes: dict[uuid.UUID, int] = {}
    for _i, b, *_ in rows:
        sizes[b.id] = sizes.get(b.id, 0) + 1
    items = [
        BoardItem(
            id=i.id,
            booking_id=b.id,
            therapist_id=i.therapist_id,
            bed_id=i.bed_id,
            travel_min=i.travel_min,
            address=b.address,
            starts_at=i.starts_at,
            ends_at=i.ends_at,
            blocked_from=i.blocked_from,
            blocked_until=i.blocked_until,
            status=i.status,
            client_name=client_name,
            guest_name=i.guest_name,
            service_name=svc.name,
            variant_label=v.label,
            addons=[a.name for a in i.addons],
            channel_name=channel_name,
            therapist_requested=i.therapist_requested,
            preferred_gender=i.preferred_gender,
            guest_count=sizes.get(b.id, 1),
            booking_type=b.booking_type,
            couples=b.booking_type == BookingType.couple,
            has_notes=bool(b.notes),
        )
        for i, b, client_name, svc, v, channel_name in rows
    ]
    return BoardOut(
        date=day,
        timezone=branch.timezone,
        opens_at=branch.opens_at,
        closes_at=branch.closes_at,
        day_starts_at=branch.day_starts_at,
        therapists=therapists,
        beds=beds,
        blocks=blocks,
        items=items,
    )
