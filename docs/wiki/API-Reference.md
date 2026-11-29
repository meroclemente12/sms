# API reference

The API is FastAPI; the live, always-current schema with request and response bodies is
at **`/docs`** (Swagger UI) and **`/openapi.json`** on any running API, for example
<http://localhost:8000/docs> locally.

- Base URL: `VITE_API_URL` (production: the Render service).
- Auth: `POST /auth/login`, then `Authorization: Bearer <token>` on every request.
- Errors: JSON `{"detail": "..."}` with a message written for the front desk. 401 = sign in
  again, 403 = role not allowed, 404 = not found or not in your branches, 409 = conflict
  (slot taken, invalid status change), 422 = validation.
- Times are ISO 8601 with offset; dates are business dates (see [[Business Day]]).
- `GET /health` (no auth) returns `{"status": "ok"}` and is Render's health check.

Roles are explained in [[Multi-tenancy and Security]]. The domain rules behind each group
are on [[Bookings and Scheduling]], [[Payments and Discounts]], [[Therapist Pay]] and
[[Accounting]].

## `auth.py`

| Method | Path | Role | Summary |
| --- | --- | --- | --- |
| POST | `/auth/login` | public | Sign in with spa code, email and password; returns a JWT and the profile |
| GET | `/auth/me` | any signed-in user | The signed-in user, their spa and branches (with `day_starts_at`) |
| GET | `/users` | admin | Staff accounts |
| POST | `/users` | admin | Add a staff account (role, branches, password) |
| PUT | `/users/{user_id}` | admin | Change name, role, branches, active, password |
| POST | `/auth/password` | any signed-in user | Change your own password |

## `setup.py`

| Method | Path | Role | Summary |
| --- | --- | --- | --- |
| GET | `/branches` | any signed-in user | Branches you can access |
| POST | `/branches` | admin | Add a branch (gets default fund accounts) |
| PUT | `/branches/{branch_id}` | manager, admin | Name, address, timezone, opening hours, `day_starts_at` |
| GET | `/bed-types` | any signed-in user | Bed types |
| POST | `/bed-types` | admin | Add a bed type |
| PUT | `/bed-types/{bed_type_id}` | admin | Rename a bed type |
| GET | `/branches/{branch_id}/rooms` | any signed-in user | Rooms with their beds |
| POST | `/branches/{branch_id}/rooms` | manager, admin | Add a room |
| PUT | `/rooms/{room_id}` | manager, admin | Edit a room |
| POST | `/rooms/{room_id}/beds` | manager, admin | Add a bed |
| PUT | `/beds/{bed_id}` | manager, admin | Edit a bed |
| GET | `/services` | any signed-in user | The spa-wide menu with variants |
| POST | `/services` | admin | Add a service |
| PUT | `/services/{service_id}` | admin | Edit a service |
| POST | `/services/{service_id}/variants` | admin | Add a variant (length, price, commission) |
| PUT | `/variants/{variant_id}` | admin | Edit a variant |
| GET | `/branches/{branch_id}/prices` | any signed-in user | Prices at a branch (override or default) and whether offered |
| PUT | `/branches/{branch_id}/prices/{variant_id}` | manager, admin | Set a branch price or hide the variant there |
| GET | `/branches/{branch_id}/therapists` | any signed-in user | Therapists with skills |
| POST | `/branches/{branch_id}/therapists` | manager, admin | Add a therapist |
| PUT | `/therapists/{therapist_id}` | manager, admin | Edit a therapist and their skills |
| GET | `/branches/{branch_id}/shifts` | any signed-in user | Shifts in a date range |
| POST | `/branches/{branch_id}/shifts` | manager, admin | Add shifts |
| DELETE | `/shifts/{shift_id}` | manager, admin | Remove a shift |
| POST | `/branches/{branch_id}/shifts/copy-week` | manager, admin | Copy one week's shifts to another week, skipping any that would overlap. |
| GET | `/branches/{branch_id}/time-blocks` | any signed-in user | Time off and bed blocks in a range |
| POST | `/time-blocks` | manager, admin | Block a therapist or bed |
| DELETE | `/time-blocks/{block_id}` | manager, admin | Remove a block |
| GET | `/channels` | any signed-in user | Booking channels |
| POST | `/channels` | admin | Add a channel |
| PUT | `/channels/{channel_id}` | admin | Edit a channel |

