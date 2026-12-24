"""Setup screens' API: branches, rooms, beds, services, prices, therapists, skills,
shifts, time blocks and booking channels.

Who can change what:
  * spa-wide lists (branches, bed types, services, booking channels): admin;
  * one branch's rooms, beds, prices, therapists, shifts and time blocks: a manager of
    that branch, or an admin;
  * every signed-in staff member can read what belongs to their branches.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import AdminSession, ManagerSession, Staff, StaffSession, ensure_branch
from app.business_day import fits_closed_hours, is_open_all_day, suggest_day_start
from app.funds import add_default_accounts, ensure_categories
from app.models import (
    Bed,
    BedType,
    BookingChannel,
    BookingItem,
    BookingStatus,
    Branch,
    BranchServicePrice,
    Room,
    RoomType,
    Service,
    ServiceVariant,
    Shift,
    Therapist,
    TherapistSkill,
    TimeBlock,
)
from app.pay import branch_today, clocked_in_today, default_commission
from app.scheduling import ensure_placeholder

router = APIRouter(tags=["setup"])


class Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


def _get(session: Session, model, obj_id: uuid.UUID, what: str):
    obj = session.get(model, obj_id)
    if obj is None:
        raise HTTPException(404, f"{what} not found")
    return obj


def _flush(session: Session, conflict: str = "That name is already used") -> None:
    try:
        session.flush()
    except IntegrityError as e:
        raise HTTPException(409, conflict) from e


def _apply(obj, data: BaseModel, exclude: set[str] | None = None) -> None:
    for key, value in data.model_dump(exclude=exclude or set()).items():
        setattr(obj, key, value)


# --- Branches ------------------------------------------------------------------------


class BranchIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    address: str | None = None
    timezone: str = "Asia/Manila"
    opens_at: time = time(9, 0)
    closes_at: time = time(22, 0)
    day_starts_at: time | None = Field(
        default=None,
        description="When the business day starts (during closed hours). Empty = pick one.",
    )
    active: bool = True
    auto_fix_clashes: bool | None = Field(
        default=None,
        description="Fix offline booking clashes by itself when it safely can. Empty = keep",
    )
    book_ahead_days: int | None = Field(
        default=None,
        ge=0,
        le=365,
        description="The desk books from today up to this many days ahead. Empty = keep",
    )

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, ValueError) as e:
            raise ValueError("Unknown timezone") from e
        return v


class BranchOut(Out):
    id: uuid.UUID
    name: str
    address: str | None
    timezone: str
    opens_at: time
    closes_at: time
    day_starts_at: time
    active: bool
    auto_fix_clashes: bool
    book_ahead_days: int


def _apply_branch(branch: Branch, body: BranchIn) -> None:
    _apply(branch, body, exclude={"day_starts_at", "auto_fix_clashes", "book_ahead_days"})
    if body.book_ahead_days is not None:
        branch.book_ahead_days = body.book_ahead_days
    elif branch.book_ahead_days is None:
        branch.book_ahead_days = 7
    if body.auto_fix_clashes is not None:
        branch.auto_fix_clashes = body.auto_fix_clashes
    elif branch.auto_fix_clashes is None:
        branch.auto_fix_clashes = False
    start = body.day_starts_at
    if start is None:
        start = branch.day_starts_at
        if start is None or not fits_closed_hours(start, body.opens_at, body.closes_at):
            start = suggest_day_start(body.opens_at, body.closes_at)
    elif not fits_closed_hours(start, body.opens_at, body.closes_at):
        if is_open_all_day(body.opens_at, body.closes_at):
            raise HTTPException(
                422, "A branch open all day starts its business day at its opening time"
            )
        raise HTTPException(
            422,
            "The business day must start while the branch is closed, between "
            f"{body.closes_at:%H:%M} and {body.opens_at:%H:%M}",
        )
    branch.day_starts_at = start


@router.get("/branches", response_model=list[BranchOut])
def list_branches(ctx: StaffSession) -> list[Branch]:
    session, staff = ctx
    rows = session.scalars(select(Branch).order_by(Branch.name))
    return [b for b in rows if staff.can_access_branch(b.id)]


@router.post("/branches", response_model=BranchOut, status_code=201)
def create_branch(ctx: AdminSession, body: BranchIn) -> Branch:
    session, staff = ctx
    branch = Branch(tenant_id=staff.tenant_id)
    _apply_branch(branch, body)
    session.add(branch)
    _flush(session)
    add_default_accounts(session, branch, branch_today(branch))
    ensure_categories(session, staff.tenant_id)
    _flush(session)
    return branch


@router.put("/branches/{branch_id}", response_model=BranchOut)
def update_branch(ctx: ManagerSession, branch_id: uuid.UUID, body: BranchIn) -> Branch:
    session, staff = ctx
    ensure_branch(session, staff, branch_id)
    branch = _get(session, Branch, branch_id, "Branch")
    _apply_branch(branch, body)
    _flush(session)
    return branch


# --- Bed types -----------------------------------------------------------------------


class BedTypeIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class BedTypeOut(Out):
    id: uuid.UUID
    name: str


@router.get("/bed-types", response_model=list[BedTypeOut])
def list_bed_types(ctx: StaffSession) -> list[BedType]:
    session, _ = ctx
    return list(session.scalars(select(BedType).order_by(BedType.name)))


@router.post("/bed-types", response_model=BedTypeOut, status_code=201)
def create_bed_type(ctx: AdminSession, body: BedTypeIn) -> BedType:
    session, staff = ctx
    bt = BedType(tenant_id=staff.tenant_id, name=body.name.strip())
    session.add(bt)
    _flush(session)
    ensure_placeholder(session, staff.tenant_id)  # the first bed type makes it possible
    return bt


@router.put("/bed-types/{bed_type_id}", response_model=BedTypeOut)
def update_bed_type(ctx: AdminSession, bed_type_id: uuid.UUID, body: BedTypeIn) -> BedType:
    session, _ = ctx
    bt = _get(session, BedType, bed_type_id, "Bed type")
    bt.name = body.name.strip()
    _flush(session)
    return bt


# --- Rooms and beds ------------------------------------------------------------------


class BedIn(BaseModel):
    label: str = Field(min_length=1, max_length=50)
    bed_type_id: uuid.UUID
    active: bool = True


class BedOut(Out):
    id: uuid.UUID
    room_id: uuid.UUID
    label: str
    bed_type_id: uuid.UUID
    active: bool


class RoomIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    room_type: RoomType = RoomType.single
    active: bool = True
    linked_room_id: uuid.UUID | None = Field(
        default=None,
        description="Another single room of the branch that this one can be joined with "
        "into a couples room. Linking is two-way; null unlinks.",
    )


class RoomOut(Out):
    id: uuid.UUID
    branch_id: uuid.UUID
    name: str
    room_type: str
    active: bool
    linked_room_id: uuid.UUID | None
    beds: list[BedOut]


def _room_out(room: Room) -> RoomOut:
    """The room with its beds in label order; removed beds are left out."""
    beds = sorted((b for b in room.beds if b.removed_at is None), key=lambda b: b.label)
    return RoomOut(
        id=room.id,
        branch_id=room.branch_id,
        name=room.name,
        room_type=room.room_type,
        active=room.active,
        linked_room_id=room.linked_room_id,
        beds=[BedOut.model_validate(b) for b in beds],
    )


@router.get("/branches/{branch_id}/rooms", response_model=list[RoomOut])
def list_rooms(ctx: StaffSession, branch_id: uuid.UUID) -> list[RoomOut]:
    session, staff = ctx
    ensure_branch(session, staff, branch_id)
    rooms = session.scalars(select(Room).where(Room.branch_id == branch_id).order_by(Room.name))
    return [_room_out(r) for r in rooms]


@router.post("/branches/{branch_id}/rooms", response_model=RoomOut, status_code=201)
def create_room(ctx: ManagerSession, branch_id: uuid.UUID, body: RoomIn) -> RoomOut:
    session, staff = ctx
    ensure_branch(session, staff, branch_id)
    _get(session, Branch, branch_id, "Branch")
    room = Room(tenant_id=staff.tenant_id, branch_id=branch_id)
    _apply(room, body, exclude={"linked_room_id"})
    session.add(room)
    _flush(session)
    _link(session, room, body.linked_room_id)
    session.refresh(room)
    return _room_out(room)


NO_COUPLES_LINK = "A couples room is already a couples room; link two single rooms"


def _link(session: Session, room: Room, partner_id: uuid.UUID | None) -> None:
    """Pair ``room`` with ``partner_id`` (both ways), or unpair it when None.

    Bookings already made stay as they are; the rule applies to new bookings and moves.
    """
    if partner_id == room.linked_room_id:
        return
    partner = None
    if partner_id is not None:
        partner = session.get(Room, partner_id)
        if partner is None or partner.branch_id != room.branch_id:
            raise HTTPException(422, "Link a room of the same branch")
        if partner.id == room.id:
            raise HTTPException(422, "A room cannot be linked to itself")
        if RoomType.couples in (room.room_type, partner.room_type):
            raise HTTPException(422, NO_COUPLES_LINK)
    # Undo old links first (each room has at most one partner).
    for r in (room, partner):
        if r is not None and r.linked_room_id is not None:
            old = session.get(Room, r.linked_room_id)
            if old is not None:
                old.linked_room_id = None
            r.linked_room_id = None
    _flush(session)
    if partner is not None:
        room.linked_room_id = partner.id
        partner.linked_room_id = room.id
        _flush(session)


def _room_for_write(session: Session, staff: Staff, room_id: uuid.UUID) -> Room:
    room = _get(session, Room, room_id, "Room")
    ensure_branch(session, staff, room.branch_id)
    return room


@router.put("/rooms/{room_id}", response_model=RoomOut)
def update_room(ctx: ManagerSession, room_id: uuid.UUID, body: RoomIn) -> RoomOut:
    session, staff = ctx
    room = _room_for_write(session, staff, room_id)
    _apply(room, body, exclude={"linked_room_id"})
    if room.room_type == RoomType.couples and body.linked_room_id is not None:
        raise HTTPException(422, NO_COUPLES_LINK)
    if room.room_type == RoomType.couples:
        _link(session, room, None)
    _flush(session)
    _link(session, room, body.linked_room_id)
    return _room_out(room)


@router.post("/rooms/{room_id}/beds", response_model=BedOut, status_code=201)
def create_bed(ctx: ManagerSession, room_id: uuid.UUID, body: BedIn) -> Bed:
    session, staff = ctx
    _room_for_write(session, staff, room_id)
    _get(session, BedType, body.bed_type_id, "Bed type")
    bed = Bed(tenant_id=staff.tenant_id, room_id=room_id)
    _apply(bed, body)
    session.add(bed)
    _flush(session)
    return bed


def _bed_for_write(session: Session, staff: Staff, bed_id: uuid.UUID) -> Bed:
    bed = _get(session, Bed, bed_id, "Bed")
    if bed.removed_at is not None:
        raise HTTPException(404, "Bed not found")
    _room_for_write(session, staff, bed.room_id)
    return bed


@router.put("/beds/{bed_id}", response_model=BedOut)
def update_bed(ctx: ManagerSession, bed_id: uuid.UUID, body: BedIn) -> Bed:
    session, staff = ctx
    bed = _bed_for_write(session, staff, bed_id)
    _get(session, BedType, body.bed_type_id, "Bed type")
    _apply(bed, body)
    _flush(session)
    return bed


# Bookings still to happen on a bed: these must move to another bed before it can go.
UPCOMING_STATUSES = (
    BookingStatus.booked,
    BookingStatus.confirmed,
    BookingStatus.checked_in,
    BookingStatus.in_service,
)


def _now() -> datetime:
    return datetime.now(UTC)


@router.delete("/beds/{bed_id}", status_code=204)
def remove_bed(ctx: ManagerSession, bed_id: uuid.UUID) -> None:
    """Remove a bed from its room.

    Refused while a booking still to come uses the bed: move those first. A bed that was
    never booked is deleted. One with past bookings is kept for their history (they
    still name it) but marked removed: hidden from Setup, the board and booking.
    """
    session, staff = ctx
    bed = _bed_for_write(session, staff, bed_id)
    tz = ZoneInfo(_get(session, Branch, bed.room.branch_id, "Branch").timezone)
    upcoming = list(
        session.scalars(
            select(BookingItem.starts_at)
            .where(
                BookingItem.bed_id == bed.id,
                BookingItem.status.in_(UPCOMING_STATUSES),
                BookingItem.ends_at > _now(),
            )
            .order_by(BookingItem.starts_at)
        )
    )
    if upcoming:
        first = upcoming[0].astimezone(tz)
        n = len(upcoming)
        raise HTTPException(
            409,
            f"{bed.label} has {n} booking{'s' if n > 1 else ''} still to come (the first on "
            f"{first:%a %d %b at %I:%M %p}). Move {'them' if n > 1 else 'it'} to another bed, "
            "then remove the bed. Or untick Active to stop new bookings for now.",
        )
    used = session.scalar(select(BookingItem.id).where(BookingItem.bed_id == bed.id).limit(1))
    if used is None:
        session.delete(bed)
    else:
        bed.removed_at = _now()
        bed.active = False
    _flush(session)


# --- Services ------------------------------------------------------------------------


class VariantIn(BaseModel):
    label: str = Field(min_length=1, max_length=100)
    duration_min: int = Field(gt=0, le=600)
    default_price: Decimal = Field(ge=0)
    commission: Decimal | None = Field(
        default=None, ge=0, description="Therapist's commission; empty = the default for the length"
    )
    member_price: Decimal | None = Field(
        default=None,
        ge=0,
        description="What members pay; empty = the normal price. Not sent = keep",
    )
    active: bool = True


class VariantOut(Out):
    id: uuid.UUID
    service_id: uuid.UUID
    label: str
    duration_min: int
    default_price: Decimal
    member_price: Decimal | None
    commission: Decimal
    active: bool


def _apply_variant(v: ServiceVariant, body: VariantIn) -> None:
    _apply(v, body, exclude={"commission", "member_price"})
    if "member_price" in body.model_fields_set:
        v.member_price = body.member_price
    v.commission = (
        body.commission if body.commission is not None else default_commission(body.duration_min)
    )


class ServiceIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    category: str | None = None
    description: str | None = Field(
        default=None, max_length=1000, description="Shown to the desk when choosing the service"
    )

    @field_validator("category", "description")
    @classmethod
    def _blank_is_none(cls, v: str | None) -> str | None:
        return v.strip() or None if v is not None else None

    bed_type_id: uuid.UUID
    buffer_before_min: int = Field(default=0, ge=0, le=120)
    buffer_after_min: int = Field(default=20, ge=0, le=120)
    guest_count: Literal[1, 2] = 1
    active: bool = True
    home_service: bool = Field(
        default=False, description="Done at the client's place: a therapist only, no room"
    )
    travel_min: int = Field(
        default=60, ge=0, le=240, description="Home service: therapist away before and after"
    )

    @model_validator(mode="after")
    def _home_is_single(self):
        if self.home_service and self.guest_count != 1:
            raise ValueError("A home service is for one guest (book several guests for more)")
        return self


class ServiceOut(Out):
    id: uuid.UUID
    name: str
    category: str | None
    description: str | None
    bed_type_id: uuid.UUID
    buffer_before_min: int
    buffer_after_min: int
    guest_count: int
    active: bool
    placeholder: bool = Field(
        default=False, description="The hidden 'Service to be chosen' (time slot only)"
    )
    home_service: bool = False
    travel_min: int = 60
    variants: list[VariantOut]


@router.get("/services", response_model=list[ServiceOut])
def list_services(ctx: StaffSession) -> list[Service]:
    session, _ = ctx
    services = list(session.scalars(select(Service).order_by(Service.category, Service.name)))
    for s in services:
        s.variants.sort(key=lambda v: v.duration_min)
    return services


@router.post("/services", response_model=ServiceOut, status_code=201)
def create_service(ctx: AdminSession, body: ServiceIn) -> Service:
    session, staff = ctx
    _get(session, BedType, body.bed_type_id, "Bed type")
    svc = Service(tenant_id=staff.tenant_id)
    _apply(svc, body)
    session.add(svc)
    _flush(session)
    session.refresh(svc)
    return svc


@router.put("/services/{service_id}", response_model=ServiceOut)
def update_service(ctx: AdminSession, service_id: uuid.UUID, body: ServiceIn) -> Service:
    session, _ = ctx
    svc = _get(session, Service, service_id, "Service")
    _get(session, BedType, body.bed_type_id, "Bed type")
    _apply(svc, body)
    _flush(session)
    return svc


@router.post("/services/{service_id}/variants", response_model=VariantOut, status_code=201)
def create_variant(ctx: AdminSession, service_id: uuid.UUID, body: VariantIn) -> ServiceVariant:
    session, staff = ctx
    _get(session, Service, service_id, "Service")
    v = ServiceVariant(tenant_id=staff.tenant_id, service_id=service_id)
    _apply_variant(v, body)
    session.add(v)
    _flush(session)
    return v


@router.put("/variants/{variant_id}", response_model=VariantOut)
def update_variant(ctx: AdminSession, variant_id: uuid.UUID, body: VariantIn) -> ServiceVariant:
    session, _ = ctx
    v = _get(session, ServiceVariant, variant_id, "Service option")
    _apply_variant(v, body)
    _flush(session)
    return v


# --- Branch prices -------------------------------------------------------------------


class PriceOut(BaseModel):
    service_id: uuid.UUID
    service_name: str
    placeholder: bool = Field(default=False, description="Time slot only; service chosen later")
    home_service: bool = Field(default=False, description="Done at the client's place")
    variant_id: uuid.UUID
    variant_label: str
    default_price: Decimal
    branch_price: Decimal | None
    default_member_price: Decimal | None = None
    branch_member_price: Decimal | None = None
    offered: bool


class PriceIn(BaseModel):
    price: Decimal | None = Field(default=None, ge=0, description="Empty = use the default")
    member_price: Decimal | None = Field(
        default=None, ge=0, description="Empty = the option's member price. Not sent = keep"
    )
    offered: bool = True


@router.get("/branches/{branch_id}/prices", response_model=list[PriceOut])
def list_prices(ctx: StaffSession, branch_id: uuid.UUID) -> list[PriceOut]:
    session, staff = ctx
    ensure_branch(session, staff, branch_id)
    ensure_placeholder(session, staff.tenant_id)
    overrides = {
        p.service_variant_id: p
        for p in session.scalars(
            select(BranchServicePrice).where(BranchServicePrice.branch_id == branch_id)
        )
    }
    rows = session.execute(
        select(Service, ServiceVariant)
        .join(ServiceVariant, ServiceVariant.service_id == Service.id)
        .where(Service.active.is_(True), ServiceVariant.active.is_(True))
        .order_by(Service.name, ServiceVariant.duration_min)
    )
    out = []
    for svc, v in rows:
        o = overrides.get(v.id)
        out.append(
            PriceOut(
                service_id=svc.id,
                service_name=svc.name,
                placeholder=svc.placeholder,
                home_service=svc.home_service,
                variant_id=v.id,
                variant_label=v.label,
                default_price=v.default_price,
                branch_price=o.price if o else None,
                default_member_price=v.member_price,
                branch_member_price=o.member_price if o else None,
                offered=o.offered if o else True,
            )
        )
    return out


@router.put("/branches/{branch_id}/prices/{variant_id}", status_code=204)
def set_price(ctx: ManagerSession, branch_id: uuid.UUID, variant_id: uuid.UUID, body: PriceIn):
    session, staff = ctx
    ensure_branch(session, staff, branch_id)
    _get(session, ServiceVariant, variant_id, "Service option")
    row = session.scalar(
        select(BranchServicePrice).where(
            BranchServicePrice.branch_id == branch_id,
            BranchServicePrice.service_variant_id == variant_id,
        )
    )
    if row is None:
        row = BranchServicePrice(
            tenant_id=staff.tenant_id, branch_id=branch_id, service_variant_id=variant_id
        )
        session.add(row)
    row.price = body.price
    if "member_price" in body.model_fields_set:
        row.member_price = body.member_price
    row.offered = body.offered
    _flush(session)


# --- Therapists and skills -----------------------------------------------------------


class TherapistIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    gender: Literal["female", "male", "other"]
    employment_status: str = "regular"
    display_colour: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    active: bool = True
    skill_service_ids: list[uuid.UUID] = []


class TherapistOut(BaseModel):
    id: uuid.UUID
    branch_id: uuid.UUID
    name: str
    gender: str
    employment_status: str
    display_colour: str | None
    active: bool
    skill_service_ids: list[uuid.UUID]
    clocked_in: bool = Field(default=False, description="Clocked in at the desk right now")


def _therapist_out(
    session: Session, t: Therapist, clocked: dict[uuid.UUID, datetime] | None = None
) -> TherapistOut:
    if clocked is None:
        clocked = clocked_in_today(session, session.get(Branch, t.branch_id))
    skills = session.scalars(
        select(TherapistSkill.service_id).where(TherapistSkill.therapist_id == t.id)
    )
    return TherapistOut(
        id=t.id,
        branch_id=t.branch_id,
        name=t.name,
        gender=t.gender,
        employment_status=t.employment_status,
        display_colour=t.display_colour,
        active=t.active,
        skill_service_ids=list(skills),
        clocked_in=t.id in clocked,
    )


def _save_therapist(session: Session, staff: Staff, t: Therapist, body: TherapistIn):
    _apply(t, body, exclude={"skill_service_ids"})
    session.add(t)
    _flush(session)
    session.execute(delete(TherapistSkill).where(TherapistSkill.therapist_id == t.id))
    for sid in set(body.skill_service_ids):
        _get(session, Service, sid, "Service")
        session.add(TherapistSkill(tenant_id=staff.tenant_id, therapist_id=t.id, service_id=sid))
    _flush(session)
    return _therapist_out(session, t)


@router.get("/branches/{branch_id}/therapists", response_model=list[TherapistOut])
def list_therapists(ctx: StaffSession, branch_id: uuid.UUID) -> list[TherapistOut]:
    session, staff = ctx
    ensure_branch(session, staff, branch_id)
    rows = session.scalars(
        select(Therapist).where(Therapist.branch_id == branch_id).order_by(Therapist.name)
    )
    clocked = clocked_in_today(session, session.get(Branch, branch_id))
    return [_therapist_out(session, t, clocked) for t in rows]


@router.post("/branches/{branch_id}/therapists", response_model=TherapistOut, status_code=201)
def create_therapist(ctx: ManagerSession, branch_id: uuid.UUID, body: TherapistIn):
    session, staff = ctx
    ensure_branch(session, staff, branch_id)
    _get(session, Branch, branch_id, "Branch")
    return _save_therapist(
        session, staff, Therapist(tenant_id=staff.tenant_id, branch_id=branch_id), body
    )


@router.put("/therapists/{therapist_id}", response_model=TherapistOut)
def update_therapist(ctx: ManagerSession, therapist_id: uuid.UUID, body: TherapistIn):
    session, staff = ctx
    t = _get(session, Therapist, therapist_id, "Therapist")
    ensure_branch(session, staff, t.branch_id)
    return _save_therapist(session, staff, t, body)


# --- Shifts --------------------------------------------------------------------------


class ShiftIn(BaseModel):
    therapist_id: uuid.UUID
    work_date: date
    start: time
    end: time = Field(description="If not after start, the shift ends the next day")


class ShiftOut(Out):
    id: uuid.UUID
    therapist_id: uuid.UUID
    work_date: date
    starts_at: datetime
    ends_at: datetime


class CopyWeekIn(BaseModel):
    from_week_start: date
    to_week_start: date


def _branch_tz(branch: Branch) -> ZoneInfo:
    return ZoneInfo(branch.timezone)


def _therapist_in_branch(session, therapist_id, branch_id) -> Therapist:
    t = _get(session, Therapist, therapist_id, "Therapist")
    if t.branch_id != branch_id:
        raise HTTPException(422, "That therapist works at another branch")
    return t


@router.get("/branches/{branch_id}/shifts", response_model=list[ShiftOut])
def list_shifts(
    ctx: StaffSession,
    branch_id: uuid.UUID,
    date_from: Annotated[date, Query(alias="from")],
    date_to: Annotated[date, Query(alias="to")],
) -> list[Shift]:
    session, staff = ctx
    ensure_branch(session, staff, branch_id)
    return list(
        session.scalars(
            select(Shift)
            .where(
                Shift.branch_id == branch_id,
                Shift.work_date >= date_from,
                Shift.work_date <= date_to,
            )
            .order_by(Shift.work_date, Shift.starts_at)
        )
    )


@router.post("/branches/{branch_id}/shifts", response_model=ShiftOut, status_code=201)
def create_shift(ctx: ManagerSession, branch_id: uuid.UUID, body: ShiftIn) -> Shift:
    session, staff = ctx
    ensure_branch(session, staff, branch_id)
    branch = _get(session, Branch, branch_id, "Branch")
    _therapist_in_branch(session, body.therapist_id, branch_id)
    tz = _branch_tz(branch)
    starts = datetime.combine(body.work_date, body.start, tzinfo=tz)
    end_day = body.work_date if body.end > body.start else body.work_date + timedelta(days=1)
    ends = datetime.combine(end_day, body.end, tzinfo=tz)
    clash = session.scalar(
        select(Shift.id).where(
            Shift.therapist_id == body.therapist_id,
            Shift.starts_at < ends,
            Shift.ends_at > starts,
        )
    )
    if clash:
        raise HTTPException(409, "This therapist already has a shift at that time")
    shift = Shift(
        tenant_id=staff.tenant_id,
        therapist_id=body.therapist_id,
        branch_id=branch_id,
        work_date=body.work_date,
        starts_at=starts,
        ends_at=ends,
    )
    session.add(shift)
    _flush(session)
    return shift


@router.delete("/shifts/{shift_id}", status_code=204)
def delete_shift(ctx: ManagerSession, shift_id: uuid.UUID) -> None:
    session, staff = ctx
    shift = _get(session, Shift, shift_id, "Shift")
    ensure_branch(session, staff, shift.branch_id)
    session.delete(shift)


@router.post("/branches/{branch_id}/shifts/copy-week", response_model=list[ShiftOut])
def copy_week(ctx: ManagerSession, branch_id: uuid.UUID, body: CopyWeekIn) -> list[Shift]:
    """Copy one week's shifts to another week, skipping any that would overlap."""
    session, staff = ctx
    ensure_branch(session, staff, branch_id)
    branch = _get(session, Branch, branch_id, "Branch")
    tz = _branch_tz(branch)
    offset = body.to_week_start - body.from_week_start
    source = session.scalars(
        select(Shift).where(
            Shift.branch_id == branch_id,
            Shift.work_date >= body.from_week_start,
            Shift.work_date < body.from_week_start + timedelta(days=7),
        )
    ).all()
    created = []
    for s in source:
        # Rebuild from local wall-clock times so a daylight-saving change keeps 09:00 at 09:00.
        local_start = s.starts_at.astimezone(tz)
        local_end = s.ends_at.astimezone(tz)
        starts = datetime.combine(local_start.date() + offset, local_start.time(), tzinfo=tz)
        ends = datetime.combine(local_end.date() + offset, local_end.time(), tzinfo=tz)
        clash = session.scalar(
            select(Shift.id).where(
                Shift.therapist_id == s.therapist_id,
                Shift.starts_at < ends,
                Shift.ends_at > starts,
            )
        )
        if clash:
            continue
        new = Shift(
            tenant_id=staff.tenant_id,
            therapist_id=s.therapist_id,
            branch_id=branch_id,
            work_date=s.work_date + offset,
            starts_at=starts,
            ends_at=ends,
        )
        session.add(new)
        created.append(new)
    _flush(session)
    return created


