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
    pick_pairs,
    reschedule,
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


def test_couple_with_two_services_starts_together(session, spa):
    hilot = _hilot90(session, spa)
    wishes = [GuestWish(), GuestWish(variant_id=hilot.id)]
    pairs = pick_pairs(
        session, spa.branch.id, spa.swedish60.id, at(10), wishes, booking_type="couple"
    )
    assert pairs[0].room_id == pairs[1].room_id
    b = _book(session, spa, pairs, wishes, at(10), kind="couple")
    assert [i.price for i in b.items] == [Decimal("800"), Decimal("1200")]
    with pytest.raises(ValueError, match="together"):
        pick_pairs(
            session,
            spa.branch.id,
            spa.swedish60.id,
            at(10),
            [GuestWish(), GuestWish(offset_min=15)],
            booking_type="couple",
        )


def test_couples_service_cannot_be_mixed(session, spa):
    with pytest.raises(ValueError, match="both guests"):
        pick_pairs(
            session,
            spa.branch.id,
            spa.couples60.id,
            at(10),
            [GuestWish(), GuestWish(variant_id=spa.swedish60.id)],
        )
