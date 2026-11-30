"""Memberships: member prices at booking, selling a membership at the desk, and its
payments in the accountant's list and the accounts."""

from datetime import date, timedelta
from decimal import Decimal

from app import models as m
from app.memberships import add_months, term
from app.scheduling import GuestRequest, GuestWish, create_booking, pick_pairs
from tests.conftest import DAY, at
from tests.test_api import _book
from tests.test_api import world as world  # noqa: F401  (pytest fixture)
from tests.test_payments import _methods


def _member(client: m.Client, until: date | None = None, number: str = "00001") -> None:
    client.membership_no = number
    client.member_until = until


def _booking(session, spa, variant, guests):
    pairs = pick_pairs(session, spa.branch.id, variant.id, at(10), [GuestWish() for _ in guests])
    return create_booking(
        session,
        tenant_id=spa.tenant.id,
        branch_id=spa.branch.id,
        client_id=spa.client.id,
        channel_id=spa.phone.id,
        variant_id=variant.id,
        starts_at=at(10),
        guests=[
            GuestRequest(pair=p, guest_client_id=g) for p, g in zip(pairs, guests, strict=True)
        ],
    )


def _prices(booking) -> list[tuple[Decimal, bool]]:
    return sorted(((i.price, i.at_member_price) for i in booking.items), reverse=True)


def test_member_gets_member_price(session, spa):
    spa.swedish60.member_price = Decimal(700)
    session.flush()
    # Not a member yet: normal price.
    assert _prices(_booking(session, spa, spa.swedish60, [None])) == [(Decimal(800), False)]

    _member(spa.client)
    later = at(12)
    (pair,) = pick_pairs(session, spa.branch.id, spa.swedish60.id, later, [GuestWish()])
    b = create_booking(
        session,
        tenant_id=spa.tenant.id,
        branch_id=spa.branch.id,
        client_id=spa.client.id,
        channel_id=spa.phone.id,
        variant_id=spa.swedish60.id,
        starts_at=later,
        guests=[GuestRequest(pair=pair)],
    )
    assert _prices(b) == [(Decimal(700), True)]


def test_branch_member_price_and_expired_membership(session, spa):
    spa.swedish60.member_price = Decimal(700)
    session.add(
        m.BranchServicePrice(
            tenant_id=spa.tenant.id,
            branch_id=spa.branch.id,
            service_variant_id=spa.swedish60.id,
            member_price=Decimal(650),
        )
    )
    # The membership ended the day before the visit.
    _member(spa.client, until=DAY - timedelta(days=1))
    session.flush()
    assert _prices(_booking(session, spa, spa.swedish60, [None])) == [(Decimal(800), False)]


def test_branch_member_price_used_for_member(session, spa):
    spa.swedish60.member_price = Decimal(700)
    session.add(
        m.BranchServicePrice(
            tenant_id=spa.tenant.id,
            branch_id=spa.branch.id,
            service_variant_id=spa.swedish60.id,
            member_price=Decimal(650),
        )
    )
    _member(spa.client, until=DAY)  # good through the day of the visit
    session.flush()
    assert _prices(_booking(session, spa, spa.swedish60, [None])) == [(Decimal(650), True)]


def test_no_member_price_means_normal_price(session, spa):
    _member(spa.client)
    session.flush()
    assert _prices(_booking(session, spa, spa.swedish60, [None])) == [(Decimal(800), False)]


def test_group_only_the_member_gets_it(session, spa):
    spa.swedish60.member_price = Decimal(700)
    _member(spa.client)
    friend = m.Client(tenant_id=spa.tenant.id, name="Friend", membership_no="00002")
    session.add(friend)
    session.flush()
    # Two unnamed guests: the first is the member who booked, the other pays normal.
    b = _booking(session, spa, spa.swedish60, [None, None])
    assert _prices(b) == [(Decimal(800), False), (Decimal(700), True)]


def test_group_named_member_guest(session, spa):
    spa.swedish60.member_price = Decimal(700)
    friend = m.Client(tenant_id=spa.tenant.id, name="Friend", membership_no="00002")
    session.add(friend)
    session.flush()
    # The client who booked is not a member; the named friend is.
    b = _booking(session, spa, spa.swedish60, [None, friend.id])
    assert _prices(b) == [(Decimal(800), False), (Decimal(700), True)]


def test_couples_member_price_covers_both(session, spa):
    spa.couples60.member_price = Decimal(1300)
    _member(spa.client)
    session.flush()
    b = _booking(session, spa, spa.couples60, [None, None])
    assert sum(i.price for i in b.items) == Decimal(1300)
    assert all(i.at_member_price for i in b.items)


