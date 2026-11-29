"""Offline front desk: the offline pack, syncing queued changes, and booking clashes."""

# ruff: noqa: F811  (the `world` fixture is imported from test_api)

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models as m
from tests.conftest import at
from tests.test_api import _book
from tests.test_api import world as world  # noqa: F401  (pytest fixture)


def _op(kind: str, payload: dict, when: datetime | None = None, op_id=None) -> dict:
    return {
        "id": str(op_id or uuid.uuid4()),
        "kind": kind,
        "at": (when or datetime.now(UTC)).isoformat(),
        "payload": payload,
    }


def _sync(world, h, *ops) -> list[dict]:
    r = world.client.post("/sync", json={"ops": list(ops)}, headers=h)
    assert r.status_code == 200, r.text
    return r.json()["results"]


def _offline_booking(world, therapist, bed, **over) -> dict:
    a = world.a
    return {
        "id": str(uuid.uuid4()),
        "branch_id": str(a.branch.id),
        "client_id": str(a.client.id),
        "channel_id": str(a.phone.id),
        "variant_id": str(a.swedish60.id),
        "starts_at": at(10).isoformat(),
        "guests": [{"therapist_id": str(therapist.id), "bed_id": str(bed.id)}],
        **over,
    }


def test_offline_pack_has_what_the_desk_needs(world):
    h = world.login("desk@banahaw.ph")
    _book(world, h)
    r = world.client.get(f"/branches/{world.a.branch.id}/offline-pack?days=3", headers=h)
    assert r.status_code == 200, r.text
    pack = r.json()
    assert len(pack["boards"]) == 3
    assert {t["name"] for t in pack["therapists"]} == {"Ana", "Ben", "Cora"}
    assert {b["label"] for b in pack["beds"]} == {"A1", "B1", "C1", "C2"}
    assert all(b["bed_type_id"] for b in pack["beds"])
    assert pack["branch"]["auto_fix_clashes"] is False
    assert any(c["name"] == "Maria Santos" for c in pack["clients"])
    assert {m["name"] for m in pack["payment_methods"]} >= {"Cash", "GCash"}
    # The accountant does not book, so has no offline pack.
    acct = world.login("acct@banahaw.ph")
    r = world.client.get(f"/branches/{world.a.branch.id}/offline-pack", headers=acct)
    assert r.status_code == 403
    # Another branch's pack is not this desk's.
    r = world.client.get(f"/branches/{world.north.id}/offline-pack", headers=h)
    assert r.status_code == 403


def test_offline_booking_syncs_once_even_if_sent_twice(world):
    a = world.a
    h = world.login("desk@banahaw.ph")
    op = _op("booking.create", _offline_booking(world, a.ana, a.bed_a))
    [first] = _sync(world, h, op)
    assert first["outcome"] == "ok", first
    assert first["data"]["items"][0]["therapist_name"] == "Ana"
    [again] = _sync(world, h, op)
    assert again["outcome"] == "ok" and again["data"]["id"] == first["data"]["id"]
    # The same booking sent online after it synced is not made twice either.
    r = world.client.post("/bookings", json=op["payload"], headers=h)
    assert r.status_code == 201 and r.json()["id"] == first["data"]["id"]
    board = world.client.get(
        f"/branches/{a.branch.id}/board?date={at(10).date()}", headers=h
    ).json()
    assert len(board["items"]) == 1