# --- Time blocks ---------------------------------------------------------------------


class TimeBlockIn(BaseModel):
    therapist_id: uuid.UUID | None = None
    bed_id: uuid.UUID | None = None
    starts_at: datetime
    ends_at: datetime
    reason: Literal["break", "leave", "maintenance", "other"]


class TimeBlockOut(Out):
    id: uuid.UUID
    therapist_id: uuid.UUID | None
    bed_id: uuid.UUID | None
    starts_at: datetime
    ends_at: datetime
    reason: str


def _block_branch(session: Session, tb_therapist, tb_bed) -> uuid.UUID:
    if tb_therapist:
        return _get(session, Therapist, tb_therapist, "Therapist").branch_id
    bed = _get(session, Bed, tb_bed, "Bed")
    return bed.room.branch_id


@router.get("/branches/{branch_id}/time-blocks", response_model=list[TimeBlockOut])
def list_time_blocks(
    ctx: StaffSession,
    branch_id: uuid.UUID,
    date_from: Annotated[datetime, Query(alias="from")],
    date_to: Annotated[datetime, Query(alias="to")],
) -> list[TimeBlock]:
    session, staff = ctx
    ensure_branch(session, staff, branch_id)
    therapist_ids = select(Therapist.id).where(Therapist.branch_id == branch_id)
    bed_ids = select(Bed.id).join(Room).where(Room.branch_id == branch_id)
    return list(
        session.scalars(
            select(TimeBlock)
            .where(
                (TimeBlock.therapist_id.in_(therapist_ids)) | (TimeBlock.bed_id.in_(bed_ids)),
                TimeBlock.starts_at < date_to,
                TimeBlock.ends_at > date_from,
            )
            .order_by(TimeBlock.starts_at)
        )
    )


