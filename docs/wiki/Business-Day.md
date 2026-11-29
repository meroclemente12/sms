# Business day

Code: `backend/app/business_day.py`. Added in migration 0007 (PR #39).

Some branches open past midnight (for example 1 PM to 1 AM). A sale at 12:30 AM belongs
to the day the branch opened, not the calendar date. Each branch has
**`day_starts_at`**, a time during its closed hours. Everything from that time until the
same time the next morning is one **business date**, named after the opening day.

For a branch that closes before midnight, the business date equals the calendar date.

| Function | Returns |
| --- | --- |
| `business_date(branch, moment)` | The business date a `timestamptz` belongs to at the branch (converted to `branch.timezone`, minus `day_starts_at`) |
| `day_bounds(branch, day)` | `[start, end)` of one business day: `day_starts_at` until the same time the next day |
| `days_bounds(branch, first, last)` | `[start, end)` covering several business days |
| `opening_hours(branch, day)` | When the branch opens and closes on that business day (closing may be after midnight) |
| `fits_closed_hours(day_start, opens, closes)` | Validation: `day_starts_at` must be between closing and the next opening (ends allowed) |
| `suggest_day_start(opens, closes)` | 6 AM if the branch is closed then, otherwise the middle of the closed hours (rounded to 15 min) |
| `is_open_all_day(opens, closes)` | `opens == closes` means open 24 hours; then `day_starts_at` must equal opening |

Default `day_starts_at` is 6:00 AM. The migration filled it in for existing branches.

## Where business dates are used

- Day board and free-time search (one business day, opening to closing).
- Payments list and the accountant's queue (date filters).
- Therapist pay: which day a service and a clock-in count for (`pay.branch_today`).
- Accounting: `fund_transactions.business_date`, account statements, the dashboard and
  "today only" petty cash rules.
- The signed-in user's branches (`/auth/me`) include `day_starts_at`, so the web app can work out "today"
  the same way (`businessToday` / `businessDayOf` in `frontend/src/time.ts`).

When you add a date filter or a "today" rule, use these helpers, never the calendar date
of `now()`.
