"""Home service: the therapist goes to the client. No room or bed; the therapist is away
for the travel time before and after; an optional transport fee is added to the bill."""

from decimal import Decimal

import pytest

from app import models as m
from app.scheduling import (
    GuestRequest,
    GuestWish,
    NotAvailable,
    SlotTaken,
    create_booking,
    find_pairs,
    free_beds,
    pick_pairs,
    reschedule,
    window_for,
)
from tests.conftest import at
from tests.test_api import world as world  # noqa: F401  (pytest fixture)


def _home(session, spa, travel=60):
    svc = m.Service(
        tenant_id=spa.tenant.id,
        name="Home massage",
        bed_type_id=spa.bed_a.bed_type_id,
        home_service=True,
        travel_min=travel,
    )
    session.add(svc)
    session.flush()
    v = m.ServiceVariant(
        tenant_id=spa.tenant.id,
        service_id=svc.id,
        label="60 min",
        duration_min=60,
        default_price=Decimal("1200"),
    )
    session.add(v)
    for th in (spa.ana, spa.ben):
        session.add(
            m.TherapistSkill(tenant_id=spa.tenant.id, therapist_id=th.id, service_id=svc.id)
        )
    session.flush()
    session.refresh(svc)
    return v


def _book(session, spa, variant, start, wish=None, **kw):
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
        **kw,
    )


def test_home_service_holds_a_therapist_only(session, spa):
    v = _home(session, spa)
    pairs = find_pairs(session, spa.branch.id, v.id, at(11))
    assert pairs and all(p.bed_id is None and p.room_id is None for p in pairs)
    b = _book(
        session,
        spa,
        v,
        at(11),
        GuestWish(therapist_id=spa.ana.id),
        address="12 Mabini St, Makati",
        transport_fee=Decimal("150"),
    )
    item = b.items[0]
    assert item.bed_id is None and item.travel_min == 60
    assert b.address == "12 Mabini St, Makati" and b.transport_fee == Decimal("150")
    assert session.get(m.Client, spa.client.id).address == "12 Mabini St, Makati"
    # Every bed is still free at that time.
    w = window_for(spa.swedish60, spa.swedish60.service, at(11))
    assert len(free_beds(session, spa.branch.id, spa.swedish60.service, w)) == 4


def test_address_is_required(session, spa):
    v = _home(session, spa)
    with pytest.raises(ValueError, match="address"):
        _book(session, spa, v, at(11))


def test_travel_time_blocks_the_therapist(session, spa):
    v = _home(session, spa)
    _book(session, spa, v, at(11), GuestWish(therapist_id=spa.ana.id), address="Makati")
    # Ana is away 10:00 to 13:00.
    for start in (at(9, 30), at(12), at(12, 45)):
        with pytest.raises(NotAvailable):
            pick_pairs(
                session,
                spa.branch.id,
                spa.swedish60.id,
                start,
                [GuestWish(therapist_id=spa.ana.id)],
            )
    assert pick_pairs(
        session, spa.branch.id, spa.swedish60.id, at(13), [GuestWish(therapist_id=spa.ana.id)]
    )
    # The database itself refuses a booking inside Ana's travel time.
    with pytest.raises(SlotTaken):
        create_booking(
            session,
            tenant_id=spa.tenant.id,
            branch_id=spa.branch.id,
            client_id=spa.client.id,
            channel_id=spa.phone.id,
            variant_id=spa.swedish60.id,
            starts_at=at(12),
            guests=[
                GuestRequest(
                    pair=pick_pairs(
                        session,
                        spa.branch.id,
                        spa.swedish60.id,
                        at(14),
                        [GuestWish(therapist_id=spa.ana.id)],
                    )[0]
                )
            ],
        )


def test_salon_booking_blocks_the_home_visit_travel(session, spa):
    v = _home(session, spa)
    (pair,) = pick_pairs(
        session, spa.branch.id, spa.swedish60.id, at(13), [GuestWish(therapist_id=spa.ana.id)]
    )
    create_booking(
        session,
        tenant_id=spa.tenant.id,
        branch_id=spa.branch.id,
        client_id=spa.client.id,
        channel_id=spa.phone.id,
        variant_id=spa.swedish60.id,
        starts_at=at(13),
        guests=[GuestRequest(pair=pair)],
    )
    # A home visit 11:00-12:00 would need Ana until 13:00 travelling back: fine. At 11:30 not.
    assert find_pairs(session, spa.branch.id, v.id, at(11), therapist_id=spa.ana.id)
    assert not find_pairs(session, spa.branch.id, v.id, at(11, 30), therapist_id=spa.ana.id)


