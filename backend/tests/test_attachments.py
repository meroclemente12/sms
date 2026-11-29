"""Photos and PDFs on payments and ledger entries (local storage stands in for R2)."""

import uuid
from urllib.parse import urlparse

import pytest

from app import storage
from app.config import settings
from tests.test_api import world as world  # noqa: F401  (pytest fixture)
from tests.test_funds import _accounts, _categories
from tests.test_payments import _checkout, _in_service, _methods

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 200
PDF = b"%PDF-1.7\n" + b"x" * 100


@pytest.fixture(autouse=True)
def local_files(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "storage_backend", "local")
    monkeypatch.setattr(settings, "local_storage_dir", str(tmp_path))
    storage.get_storage.cache_clear()
    yield tmp_path
    storage.get_storage.cache_clear()


def _path(url: str) -> str:
    return urlparse(url).path


def _attach(world, h, owner_type, owner_id, data=JPEG, ct="image/jpeg", **extra):
    """All three steps. Returns the last response."""
    body = {
        "owner_type": owner_type,
        "owner_id": str(owner_id),
        "content_type": ct,
        "size_bytes": len(data),
        "filename": "receipt.jpg",
        **extra,
    }
    r = world.client.post("/attachments", json=body, headers=h)
    if r.status_code != 201:
        return r
    up = r.json()
    put = world.client.put(_path(up["upload_url"]), content=data, headers=up["upload_headers"])
    assert put.status_code == 200, put.text
    return world.client.post(f"/attachments/{up['attachment']['id']}/done", headers=h)


def _list(world, h, owner_type, owner_id, **params):
    return world.client.get(
        "/attachments",
        params={"owner_type": owner_type, "owner_id": str(owner_id), **params},
        headers=h,
    )


def _petty_expense(world, desk) -> dict:
    petty = _accounts(world, desk)["Main/Petty cash"]
    cats = _categories(world, desk)
    r = world.client.post(
        "/fund-transactions",
        json={
            "account_id": petty["id"],
            "amount": "120",
            "category_id": cats["Laundry"]["id"],
            "description": "Towels",
        },
        headers=desk,
    )
    assert r.status_code == 201, r.text
    return r.json()


def _gcash_payment(world, desk) -> dict:
    methods = _methods(world, desk)
    b = _in_service(world, desk)
    line = {"method_id": methods["GCash"]["id"], "amount": "1000", "reference": "1234567890123"}
    r = _checkout(world, desk, b["id"], [line])
    assert r.status_code == 200, r.text
    return r.json()["payments"][0]


def test_receipt_on_petty_cash_expense(world):
    desk = world.login("desk@banahaw.ph")
    e = _petty_expense(world, desk)
    assert e["attachments"] == 0

    r = _attach(world, desk, "fund_transaction", e["id"])
    assert r.status_code == 200, r.text
    a = r.json()
    assert (a["status"], a["uploaded_by_name"], a["can_remove"]) == ("ready", "Desk", True)
    assert a["size_bytes"] == len(JPEG)

    # The view link opens the file, as the type it is.
    got = world.client.get(_path(a["url"]))
    assert got.status_code == 200 and got.content == JPEG
    assert got.headers["content-type"] == "image/jpeg"
    # A made-up or upload link does not open anything.
    assert world.client.get("/attachment-files/not-a-token").status_code == 403

    listed = _list(world, desk, "fund_transaction", e["id"]).json()
    assert [x["id"] for x in listed["items"]] == [a["id"]]
    assert listed["can_add"] and listed["locked_because"] is None

    # The ledger shows how many files each entry has.
    petty = _accounts(world, desk)["Main/Petty cash"]
    ledger = world.client.get("/fund-entries", params={"account_id": petty["id"]}, headers=desk)
    row = next(x for x in ledger.json()["items"] if x["id"] == e["id"])
    assert row["attachments"] == 1

    # Removed with a note: gone from the list, kept for the record.
    r = world.client.post(
        f"/attachments/{a['id']}/remove", json={"note": "Wrong photo"}, headers=desk
    )
    assert r.status_code == 200 and r.json()["removed"]
    assert _list(world, desk, "fund_transaction", e["id"]).json()["items"] == []
    kept = _list(world, desk, "fund_transaction", e["id"], include_removed=True).json()["items"]
    assert kept[0]["remove_note"] == "Wrong photo"