def test_clash_is_kept_and_fixed_from_suggestions(world):
    a = world.a
    h = world.login("desk@banahaw.ph")
    online = _book(world, h, guests=[{"therapist_id": str(a.ana.id), "bed_id": str(a.bed_a.id)}])
    offline = _offline_booking(world, a.ana, a.bed_a)
    check_in = _op("booking.status", {"booking_id": offline["id"], "to": "checked_in"})
    clash, held = _sync(world, h, _op("booking.create", offline), check_in)
    assert clash["outcome"] == "conflict", clash
    assert held["outcome"] == "held"

    # The clash holds nothing: the slot is still Ana's online booking only.
    listed = world.client.get(f"/branches/{a.branch.id}/conflicts", headers=h).json()
    assert [c["booking"]["id"] for c in listed] == [offline["id"]]
    assert listed[0]["booking"]["status"] == "conflict"
    assert any("Ana is booked with Maria Santos" in p for p in listed[0]["problems"])

    s = world.client.get(f"/bookings/{offline['id']}/suggestions", headers=h).json()
    assert s["same_time"], s
    pair = s["same_time"][0]["pairs"][0]
    assert pair["therapist_id"] == str(a.ben.id)  # Ana is taken; Ben does Swedish too
    assert pair["bed_id"] != str(a.bed_a.id)
    assert s["nearby"], "a nearby time with Ana is offered too"

    r = world.client.post(
        f"/bookings/{offline['id']}/resolve",
        json={"starts_at": s["same_time"][0]["starts_at"], "guests": [pair]},
        headers=h,
    )
    assert r.status_code == 200, r.text
    fixed = r.json()
    assert fixed["status"] == "booked" and fixed["items"][0]["therapist_name"] == "Ben"
    assert "booking.clash_fixed" in [e["event_type"] for e in fixed["events"]]
    assert world.client.get(f"/branches/{a.branch.id}/conflicts", headers=h).json() == []

    # The change that waited goes through now.
    [done] = _sync(world, h, check_in)
    assert done["outcome"] == "ok"
    assert (
        world.client.get(f"/bookings/{offline['id']}", headers=h).json()["status"] == "checked_in"
    )
    assert online["status"] == "booked"


def test_clash_can_be_cancelled(world):
    a = world.a
    h = world.login("desk@banahaw.ph")
    _book(world, h, guests=[{"therapist_id": str(a.ana.id), "bed_id": str(a.bed_a.id)}])
    offline = _offline_booking(world, a.ana, a.bed_a)
    [clash] = _sync(world, h, _op("booking.create", offline))
    assert clash["outcome"] == "conflict"
    r = world.client.post(
        f"/bookings/{offline['id']}/status/cancelled", json={"reason": "Clash"}, headers=h
    )
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    r = world.client.post(f"/bookings/{offline['id']}/status/checked_in", headers=h)
    assert r.status_code == 409


def test_auto_fix_moves_to_a_free_therapist_unless_one_was_requested(world, engine):
    a = world.a
    with Session(engine) as s:
        s.get(m.Branch, a.branch.id).auto_fix_clashes = True
        s.commit()
    h = world.login("desk@banahaw.ph")
    _book(world, h, guests=[{"therapist_id": str(a.ana.id), "bed_id": str(a.bed_a.id)}])
    any_one = _offline_booking(world, a.ana, a.bed_a)
    [fixed] = _sync(world, h, _op("booking.create", any_one))
    assert fixed["outcome"] == "ok", fixed
    assert fixed["data"]["auto_fixed"]
    assert fixed["data"]["items"][0]["therapist_name"] == "Ben"

    asked = _offline_booking(world, a.ana, a.bed_a, starts_at=at(10).isoformat())
    asked["guests"][0]["therapist_requested"] = True
    [kept] = _sync(world, h, _op("booking.create", asked))
    assert kept["outcome"] == "conflict"


def test_new_client_offline_with_a_known_mobile_is_that_client(world):
    a = world.a
    h = world.login("desk@banahaw.ph")
    new_id = str(uuid.uuid4())
    client = _op("client.create", {"id": new_id, "name": "Maria S.", "mobile": "0917 000 0000"})
    booking = _offline_booking(world, a.ben, a.bed_b, client_id=new_id)
    c, b = _sync(world, h, client, _op("booking.create", booking))
    assert c["outcome"] == "ok" and c["data"]["id"] == str(a.client.id)
    assert b["outcome"] == "ok", b
    assert b["data"]["client"]["id"] == str(a.client.id)

    brand_new = str(uuid.uuid4())
    [c2] = _sync(world, h, _op("client.create", {"id": brand_new, "name": "Lea"}))
    assert c2["data"]["id"] == brand_new