def test_home_service_moves_and_mixing_is_refused(session, spa):
    v = _home(session, spa)
    b = _book(session, spa, v, at(11), address="Makati")
    reschedule(session, b, starts_at=at(14), wishes=[GuestWish()])
    assert b.items[0].bed_id is None and b.items[0].travel_min == 60
    with pytest.raises(ValueError, match="home service"):
        pick_pairs(
            session,
            spa.branch.id,
            v.id,
            at(10),
            [GuestWish(), GuestWish(variant_id=spa.swedish60.id)],
            booking_type="group",
        )
    with pytest.raises(ValueError, match="couples"):
        pick_pairs(
            session, spa.branch.id, v.id, at(10), [GuestWish(), GuestWish()], booking_type="couple"
        )
    # Two guests at home: two therapists, no beds.
    pairs = pick_pairs(
        session, spa.branch.id, v.id, at(17), [GuestWish(), GuestWish()], booking_type="group"
    )
    assert len({p.therapist_id for p in pairs}) == 2 and all(p.bed_id is None for p in pairs)


def test_home_service_api(world):
    a = world.a
    owner = world.login("owner@banahaw.ph")
    desk = world.login("desk@banahaw.ph")
    bt = world.client.get("/bed-types", headers=owner).json()[0]["id"]
    bad = {"name": "Home couples", "bed_type_id": bt, "home_service": True, "guest_count": 2}
    assert world.client.post("/services", json=bad, headers=owner).status_code == 422
    r = world.client.post(
        "/services",
        json={"name": "Home massage", "bed_type_id": bt, "home_service": True, "travel_min": 45},
        headers=owner,
    )
    assert r.status_code == 201, r.text
    svc = r.json()
    assert svc["home_service"] and svc["travel_min"] == 45
    r = world.client.post(
        f"/services/{svc['id']}/variants",
        json={"label": "60 min", "duration_min": 60, "default_price": "1200"},
        headers=owner,
    )
    assert r.status_code == 201, r.text
    vid = r.json()["id"]
    r = world.client.put(
        f"/therapists/{a.ana.id}",
        json={
            "name": "Ana",
            "gender": "female",
            "skill_service_ids": [svc["id"], str(a.swedish60.service_id)],
        },
        headers=owner,
    )
    assert r.status_code == 200, r.text

    body = {
        "branch_id": str(a.branch.id),
        "client_id": str(a.client.id),
        "channel_id": str(a.phone.id),
        "variant_id": vid,
        "starts_at": at(11).isoformat(),
        "guests": [{}],
    }
    r = world.client.post(
        f"/branches/{a.branch.id}/slots",
        json={"variant_id": vid, "date": "2026-11-02", "guests": [{}], "limit": 2},
        headers=desk,
    )
    assert r.status_code == 200, r.text
    assert r.json()[0]["pairs"][0]["bed_id"] is None
    r = world.client.post("/bookings", json=body, headers=desk)
    assert r.status_code == 422 and "address" in r.json()["detail"]
    r = world.client.post(
        "/bookings",
        json={**body, "address": "Blk 4 Lot 2, Pasig", "transport_fee": "200"},
        headers=desk,
    )
    assert r.status_code == 201, r.text
    out = r.json()
    assert out["home_service"] and out["address"] == "Blk 4 Lot 2, Pasig"
    assert out["total"] == "1400.00"
    assert out["items"][0]["bed_id"] is None and out["items"][0]["travel_min"] == 45

    r = world.client.patch(
        f"/bookings/{out['id']}",
        json={"address": "Blk 5, Pasig", "transport_fee": "100"},
        headers=desk,
    )
    assert r.status_code == 200, r.text
    assert r.json()["total"] == "1300.00"

    r = world.client.post(
        "/bookings", json={**body, "check_in_now": True, "address": "x"}, headers=desk
    )
    assert r.status_code == 422
    # The client remembers the address for next time.
    r = world.client.get(f"/clients/{a.client.id}", headers=desk)
    assert r.json()["address"] == "Blk 5, Pasig" or r.json()["address"] == "Blk 4 Lot 2, Pasig"

    # The board shows it without a bed.
    r = world.client.get(
        f"/branches/{a.branch.id}/board", params={"date": "2026-11-02"}, headers=desk
    )
    assert r.status_code == 200, r.text
