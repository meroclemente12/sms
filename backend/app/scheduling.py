"""Availability engine: find valid (therapist, bed) pairs and book them safely.

Hard rules (never overridden):
  * a therapist does one booking item at a time, and only services they are skilled in;
  * a bed hosts one booking item at a time (cleanup buffer included), and only services
    its bed type allows;
  * the therapist's shift covers the whole service (buffers excluded: cleanup is bed work);
    for today, being clocked in at the front desk takes the place of the shift;
  * no overlapping time block on the therapist or the bed;
  * two linked rooms are used either as two single rooms or as one couples room, never
    both at once: a couple booking across the pair keeps every bed in both rooms for
    itself, and anything booked in either room keeps the pair from being joined;
  * a couple booking (type ``couple``, any service) has two guests side by side in one
    couples room or in a linked pair joined into one, never in two unrelated rooms.

The final guard against two desks booking the same slot at once is the pair of
exclusion constraints on ``booking_items`` (see migration 0001).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from itertools import combinations, product

from sqlalchemy import and_, exists, func, literal_column, not_, or_, select, text, true
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from app.business_day import business_date
from app.models import (
    ACTIVE_STATUSES,
    Bed,
    Booking,
    BookingEvent,
    BookingItem,
    BookingStatus,
    BookingType,
    Branch,
    BranchServicePrice,
    Client,
    Room,
    RoomType,
    Service,
    ServiceVariant,
    Shift,
    Therapist,
    TherapistAttendance,
    TherapistSkill,
    TimeBlock,
)
from app.pay import branch_today


class SlotTaken(Exception):
    """The therapist or bed was taken between search and booking."""


class NotAvailable(Exception):
    """No valid therapist and bed for the requested slot."""


@dataclass(frozen=True)
class Window:
    starts_at: datetime
    ends_at: datetime
    blocked_from: datetime
    blocked_until: datetime
    # Home service: the therapist is away this long before and after the service.
    travel_min: int = 0

    @property
    def away(self) -> tuple[datetime, datetime]:
        """When the therapist is busy: the service plus any travel."""
        t = timedelta(minutes=self.travel_min)
        return self.starts_at - t, self.ends_at + t


@dataclass(frozen=True)
class Pair:
    therapist_id: uuid.UUID
    # Empty for a home service (no room or bed).
    bed_id: uuid.UUID | None
    room_id: uuid.UUID | None


# The therapist's busy time of a booking item (service plus travel), kept by a trigger.
SERVING = literal_column("booking_items.serving")


def last_bookable_day(branch: Branch) -> date:
    """The furthest business date the desk can book: today plus the branch's days ahead."""
    return branch_today(branch) + timedelta(days=branch.book_ahead_days)


def check_book_ahead(branch: Branch, starts_at: datetime) -> None:
    """Refuse a start on a business date past the branch's booking window."""
    last = last_bookable_day(branch)
    if business_date(branch, starts_at) > last:
        n = branch.book_ahead_days
        ahead = "today only" if n == 0 else f"up to {n} day{'s' if n != 1 else ''} ahead"
        raise ValueError(
            f"Bookings can be made {ahead}: the last day is {last:%a} {last.day} {last:%b}"
        )


def _busy_overlaps(start: datetime, end: datetime):
    return SERVING.op("&&")(func.tstzrange(start, end, "[)"))


def window_for(
    variant: ServiceVariant, service: Service, starts_at: datetime, extra_min: int = 0
) -> Window:
    """The service's time from ``starts_at``; ``extra_min`` (add-ons) makes it longer."""
    ends_at = starts_at + timedelta(minutes=variant.duration_min + extra_min)
    if service.home_service:
        # No bed to clean; the therapist travels there and back.
        return Window(starts_at, ends_at, starts_at, ends_at, service.travel_min)
    return Window(
        starts_at=starts_at,
        ends_at=ends_at,
        blocked_from=starts_at - timedelta(minutes=service.buffer_before_min),
        blocked_until=ends_at + timedelta(minutes=service.buffer_after_min),
    )


def _overlaps(col_from, col_until, start: datetime, end: datetime):
    return and_(col_from < end, col_until > start)


def union(windows: list[Window]) -> Window:
    """One window covering them all (a couple's shared space)."""
    return Window(
        starts_at=min(w.starts_at for w in windows),
        ends_at=max(w.ends_at for w in windows),
        blocked_from=min(w.blocked_from for w in windows),
        blocked_until=max(w.blocked_until for w in windows),
        travel_min=max(w.travel_min for w in windows),
    )


@dataclass(frozen=True)
class GuestPlan:
    """One guest's service and time: their own option (or the booking's), start and end."""

    variant: ServiceVariant
    window: Window

    @property
    def service(self) -> Service:
        return self.variant.service


PLACEHOLDER_NAME = "Service to be chosen"
PLACEHOLDER_MINUTES = (60, 90, 120)


def ensure_placeholder(session: Session, tenant_id: uuid.UUID) -> Service | None:
    """The spa's hidden "Service to be chosen", made on first need (it needs a bed type)."""
    from app.models import BedType

    found = session.scalar(
        select(Service).where(Service.tenant_id == tenant_id, Service.placeholder.is_(True))
    )
    if found is not None:
        return found
    bed_type = session.scalar(
        select(BedType.id)
        .outerjoin(Service, Service.bed_type_id == BedType.id)
        .where(BedType.tenant_id == tenant_id)
        .group_by(BedType.id)
        .order_by(func.count(Service.id).desc(), BedType.id)
        .limit(1)
    )
    if bed_type is None:
        return None
    svc = Service(
        tenant_id=tenant_id,
        name=PLACEHOLDER_NAME,
        bed_type_id=bed_type,
        buffer_before_min=0,
        buffer_after_min=20,
        guest_count=1,
        placeholder=True,
    )
    session.add(svc)
    session.flush()
    for minutes in PLACEHOLDER_MINUTES:
        session.add(
            ServiceVariant(
                tenant_id=tenant_id,
                service_id=svc.id,
                label=f"{minutes} min",
                duration_min=minutes,
                default_price=Decimal(0),
                commission=Decimal(0),
            )
        )
    session.flush()
    return svc


def has_placeholder(session: Session, booking: Booking) -> bool:
    """Some guest's service is still to be chosen."""
    return any(
        session.get(ServiceVariant, i.service_variant_id).service.placeholder for i in booking.items
    )


def _variant(session: Session, variant_id: uuid.UUID) -> ServiceVariant:
    variant = session.get(ServiceVariant, variant_id)
    if variant is None or not variant.active:
        raise NotAvailable("Unknown service")
    return variant


