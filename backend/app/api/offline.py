"""The front desk without internet: what it keeps, how its changes come back, and clashes.

* ``GET /branches/{id}/offline-pack``: everything the desk needs to keep working for a
  few days without the server: the menu, therapists and skills, beds, the board for the
  coming days, today's bookings, recent clients and the discount codes it may use.
* ``POST /sync``: the changes the desk made while offline, in the order it made them.
  Each carries its own id, so a change sent twice is applied once.
* A booking made offline whose therapist or bed was taken by then is not lost: it is
  kept with status ``conflict`` (holding nothing) until the desk fixes it, from
  ``GET /branches/{id}/conflicts``, ``GET /bookings/{id}/suggestions`` and
  ``POST /bookings/{id}/resolve``. Each branch may let the server fix such a clash by
  itself when the guest did not ask for a therapist (``branches.auto_fix_clashes``).
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import false, func, or_, select
from sqlalchemy.orm import Session

from app.api.bookings import (
    BoardOut,
    BookingEdit,
    BookingIn,
    BookingOut,
    RescheduleIn,
    SlotOut,
    StatusIn,
    WishIn,
    _booking,
    _check_refs,
    _out,
    board,
    change_status,
    edit_booking,
    post_booking,
    post_reschedule,
)
from app.api.clients import ClientIn, ClientOut, create_client
from app.api.deps import DeskSession, Staff, ensure_branch
from app.api.discounts import ApplyIn, delete_discount, put_discount
from app.api.funds import TransactionIn, record_transaction
from app.api.payments import MethodOut, list_methods
from app.api.setup import (
    ChannelOut,
    PriceOut,
    ServiceOut,
    TherapistOut,
    list_channels,
    list_prices,
    list_services,
    list_therapists,
)
from app.business_day import business_date, opening_hours
from app.discounts import use_count
from app.lifecycle import ALLOWED
from app.models import (
    ACTIVE_STATUSES,
    Bed,
    Booking,
    BookingItem,
    BookingStatus,
    BookingType,
    Branch,
    Client,
    DiscountCode,
    Room,
    Shift,
    SyncOp,
    Therapist,
    TherapistAttendance,
    TimeBlock,
)
from app.pay import ClockError, branch_today, clock_in, clock_out, now
from app.scheduling import (
    GuestRequest,
    GuestWish,
    NotAvailable,
    SlotTaken,
    create_booking,
    find_slots,
    layout,
    pick_pairs,
    resolve_conflict,
)

router = APIRouter(tags=["offline"])

TAKEN = "Its therapist or bed was taken by the time it was sent"

# A change made offline keeps the time it was made, within reason: never in the future,
# and never more than a week back (an older clock is more likely wrong than offline).
OLDEST = timedelta(days=7)


def _when(at: datetime) -> datetime:
    current = now()
    if at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    return max(min(at, current), current - OLDEST)


# --- The offline pack -------------------------------------------------------------------


class PackBranch(BaseModel):
    id: uuid.UUID
    name: str
    timezone: str
    opens_at: Any
    closes_at: Any
    day_starts_at: Any
    auto_fix_clashes: bool
    book_ahead_days: int


class PackBed(BaseModel):
    id: uuid.UUID
    label: str
    room_id: uuid.UUID
    room_name: str
    room_type: str
    bed_type_id: uuid.UUID
    linked_room_id: uuid.UUID | None = None


class PackCode(BaseModel):
    """A discount code the desk can check offline. The server checks it again on sync."""

    id: uuid.UUID
    code: str
    description: str | None
    kind: str
    value: Decimal
    starts_on: date | None
    ends_on: date | None
    service_ids: list[uuid.UUID]
    uses_left: int | None
    once_per_client: bool


class OfflinePack(BaseModel):
    generated_at: datetime
    business_today: date
    branch: PackBranch
    services: list[ServiceOut]
    prices: list[PriceOut]
    therapists: list[TherapistOut]
    beds: list[PackBed]
    channels: list[ChannelOut]
    payment_methods: list[MethodOut]
    discount_codes: list[PackCode]
    boards: list[BoardOut]
    bookings: list[BookingOut]
    clients: list[ClientOut]


MAX_CLIENTS = 3000


@router.get("/branches/{branch_id}/offline-pack", response_model=OfflinePack)
def offline_pack(ctx: DeskSession, branch_id: uuid.UUID, days: int = 7) -> OfflinePack:
    """What the desk keeps on its computer to work offline. Refreshed every few minutes."""
    db, staff = ctx
    ensure_branch(db, staff, branch_id)
    branch = db.get(Branch, branch_id)
    today = branch_today(branch)
    days = min(max(days, 1), 14)

    beds = [
        PackBed(
            id=b.id,
            label=b.label,
            room_id=r.id,
            room_name=r.name,
            room_type=r.room_type,
            bed_type_id=b.bed_type_id,
            linked_room_id=r.linked_room_id,
        )
        for b, r in db.execute(
            select(Bed, Room)
            .join(Room, Room.id == Bed.room_id)
            .where(Room.branch_id == branch_id, Room.active.is_(True), Bed.active.is_(True))
            .order_by(Room.name, Bed.label)
        )
    ]
    boards = [board(ctx, branch_id, today + timedelta(days=n)) for n in range(days)]

    # Full details of today's and tomorrow's bookings, for check-in and check-out.
    soon = {i.booking_id for b in boards[:2] for i in b.items}
    bookings = [_out(db, db.get(Booking, bid)) for bid in sorted(soon, key=str)]

    codes = []
    for c in db.scalars(select(DiscountCode).where(DiscountCode.active.is_(True))):
        if c.branch_ids and branch_id not in c.branch_ids:
            continue
        if c.ends_on and c.ends_on < today:
            continue
        uses_left = None if c.max_uses is None else max(c.max_uses - use_count(db, c.id), 0)
        codes.append(
            PackCode(
                id=c.id,
                code=c.code,
                description=c.description,
                kind=c.kind,
                value=c.value,
                starts_on=c.starts_on,
                ends_on=c.ends_on,
                service_ids=list(c.service_ids or []),
                uses_left=uses_left,
                once_per_client=c.once_per_client,
            )
        )

    # Clients seen lately, so the desk can find a regular by name or mobile offline.
    since = now() - timedelta(days=180)
    recent = (
        select(Booking.client_id)
        .where(Booking.branch_id == branch_id, Booking.created_at >= since)
        .distinct()
    )
    clients = list(
        db.scalars(
            select(Client)
            .where(
                or_(
                    Client.id.in_(recent),
                    Client.created_at >= since,
                    # Members, so the desk still charges them member prices offline.
                    Client.membership_no.is_not(None),
                )
            )
            .order_by(Client.updated_at.desc())
            .limit(MAX_CLIENTS)
        )
    )
    return OfflinePack(
        generated_at=now(),
        business_today=today,
        branch=PackBranch(
            id=branch.id,
            name=branch.name,
            timezone=branch.timezone,
            opens_at=branch.opens_at,
            closes_at=branch.closes_at,
            day_starts_at=branch.day_starts_at,
            auto_fix_clashes=branch.auto_fix_clashes,
            book_ahead_days=branch.book_ahead_days,
        ),
        services=list_services(ctx),
        prices=list_prices(ctx, branch_id),
        therapists=list_therapists(ctx, branch_id),
        beds=beds,
        channels=list_channels(ctx),
        payment_methods=list_methods(ctx, branch_id),
        discount_codes=codes,
        boards=boards,
        bookings=bookings,
        clients=[ClientOut.model_validate(c) for c in clients],
    )


# --- Sync -------------------------------------------------------------------------------

Kind = Literal[
    "client.create",
    "booking.create",
    "booking.status",
    "booking.reschedule",
    "booking.edit",
    "booking.discount",
    "therapist.clock_in",
    "therapist.clock_out",
    "petty_cash.expense",
]


class OpIn(BaseModel):
    id: uuid.UUID
    kind: Kind
    at: datetime = Field(description="When the desk made the change")
    payload: dict[str, Any]


class SyncIn(BaseModel):
    ops: list[OpIn] = Field(max_length=100)


Outcome = Literal["ok", "conflict", "held", "failed"]


class OpResult(BaseModel):
    id: uuid.UUID
    outcome: Outcome = Field(
        description="ok: applied. conflict: kept as a clash to fix. held: waits until its "
        "booking's clash is fixed (send it again then). failed: not applied, see message."
    )
    message: str | None = None
    data: dict[str, Any] | None = None


class SyncOut(BaseModel):
    results: list[OpResult]


class _Result(Exception):
    def __init__(self, outcome: Outcome, message: str | None = None, data: dict | None = None):
        self.outcome, self.message, self.data = outcome, message, data


class StatusOp(StatusIn):
    booking_id: uuid.UUID
    to: BookingStatus


class RescheduleOp(RescheduleIn):
    booking_id: uuid.UUID


class EditOp(BookingEdit):
    booking_id: uuid.UUID


class DiscountOp(BaseModel):
    booking_id: uuid.UUID
    code: str | None = Field(default=None, max_length=40, description="Empty = take it off")


class ClockOp(BaseModel):
    therapist_id: uuid.UUID


@router.post("/sync", response_model=SyncOut)
def sync(ctx: DeskSession, body: SyncIn) -> SyncOut:
    """Apply changes made offline, in order. Each change is applied once, even if sent
    again; one that fails does not stop the others."""
    db, staff = ctx
    results = []
    for op in body.ops:
        done = db.get(SyncOp, op.id)
        if done is not None:
            results.append(
                OpResult(id=op.id, outcome=done.outcome, data=done.result.get("data") or None)
            )
            continue
        at = _when(op.at)
        try:
            with db.begin_nested():
                data = _apply(db, staff, op, at)
                outcome: Outcome = "ok"
                message = None
        except _Result as r:
            outcome, message, data = r.outcome, r.message, r.data
        except HTTPException as e:
            outcome, message, data = "failed", str(e.detail), None
        except ValidationError as e:
            first = e.errors()[0]
            outcome, message, data = "failed", f"{first['loc'][-1]}: {first['msg']}", None
        if outcome == "conflict":
            # Everything tried above was rolled back; now keep the booking as a clash.
            try:
                with db.begin_nested():
                    data = _save_conflict(db, staff, op, at)
            except (HTTPException, NotAvailable, SlotTaken, ValueError) as e:
                detail = e.detail if isinstance(e, HTTPException) else str(e)
                outcome, message, data = "failed", f"{message}. {detail}", None
        if outcome in ("ok", "conflict"):
            db.add(
                SyncOp(
                    id=op.id,
                    tenant_id=staff.tenant_id,
                    user_id=staff.user.id,
                    kind=op.kind,
                    outcome=outcome,
                    result={"data": data or {}},
                    happened_at=at,
                )
            )
            db.flush()
        results.append(OpResult(id=op.id, outcome=outcome, message=message, data=data))
    return SyncOut(results=results)


def _jsonable(model: BaseModel) -> dict:
    return model.model_dump(mode="json")


def _desk_booking(db: Session, staff: Staff, booking_id: uuid.UUID) -> Booking:
    """A booking a queued change refers to; changes wait while it has a clash."""
    b = _booking(db, staff, booking_id)
    if b.status == BookingStatus.conflict:
        raise _Result("held", "Waiting until the booking's clash is fixed")
    return b


def _real_client(db: Session, client_id: uuid.UUID) -> uuid.UUID:
    """A client added offline whose mobile already belonged to someone is that someone."""
    if db.get(Client, client_id) is not None:
        return client_id
    merged = db.scalar(
        select(SyncOp.result["data"]["id"].astext).where(
            SyncOp.kind == "client.create",
            SyncOp.result["data"]["asked_id"].astext == str(client_id),
        )
    )
    return uuid.UUID(merged) if merged else client_id


def _apply(db: Session, staff: Staff, op: OpIn, at: datetime) -> dict | None:
    ctx = (db, staff)
    p = op.payload
    if op.kind == "client.create":
        body = ClientIn.model_validate(p)
        if body.id is None:
            raise HTTPException(422, "A client added offline needs its id")
        try:
            c = create_client(ctx, body)
        except HTTPException as e:
            if e.status_code != 409:
                raise
            # The mobile number is already a client's: use that client.
            from app.api.clients import _mobile_key, _mobile_match  # noqa: PLC0415

            c = db.scalar(select(Client).where(_mobile_match(_mobile_key(body.mobile))).limit(1))
            return {**_jsonable(ClientOut.model_validate(c)), "asked_id": str(body.id)}
        return _jsonable(ClientOut.model_validate(c))

    if op.kind == "booking.create":
        return _create_booking(db, staff, BookingIn.model_validate(p), at)

    if op.kind == "booking.status":
        s = StatusOp.model_validate(p)
        b = _desk_booking(db, staff, s.booking_id)
        if b.status != s.to and s.to not in ALLOWED[b.status]:
            now_is = b.status.replace("_", " ")
            raise HTTPException(409, f"Not done: someone else changed this booking to {now_is}")
        if b.status != s.to:  # already there: it was sent before, or done online too
            change_status(
                db, staff, b, s.to, StatusIn(**s.model_dump(exclude={"booking_id", "to"})), at=at
            )
        return {"booking_id": str(b.id), "status": str(b.status)}

    if op.kind == "booking.reschedule":
        r = RescheduleOp.model_validate(p)
        _desk_booking(db, staff, r.booking_id)
        out = post_reschedule(
            ctx, r.booking_id, RescheduleIn(**r.model_dump(exclude={"booking_id"}))
        )
        return {"booking_id": str(out.id), "starts_at": out.starts_at.isoformat()}

    if op.kind == "booking.edit":
        e = EditOp.model_validate(p)
        _desk_booking(db, staff, e.booking_id)
        edit_booking(
            ctx,
            e.booking_id,
            BookingEdit(**e.model_dump(exclude={"booking_id"}, exclude_unset=True)),
        )
        return {"booking_id": str(e.booking_id)}

    if op.kind == "booking.discount":
        d = DiscountOp.model_validate(p)
        _desk_booking(db, staff, d.booking_id)
        if d.code:
            out = put_discount(ctx, d.booking_id, ApplyIn(code=d.code))
        else:
            out = delete_discount(ctx, d.booking_id)
        return {
            "booking_id": str(d.booking_id),
            "discount": out.discount.model_dump(mode="json") if out.discount else None,
            "total": str(out.total),
        }

    if op.kind in ("therapist.clock_in", "therapist.clock_out"):
        c = ClockOp.model_validate(p)
        t = db.get(Therapist, c.therapist_id)
        if t is None:
            raise HTTPException(404, "Therapist not found")
        ensure_branch(db, staff, t.branch_id)
        try:
            if op.kind == "therapist.clock_in":
                clock_in(db, t, user_id=staff.user.id, at=at)
            else:
                clock_out(db, t, user_id=staff.user.id, at=at)
        except ClockError as e:
            raise HTTPException(422, str(e)) from e
        return {"therapist_id": str(t.id)}

    if op.kind == "petty_cash.expense":
        body = TransactionIn.model_validate(p)
        branch = db.get(Branch, body.branch_id) if body.branch_id else None
        if branch is None:
            from app.models import FundAccount  # noqa: PLC0415

            account = db.get(FundAccount, body.account_id)
            branch = db.get(Branch, account.branch_id) if account and account.branch_id else None
        day = business_date(branch, at) if branch else None
        out = record_transaction(db, staff, body, desk_today=day)
        return {"id": str(out.id)}

    raise HTTPException(422, f"Unknown change {op.kind}")


def _create_booking(db: Session, staff: Staff, body: BookingIn, at: datetime) -> dict:
    """Book what the desk booked offline; if it was taken meanwhile, try the branch's
    auto-fix, else keep it as a clash."""
    if body.id is None:
        raise HTTPException(422, "An offline booking needs its id")
    body.client_id = _real_client(db, body.client_id)
    for g in body.guests:
        if g.guest_client_id is not None:
            g.guest_client_id = _real_client(db, g.guest_client_id)
    ensure_branch(db, staff, body.branch_id)
    _check_refs(db, body.client_id, body.channel_id)
    try:
        with db.begin_nested():
            out = post_booking((db, staff), body)
        _stamp(db, out.id, at)
        return _jsonable(out)
    except HTTPException as e:
        if e.status_code not in (409, 422):
            raise
        # Usually the therapist or bed was taken; otherwise say what the server said.
        taken = e.status_code == 409 or "free" in str(e.detail)
        clash = TAKEN if taken else str(e.detail)

    branch = db.get(Branch, body.branch_id)
    if branch.auto_fix_clashes and not any(g.therapist_requested for g in body.guests):
        wishes = [GuestWish(None, g.preferred_gender, None) for g in body.guests]
        try:
            with db.begin_nested():
                pairs = pick_pairs(
                    db,
                    body.branch_id,
                    body.variant_id,
                    body.starts_at,
                    wishes,
                    booking_type=body.booking_type,
                )
                fixed = body.model_copy(deep=True)
                for g, pair in zip(fixed.guests, pairs, strict=True):
                    g.therapist_id, g.bed_id = pair.therapist_id, pair.bed_id
                out = post_booking((db, staff), fixed)
            _stamp(db, out.id, at, auto_fixed=clash)
            data = _jsonable(out)
            data["auto_fixed"] = clash
            return data
        except (NotAvailable, SlotTaken, ValueError, HTTPException):
            pass
    raise _Result("conflict", clash)


def _save_conflict(db: Session, staff: Staff, op: OpIn, at: datetime) -> dict:
    """Keep a clashing offline booking, on the therapist and bed the desk chose."""
    body = BookingIn.model_validate(op.payload)
    body.client_id = _real_client(db, body.client_id)
    status = BookingStatus.checked_in if body.check_in_now else BookingStatus.booked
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
                pair=_given_pair(db, g),
                guest_client_id=_real_client(db, g.guest_client_id) if g.guest_client_id else None,
                guest_name=g.guest_name,
                therapist_requested=g.therapist_requested,
                preferred_gender=g.preferred_gender,
            )
            for g in body.guests
        ],
        user_id=staff.user.id,
        notes=body.notes,
        status=BookingStatus.conflict,
        booking_id=body.id,
        attributes={"intended_status": str(status), "offline": True},
        booking_type=body.booking_type,
    )
    _stamp(db, booking.id, at)
    return _jsonable(_out(db, booking))


def _given_pair(db: Session, g) -> Any:
    from app.scheduling import Pair  # noqa: PLC0415

    if g.therapist_id is None or g.bed_id is None:
        raise HTTPException(422, "An offline booking needs a therapist and bed per guest")
    bed = db.get(Bed, g.bed_id)
    if bed is None:
        raise HTTPException(422, "That bed no longer exists")
    return Pair(g.therapist_id, bed.id, bed.room_id)


def _stamp(db: Session, booking_id: uuid.UUID, at: datetime, **extra: str) -> None:
    """Remember when an offline booking was really made."""
    b = db.get(Booking, booking_id)
    b.created_at = at
    b.attributes = {**(b.attributes or {}), "offline": True, **extra}
    db.flush()


# --- Clashes ----------------------------------------------------------------------------


class ConflictOut(BaseModel):
    booking: BookingOut
    problems: list[str] = Field(description="What is in the way, in plain words")


def _fmt(t: datetime, tz: str) -> str:
    from zoneinfo import ZoneInfo  # noqa: PLC0415

    local = t.astimezone(ZoneInfo(tz))
    return local.strftime("%-I:%M %p")


def problems_for(db: Session, b: Booking) -> list[str]:
    """Why each guest's therapist or bed cannot be used as booked."""
    branch = db.get(Branch, b.branch_id)
    tz = branch.timezone
    out: list[str] = []
    for item in b.items:
        t = db.get(Therapist, item.therapist_id)
        name = t.name if t else "The therapist"
        others = db.execute(
            select(BookingItem, Client.name)
            .join(Booking, Booking.id == BookingItem.booking_id)
            .join(Client, Client.id == Booking.client_id)
            .where(
                BookingItem.booking_id != b.id,
                BookingItem.status.in_(ACTIVE_STATUSES),
                or_(
                    (BookingItem.therapist_id == item.therapist_id)
                    & (BookingItem.starts_at < item.ends_at)
                    & (BookingItem.ends_at > item.starts_at),
                    (BookingItem.bed_id == item.bed_id if item.bed_id else false())
                    & (BookingItem.blocked_from < item.blocked_until)
                    & (BookingItem.blocked_until > item.blocked_from),
                ),
            )
        )
        for other, client in others:
            when = f"{_fmt(other.starts_at, tz)}–{_fmt(other.ends_at, tz)}"
            if other.therapist_id == item.therapist_id:
                out.append(f"{name} is booked with {client} {when}")
            elif item.bed is not None:
                out.append(f"{item.bed.room.name} · {item.bed.label} is used by {client} {when}")
        blocked = db.scalar(
            select(TimeBlock.reason).where(
                or_(
                    TimeBlock.therapist_id == item.therapist_id,
                    TimeBlock.bed_id == item.bed_id if item.bed_id else false(),
                ),
                TimeBlock.starts_at < item.ends_at,
                TimeBlock.ends_at > item.starts_at,
            )
        )
        if blocked:
            where = f" or {item.bed.label}" if item.bed else ""
            out.append(f"{name}{where} is blocked then ({blocked})")
        out.extend(_linked_room_problems(db, b, item, tz))
        if t is not None and not _on_duty(db, branch, t, item):
            today = business_date(branch, item.starts_at) == branch_today(branch)
            out.append(f"{name} is not clocked in" if today else f"{name} has no shift then")
    if not out:
        out.append("The therapist or bed was taken while this desk was offline")
    return list(dict.fromkeys(out))


