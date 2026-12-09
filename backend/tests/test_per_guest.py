"""Guests of one booking with their own service and start time."""

from decimal import Decimal

import pytest

from app import models as m
from app.scheduling import (
    GuestRequest,
    GuestWish,
    NotAvailable,
    create_booking,
    find_slots,
    free_beds,
    pick_pairs,
    reschedule,
    window_for,
)
from tests.conftest import at


def _hilot90(session, spa):
    """A second one-guest service (90 min, ₱1,200) that Ana and Ben can do."""
    tid = spa.tenant.id
    swedish = spa.swedish60.service
    hilot = m.Service(tenant_id=tid, name="Hilot", bed_type_id=swedish.bed_type_id)
    session.add(hilot)
    session.flush()
    v = m.ServiceVariant(
        tenant_id=tid,
        service_id=hilot.id,
        label="90 min",
        duration_min=90,
        default_price=Decimal("1200"),
    )
    session.add(v)
    for th in (spa.ana, spa.ben):
        session.add(m.TherapistSkill(tenant_id=tid, therapist_id=th.id, service_id=hilot.id))
    session.flush()
    return v


def _book(session, spa, pairs, wishes, start, kind="group"):
    return create_booking(
        session,
        tenant_id=spa.tenant.id,
        branch_id=spa.branch.id,
        client_id=spa.client.id,
        channel_id=spa.phone.id,
        variant_id=spa.swedish60.id,
        starts_at=start,
        guests=[
            GuestRequest(pair=p, variant_id=w.variant_id, offset_min=w.offset_min)
            for p, w in zip(pairs, wishes, strict=True)
        ],
        booking_type=kind,
    )


def test_group_guests_with_different_services_and_prices(session, spa):
    hilot = _hilot90(session, spa)
    wishes = [GuestWish(), GuestWish(variant_id=hilot.id)]
    pairs = pick_pairs(
        session, spa.branch.id, spa.swedish60.id, at(10), wishes, booking_type="group"
    )
    b = _book(session, spa, pairs, wishes, at(10))
    first, second = b.items
    assert (first.position, second.position) == (0, 1)
    assert first.service_variant_id == spa.swedish60.id and first.price == Decimal("800")
    assert second.service_variant_id == hilot.id and second.price == Decimal("1200")
    assert second.ends_at == at(11, 30)


def test_a_guest_can_start_later_and_share_the_therapist(session, spa):
    # Only Ana is free: the second guest starts after the first is done, with Ana again.
    session.add(
        m.TimeBlock(
            tenant_id=spa.tenant.id,
            therapist_id=spa.ben.id,
            starts_at=at(9),
            ends_at=at(18),
            reason="leave",
        )
    )
    session.flush()
    together = [GuestWish(), GuestWish()]
    with pytest.raises(NotAvailable):
        pick_pairs(session, spa.branch.id, spa.swedish60.id, at(10), together, booking_type="group")
    later = [GuestWish(), GuestWish(offset_min=60)]
    pairs = pick_pairs(
        session, spa.branch.id, spa.swedish60.id, at(10), later, booking_type="group"
    )
    assert pairs[0].therapist_id == pairs[1].therapist_id == spa.ana.id
    b = _book(session, spa, pairs, later, at(10))
    assert [i.starts_at for i in b.items] == [at(10), at(11)]


def test_slots_use_the_last_guest_to_finish(session, spa):
    hilot = _hilot90(session, spa)
    wishes = [GuestWish(), GuestWish(variant_id=hilot.id, offset_min=30)]
    slots = find_slots(
        session,
        spa.branch.id,
        spa.swedish60.id,
        wishes,
        after=at(16),
        until=at(18),
        booking_type="group",
    )
    # The Hilot guest starts 30 min later and runs 90 min: done by 18:00 means start by 16:00.
    assert [s.starts_at for s in slots] == [at(16)]


