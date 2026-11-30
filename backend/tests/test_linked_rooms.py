"""Two linked rooms: booked as two single rooms or as one couples room, never both."""

# ruff: noqa: F811  (the `world` fixture is imported from test_api)

import pytest
from sqlalchemy.orm import Session

from app import models as m
from app.scheduling import (
    GuestRequest,
    GuestWish,
    NotAvailable,
    Pair,
    SlotTaken,
    create_booking,
    find_couples,
    find_pairs,
    pick_pairs,
    reschedule,
)
from tests.conftest import at
from tests.test_api import _book
from tests.test_api import world as world  # noqa: F401  (pytest fixture)
from tests.test_offline import _offline_booking, _op, _sync


def link(session: Session, spa) -> None:
    """Room A and Room B become a pair that can be joined into a couples room."""
    a, b = spa.bed_a.room, spa.bed_b.room
    a.linked_room_id, b.linked_room_id = b.id, a.id
    session.flush()


def close_couples_room(session, spa):
    """Close the real couples room so a couples search must use the linked pair."""
    spa.couples_beds[0].room.active = False
    session.flush()


def book(session, spa, pair, start, variant=None):
    return create_booking(
        session,
        tenant_id=spa.tenant.id,
        branch_id=spa.branch.id,
        client_id=spa.client.id,
        channel_id=spa.phone.id,
        variant_id=(variant or spa.swedish60).id,
        starts_at=start,
        guests=[GuestRequest(pair=pair)],
    )


def book_couples(session, spa, pairs, start):
    return create_booking(
        session,
        tenant_id=spa.tenant.id,
        branch_id=spa.branch.id,
        client_id=spa.client.id,
        channel_id=spa.phone.id,
        variant_id=spa.couples60.id,
        starts_at=start,
        guests=[GuestRequest(p) for p in pairs],
    )


def test_linked_rooms_are_joined_when_the_couples_room_is_taken(session, spa):
    link(session, spa)
    close_couples_room(session, spa)
    p1, p2 = find_couples(session, spa.branch.id, spa.couples60.id, at(10))
    assert {p1.bed_id, p2.bed_id} == {spa.bed_a.id, spa.bed_b.id}
    assert p1.room_id != p2.room_id


def test_without_a_link_two_single_rooms_are_not_a_couples_room(session, spa):
    close_couples_room(session, spa)
    with pytest.raises(NotAvailable):
        find_couples(session, spa.branch.id, spa.couples60.id, at(10))


def test_a_couples_booking_holds_both_linked_rooms(session, spa):
    link(session, spa)
    close_couples_room(session, spa)
    pairs = find_couples(session, spa.branch.id, spa.couples60.id, at(10))
    book_couples(session, spa, pairs, at(10))
    # A therapist is free, but no room is: the pair is one couples room until 11:20.
    with pytest.raises(NotAvailable):
        pick_pairs(session, spa.branch.id, spa.swedish60.id, at(10, 30), [GuestWish()])
    # After the couples booking and its cleanup the rooms are single rooms again.
    assert pick_pairs(session, spa.branch.id, spa.swedish60.id, at(11, 20), [GuestWish()])


def test_a_single_booking_in_either_room_stops_the_pair_being_joined(session, spa):
    link(session, spa)
    close_couples_room(session, spa)
    book(session, spa, Pair(spa.ben.id, spa.bed_b.id, spa.bed_b.room_id), at(9, 30))
    with pytest.raises(NotAvailable):
        find_couples(session, spa.branch.id, spa.couples60.id, at(10))
    # Room A on its own is still a single room.
    pairs = find_pairs(session, spa.branch.id, spa.swedish60.id, at(10))
    assert spa.bed_a.id in {p.bed_id for p in pairs}


def test_singles_use_plain_rooms_before_breaking_up_a_free_pair(session, spa):
    plain = m.Room(tenant_id=spa.tenant.id, branch_id=spa.branch.id, name="Room Z")
    session.add(plain)
    session.flush()
    bed_z = m.Bed(
        tenant_id=spa.tenant.id,
        room_id=plain.id,
        bed_type_id=spa.bed_a.bed_type_id,
        label="Z1",
    )
    session.add(bed_z)
    link(session, spa)
    [first] = pick_pairs(session, spa.branch.id, spa.swedish60.id, at(10), [GuestWish()])
    assert first.bed_id == bed_z.id
    # With Room Z taken, the linked rooms come before the couples room.
    book(session, spa, first, at(10))
    pairs = find_pairs(session, spa.branch.id, spa.swedish60.id, at(10))
    assert pairs[0].bed_id in {spa.bed_a.id, spa.bed_b.id}


