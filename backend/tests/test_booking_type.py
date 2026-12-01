"""Booking type: Single, Couple (side by side, couple space only) or Multiple (a group)."""

# ruff: noqa: F811  (the `world` fixture is imported from test_api)

import pytest
from sqlalchemy.orm import Session

from app.scheduling import (
    GuestRequest,
    GuestWish,
    NotAvailable,
    Pair,
    create_booking,
    free_beds,
    pick_pairs,
    reschedule,
    window_for,
)
from tests.conftest import at
from tests.test_api import world as world  # noqa: F401  (pytest fixture)
from tests.test_linked_rooms import close_couples_room, link
from tests.test_offline import _offline_booking, _op, _sync

TWO = [GuestWish(), GuestWish()]


def book_couple(session: Session, spa, start, *, variant=None, pairs=None):
    variant = variant or spa.swedish60
    pairs = pairs or pick_pairs(
        session, spa.branch.id, variant.id, start, TWO, booking_type="couple"
    )
    return create_booking(
        session,
        tenant_id=spa.tenant.id,
        branch_id=spa.branch.id,
        client_id=spa.client.id,
        channel_id=spa.phone.id,
        variant_id=variant.id,
        starts_at=start,
        guests=[GuestRequest(p) for p in pairs],
        booking_type="couple",
    )


def test_couple_on_a_one_guest_service_uses_the_couples_room(session, spa):
    b = book_couple(session, spa, at(10))
    assert b.booking_type == "couple"
    assert {i.bed_id for i in b.items} == {bed.id for bed in spa.couples_beds}
    assert {i.therapist_id for i in b.items} == {spa.ana.id, spa.ben.id}
    # Each guest pays the service's own price; no shared couples price.
    assert [i.price for i in b.items] == [800, 800]


def test_two_guests_without_a_type_are_still_a_group_in_single_rooms(session, spa):
    pairs = pick_pairs(session, spa.branch.id, spa.swedish60.id, at(10), TWO)
    assert {p.bed_id for p in pairs} == {spa.bed_a.id, spa.bed_b.id}


def test_couple_uses_a_linked_pair_when_the_couples_room_is_taken(session, spa):
    link(session, spa)
    close_couples_room(session, spa)
    b = book_couple(session, spa, at(10))
    assert {i.bed_id for i in b.items} == {spa.bed_a.id, spa.bed_b.id}


def test_couple_is_refused_when_only_separate_single_rooms_are_free(session, spa):
    close_couples_room(session, spa)
    with pytest.raises(NotAvailable, match="couple-compatible"):
        pick_pairs(session, spa.branch.id, spa.swedish60.id, at(10), TWO, booking_type="couple")


def test_couple_on_a_linked_pair_holds_both_rooms(session, spa):
    link(session, spa)
    close_couples_room(session, spa)
    book_couple(session, spa, at(10))
    variant = spa.swedish60
    w = window_for(variant, variant.service, at(10, 30))
    assert free_beds(session, spa.branch.id, variant.service, w) == []


def test_backend_refuses_a_couple_in_two_unrelated_rooms(session, spa):
    pairs = [
        Pair(spa.ana.id, spa.bed_a.id, spa.bed_a.room_id),
        Pair(spa.ben.id, spa.bed_b.id, spa.bed_b.room_id),
    ]
    with pytest.raises(ValueError, match="couples room or two linked rooms"):
        book_couple(session, spa, at(10), pairs=pairs)


def test_guest_counts_must_fit_the_type(session, spa):
    v = spa.swedish60.id
    with pytest.raises(ValueError, match="single booking is for one guest"):
        pick_pairs(session, spa.branch.id, v, at(10), TWO, booking_type="single")
    with pytest.raises(ValueError, match="2 to 12"):
        pick_pairs(session, spa.branch.id, v, at(10), [GuestWish()], booking_type="group")
    with pytest.raises(ValueError, match="couple booking is for two guests"):
        pick_pairs(session, spa.branch.id, v, at(10), [GuestWish()] * 3, booking_type="couple")
    # A couples service is always a couple.
    with pytest.raises(ValueError, match="book it as Couple"):
        pick_pairs(session, spa.branch.id, spa.couples60.id, at(10), TWO, booking_type="group")


