"""Add-ons on a guest's service (e.g. Ventosa 30 min).

The same therapist does an add-on right after the service, so adding one makes the guest's
item longer: its end and the bed's cleanup move later by the add-on's minutes. The
database guards (therapist on service time, bed on service time plus cleanup) refuse an
add-on that runs into the next booking; time blocks are checked here.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import exists, false, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import (
    Addon,
    BookingEvent,
    BookingItem,
    BookingItemAddon,
    BookingStatus,
    BranchAddonPrice,
    TimeBlock,
)
from app.scheduling import NotAvailable, SlotTaken, _overlaps, check_linked_rooms

# An add-on can be added or removed until the guest checks out.
OPEN: tuple[str, ...] = (
    BookingStatus.booked,
    BookingStatus.confirmed,
    BookingStatus.checked_in,
    BookingStatus.in_service,
)


def addon_price(session: Session, branch_id: uuid.UUID, addon: Addon) -> Decimal:
    """The add-on's price at this branch (its own if set). Refuses one not offered there."""
    if not addon.active:
        raise NotAvailable(f"{addon.name} is switched off")
    row = session.scalar(
        select(BranchAddonPrice).where(
            BranchAddonPrice.branch_id == branch_id, BranchAddonPrice.addon_id == addon.id
        )
    )
    if row is not None and not row.offered:
        raise NotAvailable(f"{addon.name} is not offered at this branch")
    return row.price if row is not None and row.price is not None else addon.price


def get_addons(session: Session, addon_ids: list[uuid.UUID]) -> list[Addon]:
    out = []
    for aid in addon_ids:
        a = session.get(Addon, aid)
        if a is None:
            raise NotAvailable("Unknown add-on")
        out.append(a)
    return out


def addon_minutes(session: Session, addon_ids: list[uuid.UUID]) -> int:
    return sum(a.duration_min for a in get_addons(session, addon_ids))


def attach(
    session: Session,
    item: BookingItem,
    addon: Addon,
    branch_id: uuid.UUID,
    user_id: uuid.UUID | None,
) -> BookingItemAddon:
    """A line for ``addon`` on ``item`` with today's price and commission (no time change)."""
    line = BookingItemAddon(
        tenant_id=item.tenant_id,
        addon_id=addon.id,
        name=addon.name,
        duration_min=addon.duration_min,
        price=addon_price(session, branch_id, addon),
        commission=addon.commission,
        added_by=user_id,
    )
    item.addons.append(line)
    return line


def _resize(session: Session, item: BookingItem, minutes: int) -> None:
    """Make the item ``minutes`` longer (or shorter), refusing a clash."""
    if minutes == 0:
        return
    old_end, old_until = item.ends_at, item.blocked_until
    new_end = old_end + timedelta(minutes=minutes)
    new_until = old_until + timedelta(minutes=minutes)
    if minutes > 0:
        blocked = session.scalar(
            select(
                exists().where(
                    (
                        (TimeBlock.therapist_id == item.therapist_id)
                        & _overlaps(TimeBlock.starts_at, TimeBlock.ends_at, old_end, new_end)
                    )
                    | (
                        (TimeBlock.bed_id == item.bed_id if item.bed_id else false())
                        & _overlaps(TimeBlock.starts_at, TimeBlock.ends_at, old_until, new_until)
                    )
                )
            )
        )
        if blocked:
            raise NotAvailable("The therapist or bed is blocked right after this service")
    try:
        with session.begin_nested():
            item.ends_at, item.blocked_until = new_end, new_until
            session.flush()
            check_linked_rooms(session, item.booking)
    except IntegrityError as exc:
        item.ends_at, item.blocked_until = old_end, old_until
        text = str(exc.orig)
        if "no_overlap_therapist_id" in text:
            raise NotAvailable(
                "The therapist has another guest right after. Move that booking first."
            ) from exc
        if "no_overlap_bed_id" in text:
            raise NotAvailable("The bed is booked right after. Move that booking first.") from exc
        raise
    except SlotTaken as exc:
        item.ends_at, item.blocked_until = old_end, old_until
        raise NotAvailable(str(exc)) from exc


def add_addon(
    session: Session, item: BookingItem, addon_id: uuid.UUID, user_id: uuid.UUID | None
) -> BookingItemAddon:
    """Add an add-on to a guest's service, making it longer."""
    booking = item.booking
    if item.status not in OPEN:
        raise ValueError("Add-ons can be added until the guest checks out")
    (addon,) = get_addons(session, [addon_id])
    price = addon_price(session, booking.branch_id, addon)  # checks it is offered
    _resize(session, item, addon.duration_min)
    line = attach(session, item, addon, booking.branch_id, user_id)
    session.add(
        BookingEvent(
            tenant_id=booking.tenant_id,
            booking_id=booking.id,
            event_type="addon.added",
            payload={
                "item_id": str(item.id),
                "name": addon.name,
                "minutes": addon.duration_min,
                "price": str(price),
            },
            user_id=user_id,
        )
    )
    session.flush()
    return line


def remove_addon(session: Session, line: BookingItemAddon, user_id: uuid.UUID | None) -> None:
    """Take an add-on off; the guest's service is shorter again."""
    item = line.item
    booking = item.booking
    if item.status not in OPEN:
        raise ValueError("Add-ons can be removed until the guest checks out")
    _resize(session, item, -line.duration_min)
    session.add(
        BookingEvent(
            tenant_id=booking.tenant_id,
            booking_id=booking.id,
            event_type="addon.removed",
            payload={"item_id": str(item.id), "name": line.name, "price": str(line.price)},
            user_id=user_id,
        )
    )
    item.addons.remove(line)
    session.flush()