def test_booking_a_joined_pair_twice_is_refused(session, spa):
    """The last guard: a single booked straight into a room of a joined pair."""
    link(session, spa)
    close_couples_room(session, spa)
    pairs = find_couples(session, spa.branch.id, spa.couples60.id, at(10))
    book_couples(session, spa, pairs, at(10))
    [free] = {spa.ana.id, spa.ben.id, spa.cora.id} - {p.therapist_id for p in pairs}
    extra = m.Bed(
        tenant_id=spa.tenant.id,
        room_id=spa.bed_a.room_id,
        bed_type_id=spa.bed_a.bed_type_id,
        label="A2",
    )
    session.add(extra)
    session.flush()
    with pytest.raises(SlotTaken):
        book(session, spa, Pair(free, extra.id, extra.room_id), at(10))


def test_couples_booking_cannot_be_moved_onto_a_used_pair(session, spa):
    link(session, spa)
    close_couples_room(session, spa)
    # A couples booking at 10:00 in the pair cannot move to 14:00: Room B has a guest then.
    pairs = find_couples(session, spa.branch.id, spa.couples60.id, at(10))
    morning = book_couples(session, spa, pairs, at(10))
    book(session, spa, Pair(spa.ben.id, spa.bed_b.id, spa.bed_b.room_id), at(14))
    with pytest.raises(NotAvailable):
        reschedule(session, morning, starts_at=at(14))


def test_setup_links_and_unlinks_rooms(world):
    a = world.a
    h = world.login("mgr@banahaw.ph")
    room_a, room_b = str(a.bed_a.room_id), str(a.bed_b.room_id)
    couples_room = str(a.couples_beds[0].room_id)
    r = world.client.put(
        f"/rooms/{room_a}", headers=h, json={"name": "Room A", "linked_room_id": room_b}
    )
    assert r.status_code == 200, r.text
    rooms = {
        x["id"]: x for x in world.client.get(f"/branches/{a.branch.id}/rooms", headers=h).json()
    }
    assert rooms[room_a]["linked_room_id"] == room_b
    assert rooms[room_b]["linked_room_id"] == room_a

    board = world.client.get(f"/branches/{a.branch.id}/board?date={at(10).date()}", headers=h)
    linked = {b["label"]: b["linked_room_id"] for b in board.json()["beds"]}
    assert linked == {"A1": room_b, "B1": room_a, "C1": None, "C2": None}

    # A couples room is a couples room already; another branch's room is not allowed.
    r = world.client.put(
        f"/rooms/{room_a}", headers=h, json={"name": "Room A", "linked_room_id": couples_room}
    )
    assert r.status_code == 422
    assert rooms[room_a]["linked_room_id"] == room_b

    r = world.client.put(f"/rooms/{room_b}", headers=h, json={"name": "Room B"})
    assert r.status_code == 200 and r.json()["linked_room_id"] is None
    rooms = {
        x["id"]: x for x in world.client.get(f"/branches/{a.branch.id}/rooms", headers=h).json()
    }
    assert rooms[room_a]["linked_room_id"] is None


def test_offline_single_in_a_joined_pair_is_a_clash_with_a_reason(world):
    a = world.a
    h = world.login("mgr@banahaw.ph")
    room_a, room_b = str(a.bed_a.room_id), str(a.bed_b.room_id)
    world.client.put(
        f"/rooms/{room_a}", headers=h, json={"name": "Room A", "linked_room_id": room_b}
    )
    couples_room = str(a.couples_beds[0].room_id)
    world.client.put(
        f"/rooms/{couples_room}",
        headers=h,
        json={"name": "Couples", "room_type": "couples", "active": False},
    )
    desk = world.login("desk@banahaw.ph")
    joined = _book(
        world,
        desk,
        variant_id=str(a.couples60.id),
        guests=[
            {"therapist_id": str(a.ana.id)},
            {"therapist_id": str(a.cora.id), "guest_name": "Partner"},
        ],
    )
    assert {i["room_name"] for i in joined["items"]} == {"Room A", "Room B"}

    # Made offline before the couples booking reached this desk: Ben in Room A at 10:30.
    offline = _offline_booking(world, a.ben, a.bed_a, starts_at=at(10, 30).isoformat())
    [res] = _sync(world, desk, _op("booking.create", offline))
    assert res["outcome"] == "conflict", res
    listed = world.client.get(f"/branches/{a.branch.id}/conflicts", headers=desk).json()
    problems = listed[0]["problems"]
    assert any("Room A and Room B are joined" in p for p in problems), problems