def plan_guests(
    session: Session, variant_id: uuid.UUID, starts_at: datetime, wishes: list[GuestWish]
) -> list[GuestPlan]:
    """Each guest's service and window. A guest may have their own service (``variant_id``),
    start a little later (``offset_min``) or run longer for add-ons (``extra_min``)."""
    plans = []
    for w in wishes:
        offset = w.offset_min or 0
        if offset < 0 or w.extra_min < 0:
            raise ValueError("A guest cannot start before the booking or run negative time")
        v = _variant(session, w.variant_id or variant_id)
        start = starts_at + timedelta(minutes=offset)
        plans.append(GuestPlan(v, window_for(v, v.service, start, w.extra_min)))
    return plans


def check_plans(plans: list[GuestPlan], kind: str) -> None:
    """Mixed services and times fit the booking type."""
    couples = [p for p in plans if p.service.guest_count == 2]
    if couples and len({p.variant.id for p in plans}) > 1:
        raise ValueError(f"{couples[0].service.name} is one service for both guests")
    homes = {p.service.home_service for p in plans}
    if len(homes) > 1:
        raise ValueError("A home service and spa services cannot be in one booking")
    if True in homes and kind == BookingType.couple:
        raise ValueError("A home service has no couples room: book the guests as Multiple")
    if kind == BookingType.couple:
        if len({p.service.bed_type_id for p in plans}) > 1:
            raise ValueError("Those services need different beds: book them as Multiple")


def hold_room(plans: list[GuestPlan], kind: str) -> list[GuestPlan]:
    """A couple's guests may start at different times, but their room is theirs from the
    first start (prep included) to the last end (cleanup included): both beds are held
    over that whole span, so no one else is put in the room in between."""
    if kind != BookingType.couple or len({p.window for p in plans}) <= 1:
        return plans
    held = union([p.window for p in plans])
    return [
        GuestPlan(
            p.variant,
            replace(p.window, blocked_from=held.blocked_from, blocked_until=held.blocked_until),
        )
        for p in plans
    ]


def branch_prices(
    session: Session, branch_id: uuid.UUID, variant: ServiceVariant
) -> tuple[Decimal, Decimal | None]:
    """(price, member price) at this branch: the branch's own if set, otherwise the
    option's. The member price is None when members pay the normal price."""
    override = session.scalar(
        select(BranchServicePrice).where(
            BranchServicePrice.branch_id == branch_id,
            BranchServicePrice.service_variant_id == variant.id,
        )
    )
    if override is not None and not override.offered:
        raise NotAvailable("This service is not offered at this branch")
    price = variant.default_price
    member = variant.member_price
    if override is not None and override.price is not None:
        price = override.price
    if override is not None and override.member_price is not None:
        member = override.member_price
    return price, member


def branch_price(session: Session, branch_id: uuid.UUID, variant: ServiceVariant) -> Decimal:
    """Price at this branch: the branch override if set, otherwise the default."""
    return branch_prices(session, branch_id, variant)[0]


def _on_duty(session: Session, branch_id: uuid.UUID, w: Window):
    """Today: clocked in at the desk. Other days: a shift covers the service."""
    branch = session.get(Branch, branch_id)
    today = branch_today(branch)
    if business_date(branch, w.starts_at) == today:
        return exists().where(
            TherapistAttendance.therapist_id == Therapist.id,
            TherapistAttendance.branch_id == branch_id,
            TherapistAttendance.clock_out_at.is_(None),
            TherapistAttendance.work_date == today,
        )
    return exists().where(
        Shift.therapist_id == Therapist.id,
        Shift.branch_id == branch_id,
        Shift.starts_at <= w.starts_at,
        Shift.ends_at >= w.ends_at,
    )


def free_therapists(
    session: Session,
    branch_id: uuid.UUID,
    service: Service,
    w: Window,
    *,
    therapist_id: uuid.UUID | None = None,
    gender: str | None = None,
) -> list[Therapist]:
    """Skilled, on-shift, unblocked, unbooked therapists of this branch.

    Ordered least-busy first (fewest active items that day) so work spreads evenly.
    """
    away_from, away_until = w.away
    day_start = w.starts_at - timedelta(hours=24)
    day_end = w.starts_at + timedelta(hours=24)
    load = (
        select(func.count(BookingItem.id))
        .where(
            BookingItem.therapist_id == Therapist.id,
            BookingItem.status.in_(ACTIVE_STATUSES),
            _overlaps(BookingItem.starts_at, BookingItem.ends_at, day_start, day_end),
        )
        .correlate(Therapist)
        .scalar_subquery()
    )
    q = (
        select(Therapist)
        .where(
            Therapist.branch_id == branch_id,
            Therapist.active.is_(True),
            # A slot whose service is chosen later can go to any therapist.
            true()
            if service.placeholder
            else exists().where(
                TherapistSkill.therapist_id == Therapist.id,
                TherapistSkill.service_id == service.id,
            ),
            _on_duty(session, branch_id, w),
            not_(
                exists().where(
                    BookingItem.therapist_id == Therapist.id,
                    BookingItem.status.in_(ACTIVE_STATUSES),
                    _busy_overlaps(away_from, away_until),
                )
            ),
            not_(
                exists().where(
                    TimeBlock.therapist_id == Therapist.id,
                    _overlaps(TimeBlock.starts_at, TimeBlock.ends_at, away_from, away_until),
                )
            ),
        )
        .order_by(load, Therapist.name)
    )
    if therapist_id is not None:
        q = q.where(Therapist.id == therapist_id)
    if gender is not None:
        q = q.where(Therapist.gender == gender)
    return list(session.scalars(q))


def _couples_items():
    """Active booking items of a couple booking (two guests side by side)."""
    return (
        select(BookingItem.id)
        .join(Booking, Booking.id == BookingItem.booking_id)
        .where(
            BookingItem.status.in_(ACTIVE_STATUSES),
            Booking.booking_type == BookingType.couple,
        )
    )


def free_beds(
    session: Session,
    branch_id: uuid.UUID,
    service: Service,
    w: Window,
    *,
    room_type: str | None = None,
) -> list[Bed]:
    """Active beds of the right type, in open rooms, free for the window incl. buffers.

    A bed in a linked room is not free while the pair is joined for a couple booking.
    """
    other = aliased(Bed)
    joined_for_couples = exists(
        _couples_items()
        .join(other, other.id == BookingItem.bed_id)
        .where(
            or_(other.room_id == Room.id, other.room_id == Room.linked_room_id),
            _overlaps(
                BookingItem.blocked_from, BookingItem.blocked_until, w.blocked_from, w.blocked_until
            ),
        )
    )
    q = (
        select(Bed)
        .join(Room, Room.id == Bed.room_id)
        .where(
            Room.branch_id == branch_id,
            Room.active.is_(True),
            Bed.active.is_(True),
            Bed.bed_type_id == service.bed_type_id,
            not_(
                exists().where(
                    BookingItem.bed_id == Bed.id,
                    BookingItem.status.in_(ACTIVE_STATUSES),
                    _overlaps(
                        BookingItem.blocked_from,
                        BookingItem.blocked_until,
                        w.blocked_from,
                        w.blocked_until,
                    ),
                )
            ),
            not_(
                exists().where(
                    TimeBlock.bed_id == Bed.id,
                    _overlaps(
                        TimeBlock.starts_at, TimeBlock.ends_at, w.blocked_from, w.blocked_until
                    ),
                )
            ),
            or_(Room.linked_room_id.is_(None), not_(joined_for_couples)),
        )
        .order_by(Room.name, Bed.label)
    )
    if room_type is not None:
        q = q.where(Room.room_type == room_type)
    return list(session.scalars(q))


