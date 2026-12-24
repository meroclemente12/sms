"""Limits on failed sign-ins, so passwords cannot be guessed by trying many.

Two counters, both kept in the database (the API may run more than one copy):

* per account (spa code + email): after ``ACCOUNT_LIMIT`` wrong passwords within
  ``WINDOW``, that account cannot sign in for ``LOCK``, even with the right password.
  This is the main protection. It is counted the same way for emails that have no
  account, so the pause does not reveal which emails exist.
* per network address: after ``ADDRESS_LIMIT`` failures within ``WINDOW`` from one
  address, sign-in from it pauses for ``LOCK``. This slows one machine trying many
  accounts.

A successful sign-in clears its account's counter. Keys are HMACs of the account or
address with the server secret, so the table holds no emails or addresses.
"""

from __future__ import annotations

import hashlib
import hmac
import math
from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from app.config import settings
from app.db import SessionLocal, use_app_role

ACCOUNT_LIMIT = 5
ADDRESS_LIMIT = 20
WINDOW = timedelta(minutes=15)
LOCK = timedelta(minutes=15)


def _key(kind: str, value: str) -> str:
    digest = hmac.new(
        settings.jwt_secret.encode(), f"{kind}:{value}".encode(), hashlib.sha256
    ).hexdigest()
    return f"{kind}:{digest}"


def account_key(spa: str, email: str) -> str:
    return _key("acct", f"{spa.strip().lower()}|{email.strip().lower()}")


def address_key(address: str | None) -> str | None:
    return _key("ip", address) if address else None


def _keys(*keys: str | None) -> list[str]:
    return [k for k in keys if k]


def locked_minutes(*keys: str | None) -> int | None:
    """Minutes until sign-in is allowed again, or None if it is allowed now."""
    with SessionLocal() as session, session.begin():
        use_app_role(session)
        until = session.scalar(
            text(
                "SELECT max(locked_until) FROM login_throttle "
                "WHERE key = ANY(:keys) AND locked_until > now()"
            ),
            {"keys": _keys(*keys)},
        )
    if until is None:
        return None
    return max(1, math.ceil((until - datetime.now(UTC)).total_seconds() / 60))


def record_failure(acct: str, addr: str | None) -> None:
    """Count one wrong sign-in. Runs in its own transaction so it is kept even though
    the sign-in itself fails."""
    with SessionLocal() as session, session.begin():
        use_app_role(session)
        for key, limit in ((acct, ACCOUNT_LIMIT), (addr, ADDRESS_LIMIT)):
            if key is None:
                continue
            session.execute(
                text(
                    """
                    INSERT INTO login_throttle AS t (key, failures, first_failed_at)
                    VALUES (:key, 1, now())
                    ON CONFLICT (key) DO UPDATE SET
                        failures = CASE WHEN t.first_failed_at < now() - :window
                                        THEN 1 ELSE t.failures + 1 END,
                        first_failed_at = CASE WHEN t.first_failed_at < now() - :window
                                               THEN now() ELSE t.first_failed_at END
                    """
                ),
                {"key": key, "window": WINDOW},
            )
            session.execute(
                text(
                    "UPDATE login_throttle SET locked_until = now() + :lock, "
                    "failures = 0, first_failed_at = now() "
                    "WHERE key = :key AND failures >= :limit"
                ),
                {"key": key, "lock": LOCK, "limit": limit},
            )
        # Forget counters nobody has touched for a day.
        session.execute(
            text(
                "DELETE FROM login_throttle WHERE first_failed_at < now() - interval '1 day' "
                "AND (locked_until IS NULL OR locked_until < now())"
            )
        )


def clear(acct: str) -> None:
    with SessionLocal() as session, session.begin():
        use_app_role(session)
        session.execute(text("DELETE FROM login_throttle WHERE key = :key"), {"key": acct})