## `bookings.py`

| Method | Path | Role | Summary |
| --- | --- | --- | --- |
| GET | `/branches/{branch_id}/availability` | any signed-in user | Therapist + bed pairs for one guest at one start time |
| POST | `/branches/{branch_id}/slots` | any signed-in user | Free start times, earliest first, each with the best therapist + bed per guest. |
| POST | `/bookings` | front desk, manager, admin | Book the given therapist + bed per guest, or auto-pick the best pair if omitted. |
| GET | `/bookings/{booking_id}` | any signed-in user | A booking with items, payments, discount and history |
| PATCH | `/bookings/{booking_id}` | front desk, manager, admin | Change the booking's client, channel or notes. Only the fields sent are changed. |
| POST | `/bookings/{booking_id}/reschedule` | front desk, manager, admin | Move a booking. Both guests of a couples booking move together. |
| POST | `/bookings/{booking_id}/status/{to}` | front desk, manager, admin | Change status; cancel/no-show reason; payment lines on `completed` |
| GET | `/branches/{branch_id}/board` | any signed-in user | Everything the day board shows for one branch and one day. |

## `clients.py`

| Method | Path | Role | Summary |
| --- | --- | --- | --- |
| GET | `/clients` | any signed-in user | Search by part of the name or mobile number. Empty = most recently added. |
| POST | `/clients` | front desk, manager, admin | Add a client |
| GET | `/clients/{client_id}` | any signed-in user | The client with their last 50 visits, newest first, at every branch. |
| PUT | `/clients/{client_id}` | front desk, manager, admin | Edit a client (notes, allergies) |

## `payments.py`

| Method | Path | Role | Summary |
| --- | --- | --- | --- |
| GET | `/branches/{branch_id}/payment-methods` | any signed-in user | Payment methods at a branch |
| POST | `/branches/{branch_id}/payment-methods` | manager, admin | Add a method (the web app now uses Setup > Accounts) |
| PUT | `/payment-methods/{method_id}` | manager, admin | Edit a method |
| POST | `/bookings/{booking_id}/payments` | front desk, manager, admin | Log a payment on a booking (for example the second half of a split payment). |
| PUT | `/payments/{payment_id}` | front desk, manager, admin | Correct a payment that is not verified yet. It goes back to be checked again. |
| GET | `/branches/{branch_id}/payments` | accountant, manager, admin | Payments logged at a branch between two days (branch time), newest first. |
| POST | `/payments/{payment_id}/verify` | accountant, manager, admin | The money arrived (seen in the GCash / bank statement). |
| POST | `/payments/{payment_id}/flag` | accountant, manager, admin | Something is wrong (not found, wrong amount, wrong reference). A note is required. |
| POST | `/payments/{payment_id}/reopen` | accountant, manager, admin | Undo a verify or flag: the payment goes back to waiting for a check. |

## `discounts.py`

| Method | Path | Role | Summary |
| --- | --- | --- | --- |
| GET | `/discount-codes` | any signed-in user | All codes with use counts |
| POST | `/discount-codes` | manager, admin | Add a code |
| PUT | `/discount-codes/{code_id}` | manager, admin | Edit a code |
| DELETE | `/discount-codes/{code_id}` | manager, admin | Delete an unused code |
| GET | `/discount-codes/{code_id}/uses` | manager, admin | Every booking the code was put on, newest first. Cancelled ones don't count. |
| POST | `/bookings/{booking_id}/discount/check` | front desk, manager, admin | What the code would take off, without applying it. |
| PUT | `/bookings/{booking_id}/discount` | front desk, manager, admin | Put a code on the booking (replacing any other). Returns the booking. |
| DELETE | `/bookings/{booking_id}/discount` | front desk, manager, admin | Remove the code from a booking |

## `pay.py`

| Method | Path | Role | Summary |
| --- | --- | --- | --- |
| POST | `/therapists/{therapist_id}/clock-in` | front desk, manager, admin | Clock a therapist in (today) |
| POST | `/therapists/{therapist_id}/clock-out` | front desk, manager, admin | Clock a therapist out |
| GET | `/pay-settings` | manager, accountant, admin | Allowance, quota basis, tiers, week start |
| PUT | `/pay-settings` | admin | Change pay rules |
| GET | `/branches/{branch_id}/pay` | manager, accountant, admin | Week pay per therapist (`week` = any day of the week) |