def busy_rooms(session: Session, branch_id: uuid.UUID, w: Window) -> set[uuid.UUID]:
    """Rooms of the branch with anything booked during the window (buffers included)."""
    return set(
        session.scalars(
            select(Bed.room_id)
            .join(BookingItem, BookingItem.bed_id == Bed.id)
            .join(Room, Room.id == Bed.room_id)
            .where(
                Room.branch_id == branch_id,
                BookingItem.status.in_(ACTIVE_STATUSES),
                _overlaps(
                    BookingItem.blocked_from,
                    BookingItem.blocked_until,
                    w.blocked_from,
                    w.blocked_until,
                ),
            )
            .distinct()
        )
    )


def single_order(beds: list[Bed], busy: set[uuid.UUID]) -> list[Bed]:
    """Beds for one-guest services, best first. Plain single rooms come first; then a
    linked room whose partner is already in use (the pair cannot be joined anyway); then
    a linked room whose partner is free; couples rooms last. This keeps couples space
    open for as long as possible."""

    def rank(b: Bed) -> int:
        room = b.room
        if room.room_type == RoomType.couples:
            return 3
        if room.linked_room_id is None:
            return 0
        return 1 if room.linked_room_id in busy else 2

    return sorted(beds, key=rank)


def couple_spaces(
    session: Session, branch_id: uuid.UUID, service: Service, w: Window
) -> list[tuple[Bed, Bed]]:
    """Where a couple can lie side by side for the window, best first: two free beds of
    the right type in one couples room, else one bed in each room of a linked pair that
    can be joined (both rooms open, nothing booked in either)."""
    beds = free_beds(session, branch_id, service, w)
    by_room: dict[uuid.UUID, list[Bed]] = {}
    for bed in beds:
        by_room.setdefault(bed.room_id, []).append(bed)
    out: list[tuple[Bed, Bed]] = []
    for room_beds in by_room.values():
        if room_beds[0].room.room_type == RoomType.couples:
            out.extend(combinations(room_beds, 2))
    busy = busy_rooms(session, branch_id, w)
    seen: set[uuid.UUID] = set()
    for room_id, room_beds in sorted(by_room.items(), key=lambda kv: kv[1][0].room.name):
        partner = room_beds[0].room.linked_room_id
        if partner is None or room_id in seen or partner not in by_room:
            continue
        seen |= {room_id, partner}
        if room_id in busy or partner in busy:
            continue
        out.extend(product(room_beds, by_room[partner]))
    return out


def is_couple_space(session: Session, bed_ids: list[uuid.UUID]) -> bool:
    """Two beds a couple can share: one couples room, or the two rooms of a linked pair."""
    if len(bed_ids) != 2 or bed_ids[0] == bed_ids[1]:
        return False
    beds = [session.get(Bed, b) for b in bed_ids]
    if any(b is None for b in beds):
        return False
    r1, r2 = beds[0].room, beds[1].room
    if r1.id == r2.id:
        return r1.room_type == RoomType.couples
    return r1.linked_room_id == r2.id and r2.linked_room_id == r1.id


def find_pairs(
    session: Session,
    branch_id: uuid.UUID,
    variant_id: uuid.UUID,
    starts_at: datetime,
    *,
    therapist_id: uuid.UUID | None = None,
    gender: str | None = None,
    extra_min: int = 0,
) -> list[Pair]:
    """Valid (therapist, bed) pairs for a one-guest service, best first."""
    variant = _variant(session, variant_id)
    service = variant.service
    w = window_for(variant, service, starts_at, extra_min)
    therapists = free_therapists(
        session, branch_id, service, w, therapist_id=therapist_id, gender=gender
    )
    if service.home_service:
        return [Pair(t.id, None, None) for t in therapists]
    # Single-guest services keep couples space free when a single room will do.
    beds = free_beds(session, branch_id, service, w)
    beds = single_order(beds, busy_rooms(session, branch_id, w))
    return [Pair(t.id, b.id, b.room_id) for t in therapists for b in beds]


def find_couples(
    session: Session,
    branch_id: uuid.UUID,
    variant_id: uuid.UUID,
    starts_at: datetime,
    *,
    therapist_ids: tuple[uuid.UUID | None, uuid.UUID | None] = (None, None),
    genders: tuple[str | None, str | None] = (None, None),
    bed_ids: tuple[uuid.UUID | None, uuid.UUID | None] = (None, None),
    room_ids: tuple[uuid.UUID | None, uuid.UUID | None] = (None, None),
    prefer: list[Pair] | None = None,
    plans: list[GuestPlan] | None = None,
) -> tuple[Pair, Pair]:
    """Two therapists and two beds, same start and end: in one couples room, or else in
    two linked rooms joined into one. Works for any service: a couples service, or a
    one-guest service booked for a couple.

    ``bed_ids`` are beds the desk chose (offline, or on the board); ``prefer`` keeps a
    moved booking where it is when it still fits. ``plans`` give each guest their own
    service and length (same start); the room is held for the longer of the two."""
    if plans is None:
        variant = _variant(session, variant_id)
        plans = [GuestPlan(variant, window_for(variant, variant.service, starts_at))] * 2
    service = plans[0].service
    if service.home_service:
        raise NotAvailable("A home service has no couples room: book the guests as Multiple")
    w = union([p.window for p in plans])

    spaces: list[tuple[Bed, Bed]] = []
    for a, b in couple_spaces(session, branch_id, service, w):
        for first, second in ((a, b), (b, a)):
            if bed_ids[0] not in (None, first.id) or bed_ids[1] not in (None, second.id):
                continue
            if room_ids[0] not in (None, first.room_id) or room_ids[1] not in (
                None,
                second.room_id,
            ):
                continue
            spaces.append((first, second))
            if not any(bed_ids) and not any(room_ids):
                break  # either way round is the same space
    if not spaces:
        if any(bed_ids):
            raise NotAvailable("Those beds are not a free couples room at that time")
        if any(room_ids):
            raise NotAvailable("That room is not free for a couple at that time")
        raise NotAvailable("No couple-compatible room free at that time")
    if prefer:
        mine = {p.bed_id for p in prefer}
        spaces.sort(key=lambda s: -sum(b.id in mine for b in s))
    first_bed, second_bed = spaces[0]

    first = free_therapists(
        session,
        branch_id,
        plans[0].service,
        plans[0].window,
        therapist_id=therapist_ids[0],
        gender=genders[0],
    )
    second = free_therapists(
        session,
        branch_id,
        plans[1].service,
        plans[1].window,
        therapist_id=therapist_ids[1],
        gender=genders[1],
    )
    if prefer and len(prefer) == 2:
        first.sort(key=lambda t: t.id != prefer[0].therapist_id)
        second.sort(key=lambda t: t.id != prefer[1].therapist_id)
    for t1 in first:
        for t2 in second:
            if t1.id != t2.id:
                return (
                    Pair(t1.id, first_bed.id, first_bed.room_id),
                    Pair(t2.id, second_bed.id, second_bed.room_id),
                )
    raise NotAvailable("Not enough free therapists for a couple booking")


