# Database migrations

Migrations use **Alembic** (`backend/alembic/`, `backend/alembic.ini`). `alembic/env.py`
takes the URL from `app.config.settings.owner_url` (`OWNER_DATABASE_URL`, else `DATABASE_URL`) and uses `app.models.Base.metadata`
for autogenerate. Revision ids are short numbers (`"0001"`, `"0002"`, ...), one linear
chain.

## Running them

```bash
cd backend
uv run alembic upgrade head      # apply everything
uv run alembic current           # what the database is at
uv run alembic history           # the chain
uv run alembic downgrade -1      # step back one (local only)
```

In Docker and on Render, `docker-entrypoint.sh` runs `alembic upgrade head` before the
API starts, so **deploying a merged migration migrates production**. The nightly
backup prints the restored `alembic_version`, see [[Deployment]].

## History

| Rev | File | What it does |
| --- | --- | --- |
| 0001 | `0001_initial_schema.py` | All core tables (tenants, branches, rooms, beds, bed types, services, variants, branch prices, therapists, skills, shifts, time blocks, clients, channels, bookings, items, events, users, user branches); `btree_gist`; generated `booking_items.during` and the two **exclusion constraints**; **RLS** policy `tenant_isolation` on every table |
| 0002 | `0002_tenant_slug.py` | `tenants.slug` (unique) and `tenant_id_for_slug()` `SECURITY DEFINER` function for sign-in |
| 0003 | `0003_app_role.py` | `banahaw_app` `NOLOGIN` role with DML grants and default privileges, so RLS applies to the API |
| 0004 | `0004_payments.py` | `payment_methods`, `payments`, the `accountant` role; default methods per branch |
| 0005 | `0005_discount_codes.py` | `discount_codes`, `discount_redemptions` |
| 0006 | `0006_therapist_pay.py` | `service_variants.commission`, `booking_items.commission`, `therapist_attendance`, `pay_settings` |
| 0007 | `0007_business_day.py` | `branches.day_starts_at` with a default, filled for existing branches |
| 0008 | `0008_accounting.py` | `fund_accounts`, `fund_categories`, `fund_transactions`, `payment_methods.account_id`; one account per existing method plus Petty cash per branch |
| 0009 | `0009_recurring_allocations.py` | `fund_schedules`, `fund_allocations`, `fund_allocation_moves`; links on `fund_transactions` (schedule occurrence, allocation, therapist payout) and their partial unique indexes |
| 0010 | `0010_allocation_sources.py` | `fund_allocation_moves.account_id` (several source accounts), `schedule_id`/`due_date` on moves, `fund_schedules.allocation_id` and kind `allocation` |
| 0017 | `0017_therapist_overlap.py` | `booking_items.serving` (service time without buffers); the therapist exclusion constraint uses it instead of `during` |
| 0018 | `0018_item_position.py` | `booking_items.position` (guest order); existing items numbered by bed label |
| 0019 | `0019_addons.py` | `addons`, `branch_addon_prices`, `booking_item_addons` (see [[Add-ons]]) |
| 0020 | `0020_service_to_be_chosen.py` | `services.placeholder` + one "Service to be chosen" service (60/90/120 min, ₱0) per tenant for time-slot-only reservations |
| 0021 | `0021_deposits.py` | `payments.deposit`, `refunded_at`, `refunded_by`; `fund_transactions.payment_id` (deposit refunds, see [[Payments and Discounts]]) |
| 0022 | `0022_home_service.py` | `services.home_service`, `travel_min`; `bookings.address`, `transport_fee`; `clients.address`; `booking_items.bed_id` nullable + `travel_min`; `serving` now kept by a trigger (includes travel) |
| 0023 | `0023_book_ahead.py` | `branches.book_ahead_days` (default 7, 0-365): how far ahead the desk can book |
| 0024 | `0024_login_limits.py` | `login_throttle`: failed sign-in counters per account and per address (no spa data, no RLS) |
| 0025 | `0025_limit_app_role.py` | `alembic_version` and `tenants` read-only for `banahaw_app` |

## Writing a new migration

1. Change `app/models.py`.
2. Create the file, numbered next in the chain:
   ```bash
   uv run alembic revision --autogenerate -m "short description" --rev-id 0011
   ```
   Rename it to `0011_short_description.py` and set `down_revision = "0010"`.
3. **Review autogenerate output.** It does not know about RLS, exclusion constraints,
   generated columns, functions or data back-fills; write those with `op.execute`.
4. For a **new tenant table**: include `tenant_id` (use `_tenant_fk()` in the model), then
   in the migration:
   ```python
   op.execute("ALTER TABLE my_table ENABLE ROW LEVEL SECURITY")
   op.execute(
       "CREATE POLICY tenant_isolation ON my_table "
       "USING (tenant_id = current_setting('app.tenant_id', true)::uuid) "
       "WITH CHECK (tenant_id = current_setting('app.tenant_id', true)::uuid)"
   )
   ```
   Grants for `banahaw_app` come from the default privileges set in 0003.
5. Keep migrations **additive and safe on live data**: add nullable columns or columns
   with defaults, back-fill in the same migration, and write in the docstring what
   existing rows change (as 0007 to 0010 do).
6. Write `downgrade()`.
7. Run `uv run pytest`: the test suite builds its database by running every migration
   from scratch, so a broken migration fails CI.

Migrations are excluded from ruff (`extend-exclude = ["alembic"]`).