## `funds.py`

| Method | Path | Role | Summary |
| --- | --- | --- | --- |
| GET | `/accounts` | any signed-in user | Accounts with their balance now, optionally only one branch's. |
| POST | `/accounts` | admin | Add a fund account |
| PUT | `/accounts/{account_id}` | admin | Edit an account (opening balance, accepts payments...) |
| GET | `/fund-categories` | any signed-in user | Categories |
| POST | `/fund-categories` | admin | Add a category |
| PUT | `/fund-categories/{category_id}` | admin | Edit a category |
| GET | `/fund-entries` | any signed-in user | Money in and out on business days date_from..date_to, newest first. |
| POST | `/fund-transactions` | any signed-in user | Record money in or out (admin; desk roles: petty cash out today) |
| POST | `/fund-transfers` | admin | Move money between two accounts, e.g. refill petty cash from BPI, or deposit cash at the bank |
| POST | `/fund-transactions/{transaction_id}/void` | any signed-in user | Void an entry with a reason (admin; desk roles: own petty cash entry today) |

## `attachments.py`

| Method | Path | Role | Summary |
| --- | --- | --- | --- |
| GET | `/attachments/config` | any signed-in user | Whether storage is set up, size limit, allowed types |
| GET | `/attachments?owner_type=&owner_id=` | whoever can see the payment / entry | Its files with view links (5 minutes); `include_removed=true` also lists removed and replaced ones |
| POST | `/attachments` | whoever can see it | Start an upload: checks type and size, returns an upload link (15 minutes). `id` from the device makes a retry safe; `replaces_id` + `note` replaces a file |
| POST | `/attachments/{id}/done` | the uploader | The file was sent: checks size and real type, then shows it |
| POST | `/attachments/{id}/remove` | uploader, branch manager, admin | Remove with a note (kept, marked removed). Refused once the payment is verified or the entry voided |
| PUT/GET | `/attachment-files/{token}` | link holder | Local storage only (development): upload / view by signed link |

`EntryOut` (ledger) and `PaymentOut` carry `attachments`, the number of files.
`PaymentIn` takes an optional `id` chosen by the desk.

## `fund_plans.py`

| Method | Path | Role | Summary |
| --- | --- | --- | --- |
| GET | `/fund-schedules` | accountant, admin | Recurring entries |
| POST | `/fund-schedules` | admin | Add a recurring entry |
| PUT | `/fund-schedules/{schedule_id}` | admin | Edit a recurring entry |
| GET | `/fund-due` | accountant, admin | Recurring entries to post: overdue ones, today's, and the next few days'. |
| POST | `/fund-schedules/{schedule_id}/post` | admin | Post one due occurrence with the real amount |
| POST | `/fund-schedules/{schedule_id}/skip` | admin | Skip one due occurrence |
| GET | `/fund-allocations` | accountant, admin | Allocations with totals per account |
| POST | `/fund-allocations` | admin | Create an allocation (optionally from several accounts) |
| PUT | `/fund-allocations/{allocation_id}` | admin | Edit name, main account, target |
| POST | `/fund-allocations/{allocation_id}/moves` | admin | Set money aside (+) or release it (−), per account |
| POST | `/fund-allocations/{allocation_id}/spend` | admin | Pay an expense out of the money set aside |
| POST | `/fund-allocations/{allocation_id}/close` | admin | Close; what is left goes back to the accounts |
| POST | `/fund-allocations/{allocation_id}/reopen` | admin | Open a closed allocation again, to set money aside or pay from it. |
| GET | `/fund-allocations/{allocation_id}/history` | accountant, admin | Everything put in, released and spent, newest first. |
| GET | `/branches/{branch_id}/pay/payouts` | accountant, admin | Who has been paid for a week |
| POST | `/branches/{branch_id}/pay/payouts` | admin | Pay weekly totals out of one account |
| GET | `/fund-dashboard` | accountant, admin | Money now and over a period (default: this month so far). |
