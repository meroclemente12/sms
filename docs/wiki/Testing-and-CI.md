# Testing and CI

## Backend tests

pytest suite in `backend/tests/`, run against a **real PostgreSQL 16** (RLS, exclusion
constraints and `tstzrange` cannot be faked).

```bash
docker compose up -d db
docker compose exec db createdb -U banahaw banahaw_test   # once
cd backend
export TEST_DATABASE_URL=postgresql+psycopg://banahaw:banahaw@localhost:5432/banahaw_test
uv run pytest            # all
uv run pytest tests/test_funds.py -k transfer   # a subset
```

How it works (`tests/conftest.py`):

- The session fixture **drops and recreates the `public` schema** of the test database,
  then runs every migration (`alembic upgrade head`). Point `TEST_DATABASE_URL` only at
  a database you can throw away.
- Each test runs inside a transaction that is rolled back afterwards (savepoints), so
  tests do not see each other's data.
- Fixtures build a small spa (`Spa`: tenant, branch with default accounts, channels,
  client...). `DAY` is 2 Nov 2026 and `at(hh, mm)` gives a Manila time that day.

| File | Covers |
| --- | --- |
| `test_scheduling.py` | Availability, couples, groups, rescheduling, double-booking guard |
| `test_api.py` | Sign-in, users, roles and branch access, tenant isolation (`one_spa_cannot_see_another`), setup screens, bookings over HTTP, day board, clients |
| `test_payments.py` | Recording, correcting, verifying, flagging |
| `test_discounts.py` | Code rules and limits |
| `test_pay.py` | Clock in/out, commission, allowance, quota bonus |
| `test_business_day.py` | Business dates for late-night branches |
| `test_funds.py` | Accounts, balances, ledger, petty cash rules, transfers, void |
| `test_fund_plans.py` | Recurring, allocations, payouts, dashboard |
| `test_attachments.py` | Upload, checks, access, lock after verification, local storage, R2 links |
| `test_menus.py` | Menu import |
| `test_demo.py` | Demo seed |
| `test_config.py` | Settings validation |

## Frontend checks

There are no frontend unit tests. `npx eslint .` and `npm run build` (which type-checks
with `tsc -b`) must pass.

## GitHub Actions

`.github/workflows/ci.yml` runs on every pull request and on pushes to `main`:

| Job | Steps |
| --- | --- |
| `backend` | PostgreSQL 16 service; `uv sync`; `ruff check .`; `ruff format --check .`; `pytest -q` |
| `frontend` | Node 22; `npm ci`; `npx eslint .`; `npm run build` |

`.github/workflows/backup.yml` is the nightly backup, see [[Deployment]].

## Conventions

- Python: ruff, line length 100, rules `E F I B UP`, target 3.12.
- Domain modules raise their own errors with messages written for the front desk; the
  API passes them through as `detail`.
- Keep the README and these wiki pages in step when behaviour changes.
