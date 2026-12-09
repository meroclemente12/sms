"""Deposits: a payment taken before the visit, off the bill at check-out, kept on a
no-show, refunded or kept when the booking is cancelled."""

from tests.test_api import _book
from tests.test_api import world as world  # noqa: F401  (pytest fixture)
from tests.test_funds import _accounts
from tests.test_payments import _checkout, _methods


def _deposit(world, h, booking_id, method, amount, **extra):
    r = world.client.post(
        f"/bookings/{booking_id}/payments",
        json={"method_id": method["id"], "amount": amount, **extra},
        headers=h,
    )
    assert r.status_code == 201, r.text
    return r.json()


def test_deposit_comes_off_the_bill_at_check_out(world):
    desk = world.login("desk@banahaw.ph")
    methods = _methods(world, desk)
    b = _book(world, desk)
    p = _deposit(world, desk, b["id"], methods["GCash"], "300", reference="DEP1")
    assert p["deposit"] is True and p["status"] == "pending"  # the accountant checks it

    r = world.client.get(f"/bookings/{b['id']}", headers=desk)
    assert r.json()["deposit_held"] == "300.00"
    assert r.json()["amount_paid"] == "300.00"

    for to in ("checked_in", "in_service"):
        assert (
            world.client.post(f"/bookings/{b['id']}/status/{to}", headers=desk).status_code == 200
        )
    r = _checkout(world, desk, b["id"], [{"method_id": methods["Cash"]["id"], "amount": "500"}])
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["total"] == "800.00" and out["amount_paid"] == "800.00"
    assert [x["deposit"] for x in out["payments"]] == [True, False]


def test_no_show_keeps_the_deposit(world):
    desk = world.login("desk@banahaw.ph")
    acct = world.login("acct@banahaw.ph")
    methods = _methods(world, desk)
    b = _book(world, desk)
    _deposit(world, desk, b["id"], methods["Cash"], "200")
    r = world.client.post(f"/bookings/{b['id']}/status/no_show", headers=desk)
    assert r.status_code == 200, r.text
    assert any(e["event_type"] == "deposit.kept" for e in r.json()["events"])
    assert r.json()["deposit_held"] == "200.00"
    assert _accounts(world, acct)["Main/Cash"]["balance"] == "200.00"


def test_cancel_asks_then_refunds_or_keeps(world):
    desk = world.login("desk@banahaw.ph")
    acct = world.login("acct@banahaw.ph")
    owner = world.login("owner@banahaw.ph")
    methods = _methods(world, desk)
    b = _book(world, desk)
    _deposit(world, desk, b["id"], methods["Cash"], "250")

    r = world.client.post(f"/bookings/{b['id']}/status/cancelled", headers=desk)
    assert r.status_code == 422
    assert "refund it or keep it" in r.json()["detail"]
    # Nothing changed.
    assert world.client.get(f"/bookings/{b['id']}", headers=desk).json()["status"] == "booked"

    r = world.client.post(
        f"/bookings/{b['id']}/status/cancelled",
        json={"deposit": "refund", "reason": "Client is sick"},
        headers=desk,
    )
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["deposit_held"] == "0.00" and out["amount_paid"] == "0.00"
    assert out["payments"][0]["refunded_at"] is not None
    assert any(e["event_type"] == "deposit.refunded" for e in out["events"])
    # Money in and money out: the account is back where it was.
    assert _accounts(world, acct)["Main/Cash"]["balance"] == "0.00"
    r = world.client.get("/fund-entries", headers=owner)
    refund = next(e for e in r.json()["items"] if e.get("description", "").startswith("Deposit"))
    assert refund["direction"] == "out" and refund["amount"] == "250.00"

    # A refunded deposit cannot be edited.
    pid = out["payments"][0]["id"]
    r = world.client.put(
        f"/payments/{pid}", json={"method_id": methods["Cash"]["id"], "amount": "1"}, headers=desk
    )
    assert r.status_code == 422

    # Voiding the refund puts the deposit back on hold.
    r = world.client.post(
        f"/fund-transactions/{refund['id']}/void", json={"reason": "Wrong"}, headers=owner
    )
    assert r.status_code == 200, r.text
    assert world.client.get(f"/bookings/{b['id']}", headers=desk).json()["deposit_held"] == "250.00"

    # Keeping it: the money stays as income.
    b2 = _book(world, desk, starts_at=b["starts_at"].replace("T10", "T14"))
    _deposit(world, desk, b2["id"], methods["Cash"], "100")
    r = world.client.post(
        f"/bookings/{b2['id']}/status/cancelled", json={"deposit": "keep"}, headers=desk
    )
    assert r.status_code == 200, r.text
    assert any(e["event_type"] == "deposit.kept" for e in r.json()["events"])
    assert r.json()["deposit_held"] == "100.00"


def test_payment_after_check_in_is_not_a_deposit(world):
    desk = world.login("desk@banahaw.ph")
    methods = _methods(world, desk)
    b = _book(world, desk)
    assert (
        world.client.post(f"/bookings/{b['id']}/status/checked_in", headers=desk).status_code == 200
    )
    p = _deposit(world, desk, b["id"], methods["Cash"], "100")
    assert p["deposit"] is False