def test_only_photos_and_pdfs_within_the_limit(world):
    desk = world.login("desk@banahaw.ph")
    e = _petty_expense(world, desk)
    r = _attach(world, desk, "fund_transaction", e["id"], data=b"MZ\x90\x00", ct="application/x")
    assert r.status_code == 422
    r = world.client.post(
        "/attachments",
        json={
            "owner_type": "fund_transaction",
            "owner_id": e["id"],
            "content_type": "image/jpeg",
            "size_bytes": storage.MAX_BYTES + 1,
        },
        headers=desk,
    )
    assert r.status_code == 422 and "too big" in r.json()["detail"]
    # Says it is a JPEG but is not: refused once it arrives, and never listed.
    r = _attach(world, desk, "fund_transaction", e["id"], data=b"<html>hi</html>")
    assert r.status_code == 422
    assert _list(world, desk, "fund_transaction", e["id"]).json()["items"] == []
    # A PDF is fine.
    r = _attach(world, desk, "fund_transaction", e["id"], data=PDF, ct="application/pdf")
    assert r.status_code == 200 and r.json()["content_type"] == "application/pdf"


def test_finish_before_the_file_arrived(world):
    desk = world.login("desk@banahaw.ph")
    e = _petty_expense(world, desk)
    body = {
        "owner_type": "fund_transaction",
        "owner_id": e["id"],
        "content_type": "image/jpeg",
        "size_bytes": 10,
    }
    up = world.client.post("/attachments", json=body, headers=desk).json()
    r = world.client.post(f"/attachments/{up['attachment']['id']}/done", headers=desk)
    assert r.status_code == 409


def test_upload_sent_twice_is_kept_once(world):
    desk = world.login("desk@banahaw.ph")
    e = _petty_expense(world, desk)
    aid = str(uuid.uuid4())
    assert _attach(world, desk, "fund_transaction", e["id"], id=aid).status_code == 200
    r = world.client.post(
        "/attachments",
        json={
            "id": aid,
            "owner_type": "fund_transaction",
            "owner_id": e["id"],
            "content_type": "image/jpeg",
            "size_bytes": len(JPEG),
        },
        headers=desk,
    )
    assert r.status_code == 201
    assert r.json()["upload_url"] == "" and r.json()["attachment"]["status"] == "ready"
    assert len(_list(world, desk, "fund_transaction", e["id"]).json()["items"]) == 1


def test_who_can_see_and_remove(world):
    desk = world.login("desk@banahaw.ph")
    owner = world.login("owner@banahaw.ph")
    acct = world.login("acct@banahaw.ph")
    north = world.login("north.mgr@banahaw.ph")
    other = world.login("owner@other.ph", spa="other-spa")
    e = _petty_expense(world, desk)
    a = _attach(world, desk, "fund_transaction", e["id"]).json()

    # Admins and accountants see every account; the accountant cannot remove the desk's file.
    for h in (owner, acct):
        assert _list(world, h, "fund_transaction", e["id"]).status_code == 200
    r = world.client.post(f"/attachments/{a['id']}/remove", json={"note": "x"}, headers=acct)
    assert r.status_code == 403
    # Another branch's manager and another spa see nothing at all.
    for h in (north, other):
        assert _list(world, h, "fund_transaction", e["id"]).status_code == 404
        r = world.client.post(f"/attachments/{a['id']}/remove", json={"note": "x"}, headers=h)
        assert r.status_code == 404
        r = _attach(world, h, "fund_transaction", e["id"])
        assert r.status_code == 404