@router.post("/time-blocks", response_model=TimeBlockOut, status_code=201)
def create_time_block(ctx: ManagerSession, body: TimeBlockIn) -> TimeBlock:
    session, staff = ctx
    if (body.therapist_id is None) == (body.bed_id is None):
        raise HTTPException(422, "Choose either a therapist or a bed")
    if body.ends_at <= body.starts_at:
        raise HTTPException(422, "The end must be after the start")
    ensure_branch(session, staff, _block_branch(session, body.therapist_id, body.bed_id))
    tb = TimeBlock(tenant_id=staff.tenant_id)
    _apply(tb, body)
    session.add(tb)
    _flush(session)
    return tb


@router.delete("/time-blocks/{block_id}", status_code=204)
def delete_time_block(ctx: ManagerSession, block_id: uuid.UUID) -> None:
    session, staff = ctx
    tb = _get(session, TimeBlock, block_id, "Time block")
    ensure_branch(session, staff, _block_branch(session, tb.therapist_id, tb.bed_id))
    session.delete(tb)


# --- Booking channels ----------------------------------------------------------------

DEFAULT_CHANNELS: tuple[tuple[str, str], ...] = (
    ("phone", "Phone call"),
    ("email", "Email"),
    ("walk_in", "Walk-in"),
)


