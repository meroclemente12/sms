"""A reservation that holds a time slot; the service is chosen at check-in."""

from decimal import Decimal

import pytest

from app import models as m
from app.lifecycle import transition
from app.scheduling import (
    GuestRequest,
    GuestWish,
    NotAvailable,
    create_booking,
    ensure_placeholder,
    has_placeholder,
    pick_pairs,
    reschedule,
)
from tests.conftest import at


def _slot(session, spa, minutes=60):
    svc = ensure_placeholder(session, spa.tenant.id)
    session.refresh(svc)
    return next(v for v in svc.variants if v.duration_min == minutes)


def _hold(session, spa, variant, start, wish=None):
    (pair,) = pick_pairs(session, spa.branch.id, variant.id, start, [wish or GuestWish()])
    return create_booking(
        session,
        tenant_id=spa.tenant.id,
        branch_id=spa.branch.id,
        client_id=spa.client.id,
        channel_id=spa.phone.id,
        variant_id=variant.id,
        starts_at=start,
        guests=[GuestRequest(pair=pair)],
    )


def test_placeholder_is_made_once_with_three_lengths(session, spa):
    svc = ensure_placeholder(session, spa.tenant.id)
    assert svc.placeholder and svc is ensure_placeholder(session, spa.tenant.id)
    session.refresh(svc)
    assert sorted(v.duration_min for v in svc.variants) == [60, 90, 120]
    assert all(v.default_price == 0 for v in svc.variants)


def test_any_therapist_can_hold_the_slot(session, spa):
    v = _slot(session, spa)
    # Cora has no Swedish skill but can hold a slot whose service is not chosen yet.
    pairs = pick_pairs(session, spa.branch.id, v.id, at(10), [GuestWish(therapist_id=spa.cora.id)])
    assert pairs[0].therapist_id == spa.cora.id


def test_choose_the_service_at_check_in(session, spa):
    b = _hold(session, spa, _slot(session, spa), at(10), GuestWish(therapist_id=spa.ana.id))
    assert has_placeholder(session, b) and b.items[0].price == Decimal("0")
    reschedule(session, b, starts_at=at(10), wishes=[GuestWish(variant_id=spa.swedish60.id)])
    item = b.items[0]
    assert item.service_variant_id == spa.swedish60.id
    assert item.price == Decimal("800") and item.therapist_id == spa.ana.id
    assert not has_placeholder(session, b)
    transition(session, b, m.BookingStatus.checked_in)


def test_service_the_therapist_cannot_do_finds_another_or_fails(session, spa):
    b = _hold(session, spa, _slot(session, spa), at(10), GuestWish(therapist_id=spa.cora.id))
    # Cora cannot do Swedish: choosing it moves the guest to a therapist who can.
    reschedule(session, b, starts_at=at(10), wishes=[GuestWish(variant_id=spa.swedish60.id)])
    assert b.items[0].therapist_id in {spa.ana.id, spa.ben.id}
    for t in (spa.ana, spa.ben):
        session.add(
            m.TimeBlock(
                tenant_id=spa.tenant.id,
                therapist_id=t.id,
                starts_at=at(13),
                ends_at=at(18),
                reason="leave",
            )
        )
    session.flush()
    b2 = _hold(session, spa, _slot(session, spa), at(14), GuestWish(therapist_id=spa.cora.id))
    with pytest.raises(NotAvailable):
        reschedule(session, b2, starts_at=at(14), wishes=[GuestWish(variant_id=spa.swedish60.id)])