def test_a_couple_moves_only_to_couple_space(session, spa):
    b = book_couple(session, spa, at(10))
    reschedule(session, b, starts_at=at(11))
    assert {i.bed_id for i in b.items} == {bed.id for bed in spa.couples_beds}
    close_couples_room(session, spa)
    with pytest.raises(NotAvailable):
        reschedule(session, b, starts_at=at(13))


def test_existing_couples_service_bookings_are_couples(session, spa):
    pairs = pick_pairs(session, spa.branch.id, spa.couples60.id, at(10), TWO)
    b = create_booking(
        session,
        tenant_id=spa.tenant.id,
        branch_id=spa.branch.id,
        client_id=spa.client.id,
        channel_id=spa.phone.id,
        variant_id=spa.couples60.id,
        starts_at=at(10),
        guests=[GuestRequest(p) for p in pairs],
    )
    assert b.booking_type == "couple"
    assert sum(i.price for i in b.items) == 1500  # one price covers both


# --- Over the API -----------------------------------------------------------------------


def test_couple_over_the_api(world):
    a = world.a
    h = world.login("desk@banahaw.ph")
    r = world.client.post(
        f"/branches/{a.branch.id}/slots",
        json={
            "variant_id": str(a.swedish60.id),
            "date": "2026-11-02",
            "guests": [{}, {}],
            "booking_type": "couple",
            "limit": 1,
        },
        headers=h,
    )
    assert r.status_code == 200, r.text
    slot = r.json()[0]
    assert {p["bed_id"] for p in slot["pairs"]} == {str(b.id) for b in a.couples_beds}

    r = world.client.post(
        "/bookings",
        json={
            "branch_id": str(a.branch.id),
            "client_id": str(a.client.id),
            "channel_id": str(a.phone.id),
            "variant_id": str(a.swedish60.id),
            "starts_at": slot["starts_at"],
            "guests": [
                {**p, "guest_name": n} for p, n in zip(slot["pairs"], [None, "Jun"], strict=True)
            ],
            "booking_type": "couple",
        },
        headers=h,
    )
    assert r.status_code == 201, r.text
    b = r.json()
    assert b["booking_type"] == "couple" and b["guest_count"] == 2
    assert b["total"] == "1600.00"

    r = world.client.get(f"/branches/{a.branch.id}/board?date=2026-11-02", headers=h)
    items = [i for i in r.json()["items"] if i["booking_id"] == b["id"]]
    assert len(items) == 2
    assert all(i["booking_type"] == "couple" and i["couples"] for i in items)


def test_single_with_two_guests_is_refused_over_the_api(world):
    a = world.a
    h = world.login("desk@banahaw.ph")
    r = world.client.post(
        "/bookings",
        json={
            "branch_id": str(a.branch.id),
            "client_id": str(a.client.id),
            "channel_id": str(a.phone.id),
            "variant_id": str(a.swedish60.id),
            "starts_at": at(10).isoformat(),
            "guests": [{}, {}],
            "booking_type": "single",
        },
        headers=h,
    )
    assert r.status_code == 422
    assert "one guest" in r.json()["detail"]


def test_offline_couple_is_checked_again_on_sync(world):
    a = world.a
    h = world.login("desk@banahaw.ph")
    c1, c2 = a.couples_beds
    ok = _offline_booking(
        world,
        a.ana,
        c1,
        booking_type="couple",
        guests=[
            {"therapist_id": str(a.ana.id), "bed_id": str(c1.id)},
            {"therapist_id": str(a.ben.id), "bed_id": str(c2.id)},
        ],
    )
    [res] = _sync(world, h, _op("booking.create", ok))
    assert res["outcome"] == "ok", res
    assert res["data"]["booking_type"] == "couple"

    # A couple in two unrelated single rooms is never kept.
    apart = _offline_booking(
        world,
        a.ana,
        a.bed_a,
        starts_at=at(14).isoformat(),
        booking_type="couple",
        guests=[
            {"therapist_id": str(a.ana.id), "bed_id": str(a.bed_a.id)},
            {"therapist_id": str(a.ben.id), "bed_id": str(a.bed_b.id)},
        ],
    )
    [res] = _sync(world, h, _op("booking.create", apart))
    assert res["outcome"] == "failed", res
    assert "couples room" in res["message"]