class ChannelIn(BaseModel):
    code: str = Field(min_length=1, max_length=30, pattern=r"^[a-z0-9_]+$")
    name: str = Field(min_length=1, max_length=100)
    active: bool = True


class ChannelOut(Out):
    id: uuid.UUID
    code: str
    name: str
    active: bool


@router.get("/channels", response_model=list[ChannelOut])
def list_channels(ctx: StaffSession) -> list[BookingChannel]:
    session, _ = ctx
    return list(session.scalars(select(BookingChannel).order_by(BookingChannel.name)))


@router.post("/channels", response_model=ChannelOut, status_code=201)
def create_channel(ctx: AdminSession, body: ChannelIn) -> BookingChannel:
    session, staff = ctx
    ch = BookingChannel(tenant_id=staff.tenant_id)
    _apply(ch, body)
    session.add(ch)
    _flush(session, "That channel code is already used")
    return ch


@router.put("/channels/{channel_id}", response_model=ChannelOut)
def update_channel(ctx: AdminSession, channel_id: uuid.UUID, body: ChannelIn) -> BookingChannel:
    session, _ = ctx
    ch = _get(session, BookingChannel, channel_id, "Channel")
    if ch.code in {c for c, _ in DEFAULT_CHANNELS} and body.code != ch.code:
        raise HTTPException(422, "The built-in channel codes cannot be changed")
    _apply(ch, body)
    _flush(session, "That channel code is already used")
    return ch