MAX_GROUP = 12


def find_group(
    session: Session,
    branch_id: uuid.UUID,
    variant_id: uuid.UUID,
    starts_at: datetime,
    wishes: list[GuestWish],
    *,
    prefer: list[Pair] | None = None,
    plans: list[GuestPlan] | None = None,
) -> tuple[Pair, ...]:
    """A therapist and a bed for every guest of a group.

    For several people (a family, a barkada). Each guest gets their own therapist and bed;
    wishes such as "2 male, 1 female, rest any" are honoured. The most specific wishes are
    served first (a named therapist, then a gender, then anyone), so the "any" guests take
    whoever is left. Guests may have their own service and start time (``plans``); two
    guests share a therapist or bed only if their times do not overlap.
    """
    if plans is None:
        plans = plan_guests(session, variant_id, starts_at, wishes)
    n = len(wishes)
    home = plans[0].service.home_service
    t_cache: dict[tuple, list[Therapist]] = {}
    b_cache: dict[tuple, list[Bed]] = {}

    def therapists_for(p: GuestPlan) -> list[Therapist]:
        key = (p.service.id, p.window.starts_at, p.window.ends_at)
        if key not in t_cache:
            t_cache[key] = free_therapists(session, branch_id, p.service, p.window)
        return t_cache[key]

    def beds_for(p: GuestPlan) -> list[Bed]:
        key = (p.service.bed_type_id, p.window.blocked_from, p.window.blocked_until)
        if key not in b_cache:
            beds = free_beds(session, branch_id, p.service, p.window)
            b_cache[key] = single_order(beds, busy_rooms(session, branch_id, p.window))
        return b_cache[key]

    if not home and len({(p.variant.id, p.window) for p in plans}) == 1:
        free = len(beds_for(plans[0]))
        if free < n:
            raise NotAvailable(f"Only {free} free bed(s) at that time for {n} guests")

    def preferred(i: int) -> Pair | None:
        return prefer[i] if prefer and i < len(prefer) else None

    def clashes(used: list[tuple[uuid.UUID, datetime, datetime]], rid, start, end) -> bool:
        return any(u == rid and s < end and e > start for u, s, e in used)

    order = sorted(
        range(n), key=lambda i: (wishes[i].therapist_id is None, wishes[i].gender is None)
    )
    # A therapist a guest asked for (or already has, when moving) is kept for that guest.
    claimed = {wishes[i].therapist_id for i in range(n) if wishes[i].therapist_id}
    claimed |= {p.therapist_id for i in range(n) if (p := preferred(i))}
    used_t: list[tuple[uuid.UUID, datetime, datetime]] = []
    chosen_t: dict[int, Therapist] = {}
    for i in order:
        wish, mine, w = wishes[i], preferred(i), plans[i].window
        options = [
            t
            for t in therapists_for(plans[i])
            if not clashes(used_t, t.id, *w.away)
            and (wish.therapist_id is None or t.id == wish.therapist_id)
            and (wish.gender is None or t.gender == wish.gender)
        ]
        if not options:
            if wish.therapist_id:
                raise NotAvailable("The requested therapist is not free at that time")
            if wish.gender:
                want = sum(1 for x in wishes if x.gender == wish.gender and not x.therapist_id)
                raise NotAvailable(f"Not enough free {wish.gender} therapists for {want} guest(s)")
            raise NotAvailable(f"Not enough free therapists for {n} guests")
        options.sort(
            key=lambda t: (
                not (mine and t.id == mine.therapist_id),
                t.id in claimed and not (mine and t.id == mine.therapist_id),
            )
        )
        chosen_t[i] = options[0]
        used_t.append((options[0].id, *w.away))
    if home:
        return tuple(Pair(chosen_t[i].id, None, None) for i in range(n))

    used_b: list[tuple[uuid.UUID, datetime, datetime]] = []
    chosen_b: dict[int, Bed] = {}
    bed_order = sorted(
        range(n), key=lambda i: (wishes[i].bed_id is None, wishes[i].room_id is None)
    )
    claimed_b = {wishes[i].bed_id for i in range(n) if wishes[i].bed_id}
    claimed_b |= {p.bed_id for i in range(n) if (p := preferred(i))}
    for i in bed_order:
        wish, mine, w = wishes[i], preferred(i), plans[i].window
        options = [
            b
            for b in beds_for(plans[i])
            if not clashes(used_b, b.id, w.blocked_from, w.blocked_until) and wish.fits(b)
        ]
        if not options:
            if wish.bed_id:
                raise NotAvailable("The requested bed is not free at that time")
            if wish.room_id:
                raise NotAvailable("The requested room is not free at that time")
            raise NotAvailable(f"Not enough free beds for {n} guests")
        options.sort(
            key=lambda b: (
                not (mine and b.id == mine.bed_id),
                b.id in claimed_b and not (mine and b.id == mine.bed_id),
            )
        )
        chosen_b[i] = options[0]
        used_b.append((options[0].id, w.blocked_from, w.blocked_until))
    return tuple(Pair(chosen_t[i].id, chosen_b[i].id, chosen_b[i].room_id) for i in range(n))


