# Architecture

```
 Browser (front desk, manager, accountant, admin)
    │  React SPA  (Cloudflare Pages; nginx in Docker)
    │  HTTPS + JSON, "Authorization: Bearer <JWT>"
    ▼
 FastAPI app  app.api.main:app  (Render, Docker, uvicorn)
    │  per request: one DB transaction
    │    SET LOCAL ROLE banahaw_app
    │    set_config('app.tenant_id', <tenant from JWT>, true)
    ▼
 PostgreSQL 16  (Neon)
    row-level security on every tenant table
    exclusion constraints on booking_items (no double booking)
```

## Repository layout

| Path | What |
| --- | --- |
| `backend/app/api/main.py` | FastAPI app, CORS, `/health`, router registration |
| `backend/app/api/deps.py` | Auth dependency, tenant-scoped session, role checks (`StaffSession`, `DeskSession`, `ManagerSession`, `AdminSession`, `CheckerSession`) |
| `backend/app/api/*.py` | HTTP routers: `auth`, `setup`, `bookings`, `clients`, `payments`, `discounts`, `pay`, `funds`, `fund_plans` |
| `backend/app/models.py` | SQLAlchemy models for every table |
| `backend/app/scheduling.py` | Availability engine and booking creation / rescheduling |
| `backend/app/lifecycle.py` | Booking status transitions and history events |
| `backend/app/business_day.py` | Business date and day bounds per branch |
| `backend/app/payments.py` | Recording, correcting and checking payments |
| `backend/app/discounts.py` | Quoting, applying and counting discount codes |
| `backend/app/pay.py` | Clock in/out, commission, weekly pay |
| `backend/app/funds.py` | Fund accounts, balances, ledger, transfers, void |
| `backend/app/fund_plans.py` | Recurring entries, allocations, salary payouts |
| `backend/app/menus.py` | Branch menus and the `import-menu` loader |
| `backend/app/demo.py` | Demo spa used by Docker (`seed-demo`) |
| `backend/app/cli.py` | Admin commands, see [[CLI]] |
| `backend/app/config.py` | Settings from environment, see [[Configuration]] |
| `backend/app/db.py` | Engine, session factory, `set_tenant`, `use_app_role` |
| `backend/app/security.py` | Argon2 password hashing, JWT issue/read |
| `backend/alembic/versions/` | Migrations 0001 to 0010, see [[Database Migrations]] |
| `backend/tests/` | pytest suite against a real PostgreSQL |
| `frontend/src/` | React app, see [[Frontend]] |
| `docker-compose.yml` | db + api + web for local use |
| `render.yaml` | Render Blueprint for the API |
| `.github/workflows/ci.yml` | Lint, format check, tests, frontend build |
| `.github/workflows/backup.yml` | Nightly encrypted database backup with restore check |

## Layering in the backend

1. **Routers** (`app/api/*.py`) parse and validate input with Pydantic models, check the
   caller's role and branch access, and shape the response.
2. **Domain modules** (`app/scheduling.py`, `app/payments.py`, `app/funds.py`, ...)
   hold the rules. They take a `Session` and plain values, raise their own error types
   (`NotAvailable`, `SlotTaken`, `PaymentError`, `DiscountError`, `FundError`,
   `ClockError`, `InvalidTransition`), and never commit. Routers turn those errors into
   HTTP 4xx responses.
3. **The database** enforces what must never break even under concurrency: tenant
   isolation (RLS) and no double booking (exclusion constraints).

Each request runs in a single transaction opened by `staff_session` in `deps.py`, so a
request either fully succeeds or changes nothing.

## Key design decisions

- **Tenant on every row.** Every table has `tenant_id`; RLS policies compare it with the
  `app.tenant_id` setting. See [[Multi-tenancy and Security]].
- **Money as `Numeric`, read live.** Guest payments are read from `payments` through the
  payment method's linked account and are never copied into the ledger, so a corrected
  payment is always right in [[Accounting]].
- **Nothing is deleted in money tables.** Mistakes are voided with a reason.
- **Append-only booking history** in `booking_events`.
- **Per-branch business day** so night-time sales belong to the opening day. See
  [[Business Day]].
- **Times are stored as `timestamptz`**; the branch's `timezone` (default
  `Asia/Manila`) converts them for display and for business dates.
