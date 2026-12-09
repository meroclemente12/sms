"""Payments: what the front desk logs at check-out, and the accountant's check of the
cashless ones. Every change is also written to the booking's history."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    Booking,
    BookingEvent,
    BookingStatus,
    Branch,
    Client,
    FundAccount,
    FundCategory,
    FundDirection,
    Payment,
    PaymentKind,
    PaymentMethod,
    PaymentStatus,
)


class PaymentError(ValueError):
    pass


@dataclass
class PaymentLine:
    method_id: uuid.UUID
    amount: Decimal
    reference: str | None = None
    # Chosen by the desk (so photos taken offline can name the payment before it syncs).
    id: uuid.UUID | None = None


def _event(session: Session, payment: Payment, event_type: str, user_id, **extra) -> None:
    if payment.booking_id is None:
        return  # a membership sale's payment: its history is the payment row itself
    session.add(
        BookingEvent(
            tenant_id=payment.tenant_id,
            booking_id=payment.booking_id,
            event_type=event_type,
            payload={
                "payment_id": str(payment.id),
                "method": payment.method.name,
                "amount": str(payment.amount),
                **({"reference": payment.reference} if payment.reference else {}),
                **extra,
            },
            user_id=user_id,
        )
    )


def _checked_line(session: Session, branch_id: uuid.UUID, line: PaymentLine) -> PaymentMethod:
    method = session.get(PaymentMethod, line.method_id)
    if method is None or method.branch_id != branch_id:
        raise PaymentError("That payment method is not used at this branch")
    if line.amount <= 0:
        raise PaymentError("The amount must be more than zero")
    if method.kind == PaymentKind.cashless and method.needs_reference and not line.reference:
        raise PaymentError(f"Enter the {method.name} reference number")
    return method


def _initial_status(method: PaymentMethod) -> PaymentStatus:
    if method.kind == PaymentKind.cashless:
        return PaymentStatus.pending
    return PaymentStatus.not_needed


def record_payment(
    session: Session,
    booking: Booking,
    line: PaymentLine,
    *,
    user_id: uuid.UUID | None,
    recorded_at: datetime | None = None,
) -> Payment:
    """Log a payment. ``recorded_at``: when it was taken, if the desk was offline then."""
    if booking.status in (BookingStatus.cancelled, BookingStatus.no_show):
        raise PaymentError("This booking was cancelled, so it cannot take a payment")
    return new_payment(
        session,
        tenant_id=booking.tenant_id,
        branch_id=booking.branch_id,
        line=line,
        user_id=user_id,
        recorded_at=recorded_at,
        booking_id=booking.id,
        deposit=booking.status in BEFORE_VISIT,
    )


# A payment taken while the booking is still in one of these is a deposit.
BEFORE_VISIT = (BookingStatus.booked, BookingStatus.confirmed)
REFUND_CATEGORY = "Deposit refund"


def held_deposits(session: Session, booking_id: uuid.UUID) -> list[Payment]:
    """Deposits on a booking that were not given back."""
    return list(
        session.scalars(
            select(Payment)
            .where(
                Payment.booking_id == booking_id,
                Payment.deposit.is_(True),
                Payment.refunded_at.is_(None),
            )
            .order_by(Payment.recorded_at, Payment.id)
        )
    )


def _refund_category(session: Session, tenant_id: uuid.UUID) -> FundCategory:
    found = session.scalar(
        select(FundCategory).where(
            FundCategory.tenant_id == tenant_id,
            FundCategory.name == REFUND_CATEGORY,
            FundCategory.direction == FundDirection.money_out,
        )
    )
    if found is None:
        found = FundCategory(
            tenant_id=tenant_id,
            name=REFUND_CATEGORY,
            direction=FundDirection.money_out,
            desk_can_use=False,
            sort_order=90,
        )
        session.add(found)
        session.flush()
    elif not found.active:
        found.active = True
    return found


def refund_deposits(
    session: Session, booking: Booking, *, user_id: uuid.UUID | None, at: datetime | None = None
) -> list[Payment]:
    """Give back a cancelled booking's deposits: each one is money out of the account it
    went into, in the "Deposit refund" category, and the payment is marked refunded."""
    from app.business_day import business_date
    from app.funds import FundError, record

    held = held_deposits(session, booking.id)
    if not held:
        return []
    category = _refund_category(session, booking.tenant_id)
    moment = at or datetime.now(UTC)
    day = business_date(session.get(Branch, booking.branch_id), moment)
    found = session.get(Client, booking.client_id)
    client = found.name if found else "guest"
    for p in held:
        account = session.get(FundAccount, p.method.account_id) if p.method.account_id else None
        if account is None:
            raise PaymentError(
                f"{p.method.name} has no account, so the refund cannot be recorded. "
                "An admin can link it in Setup › Accounts."
            )
        try:
            record(
                session,
                account=account,
                direction=FundDirection.money_out,
                amount=p.amount,
                day=day,
                branch_id=booking.branch_id,
                category=category,
                description=f"Deposit refund · {client}",
                reference=p.reference,
                user_id=user_id,
                links={"payment_id": p.id},
            )
        except FundError as e:
            raise PaymentError(str(e)) from e
        p.refunded_at = moment
        p.refunded_by = user_id
        session.flush()
        _event(session, p, "deposit.refunded", user_id)
    session.flush()
    return held


def new_payment(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    branch_id: uuid.UUID,
    line: PaymentLine,
    user_id: uuid.UUID | None,
    recorded_at: datetime | None = None,
    booking_id: uuid.UUID | None = None,
    membership_sale_id: uuid.UUID | None = None,
    deposit: bool = False,
) -> Payment:
    """Log a payment for a booking or a membership sale (exactly one)."""
    method = _checked_line(session, branch_id, line)
    if not method.active:
        raise PaymentError(f"{method.name} is no longer in use at this branch")
    if line.id is not None and session.get(Payment, line.id) is not None:
        raise PaymentError("This payment was already logged")
    payment = Payment(
        id=line.id or uuid.uuid4(),
        tenant_id=tenant_id,
        branch_id=branch_id,
        booking_id=booking_id,
        membership_sale_id=membership_sale_id,
        method_id=method.id,
        amount=line.amount,
        reference=(line.reference or None),
        status=_initial_status(method),
        recorded_by=user_id,
        deposit=deposit,
    )
    if recorded_at is not None:
        payment.recorded_at = recorded_at
    payment.method = method
    session.add(payment)
    session.flush()
    _event(session, payment, "payment.recorded", user_id, **({"deposit": True} if deposit else {}))
    session.flush()
    return payment


def correct_payment(
    session: Session, payment: Payment, line: PaymentLine, *, user_id: uuid.UUID | None
) -> Payment:
    """The desk fixes a payment (usually one the accountant flagged). It goes back in
    the queue to be checked again. A verified payment is locked."""
    if payment.status == PaymentStatus.verified:
        raise PaymentError("This payment was already verified. Ask the accountant to reopen it.")
    if payment.refunded_at is not None:
        raise PaymentError("This deposit was refunded, so it cannot be changed")
    method = _checked_line(session, payment.branch_id, line)
    payment.method_id = method.id
    payment.method = method
    payment.amount = line.amount
    payment.reference = line.reference or None
    payment.status = _initial_status(method)
    payment.checked_by = None
    payment.checked_at = None
    session.flush()
    _event(session, payment, "payment.corrected", user_id)
    session.flush()
    return payment


def check_payment(
    session: Session,
    payment: Payment,
    to: PaymentStatus,
    *,
    user_id: uuid.UUID,
    note: str | None = None,
    may_check_own: bool = False,
) -> Payment:
    """Verify, flag or reopen a cashless payment."""
    if payment.status == PaymentStatus.not_needed:
        raise PaymentError("Cash payments are not checked here")
    if to == PaymentStatus.flagged and not note:
        raise PaymentError("Say what is wrong so the front desk can fix it")
    if to in (PaymentStatus.verified, PaymentStatus.flagged):
        if payment.recorded_by == user_id and not may_check_own:
            raise PaymentError("Someone else must check a payment you logged yourself")
        payment.checked_by = user_id
        payment.checked_at = func.now()
    elif to == PaymentStatus.pending:
        payment.checked_by = None
        payment.checked_at = None
    else:
        raise PaymentError(f"Cannot set a payment to {to}")
    before = payment.status
    payment.status = to
    payment.check_note = note
    session.flush()
    event = {
        PaymentStatus.verified: "payment.verified",
        PaymentStatus.flagged: "payment.flagged",
        PaymentStatus.pending: "payment.reopened",
    }[to]
    _event(session, payment, event, user_id, **({"note": note} if note else {}), **{"from": before})
    session.flush()
    session.refresh(payment)
    return payment


def booking_payments(session: Session, booking_id: uuid.UUID) -> list[Payment]:
    return list(
        session.scalars(
            select(Payment)
            .where(Payment.booking_id == booking_id)
            .order_by(Payment.recorded_at, Payment.id)
        )
    )
