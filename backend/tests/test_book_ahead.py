"""The booking window: the desk books from today up to the branch's days ahead (7)."""

from datetime import datetime, time, timedelta

import pytest

from app import models as m
from app import pay
from app.scheduling import Pair, check_book_ahead, last_bookable_day, reschedule
from tests.conftest import DAY, MNL, at
from tests.test_scheduling import book


def on(days: int, hh: int = 10) -> datetime:
    return datetime.combine(DAY + timedelta(days=days), time(hh), tzinfo=MNL)


@pytest.fixture(autouse=True)
def today(monkeypatch):
    monkeypatch.setattr(pay, "now", lambda: at(9))


def shifts(session, spa, *days: int) -> None:
    for d in days:
        for th in (spa.ana, spa.ben):
            session.add(
                m.Shift(
                    tenant_id=spa.tenant.id,
                    therapist_id=th.id,
                    branch_id=spa.branch.id,
                    work_date=DAY + timedelta(days=d),
                    starts_at=on(d, 9),
                    ends_at=on(d, 18),
                )
            )
    session.flush()


def pair(spa) -> Pair:
    return Pair(spa.ana.id, spa.bed_a.id, spa.bed_a.room_id)


def test_default_is_seven_days(session, spa):
    session.refresh(spa.branch)
    assert spa.branch.book_ahead_days == 7
    assert last_bookable_day(spa.branch) == DAY + timedelta(days=7)
    assert book(session, spa, pair(spa), on(7)) is not None
    with pytest.raises(ValueError, match="up to 7 days ahead: the last day is Mon 9 Nov"):
        book(session, spa, pair(spa), on(8))


def test_late_night_counts_on_the_opening_day(session, spa):
    # 1 AM on day 8 still belongs to business day 7 (the day starts at 6 AM).
    check_book_ahead(spa.branch, on(8, 1))
    with pytest.raises(ValueError):
        check_book_ahead(spa.branch, on(8, 7))


def test_today_only(session, spa):
    spa.branch.book_ahead_days = 0
    assert book(session, spa, pair(spa), at(15)) is not None
    with pytest.raises(ValueError, match="today only"):
        book(session, spa, pair(spa), on(1))


def test_bookings_already_further_out_are_kept(session, spa):
    shifts(session, spa, 1, 10)
    spa.branch.book_ahead_days = 30
    far = book(session, spa, pair(spa), on(10))
    session.flush()
    spa.branch.book_ahead_days = 7

    # Same day, another time: fine.
    reschedule(session, far, starts_at=on(10, 14))
    # Another day past the window: refused.
    with pytest.raises(ValueError, match="7 days ahead"):
        reschedule(session, far, starts_at=on(9, 14))
    # Brought nearer: fine.
    reschedule(session, far, starts_at=on(1, 14))
    assert min(i.starts_at for i in far.items) == on(1, 14)
