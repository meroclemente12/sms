# Therapist pay

Code: `backend/app/pay.py`, `backend/app/api/pay.py`. Migration 0006 (PR #36/#37).
Payouts from an account are in [[Accounting]].

A therapist's week = **commission + daily allowance + quota bonus**.

## Commission

Each service variant has a `commission` amount, set by length in Setup > Services and
prices. New variants get Banahaw's default by length (`DEFAULT_COMMISSION_BY_MINUTES`):

| Minutes | 60 | 75 | 90 | 100 | 130 | 165 | 180 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Commission (₱) | 120 | 140 | 192 | 224 | 272 | 296 | 368 |

Other lengths default to 0 and must be set by hand. When a booking is **completed** the
commission is copied onto each `booking_items.commission` (`fix_commission`), so later
menu changes do not alter past pay.

## Clock in / out and allowance

The front desk clocks therapists in and out from the day board
(`POST /therapists/{id}/clock-in`, `/clock-out`). Rows go to `therapist_attendance`
with the business `work_date`; at most one open row per therapist.

- **Today, only clocked-in therapists can be booked** (booking panel, walk-ins, drag to
  move, auto-pick). Other days still use shifts.
- Each business day with at least one clock-in earns the daily allowance
  (`pay_settings.daily_allowance`, default ₱250).

## Weekly quota bonus

`pay_settings.quota_tiers` is a list of `{"threshold": n, "min_days": d, "bonus": amount}`.
`quota_basis` decides what `threshold` counts:

- pesos of completed services at **menu price, before discounts** (the therapist's
  commission is not added), or
- the number of completed services.

A therapist earns the bonus of the **best tier reached** (enough sales and at least
`min_days` days clocked in). Tiers are not added up. Banahaw's first tier: 6+ days and
₱25,000 sales gives ₱200.

`week_starts_on` (0 = Monday) sets the pay week.

## Endpoints

| Method and path | Role | What |
| --- | --- | --- |
| `POST /therapists/{id}/clock-in`, `/clock-out` | desk | Clock in/out |
| `GET /pay-settings` | manager, accountant, admin | Pay rules |
| `PUT /pay-settings` | admin | Change pay rules |
| `GET /branches/{id}/pay?week=` (any day in the week) | manager, accountant, admin | One week per therapist: per-day services, commission, allowance, sales, bonus, total (`week_pay`). The web app downloads it as CSV |
| `GET /branches/{id}/pay/payouts`, `POST` | accountant (read), admin | Weekly payouts, see [[Accounting]] |