def check_linked_rooms(session: Session, booking: Booking) -> None:
    """The last guard for linked rooms, run after a booking's items are written.

    Two desks could each see a linked pair as free and book it, one as a couples room and
    one as a single room. A lock per pair makes them take turns; the second one then sees
    the first booking here and gets ``SlotTaken``.
    """
    items = [i for i in booking.items if i.status in ACTIVE_STATUSES]
    if not items:
        return
    rooms = {
        r.id: r
        for r in session.scalars(
            select(Room)
            .join(Bed, Bed.room_id == Room.id)
            .where(Bed.id.in_({i.bed_id for i in items if i.bed_id}))
        )
    }
    pairs = {frozenset((r.id, r.linked_room_id)) for r in rooms.values() if r.linked_room_id}
    for pair in sorted(pairs, key=lambda p: sorted(map(str, p))):
        key = "linked-rooms:" + ":".join(sorted(map(str, pair)))
        session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": key})
        mine = aliased(BookingItem)
        mine_bed = aliased(Bed)
        theirs = aliased(BookingItem)
        their_bed = aliased(Bed)
        their_booking = aliased(Booking)
        clash = session.scalar(
            select(func.count())
            .select_from(mine)
            .join(mine_bed, mine_bed.id == mine.bed_id)
            .join(
                theirs,
                and_(
                    theirs.booking_id != booking.id,
                    theirs.status.in_(ACTIVE_STATUSES),
                    theirs.blocked_from < mine.blocked_until,
                    theirs.blocked_until > mine.blocked_from,
                ),
            )
            .join(their_bed, their_bed.id == theirs.bed_id)
            .join(their_booking, their_booking.id == theirs.booking_id)
            .where(
                mine.booking_id == booking.id,
                mine.status.in_(ACTIVE_STATUSES),
                mine_bed.room_id.in_(pair),
                their_bed.room_id.in_(pair),
                # A couple booking holds both rooms; otherwise only another couple clashes.
                *(
                    []
                    if booking.booking_type == BookingType.couple
                    else [their_booking.booking_type == BookingType.couple]
                ),
            )
        )
        if clash:
            raise SlotTaken("Those linked rooms were just booked by someone else")


def guest_prices(service: Service, total: Decimal, guests: int) -> list[Decimal]:
    """A couples price covers both guests; a one-guest service is charged per guest."""
    if service.guest_count == 1:
        return [total] * guests
    return split_price(total, guests)


def member_flags(
    session: Session,
    service: Service,
    client_id: uuid.UUID,
    guest_client_ids: list[uuid.UUID | None],
    day,
) -> list[bool]:
    """Which guests get the member price.

    A couples price is for the pair, so it is the member price when the client who
    booked is a member. Otherwise each guest is priced on their own: a guest named as a
    client gets it if that client is a member; the first unnamed guest is the client who
    booked; other unnamed guests pay the normal price."""

    def member(cid: uuid.UUID | None) -> bool:
        c = session.get(Client, cid) if cid else None
        return bool(c and c.is_member_on(day))

    if service.guest_count == 2:
        return [member(client_id)] * len(guest_client_ids)
    out: list[bool] = []
    booker_seen = client_id in guest_client_ids
    for g in guest_client_ids:
        if g is None and not booker_seen:
            booker_seen = True
            g = client_id
        out.append(member(g))
    return out


def guest_charges(
    session: Session,
    branch_id: uuid.UUID,
    variant: ServiceVariant,
    client_id: uuid.UUID,
    guest_client_ids: list[uuid.UUID | None],
    starts_at: datetime,
) -> list[tuple[Decimal, bool]]:
    """(price, at member price) for each guest of a booking starting at ``starts_at``."""
    service = variant.service
    price, member_price = branch_prices(session, branch_id, variant)
    day = business_date(session.get(Branch, branch_id), starts_at)
    flags = member_flags(session, service, client_id, guest_client_ids, day)
    if member_price is None:
        flags = [False] * len(flags)
    if service.guest_count == 2:
        total = member_price if flags and flags[0] else price
        return list(zip(guest_prices(service, total, len(flags)), flags, strict=True))
    return [(member_price if f else price, f) for f in flags]


def charges_for(
    session: Session,
    branch_id: uuid.UUID,
    variants: list[ServiceVariant],
    client_id: uuid.UUID,
    guest_client_ids: list[uuid.UUID | None],
    starts_at: datetime,
) -> list[tuple[Decimal, bool]]:
    """(price, at member price) per guest when guests may have different services.

    A couples service is one price for both (``guest_charges``). Otherwise each guest pays
    their own service's price, or its member price if they are a member and it has one."""
    if len({v.id for v in variants}) == 1:
        return guest_charges(
            session, branch_id, variants[0], client_id, guest_client_ids, starts_at
        )
    day = business_date(session.get(Branch, branch_id), starts_at)
    flags = member_flags(session, variants[0].service, client_id, guest_client_ids, day)
    out: list[tuple[Decimal, bool]] = []
    for v, flag in zip(variants, flags, strict=True):
        price, member_price = branch_prices(session, branch_id, v)
        at_member = flag and member_price is not None
        out.append((member_price if at_member else price, at_member))
    return out


def booking_type_for(service: Service, guests: int, booking_type: str | None = None) -> str:
    """The booking's type: the one the desk chose, else what the guests and service say
    (a couples service is a couple, several guests a group, one guest single)."""
    if booking_type is None:
        if service.guest_count == 2:
            return BookingType.couple
        return BookingType.single if guests == 1 else BookingType.group
    booking_type = BookingType(booking_type)
    if service.guest_count == 2 and booking_type != BookingType.couple:
        raise ValueError(f"{service.name} is a couples service: book it as Couple")
    return booking_type


def check_guest_count(service: Service, guests: int, booking_type: str | None = None) -> None:
    """The number of guests fits the booking type (and the service)."""
    kind = booking_type_for(service, guests, booking_type)
    if kind == BookingType.single and guests != 1:
        raise ValueError("A single booking is for one guest")
    if kind == BookingType.couple and guests != 2:
        raise ValueError("A couple booking is for two guests")
    if kind == BookingType.group and not 2 <= guests <= MAX_GROUP:
        raise ValueError(f"A group booking is for 2 to {MAX_GROUP} guests")


def check_couple_space(session: Session, booking_type: str, pairs: list[Pair]) -> None:
    """A couple is placed in one couples room or one linked pair, never apart."""
    if booking_type == BookingType.couple and not is_couple_space(
        session, [p.bed_id for p in pairs]
    ):
        raise ValueError("A couple booking needs a couples room or two linked rooms")


def split_price(total: Decimal, guests: int) -> list[Decimal]:
    """The menu price is for the whole booking; a couples price is shared by both guests
    (any odd centavo goes to the first guest), so the booking total equals the menu."""
    share = (total / guests).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
    return [total - share * (guests - 1)] + [share] * (guests - 1)


