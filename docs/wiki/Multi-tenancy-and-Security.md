# Multi-tenancy and security

## Tenant isolation with row-level security

Each spa is a row in `tenants`; every other table has `tenant_id`. Migration 0001
enables RLS on every tenant table with the policy:

```sql
CREATE POLICY tenant_isolation ON <table>
  USING      (tenant_id = current_setting('app.tenant_id', true)::uuid)
  WITH CHECK (tenant_id = current_setting('app.tenant_id', true)::uuid);
```

(`tenants` itself uses `id = current_setting(...)`.) So a query only ever sees, and can
only ever write, rows of the tenant set in `app.tenant_id`. If the setting is missing,
nothing is visible.

Table owners and superusers bypass RLS, so the API does not sign in as the owner.
**Migration 0003** creates the role `banahaw_app` with only `SELECT/INSERT/UPDATE/DELETE`;
in production it is given a password and the API signs in with it (`DATABASE_URL`),
while the owner login (`OWNER_DATABASE_URL`) is used only by migrations and the CLI
(deploy guide, step 7). **Migration 0025** makes `alembic_version` and `tenants`
read-only for it. As a second layer, and for local setups where both URLs are the
owner, the API also switches to the role at the start of every request:

```python
# app/api/deps.py, staff_session()
with SessionLocal() as session, session.begin():
    use_app_role(session)                  # SET LOCAL ROLE banahaw_app
    set_tenant(session, claims.tenant_id)  # set_config('app.tenant_id', ..., true)
    ...
```

Both are transaction-local (`SET LOCAL`, `set_config(..., true)`), so a pooled
connection never leaks a tenant to the next request. Migrations and CLI commands run as
the owner through `OwnerSessionLocal` (CLI commands still call `set_tenant`). At start-up
the API logs a warning if `DATABASE_URL` is a superuser, can bypass RLS or owns the
tables (`app.db.login_role_problems`). `tests/test_db_login.py` fails if a table with
`tenant_id` has no RLS policy.

When you add a table: include `tenant_id`, add it to RLS in the migration (enable RLS +
`tenant_isolation` policy), and check `banahaw_app` has privileges (the default
privileges from 0003 cover new tables created by the same owner).

## Sign-in

`POST /auth/login` takes `{spa, email, password}`:

1. The tenant id is looked up with `tenant_id_for_slug(slug)` (migration 0002), a
   `SECURITY DEFINER` function that returns only the id of an **active** tenant. It is
   needed because RLS hides `tenants` before the tenant is known.
2. With the tenant set, the user is found by lower-cased email and the password is
   checked with Argon2 (`argon2-cffi`). Unknown spa or email still runs a dummy hash
   check so response time does not reveal which accounts exist. Every failure returns
   the same 401 message.
3. The response has a JWT (HS256, `JWT_SECRET`) with `sub` = user id, `tid` = tenant id
   and `exp` (`ACCESS_TOKEN_HOURS`, default 12), plus the user's profile and branches.

Every other endpoint needs `Authorization: Bearer <token>`. `staff_session` rejects an
invalid or expired token, an unknown or inactive user, or a user whose tenant differs
from the token. Passwords must be at least 12 characters (older, shorter ones still
work until changed). Failed sign-ins are limited (`app.login_limits`, table
`login_throttle`, migration 0024): 5 wrong passwords for one spa code + email within 15
minutes pause that account for 15 minutes, counted the same for emails with no account;
20 failures from one network address pause that address. The API answers 429 with
`Retry-After`. A successful sign-in clears the account's count. Keys are HMACs, so the
table holds no emails or addresses. `POST /auth/password` changes
your own password.

The frontend keeps the token in `localStorage` (`banahaw.token`) and signs out on a 401.

## Roles

`users.role` is one of:

| Role | Can |
| --- | --- |
| `front_desk` | Day board, bookings, walk-ins, clients, check-out payments, clock in/out, petty cash expenses, at their branches. No Setup |
| `manager` | Front desk work, plus rooms, beds, branch prices, therapists, shifts, time off, discount codes for their branches; checks payments; reads therapist pay |
| `accountant` | Payments screen (verify/flag cashless payments), therapist pay, Accounting **read only**. Cannot book |
| `admin` | Everything at every branch: branches, the menu, bed types, channels, staff, pay rules, fund accounts and all money movements |

Server-side checks (`app/api/deps.py`):

| Dependency | Allowed roles |
| --- | --- |
| `StaffSession` | any signed-in user |
| `DeskSession` | front desk, manager, admin |
| `ManagerSession` | manager, admin |
| `CheckerSession` | accountant, manager, admin |
| `AdminSession` | admin |
| `ViewerSession` (`fund_plans.py`) | accountant, admin |
| `PayReaderSession` (`pay.py`) | manager, accountant, admin |

Branch access: non-admins can only touch branches listed in `user_branches`
(`Staff.can_access_branch`, `ensure_branch`). A booking or payment in another branch
answers 404.

Extra rules inside the domain code:

- Nobody but an admin checks a payment they logged themselves.
- Front desk and managers see only their branches' petty cash, log money **out** only,
  dated today, in categories marked `desk_can_use`, with a note; they may void their own
  entry the same day.
- Managers manage only discount codes limited to their own branches.
- Payment methods are set up through fund accounts in Setup > Accounts, which is
  admin only in the web app. The older `/branches/{id}/payment-methods` endpoints still
  accept managers.

The frontend hides menus by role too (`frontend/src/auth.tsx`), but the API is the
source of truth.

## Other protections

- `ENVIRONMENT=production` refuses to start with the default or a short `JWT_SECRET`.
- CORS allows only `CORS_ORIGINS`.
- The API container runs as an unprivileged user.
- Cloudflare Pages sends `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`,
  a strict referrer policy and a permissions policy blocking camera, mic and location.