def test_term_is_a_year():
    assert term(date(2026, 11, 30)) == date(2027, 11, 29)
    assert add_months(date(2028, 2, 29), 12) == date(2029, 2, 28)
    assert add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)


# --- API --------------------------------------------------------------------------------


def _sell(world, h, client_id, payments, **over):
    body = {"branch_id": str(world.a.branch.id), "payments": payments, **over}
    return world.client.post(f"/clients/{client_id}/memberships", json=body, headers=h)


def test_fee_is_set_by_a_manager(world):
    bid = world.a.branch.id
    desk = world.login("desk@banahaw.ph")
    mgr = world.login("mgr@banahaw.ph")
    r = world.client.get(f"/branches/{bid}/membership", headers=desk)
    assert r.status_code == 200 and r.json()["fee"] is None and r.json()["months"] == 12
    assert r.json()["next_number"] == "00001"
    r = world.client.put(f"/branches/{bid}/membership", json={"fee": "1000"}, headers=desk)
    assert r.status_code == 403
    r = world.client.put(f"/branches/{bid}/membership", json={"fee": "1000"}, headers=mgr)
    assert r.status_code == 200 and Decimal(r.json()["fee"]) == 1000


def test_selling_a_membership(world):
    a = world.a
    bid = a.branch.id
    desk = world.login("desk@banahaw.ph")
    mgr = world.login("mgr@banahaw.ph")
    methods = _methods(world, desk)
    cash, gcash = methods["Cash"]["id"], methods["GCash"]["id"]

    # Not sold here until a manager sets the fee.
    r = _sell(world, desk, a.client.id, [{"method_id": cash, "amount": "1000"}])
    assert r.status_code == 422 and "Setup" in r.json()["detail"]
    world.client.put(f"/branches/{bid}/membership", json={"fee": "1000"}, headers=mgr)

    # The payments must add up to the fee.
    r = _sell(world, desk, a.client.id, [{"method_id": cash, "amount": "900"}])
    assert r.status_code == 422 and "1,000.00" in r.json()["detail"]

    r = _sell(
        world,
        desk,
        a.client.id,
        [
            {"method_id": cash, "amount": "400"},
            {"method_id": gcash, "amount": "600", "reference": "1012345"},
        ],
    )
    assert r.status_code == 201, r.text
    sale = r.json()
    assert sale["membership_no"] == "00001" and not sale["renewal"]
    starts = date.fromisoformat(sale["starts_on"])
    assert date.fromisoformat(sale["member_until"]) == term(starts)
    assert [p["status"] for p in sale["payments"]] == ["not_needed", "pending"]
    assert all(p["membership_sale_id"] == sale["id"] for p in sale["payments"])

    client = world.client.get(f"/clients/{a.client.id}", headers=desk).json()
    assert client["membership_no"] == "00001"
    assert client["member_until"] == sale["member_until"]
    # Found by membership number.
    found = world.client.get("/clients?q=00001", headers=desk).json()
    assert [c["id"] for c in found] == [str(a.client.id)]

    # Selling again renews: the new year follows the current one.
    r = _sell(world, desk, a.client.id, [{"method_id": cash, "amount": "1000"}])
    assert r.status_code == 201, r.text
    again = r.json()
    assert again["renewal"] and again["membership_no"] == "00001"
    assert date.fromisoformat(again["starts_on"]) == date.fromisoformat(sale["member_until"]) + (
        timedelta(days=1)
    )
    history = world.client.get(f"/clients/{a.client.id}/memberships", headers=desk).json()
    assert [s["id"] for s in history] == [again["id"], sale["id"]]

    # The GCash part waits for the accountant, listed as a membership.
    acct = world.login("acct@banahaw.ph")
    r = world.client.get(f"/branches/{bid}/payments?status=pending", headers=acct)
    assert r.status_code == 200, r.text
    (row,) = r.json()["items"]
    assert row["service_name"] == "Membership" and row["client_name"] == "Maria Santos"
    assert row["booking_id"] is None
    r = world.client.post(f"/payments/{row['id']}/verify", headers=acct)
    assert r.status_code == 200 and r.json()["status"] == "verified"

    # In the accounts, each membership payment is money in (a sale).
    owner = world.login("owner@banahaw.ph")
    r = world.client.get(f"/fund-entries?branch_id={bid}&show=sales", headers=owner)
    assert r.status_code == 200, r.text
    ms = [e for e in r.json()["items"] if e["membership"]]
    assert sorted(Decimal(e["amount"]) for e in ms) == [400, 600, 1000]
    assert {e["client_name"] for e in ms} == {"Maria Santos"}
    dash = world.client.get(f"/fund-dashboard?branch_id={bid}", headers=owner).json()
    assert Decimal(dash["sales"]) >= 2000

    r = world.client.post("/clients", json={"name": "New guest"}, headers=desk)
    guest = r.json()["id"]
    # A number someone else has is refused.
    r = _sell(world, desk, guest, [{"method_id": cash, "amount": "1000"}], membership_no="00001")
    assert r.status_code == 422 and "Maria Santos" in r.json()["detail"]
    r = _sell(world, desk, guest, [{"method_id": cash, "amount": "1000"}], membership_no="BH 77")
    assert r.status_code == 201 and r.json()["membership_no"] == "BH 77"