def test_verified_payment_files_can_only_be_replaced(world):
    desk = world.login("desk@banahaw.ph")
    acct = world.login("acct@banahaw.ph")
    p = _gcash_payment(world, desk)
    a = _attach(world, desk, "payment", p["id"]).json()

    # The accountant sees it in the list to check.
    r = world.client.get(f"/branches/{world.a.branch.id}/payments", headers=acct)
    row = next(x for x in r.json()["items"] if x["id"] == p["id"])
    assert row["attachments"] == 1
    assert _list(world, acct, "payment", p["id"]).json()["items"][0]["url"]

    assert world.client.post(f"/payments/{p['id']}/verify", headers=acct).status_code == 200
    listed = _list(world, desk, "payment", p["id"]).json()
    assert listed["locked_because"] == "The payment was verified"
    assert not listed["items"][0]["can_remove"]
    r = world.client.post(f"/attachments/{a['id']}/remove", json={"note": "oops"}, headers=desk)
    assert r.status_code == 422

    # Replacing needs a note; the original stays, marked replaced.
    r = _attach(world, desk, "payment", p["id"], replaces_id=a["id"])
    assert r.status_code == 422
    r = _attach(world, desk, "payment", p["id"], replaces_id=a["id"], note="Clearer photo")
    assert r.status_code == 200, r.text
    new = r.json()
    assert new["replaces_id"] == a["id"]
    items = _list(world, desk, "payment", p["id"], include_removed=True).json()["items"]
    old = next(x for x in items if x["id"] == a["id"])
    assert old["removed"] and old["remove_note"] == "Replaced: Clearer photo"
    assert [x["id"] for x in _list(world, desk, "payment", p["id"]).json()["items"]] == [new["id"]]


def test_payment_id_chosen_by_the_desk(world):
    """Offline, the desk names the payment, so a photo can wait for it to sync."""
    desk = world.login("desk@banahaw.ph")
    methods = _methods(world, desk)
    b = _in_service(world, desk)
    pid = str(uuid.uuid4())
    line = {"id": pid, "method_id": methods["Cash"]["id"], "amount": "1000"}
    r = _checkout(world, desk, b["id"], [line])
    assert r.status_code == 200, r.text
    assert r.json()["payments"][0]["id"] == pid
    assert _attach(world, desk, "payment", pid).status_code == 200


def test_voided_entry_is_locked(world):
    desk = world.login("desk@banahaw.ph")
    e = _petty_expense(world, desk)
    a = _attach(world, desk, "fund_transaction", e["id"]).json()
    r = world.client.post(f"/fund-transactions/{e['id']}/void", json={"reason": "x"}, headers=desk)
    assert r.status_code == 200
    r = world.client.post(f"/attachments/{a['id']}/remove", json={"note": "x"}, headers=desk)
    assert r.status_code == 422


def test_attachments_off(world, monkeypatch):
    monkeypatch.setattr(settings, "storage_backend", "off")
    storage.get_storage.cache_clear()
    desk = world.login("desk@banahaw.ph")
    assert world.client.get("/attachments/config", headers=desk).json()["enabled"] is False
    e = _petty_expense(world, desk)
    assert _attach(world, desk, "fund_transaction", e["id"]).status_code == 503


def test_r2_links_are_presigned():
    s = storage.R2Storage("acct123", "AKID", "secret", "receipts")
    url, headers = s.upload_url("t/b/2026/11/x.jpg", "image/jpeg")
    assert url.startswith("https://acct123.r2.cloudflarestorage.com/receipts/t/b/2026/11/x.jpg?")
    assert "X-Amz-Signature=" in url and "X-Amz-Expires=900" in url
    assert headers == {"Content-Type": "image/jpeg"}
    view = s.view_url("t/b/2026/11/x.jpg", "image/jpeg", "Résibo.jpg")
    assert "X-Amz-Expires=300" in view and "response-content-disposition=inline" in view


def test_sniff():
    assert storage.sniff(JPEG) == "image/jpeg"
    assert storage.sniff(PDF) == "application/pdf"
    assert storage.sniff(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == "image/webp"
    assert storage.sniff(b"\x89PNG\r\n\x1a\n....") == "image/png"
    assert storage.sniff(b"GIF89a") is None


def test_clean_unfinished_uploads(world, engine):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import text

    from app.cli import clean_uploads

    desk = world.login("desk@banahaw.ph")
    e = _petty_expense(world, desk)
    body = {
        "owner_type": "fund_transaction",
        "owner_id": e["id"],
        "content_type": "image/jpeg",
        "size_bytes": 10,
    }
    stale = world.client.post("/attachments", json=body, headers=desk).json()["attachment"]
    fresh = world.client.post("/attachments", json=body, headers=desk).json()["attachment"]
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE attachments SET created_at = :t WHERE id = :id"),
            {"t": datetime.now(UTC) - timedelta(days=2), "id": stale["id"]},
        )
    assert clean_uploads() >= 1
    with engine.begin() as conn:
        left = set(conn.execute(text("SELECT id::text FROM attachments")).scalars())
    assert stale["id"] not in left and fresh["id"] in left
