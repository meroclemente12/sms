# Payments and discounts

## Payments

Code: `backend/app/payments.py`, `backend/app/api/payments.py`. Migration 0004 (PR #30),
accounts link in 0008.

### Payment methods

Each branch has its own list (`payment_methods`): Cash, GCash, BPI bank transfer to
start. `kind` is `cash` or `cashless`; a method can require a reference number. Since
accounting (0008), every method is linked to a **fund account** (`account_id`): an
account with "accepts payments" switched on keeps a payment method in step with it
(`funds.sync_methods`). Methods are switched off, never deleted.

### Recording

At check-out (`POST /bookings/{id}/status/completed` with `payments: [...]`) or later
(`POST /bookings/{id}/payments`) the desk logs one or more lines (split bills): method,
amount, reference. Cash lines start as `not_needed`; cashless lines start as `pending`.
A cancelled or no-show booking cannot take a payment. Every change is written to the
booking's history.

### Deposits

A payment logged while the booking is still `booked` or `confirmed` is a deposit
(`payments.deposit = true`, migration 0021). It uses the normal endpoint
(`POST /bookings/{id}/payments`), any payment method, and a cashless deposit goes to
the accountant's check like any other payment. `BookingOut.deposit_held` is the sum of
deposits not given back; the check-out screen takes it off the total.

- **No-show:** the deposit is kept. It stays in the account as income and the
  booking history says "Deposit of ₱… kept".
- **Cancel:** `POST /bookings/{id}/status/cancelled` must say `"deposit": "refund"` or
  `"keep"` when a deposit is held (HTTP 422 otherwise). A refund writes one
  `fund_transactions` row per deposit: money out of the account the deposit was paid
  into, category "Deposit refund" (made on first use), `payment_id` pointing back at
  the payment, and sets `payments.refunded_at`. A refunded deposit can't be corrected.
  Voiding that fund transaction puts the deposit back on hold.

### The accountant's check

```mermaid
stateDiagram-v2
    [*] --> pending : cashless logged
    [*] --> not_needed : cash logged
    pending --> verified : verify
    pending --> flagged : flag (with note)
    flagged --> pending : desk corrects it
    verified --> pending : reopen
    flagged --> pending : reopen
```

- `GET /branches/{id}/payments`: payments for a day or range, totals per method, and the
  cashless ones to check against GCash / bank statements.
- `POST /payments/{id}/verify`, `/flag` (note required), `/reopen`: accountant, manager
  or admin.
- **Nobody but an admin checks a payment they logged themselves.**
- `PUT /payments/{id}` (desk) corrects a payment; it goes back to `pending`. A verified
  payment is locked until reopened.
- A flagged payment shows in red on the booking for the desk.

Payments are **not** copied into the accounting ledger. Account balances read them
live through `payment_methods.account_id`. See [[Accounting]].

## Discount codes

Code: `backend/app/discounts.py`, `backend/app/api/discounts.py`. Migration 0005 (PR #35).

A code (for example `BDAY20`) takes a percentage or a fixed peso amount off the services
it covers. Codes are normalised (spaces removed, upper case).

| Field | Meaning |
| --- | --- |
| `kind`, `value` | `percent` or `fixed` |
| `starts_on`, `ends_on` | Optional validity dates (business dates) |
| `max_uses` | Optional total limit |
| `once_per_client` | A client may use it once |
| `branch_ids` | Branches where it works; empty = all |
| `service_ids` | Services it covers; empty = all |
| `active` | A code that has been used can only be switched off, not deleted |

Rules (`discounts.quote`):

- One code per booking (unique `discount_redemptions.booking_id`); applying a new code
  replaces the old one.
- Refused when unknown or switched off, booking cancelled, wrong branch, before
  `starts_on` or after `ends_on`, used up, already used by this client, covers none of the
  booking's services, takes nothing off, or the booking is already checked out.
- Uses on cancelled or no-show bookings stay on record but **do not count** against limits.
- The code row is locked while checking so two desks cannot pass `max_uses` together.
- `discounts.refresh` recomputes the amount when a booking's services, prices or client
  change (limits are not re-checked).
- The booking's `total` = `subtotal` (menu prices) minus the discount.

Endpoints:

| Method and path | Role |
| --- | --- |
| `GET /discount-codes` | any |
| `POST /discount-codes`, `PUT /discount-codes/{id}`, `DELETE /discount-codes/{id}`, `GET /discount-codes/{id}/uses` | manager (only codes limited to their branches) or admin |
| `POST /bookings/{id}/discount/check` | desk: preview the amount |
| `PUT /bookings/{id}/discount` | desk: apply |
| `DELETE /bookings/{id}/discount` | desk: remove |

Not built yet: bundles, memberships and member pricing, gift certificates. The menu
importer models member prices as separate service options for now (see [[CLI]]).