def test_offline_checkout_and_clock_keep_their_times(world, engine):
    a = world.a
    h = world.login("desk@banahaw.ph")
    b = _book(world, h)
    methods = {
        x["name"]: x
        for x in world.client.get(f"/branches/{a.branch.id}/payment-methods", headers=h).json()
    }
    then = datetime.now(UTC) - timedelta(hours=2)
    results = _sync(
        world,
        h,
        _op("booking.status", {"booking_id": b["id"], "to": "checked_in"}, then),
        _op("booking.status", {"booking_id": b["id"], "to": "in_service"}, then),
        _op(
            "booking.status",
            {
                "booking_id": b["id"],
                "to": "completed",
                "payments": [
                    {"method_id": methods["GCash"]["id"], "amount": "800", "reference": "123"}
                ],
            },
            then,
        ),
        _op("therapist.clock_in", {"therapist_id": str(a.cora.id)}, then),
    )
    assert [r["outcome"] for r in results] == ["ok"] * 4, results
    done = world.client.get(f"/bookings/{b['id']}", headers=h).json()
    assert done["status"] == "completed"
    [pay] = done["payments"]
    assert abs(datetime.fromisoformat(pay["recorded_at"]) - then) < timedelta(seconds=1)
    assert pay["status"] == "pending"  # the accountant still checks it

    # Sent again (the answer was lost): nothing is logged twice.
    _sync(
        world,
        h,
        _op(
            "booking.status",
            {"booking_id": b["id"], "to": "completed", "payments": []},
            then,
            op_id=uuid.uuid4(),
        ),
    )
    assert len(world.client.get(f"/bookings/{b['id']}", headers=h).json()["payments"]) == 1

    with Session(engine) as s:
        row = s.scalar(
            select(m.TherapistAttendance).where(m.TherapistAttendance.therapist_id == a.cora.id)
        )
        assert abs(row.clock_in_at - then) < timedelta(seconds=1)


def test_offline_petty_cash_and_failures_are_reported(world):
    a = world.a
    h = world.login("desk@banahaw.ph")
    accounts = world.client.get(f"/accounts?branch_id={a.branch.id}", headers=h).json()
    petty = next(x for x in accounts if x["kind"] == "petty_cash")
    cats = world.client.get("/fund-categories", headers=h).json()
    cat = next(c for c in cats if c["desk_can_use"] and c["direction"] == "out")
    entry = {
        "id": str(uuid.uuid4()),
        "account_id": petty["id"],
        "amount": "150",
        "category_id": cat["id"],
        "description": "Laundry",
    }
    op = _op("petty_cash.expense", entry)
    [ok] = _sync(world, h, op)
    assert ok["outcome"] == "ok", ok
    [again] = _sync(world, h, {**op, "id": str(uuid.uuid4())})  # same entry, new change id
    assert again["outcome"] == "ok" and again["data"]["id"] == ok["data"]["id"]

    bad = _op("booking.status", {"booking_id": str(uuid.uuid4()), "to": "checked_in"})
    [failed] = _sync(world, h, bad)
    assert failed["outcome"] == "failed" and failed["message"] == "Booking not found"
    # A failed change is not remembered, so it can be tried again.
    [failed2] = _sync(world, h, bad)
    assert failed2["outcome"] == "failed"


def test_branch_auto_fix_setting(world):
    mgr = world.login("mgr@banahaw.ph")
    bid = world.a.branch.id
    branch = next(
        b for b in world.client.get("/branches", headers=mgr).json() if b["id"] == str(bid)
    )
    assert branch["auto_fix_clashes"] is False
    body = {k: branch[k] for k in ("name", "address", "timezone", "opens_at", "closes_at")}
    r = world.client.put(f"/branches/{bid}", json={**body, "auto_fix_clashes": True}, headers=mgr)
    assert r.status_code == 200 and r.json()["auto_fix_clashes"] is True
    r = world.client.put(f"/branches/{bid}", json=body, headers=mgr)  # left out = kept
    assert r.json()["auto_fix_clashes"] is True


def test_offline_change_overtaken_online_says_so(world):
    h = world.login("desk@banahaw.ph")
    b = _book(world, h)
    r = world.client.post(f"/bookings/{b['id']}/status/cancelled", json={}, headers=h)
    assert r.status_code == 200
    [res] = _sync(world, h, _op("booking.status", {"booking_id": b["id"], "to": "no_show"}))
    assert res["outcome"] == "failed"
    assert res["message"] == "Not done: someone else changed this booking to cancelled"