def test_move_keeps_each_guests_service_and_offset(session, spa):
    hilot = _hilot90(session, spa)
    wishes = [GuestWish(), GuestWish(variant_id=hilot.id, offset_min=15)]
    pairs = pick_pairs(
        session, spa.branch.id, spa.swedish60.id, at(10), wishes, booking_type="group"
    )
    b = _book(session, spa, pairs, wishes, at(10))
    reschedule(session, b, starts_at=at(13))
    first, second = b.items
    assert (first.starts_at, second.starts_at, second.ends_at) == (at(13), at(13, 15), at(14, 45))
    assert second.service_variant_id == hilot.id and second.price == Decimal("1200")
    # One length for every guest cannot be set when their services differ.
    with pytest.raises(ValueError):
        reschedule(session, b, starts_at=at(13), variant_id=spa.swedish60.id)


def test_couple_with_two_services(session, spa):
    hilot = _hilot90(session, spa)
    wishes = [GuestWish(), GuestWish(variant_id=hilot.id)]
    pairs = pick_pairs(
        session, spa.branch.id, spa.swedish60.id, at(10), wishes, booking_type="couple"
    )
    assert pairs[0].room_id == pairs[1].room_id
    b = _book(session, spa, pairs, wishes, at(10), kind="couple")
    assert [i.price for i in b.items] == [Decimal("800"), Decimal("1200")]


def test_couple_guests_may_start_apart_and_hold_the_room(session, spa):
    wishes = [GuestWish(), GuestWish(offset_min=30)]
    pairs = pick_pairs(
        session, spa.branch.id, spa.swedish60.id, at(14), wishes, booking_type="couple"
    )
    b = _book(session, spa, pairs, wishes, at(14), kind="couple")
    first, second = b.items
    assert (first.starts_at, second.starts_at) == (at(14), at(14, 30))
    # Both beds are held from the first start to the last end plus cleanup.
    assert first.blocked_from == second.blocked_from == at(14)
    assert first.blocked_until == second.blocked_until == at(15, 50)
    # Nobody else gets the couples room in between: only the two singles are offered.
    w = window_for(spa.swedish60, spa.swedish60.service, at(14))
    free = free_beds(session, spa.branch.id, spa.swedish60.service, w)
    assert {x.id for x in free} == {spa.bed_a.id, spa.bed_b.id}


def test_drag_one_guest_of_a_group(session, spa):
    wishes = [GuestWish(), GuestWish()]
    pairs = pick_pairs(
        session, spa.branch.id, spa.swedish60.id, at(14), wishes, booking_type="group"
    )
    b = _book(session, spa, pairs, wishes, at(14))
    one, two = b.items
    keep = (two.therapist_id, two.bed_id)
    # Guest 1 is dragged an hour earlier; guest 2 stays exactly where they are.
    reschedule(
        session,
        b,
        starts_at=at(13),
        wishes=[
            GuestWish(therapist_id=one.therapist_id, offset_min=0),
            GuestWish(therapist_id=keep[0], bed_id=keep[1], offset_min=60),
        ],
    )
    assert (one.starts_at, two.starts_at) == (at(13), at(14))
    assert (two.therapist_id, two.bed_id) == keep
    # Then the earlier guest is dragged back after the other: offsets follow the new start.
    reschedule(
        session,
        b,
        starts_at=at(14),
        wishes=[
            GuestWish(therapist_id=one.therapist_id, offset_min=45),
            GuestWish(therapist_id=keep[0], bed_id=keep[1], offset_min=0),
        ],
    )
    assert (one.starts_at, two.starts_at) == (at(14, 45), at(14))


def test_couples_service_cannot_be_mixed(session, spa):
    with pytest.raises(ValueError, match="both guests"):
        pick_pairs(
            session,
            spa.branch.id,
            spa.couples60.id,
            at(10),
            [GuestWish(), GuestWish(variant_id=spa.swedish60.id)],
        )