@dataclass(frozen=True)
class GuestRequest:
    """One guest's line in a booking."""

    pair: Pair
    guest_client_id: uuid.UUID | None = None
    guest_name: str | None = None
    therapist_requested: bool = False
    preferred_gender: str | None = None
    # This guest's own service option and how many minutes after the booking they start.
    variant_id: uuid.UUID | None = None
    offset_min: int = 0
    # Add-ons done right after this guest's service (they make it longer).
    addon_ids: tuple[uuid.UUID, ...] = ()


def create_booking(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    branch_id: uuid.UUID,
    client_id: uuid.UUID,
    channel_id: uuid.UUID,
    variant_id: uuid.UUID,
    starts_at: datetime,
    guests: list[GuestRequest],
    user_id: uuid.UUID | None = None,
    notes: str | None = None,
    status: BookingStatus = BookingStatus.booked,
    booking_id: uuid.UUID | None = None,
    attributes: dict | None = None,
    booking_type: str | None = None,
    address: str | None = None,
    transport_fee: Decimal = Decimal(0),
) -> Booking:
    """Insert a booking with one item per guest, atomically.

    Raises ``SlotTaken`` if another desk took the therapist or bed first. ``booking_id``
    is the id the desk chose (offline bookings carry their own id). ``booking_type``
    defaults to what the guests and service say (see ``booking_type_for``).
    """
    variant = session.get(ServiceVariant, variant_id)
    if variant is None:
        raise NotAvailable("Unknown service")
    check_book_ahead(session.get(Branch, branch_id), starts_at)
    service = variant.service
    kind = booking_type_for(service, len(guests), booking_type)
    check_guest_count(service, len(guests), kind)
    from app.addons import addon_minutes, attach, get_addons

    plans = plan_guests(
        session,
        variant_id,
        starts_at,
        [
            GuestWish(
                variant_id=g.variant_id,
                offset_min=g.offset_min,
                extra_min=addon_minutes(session, list(g.addon_ids)),
            )
            for g in guests
        ],
    )
    check_plans(plans, kind)
    plans = hold_room(plans, kind)
    check_couple_space(session, kind, [g.pair for g in guests])
    home = plans[0].service.home_service
    address = (address or "").strip() or None
    if home and not address:
        raise ValueError("Enter the client's address for a home service")
    if transport_fee < 0 or (transport_fee and not home):
        raise ValueError("A transport fee is only for a home service")
    if home and any(g.pair.bed_id for g in guests):
        raise ValueError("A home service has no room or bed")
    if not home and any(g.pair.bed_id is None for g in guests):
        raise ValueError("Choose a bed for every guest")
    w = union([p.window for p in plans])
    charges = charges_for(
        session,
        branch_id,
        [p.variant for p in plans],
        client_id,
        [g.guest_client_id for g in guests],
        w.starts_at,
    )

    booking = Booking(
        id=booking_id or uuid.uuid4(),
        tenant_id=tenant_id,
        branch_id=branch_id,
        client_id=client_id,
        channel_id=channel_id,
        status=status,
        booking_type=kind,
        notes=notes,
        address=address if home else None,
        transport_fee=transport_fee if home else Decimal(0),
        created_by=user_id,
        attributes=attributes or {},
    )
    if home:
        client = session.get(Client, client_id)
        if client is not None and client.address != address:
            client.address = address  # remembered for the next home service
    for n, (g, plan, (item_price, at_member)) in enumerate(
        zip(guests, plans, charges, strict=True)
    ):
        gw = plan.window
        booking.items.append(
            BookingItem(
                tenant_id=tenant_id,
                position=n,
                guest_client_id=g.guest_client_id,
                guest_name=g.guest_name,
                service_variant_id=plan.variant.id,
                therapist_id=g.pair.therapist_id,
                bed_id=g.pair.bed_id,
                travel_min=gw.travel_min,
                starts_at=gw.starts_at,
                ends_at=gw.ends_at,
                blocked_from=gw.blocked_from,
                blocked_until=gw.blocked_until,
                price=item_price,
                at_member_price=at_member,
                status=status,
                therapist_requested=g.therapist_requested,
                preferred_gender=g.preferred_gender,
            )
        )
    for g, item in zip(guests, booking.items, strict=True):
        for addon in get_addons(session, list(g.addon_ids)):
            attach(session, item, addon, branch_id, user_id)
    try:
        with session.begin_nested():
            session.add(booking)
            session.flush()
            session.add(
                BookingEvent(
                    tenant_id=tenant_id,
                    booking_id=booking.id,
                    event_type="booking.created",
                    payload={"status": str(status), "starts_at": w.starts_at.isoformat()},
                    user_id=user_id,
                )
            )
            session.flush()
            check_linked_rooms(session, booking)
    except IntegrityError as exc:
        if "no_overlap_" in str(exc.orig):
            raise SlotTaken("That therapist or bed was just booked by someone else") from exc
        raise
    return booking


# --- Picking, searching and moving -------------------------------------------------------


@dataclass(frozen=True)
class GuestWish:
    """What the desk asked for one guest: a therapist, a gender, a room or a bed (all
    optional). A room lets the system pick any free bed in it."""

    therapist_id: uuid.UUID | None = None
    gender: str | None = None
    bed_id: uuid.UUID | None = None
    room_id: uuid.UUID | None = None
    # This guest's own service option (default: the booking's), how many minutes after
    # the booking's start they begin, and extra minutes after the service (add-ons).
    variant_id: uuid.UUID | None = None
    # None: unchanged when moving (0 when booking).
    offset_min: int | None = None
    extra_min: int = 0

    def fits(self, bed: Bed | Pair) -> bool:
        """The bed (or pair) is in the room and is the bed the desk asked for, if any."""
        bed_id = bed.id if isinstance(bed, Bed) else bed.bed_id
        return (self.bed_id is None or bed_id == self.bed_id) and (
            self.room_id is None or bed.room_id == self.room_id
        )


def pick_pairs(
    session: Session,
    branch_id: uuid.UUID,
    variant_id: uuid.UUID,
    starts_at: datetime,
    wishes: list[GuestWish],
    *,
    prefer: list[Pair] | None = None,
    booking_type: str | None = None,
) -> tuple[Pair, ...]:
    """Best therapist + bed per guest, honouring each guest's wishes.

    ``prefer`` (one pair per guest) keeps a moved booking on its current therapist and
    bed when they are still free, so a reschedule changes as little as possible.
    ``booking_type`` (single, couple, group) decides the rooms; left out, it follows the
    guests and service.
    """
    variant = _variant(session, variant_id)
    kind = booking_type_for(variant.service, len(wishes), booking_type)
    check_guest_count(variant.service, len(wishes), kind)
    plans = plan_guests(session, variant_id, starts_at, wishes)
    check_plans(plans, kind)
    if kind == BookingType.group:
        return find_group(
            session, branch_id, variant_id, starts_at, wishes, prefer=prefer, plans=plans
        )
    if kind == BookingType.couple:
        w1, w2 = wishes
        return find_couples(
            session,
            branch_id,
            variant_id,
            starts_at,
            therapist_ids=(w1.therapist_id, w2.therapist_id),
            genders=(w1.gender, w2.gender),
            bed_ids=(w1.bed_id, w2.bed_id),
            room_ids=(w1.room_id, w2.room_id),
            prefer=prefer,
            plans=plans,
        )
    wish, plan = wishes[0], plans[0]
    pairs = find_pairs(
        session,
        branch_id,
        plan.variant.id,
        plan.window.starts_at,
        therapist_id=wish.therapist_id,
        gender=wish.gender,
        extra_min=wish.extra_min,
    )
    pairs = [p for p in pairs if wish.fits(p)]
    if not pairs:
        raise NotAvailable("No free therapist and bed at that time")
    if prefer:
        current = prefer[0]
        pairs.sort(
            key=lambda p: (p.therapist_id != current.therapist_id, p.bed_id != current.bed_id)
        )
    return (pairs[0],)


