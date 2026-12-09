"""Add-ons: the same therapist right after the service, so the booking gets longer."""

from decimal import Decimal

import pytest

from app import models as m
from app.addons import add_addon, remove_addon
from app.pay import week_pay
from app.scheduling import (
    GuestRequest,
    GuestWish,
    NotAvailable,
    Pair,
    create_booking,
    pick_pairs,
    reschedule,
)
from tests.conftest import DAY, at


def _ventosa(session, spa, minutes=30, price="350", commission="70"):
    a = m.Addon(
        tenant_id=spa.tenant.id,
        name="Ventosa",
        duration_min=minutes,
        price=Decimal(price),
        commission=Decimal(commission),
    )
    session.add(a)
    session.flush()
    return a


def _book(session, spa, therapist, bed, start, addon_ids=()):
    return create_booking(
        session,
        tenant_id=spa.tenant.id,
        branch_id=spa.branch.id,
        client_id=spa.client.id,
        channel_id=spa.phone.id,
        variant_id=spa.swedish60.id,
        starts_at=start,
        guests=[GuestRequest(pair=Pair(therapist.id, bed.id, bed.room_id), addon_ids=addon_ids)],
    )


def test_booked_with_an_addon_is_longer_and_costs_more(session, spa):
    v = _ventosa(session, spa)
    b = _book(session, spa, spa.ana, spa.bed_a, at(10), (v.id,))
    item = b.items[0]
    assert item.ends_at == at(11, 30)
    assert item.blocked_until == at(11, 50)  # cleanup after the add-on
    assert [(a.name, a.price) for a in item.addons] == [("Ventosa", Decimal("350"))]
    assert item.addon_total == Decimal("350")


def test_add_and_remove_at_check_in(session, spa):
    v = _ventosa(session, spa)
    b = _book(session, spa, spa.ana, spa.bed_a, at(10))
    line = add_addon(session, b.items[0], v.id, None)
    assert b.items[0].ends_at == at(11, 30)
    remove_addon(session, line, None)
    assert b.items[0].ends_at == at(11) and b.items[0].addons == []


def test_addon_refused_when_the_therapist_has_the_next_guest(session, spa):
    v = _ventosa(session, spa)
    b = _book(session, spa, spa.ana, spa.bed_a, at(10))
    _book(session, spa, spa.ana, spa.bed_b, at(11))
    with pytest.raises(NotAvailable, match="therapist"):
        add_addon(session, b.items[0], v.id, None)
    assert b.items[0].ends_at == at(11) and b.items[0].addons == []


def test_addon_refused_when_the_bed_is_booked_right_after(session, spa):
    v = _ventosa(session, spa)
    b = _book(session, spa, spa.ana, spa.bed_a, at(10))
    _book(session, spa, spa.ben, spa.bed_a, at(11, 20))  # right after the cleanup
    with pytest.raises(NotAvailable, match="bed"):
        add_addon(session, b.items[0], v.id, None)


def test_branch_can_switch_an_addon_off_or_price_it(session, spa):
    v = _ventosa(session, spa)
    row = m.BranchAddonPrice(
        tenant_id=spa.tenant.id, branch_id=spa.branch.id, addon_id=v.id, price=Decimal("300")
    )
    session.add(row)
    session.flush()
    b = _book(session, spa, spa.ana, spa.bed_a, at(10), (v.id,))
    assert b.items[0].addons[0].price == Decimal("300")
    row.offered = False
    session.flush()
    with pytest.raises(NotAvailable, match="not offered"):
        add_addon(session, b.items[0], v.id, None)


def test_search_and_move_keep_the_addon_time(session, spa):
    v = _ventosa(session, spa)
    # Ana is busy from 11:30, so 10:00 with a 30-min add-on is not possible for her.
    _book(session, spa, spa.ana, spa.bed_b, at(11, 30))
    pairs = pick_pairs(
        session,
        spa.branch.id,
        spa.swedish60.id,
        at(10, 30),
        [GuestWish(therapist_id=spa.ana.id)],
    )
    assert pairs
    with pytest.raises(NotAvailable):
        pick_pairs(
            session,
            spa.branch.id,
            spa.swedish60.id,
            at(10, 30),
            [GuestWish(therapist_id=spa.ana.id, extra_min=30)],
        )
    b = _book(session, spa, spa.ben, spa.bed_a, at(9), (v.id,))
    reschedule(session, b, starts_at=at(13))
    assert (b.items[0].starts_at, b.items[0].ends_at) == (at(13), at(14, 30))


def test_addon_counts_in_therapist_sales_and_commission(session, spa):
    v = _ventosa(session, spa)
    b = _book(session, spa, spa.ana, spa.bed_a, at(10), (v.id,))
    for it in b.items:
        it.status = m.BookingStatus.completed
        it.commission = Decimal("100")
    b.status = m.BookingStatus.completed
    session.flush()
    report = week_pay(session, spa.branch, DAY)
    ana = next(p for p in report.therapists if p.therapist_id == spa.ana.id)
    assert ana.sales == Decimal("1150")  # 800 + 350
    assert ana.commission == Decimal("170")  # 100 + 70