def test_member_booking_and_client_change(world):
    a = world.a
    desk = world.login("desk@banahaw.ph")
    mgr = world.login("mgr@banahaw.ph")
    owner = world.login("owner@banahaw.ph")

    # Setup: member price on the option, and a different one at this branch.
    v = world.client.get("/services", headers=desk).json()
    sw = next(x for s in v for x in s["variants"] if x["id"] == str(a.swedish60.id))
    r = world.client.put(
        f"/variants/{sw['id']}",
        json={"label": "60 min", "duration_min": 60, "default_price": "800", "member_price": "700"},
        headers=owner,
    )
    assert r.status_code == 200 and Decimal(r.json()["member_price"]) == 700
    # Saving without member_price keeps it.
    r = world.client.put(
        f"/variants/{sw['id']}",
        json={"label": "60 min", "duration_min": 60, "default_price": "820"},
        headers=owner,
    )
    assert Decimal(r.json()["member_price"]) == 700
    bid = a.branch.id
    r = world.client.put(
        f"/branches/{bid}/prices/{sw['id']}",
        json={"price": None, "member_price": "680", "offered": True},
        headers=mgr,
    )
    assert r.status_code == 204
    prices = world.client.get(f"/branches/{bid}/prices", headers=desk).json()
    p = next(x for x in prices if x["variant_id"] == sw["id"])
    assert Decimal(p["default_member_price"]) == 700 and Decimal(p["branch_member_price"]) == 680
    # Saving the price without member_price keeps the branch member price.
    world.client.put(
        f"/branches/{bid}/prices/{sw['id']}", json={"price": "810", "offered": True}, headers=mgr
    )
    prices = world.client.get(f"/branches/{bid}/prices", headers=desk).json()
    p = next(x for x in prices if x["variant_id"] == sw["id"])
    assert Decimal(p["branch_member_price"]) == 680

    # A manager enters a card given out before the system; the desk cannot.
    body = {"membership_no": "A-12", "member_until": None}
    r = world.client.put(f"/clients/{a.client.id}/membership", json=body, headers=desk)
    assert r.status_code == 403
    r = world.client.put(f"/clients/{a.client.id}/membership", json=body, headers=mgr)
    assert r.status_code == 200, r.text

    b = _book(world, desk)
    assert Decimal(b["total"]) == 680 and b["items"][0]["at_member_price"]
    assert b["client"]["membership_no"] == "A-12"

    # Switching the booking to a client who is not a member: normal price.
    r = world.client.post("/clients", json={"name": "Walk-in guest"}, headers=desk)
    r = world.client.patch(f"/bookings/{b['id']}", json={"client_id": r.json()["id"]}, headers=desk)
    assert r.status_code == 200
    assert Decimal(r.json()["total"]) == 810 and not r.json()["items"][0]["at_member_price"]
    # And back.
    r = world.client.patch(
        f"/bookings/{b['id']}", json={"client_id": str(a.client.id)}, headers=desk
    )
    assert Decimal(r.json()["total"]) == 680

    # Taking the membership away (empty number).
    r = world.client.put(
        f"/clients/{a.client.id}/membership", json={"membership_no": " "}, headers=mgr
    )
    assert r.json()["membership_no"] is None


def test_selling_reprices_upcoming_bookings(world):
    a = world.a
    desk = world.login("desk@banahaw.ph")
    mgr = world.login("mgr@banahaw.ph")
    owner = world.login("owner@banahaw.ph")
    world.client.put(
        f"/variants/{a.swedish60.id}",
        json={"label": "60 min", "duration_min": 60, "default_price": "800", "member_price": "700"},
        headers=owner,
    )
    world.client.put(f"/branches/{a.branch.id}/membership", json={"fee": "500"}, headers=mgr)
    b = _book(world, desk)
    assert Decimal(b["total"]) == 800
    cash = _methods(world, desk)["Cash"]["id"]
    r = _sell(world, desk, a.client.id, [{"method_id": cash, "amount": "500"}])
    assert r.status_code == 201, r.text
    again = world.client.get(f"/bookings/{b['id']}", headers=desk).json()
    assert Decimal(again["total"]) == 700 and again["items"][0]["at_member_price"]