def _linked_room_problems(db: Session, b: Booking, item: BookingItem, tz: str) -> list[str]:
    """Two linked rooms are used as two singles or as one couples room, never both."""
    if item.bed is None:
        return []  # a home service has no room
    room = item.bed.room
    if room.linked_room_id is None:
        return []
    partner = db.get(Room, room.linked_room_id)
    mine_couple = b.booking_type == BookingType.couple
    rows = db.execute(
        select(BookingItem, Client.name, Booking.booking_type, Room.name)
        .join(Booking, Booking.id == BookingItem.booking_id)
        .join(Client, Client.id == Booking.client_id)
        .join(Bed, Bed.id == BookingItem.bed_id)
        .join(Room, Room.id == Bed.room_id)
        .where(
            BookingItem.booking_id != b.id,
            BookingItem.status.in_(ACTIVE_STATUSES),
            Bed.room_id.in_([room.id, partner.id]),
            BookingItem.blocked_from < item.blocked_until,
            BookingItem.blocked_until > item.blocked_from,
        )
    )
    out = []
    for other, client, kind, room_name in rows:
        when = f"{_fmt(other.starts_at, tz)}–{_fmt(other.ends_at, tz)}"
        if kind == BookingType.couple:
            pair = f"{room.name} and {partner.name}"
            out.append(f"{pair} are joined for {client}'s couple booking {when}")
        elif mine_couple:
            out.append(f"{room_name} is used by {client} {when}, so the rooms cannot be joined")
    return out


