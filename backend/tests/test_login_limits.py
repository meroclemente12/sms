"""Sign-in attempt limits (app.login_limits)."""

from app import login_limits
from tests.test_api import PW
from tests.test_api import world as world  # noqa: F401  (pytest fixture)


def _try(world, email="desk@banahaw.ph", password="wrong-password", spa="banahaw-heals"):
    return world.client.post("/auth/login", json={"spa": spa, "email": email, "password": password})


def test_account_pauses_after_repeated_wrong_passwords(world):
    for _ in range(login_limits.ACCOUNT_LIMIT):
        assert _try(world).status_code == 401
    # Now even the right password is refused for a while.
    r = _try(world, password=PW)
    assert r.status_code == 429
    assert "Try again in 15 minutes" in r.json()["detail"]
    assert r.headers["Retry-After"] == "900"
    # Other accounts are not affected.
    world.login("mgr@banahaw.ph")


def test_success_clears_the_count(world):
    for _ in range(login_limits.ACCOUNT_LIMIT - 1):
        assert _try(world).status_code == 401
    world.login("desk@banahaw.ph")
    for _ in range(login_limits.ACCOUNT_LIMIT - 1):
        assert _try(world).status_code == 401
    world.login("desk@banahaw.ph")


def test_unknown_email_pauses_the_same_way(world):
    """The pause looks the same whether or not the email has an account."""
    for _ in range(login_limits.ACCOUNT_LIMIT):
        assert _try(world, email="nobody@banahaw.ph").status_code == 401
    assert _try(world, email="nobody@banahaw.ph").status_code == 429


def test_one_address_trying_many_accounts_is_paused(world):
    for i in range(login_limits.ADDRESS_LIMIT):
        assert _try(world, email=f"guess{i}@banahaw.ph").status_code == 401
    assert _try(world, email="owner@banahaw.ph", password=PW).status_code == 429


def test_window_expiry_unlocks(world, engine):
    from sqlalchemy import text

    for _ in range(login_limits.ACCOUNT_LIMIT):
        _try(world)
    assert _try(world, password=PW).status_code == 429
    with engine.begin() as conn:
        conn.execute(text("UPDATE login_throttle SET locked_until = now() - interval '1 second'"))
    world.login("desk@banahaw.ph")


def test_keys_hold_no_emails(world, engine):
    from sqlalchemy import text

    _try(world)
    with engine.begin() as conn:
        keys = conn.execute(text("SELECT key FROM login_throttle")).scalars().all()
    assert keys and not any("banahaw" in k for k in keys)
