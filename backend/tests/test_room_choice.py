"""The desk picks a room, and changes therapist or room at check-in."""

import pytest

from app.scheduling import (
    GuestRequest,
    GuestWish,
    NotAvailable,
    Pair,
    create_booking,
    pick_pairs,
    reschedule,
)
from tests.conftest import at


def _book(session, spa, pair, start, requested=False):
    return create_booking(
        session,
        tenant_id=spa.tenant.id,
        branch_id=spa.branch.id,
        client_id=spa.client.id,
        channel_id=spa.phone.id,
        variant_id=spa.swedish60.id,
        starts_at=start,
        guests=[GuestRequest(pair=pair, therapist_requested=requested)],
    )


def test_single_guest_in_the_chosen_room(session, spa):
    room_b = spa.bed_b.room_id
    (pair,) = pick_pairs(
        session, spa.branch.id, spa.swedish60.id, at(10), [GuestWish(room_id=room_b)]
    )
    assert pair.bed_id == spa.bed_b.id
    # A single guest may also be put in the couples room when the desk asks for it.
    couples = spa.couples_beds[0].room_id
    (pair,) = pick_pairs(
        session, spa.branch.id, spa.swedish60.id, at(10), [GuestWish(room_id=couples)]
    )
    assert pair.room_id == couples


def test_chosen_room_taken_is_refused(session, spa):
    _book(session, spa, Pair(spa.ana.id, spa.bed_b.id, spa.bed_b.room_id), at(10))
    with pytest.raises(NotAvailable):
        pick_pairs(
            session, spa.branch.id, spa.swedish60.id, at(10), [GuestWish(room_id=spa.bed_b.room_id)]
        )


def test_group_guests_each_in_their_room(session, spa):
    wishes = [GuestWish(room_id=spa.bed_b.room_id), GuestWish(room_id=spa.bed_a.room_id)]
    pairs = pick_pairs(
        session, spa.branch.id, spa.swedish60.id, at(10), wishes, booking_type="group"
    )
    assert [p.bed_id for p in pairs] == [spa.bed_b.id, spa.bed_a.id]


def test_couple_in_the_chosen_room(session, spa):
    room = spa.couples_beds[0].room_id
    pairs = pick_pairs(
        session,
        spa.branch.id,
        spa.couples60.id,
        at(10),
        [GuestWish(room_id=room), GuestWish(room_id=room)],
    )
    assert {p.room_id for p in pairs} == {room}
    with pytest.raises(NotAvailable):
        pick_pairs(
            session,
            spa.branch.id,
            spa.couples60.id,
            at(10),
            [GuestWish(room_id=spa.bed_a.room_id), GuestWish(room_id=spa.bed_b.room_id)],
        )


def test_change_therapist_and_room_at_check_in(session, spa):
    b = _book(session, spa, Pair(spa.ana.id, spa.bed_a.id, spa.bed_a.room_id), at(10), True)
    reschedule(
        session,
        b,
        starts_at=at(10),
        wishes=[GuestWish(therapist_id=spa.ben.id, room_id=spa.bed_b.room_id)],
    )
    item = b.items[0]
    assert (item.therapist_id, item.bed_id, item.starts_at) == (spa.ben.id, spa.bed_b.id, at(10))
    # The client asked for Ana; Ben does it now, so it is no longer a requested therapist.
    assert item.therapist_requested is False


def test_keep_the_bed_when_only_the_therapist_changes(session, spa):
    b = _book(session, spa, Pair(spa.ana.id, spa.bed_b.id, spa.bed_b.room_id), at(10))
    reschedule(session, b, starts_at=at(10), wishes=[GuestWish(therapist_id=spa.ben.id)])
    assert (b.items[0].therapist_id, b.items[0].bed_id) == (spa.ben.id, spa.bed_b.id)


def test_therapist_can_take_the_next_guest_right_away(session, spa):
    """The bed's cleanup time does not keep the therapist busy (only the bed)."""
    _book(session, spa, Pair(spa.ben.id, spa.bed_a.id, spa.bed_a.room_id), at(11))
    b = _book(session, spa, Pair(spa.ana.id, spa.bed_b.id, spa.bed_b.room_id), at(10))
    reschedule(session, b, starts_at=at(10), wishes=[GuestWish(therapist_id=spa.ben.id)])
    assert b.items[0].therapist_id == spa.ben.id