def _on_duty(db: Session, branch: Branch, t: Therapist, item: BookingItem) -> bool:
    day = business_date(branch, item.starts_at)
    if day == branch_today(branch):
        return (
            db.scalar(
                select(func.count())
                .select_from(TherapistAttendance)
                .where(
                    TherapistAttendance.therapist_id == t.id,
                    TherapistAttendance.clock_out_at.is_(None),
                    TherapistAttendance.work_date == day,
                )
            )
            > 0
        )
    return (
        db.scalar(
            select(func.count())
            .select_from(Shift)
            .where(
                Shift.therapist_id == t.id,
                Shift.starts_at <= item.starts_at,
                Shift.ends_at >= item.ends_at,
            )
        )
        > 0
    )


@router.get("/branches/{branch_id}/conflicts", response_model=list[ConflictOut])
def conflicts(ctx: DeskSession, branch_id: uuid.UUID) -> list[ConflictOut]:
    """Offline bookings that clashed when they synced, soonest first."""
    db, staff = ctx
    ensure_branch(db, staff, branch_id)
    rows = db.scalars(
        select(Booking).where(
            Booking.branch_id == branch_id, Booking.status == BookingStatus.conflict
        )
    )
    out = [ConflictOut(booking=_out(db, b), problems=problems_for(db, b)) for b in rows]
    return sorted(out, key=lambda c: c.booking.starts_at)