@dataclass(frozen=True)
class Slot:
    starts_at: datetime
    pairs: tuple[Pair, ...]


def find_slots(
    session: Session,
    branch_id: uuid.UUID,
    variant_id: uuid.UUID,
    wishes: list[GuestWish],
    *,
    after: datetime,
    until: datetime,
    step_min: int = 15,
    limit: int = 12,
    booking_type: str | None = None,
) -> list[Slot]:
    """Start times from ``after`` (rounded up to the step) whose service ends by ``until``,
    each with the best pairs, earliest first."""
    variant = _variant(session, variant_id)
    kind = booking_type_for(variant.service, len(wishes), booking_type)
    check_guest_count(variant.service, len(wishes), kind)  # a wrong ask is no slot
    plans = plan_guests(session, variant_id, after, wishes)
    check_plans(plans, kind)
    for v in {p.variant.id: p.variant for p in plans}.values():
        branch_price(session, branch_id, v)  # refuses services the branch does not offer
    step = timedelta(minutes=step_min)
    epoch = datetime(2000, 1, 1, tzinfo=after.tzinfo)
    t = epoch + -((epoch - after) // step) * step  # ceil to the step
    # The last guest to finish must be done by closing time.
    duration = max(p.window.ends_at for p in plans) - after
    out: list[Slot] = []
    while t + duration <= until and len(out) < limit:
        try:
            out.append(
                Slot(
                    t,
                    pick_pairs(
                        session, branch_id, variant_id, t, wishes, booking_type=booking_type
                    ),
                )
            )
        except NotAvailable:
            pass
        t += step
    return out


@contextmanager
def without_booking(session: Session, booking: Booking) -> Iterator[dict]:
    """While inside, ``booking``'s own slots count as free.

    Used to search or move a booking without it blocking itself. Everything done inside
    is rolled back unless the caller sets ``handle["keep"] = True`` (after restoring the
    items' statuses) and the block exits normally.
    """
    nested = session.begin_nested()
    handle = {"keep": False, "statuses": [i.status for i in booking.items]}
    for item in booking.items:
        item.status = BookingStatus.cancelled
    session.flush()
    try:
        yield handle
    except BaseException:
        nested.rollback()
        raise
    if handle["keep"]:
        nested.commit()
    else:
        nested.rollback()


def layout(session: Session, items: list[BookingItem]) -> tuple[datetime, list[GuestWish]]:
    """A booking's start and, per item, its service, start offset and extra (add-on)
    minutes, so it can be searched or moved as it is."""
    start = min(i.starts_at for i in items)
    out = []
    for i in items:
        v = session.get(ServiceVariant, i.service_variant_id)
        minutes = int((i.ends_at - i.starts_at).total_seconds() // 60)
        out.append(
            GuestWish(
                variant_id=v.id,
                offset_min=int((i.starts_at - start).total_seconds() // 60),
                extra_min=max(0, minutes - v.duration_min),
            )
        )
    return start, out


def _with_layout(wish: GuestWish, lay: GuestWish, variant_id: uuid.UUID | None) -> GuestWish:
    """The desk's wish for a guest, keeping the guest's own service, offset and add-on
    time unless the wish (or a new booking-wide option) changes them."""
    return GuestWish(
        therapist_id=wish.therapist_id,
        gender=wish.gender,
        bed_id=wish.bed_id,
        room_id=wish.room_id,
        variant_id=wish.variant_id or variant_id or lay.variant_id,
        offset_min=lay.offset_min if wish.offset_min is None else wish.offset_min,
        extra_min=lay.extra_min,
    )


MOVABLE: tuple[str, ...] = (BookingStatus.booked, BookingStatus.confirmed, BookingStatus.checked_in)


def _check_new_day(
    session: Session, booking: Booking, old_start: datetime, starts_at: datetime
) -> None:
    """Moving to another day must stay inside the booking window. A booking already
    further out (made before the limit) can still change time or therapist on its day."""
    branch = session.get(Branch, booking.branch_id)
    if business_date(branch, starts_at) != business_date(branch, old_start):
        check_book_ahead(branch, starts_at)


def reschedule(
    session: Session,
    booking: Booking,
    *,
    starts_at: datetime,
    variant_id: uuid.UUID | None = None,
    wishes: list[GuestWish] | None = None,
    user_id: uuid.UUID | None = None,
) -> Booking:
    """Move a booking (every guest together) to a new time, therapist, bed or length.

    Raises ``NotAvailable`` if nothing fits, ``SlotTaken`` if another desk won the race.
    """
    if booking.status not in MOVABLE:
        raise ValueError(f"A {booking.status.replace('_', ' ')} booking cannot be moved")
    items = list(booking.items)
    old_start, lay = layout(session, items)
    old_variants = [w.variant_id for w in lay]
    _check_new_day(session, booking, old_start, starts_at)
    if variant_id is not None:
        new = _variant(session, variant_id)
        old_services = {session.get(ServiceVariant, v).service_id for v in old_variants}
        if old_services != {new.service_id}:
            raise ValueError("The guests have different services: change each guest's service")
    if wishes is None:
        wishes = [GuestWish() for _ in items]
    if len(wishes) != len(items):
        raise ValueError("Give one wish per guest")
    # A guest who asked for a male or female therapist keeps that wish when moved,
    # unless the desk picked a therapist by name.
    wishes = [
        _with_layout(
            w if w.therapist_id else replace(w, gender=w.gender or i.preferred_gender),
            g,
            variant_id,
        )
        for w, i, g in zip(wishes, items, lay, strict=True)
    ]
    first = _variant(session, wishes[0].variant_id)
    # The booking keeps its type: a couple stays side by side, a group stays a group.
    check_guest_count(first.service, len(items), booking.booking_type)
    current = [Pair(i.therapist_id, i.bed_id, i.bed.room_id if i.bed else None) for i in items]
    before = {
        "starts_at": old_start.isoformat(),
        "variant_id": str(old_variants[0]),
        "variants": [str(v) for v in old_variants],
        "starts": [i.starts_at.isoformat() for i in items],
        "therapists": [str(i.therapist_id) for i in items],
        "beds": [str(i.bed_id) for i in items],
    }
    plans = hold_room(plan_guests(session, first.id, starts_at, wishes), booking.booking_type)
    new_variants = [p.variant for p in plans]
    fresh = charges_for(
        session,
        booking.branch_id,
        new_variants,
        booking.client_id,
        [i.guest_client_id for i in items],
        starts_at,
    )
    # A guest whose service did not change keeps the price they were given.
    charges = [
        (i.price, i.at_member_price) if v.id == old else c
        for i, v, old, c in zip(items, new_variants, old_variants, fresh, strict=True)
    ]
    try:
        with without_booking(session, booking) as handle:
            pairs = pick_pairs(
                session,
                booking.branch_id,
                first.id,
                starts_at,
                wishes,
                prefer=current,
                booking_type=booking.booking_type,
            )
            for item, pair, plan, status, wish, (price, at_member) in zip(
                items, pairs, plans, handle["statuses"], wishes, charges, strict=True
            ):
                if pair.therapist_id != item.therapist_id:
                    # Someone else does it now: the client's request no longer holds.
                    item.therapist_requested = False
                w = plan.window
                item.therapist_id = pair.therapist_id
                item.bed_id = pair.bed_id
                item.travel_min = w.travel_min
                item.service_variant_id = plan.variant.id
                item.starts_at, item.ends_at = w.starts_at, w.ends_at
                item.blocked_from, item.blocked_until = w.blocked_from, w.blocked_until
                item.price = price
                item.at_member_price = at_member
                item.status = status
                if wish.gender:
                    item.preferred_gender = wish.gender
            session.flush()
            check_linked_rooms(session, booking)
            session.add(
                BookingEvent(
                    tenant_id=booking.tenant_id,
                    booking_id=booking.id,
                    event_type="booking.rescheduled",
                    payload={
                        "from": before,
                        "to": {
                            "starts_at": starts_at.isoformat(),
                            "variant_id": str(first.id),
                            "variants": [str(v.id) for v in new_variants],
                            "starts": [p.window.starts_at.isoformat() for p in plans],
                            "therapists": [str(p.therapist_id) for p in pairs],
                            "beds": [str(p.bed_id) for p in pairs],
                        },
                    },
                    user_id=user_id,
                )
            )
            session.flush()
            handle["keep"] = True
    except IntegrityError as exc:
        if "no_overlap_" in str(exc.orig):
            raise SlotTaken("That therapist or bed was just booked by someone else") from exc
        raise
    for item in items:
        session.refresh(item, ["bed"])
    return booking


def resolve_conflict(
    session: Session,
    booking: Booking,
    *,
    starts_at: datetime,
    wishes: list[GuestWish],
    user_id: uuid.UUID | None = None,
) -> Booking:
    """Give a clashing offline booking a free therapist and bed (and maybe a new time).

    The booking gets back the status it was made with (booked, or checked in for a
    walk-in). Raises ``NotAvailable`` if the choice is not free, ``SlotTaken`` on a race.
    """
    if booking.status != BookingStatus.conflict:
        raise ValueError("This booking has no clash to fix")
    items = list(booking.items)
    old_start, lay = layout(session, items)
    _check_new_day(session, booking, old_start, starts_at)
    wishes = [_with_layout(w, g, None) for w, g in zip(wishes, lay, strict=True)]
    pairs = pick_pairs(
        session,
        booking.branch_id,
        wishes[0].variant_id,
        starts_at,
        wishes,
        booking_type=booking.booking_type,
    )
    plans = hold_room(
        plan_guests(session, wishes[0].variant_id, starts_at, wishes), booking.booking_type
    )
    to = (booking.attributes or {}).get("intended_status") or BookingStatus.booked
    before = {
        "starts_at": old_start.isoformat(),
        "therapists": [str(i.therapist_id) for i in items],
        "beds": [str(i.bed_id) for i in items],
    }
    try:
        with session.begin_nested():
            for item, pair, wish, plan in zip(items, pairs, wishes, plans, strict=True):
                w = plan.window
                item.therapist_id = pair.therapist_id
                item.bed_id = pair.bed_id
                item.travel_min = w.travel_min
                item.starts_at, item.ends_at = w.starts_at, w.ends_at
                item.blocked_from, item.blocked_until = w.blocked_from, w.blocked_until
                item.status = to
                if wish.therapist_id is None:
                    item.therapist_requested = False
            booking.status = to
            attrs = dict(booking.attributes or {})
            attrs.pop("conflict_reason", None)
            booking.attributes = attrs
            session.flush()
            check_linked_rooms(session, booking)
            session.add(
                BookingEvent(
                    tenant_id=booking.tenant_id,
                    booking_id=booking.id,
                    event_type="booking.clash_fixed",
                    payload={
                        "from": before,
                        "to": {
                            "starts_at": starts_at.isoformat(),
                            "therapists": [str(p.therapist_id) for p in pairs],
                            "beds": [str(p.bed_id) for p in pairs],
                        },
                        "status": str(to),
                    },
                    user_id=user_id,
                )
            )
            session.flush()
    except IntegrityError as exc:
        if "no_overlap_" in str(exc.orig):
            raise SlotTaken("That therapist or bed was just booked by someone else") from exc
        raise
    for item in items:
        session.refresh(item, ["bed"])
    return booking


REPRICEABLE: tuple[str, ...] = (
    BookingStatus.booked,
    BookingStatus.confirmed,
    BookingStatus.checked_in,
    BookingStatus.in_service,
    BookingStatus.conflict,
)


def reprice_for_client(session: Session, booking: Booking) -> bool:
    """After the booking's client changed: switch between member and normal prices.

    Only a booking not yet checked out is repriced. Returns True if a price changed."""
    if booking.status not in REPRICEABLE:
        return False
    items = list(booking.items)
    try:
        charges = charges_for(
            session,
            booking.branch_id,
            [session.get(ServiceVariant, i.service_variant_id) for i in items],
            booking.client_id,
            [i.guest_client_id for i in items],
            min(i.starts_at for i in items),
        )
    except NotAvailable:
        return False
    changed = False
    for item, (price, at_member) in zip(items, charges, strict=True):
        if (item.price, item.at_member_price) != (price, at_member):
            item.price, item.at_member_price = price, at_member
            changed = True
    if changed:
        session.flush()
    return changed