class Suggestions(BaseModel):
    problems: list[str]
    same_time: list[SlotOut] = Field(
        description="Free therapists and beds at the time booked (the requested therapist "
        "first, if the guest asked for one)"
    )
    nearby: list[SlotOut] = Field(description="The closest free times with the same wishes")


def _wishes(db: Session, b: Booking, *, keep_therapist: bool) -> list[GuestWish]:
    """Each guest's wishes, with their own service, start offset and add-on time."""
    _, lay = layout(db, list(b.items))
    return [
        replace(
            g,
            therapist_id=i.therapist_id if keep_therapist and i.therapist_requested else None,
            gender=i.preferred_gender,
        )
        for i, g in zip(b.items, lay, strict=True)
    ]


@router.get("/bookings/{booking_id}/suggestions", response_model=Suggestions)
def suggestions(ctx: DeskSession, booking_id: uuid.UUID) -> Suggestions:
    """Ways to fix a clash: another therapist or bed at the same time, or a nearby time."""
    db, staff = ctx
    b = _booking(db, staff, booking_id)
    if b.status != BookingStatus.conflict:
        raise HTTPException(409, "This booking has no clash to fix")
    items = list(b.items)
    start = min(i.starts_at for i in items)
    variant_id = items[0].service_variant_id
    requested = any(i.therapist_requested for i in items)

    same: list[SlotOut] = []
    seen: set[tuple] = set()
    for keep in [True, False] if requested else [False]:
        try:
            pairs = pick_pairs(
                db,
                b.branch_id,
                variant_id,
                start,
                _wishes(db, b, keep_therapist=keep),
                booking_type=b.booking_type,
            )
        except (NotAvailable, ValueError):
            continue
        key = tuple((p.therapist_id, p.bed_id) for p in pairs)
        if key not in seen:
            seen.add(key)
            same.append(SlotOut(starts_at=start, pairs=[p.__dict__ for p in pairs]))

    branch = db.get(Branch, b.branch_id)
    day = business_date(branch, start)
    opens, closes = opening_hours(branch, day)
    earliest = max(opens, start - timedelta(hours=3))
    if day == branch_today(branch):
        earliest = max(earliest, now())  # a time already gone is no use to the guest
    found = []
    try:
        found = find_slots(
            db,
            b.branch_id,
            variant_id,
            _wishes(db, b, keep_therapist=True),
            after=earliest,
            until=closes,
            limit=60,
            booking_type=b.booking_type,
        )
    except (NotAvailable, ValueError):
        pass
    nearby = sorted(
        (s for s in found if s.starts_at != start), key=lambda s: abs(s.starts_at - start)
    )[:4]
    return Suggestions(
        problems=problems_for(db, b),
        same_time=same,
        nearby=[
            SlotOut(starts_at=s.starts_at, pairs=[p.__dict__ for p in s.pairs])
            for s in sorted(nearby, key=lambda s: s.starts_at)
        ],
    )


class ResolveIn(BaseModel):
    starts_at: datetime
    guests: list[WishIn] = Field(min_length=1, description="A therapist and bed per guest")


@router.post("/bookings/{booking_id}/resolve", response_model=BookingOut)
def resolve(ctx: DeskSession, booking_id: uuid.UUID, body: ResolveIn) -> BookingOut:
    """Fix a clash: book the guest(s) on the chosen therapist, bed and time."""
    db, staff = ctx
    b = _booking(db, staff, booking_id)
    try:
        resolve_conflict(
            db,
            b,
            starts_at=body.starts_at,
            wishes=[g.wish() for g in body.guests],
            user_id=staff.user.id,
        )
    except SlotTaken as e:
        raise HTTPException(409, str(e)) from e
    except (NotAvailable, ValueError) as e:
        raise HTTPException(422, str(e)) from e
    return _out(db, b, with_events=True)
