# Accounting

Code: `backend/app/funds.py` + `backend/app/api/funds.py` (accounts, ledger, petty cash,
transfers) and `backend/app/fund_plans.py` + `backend/app/api/fund_plans.py` (recurring,
allocations, payouts, dashboard). Migrations 0008, 0009, 0010 (PRs #40 to #43).

## Accounts

A **fund account** (`fund_accounts`) is a place money sits: a branch's cash drawer,
petty cash, a bank account, an e-wallet (GCash, Maya). Kinds: `cash`, `bank`, `ewallet`,
`petty_cash`.

- **Every account belongs to one branch.** The same bank account used by two branches is
  set up twice. An account cannot move to another branch.
- A new branch gets default accounts (cash drawer, GCash, BPI, petty cash) via
  `add_default_accounts`. Migration 0008 created one account per existing payment
  method, plus Petty cash per branch.
- `accepts_payments` makes the account a payment method at its branch
  (`sync_methods` creates or renames the linked `payment_methods` row and switches it off
  when the account stops accepting payments). Setup > Accounts (admin) is where payment
  methods are now managed.
- `opening_balance` is what the account held at the start of `opening_date` (a business
  date). Nothing before that date counts, and entries cannot be dated before it. **Enter
  real opening balances in Setup before trusting balances.**

## Balance

```
balance   = opening_balance
          + guest payments into the account (payments via a method linked to it, from opening_date)
          + ledger money in − ledger money out (non-voided fund_transactions)
allocated = money set aside in this account by open allocations
available = balance − allocated
```

Guest payments are **read live from `payments`**, never copied, so a corrected payment
is always right. Unverified cashless payments (pending or flagged) are included in the
balance and also reported separately as `unverified`.

## The ledger

`fund_transactions` holds every hand-logged movement: one row = one direction (`in` /
`out`), amount > 0, in one account, on a `business_date`, with a category and
description.

- **Transfer** (petty cash refill, cash deposited at the bank): two rows sharing a
  `transfer_id`, out of one account and into the other.
- **Void**: nothing is deleted. A mistake is voided with a reason (both halves of a
  transfer together) and stops counting, but stays in the history.
- **Categories** (`fund_categories`): Laundry, Electricity, Salaries, Other income... Each
  has a direction and `desk_can_use`. A spa gets the usual set the first time it opens
  accounting (`ensure_categories`).
- **Statement** (`entries`): ledger rows plus guest payments for a set of accounts and
  business days, oldest first, voided rows included and marked.

### Who can do what

| Role | Accounting |
| --- | --- |
| Admin | Set up accounts and categories; see everything; record any money in or out; transfer; void |
| Accountant | See every account, entry, recurring item, allocation and the dashboard. **Records nothing** |
| Manager, front desk | **Petty cash only**, at their branches: log money out, dated today, in a desk category, with a note; void their own entry the same day |

## Recurring entries

`fund_schedules`: rent, electricity, the weekly petty cash refill, a monthly set-aside.

- `kind`: `expense`, `income`, `transfer` (`account_id` → `to_account_id`) or
  `allocation` (sets money aside, migration 0010).
- `frequency` `weekly` (`weekday` 0 to 6) or `monthly` (`day_of_month` 1 to 31; short
  months use their last day), from `starts_on` to optional `ends_on`.
- **Nothing posts by itself.** Each occurrence shows as **Due** on its date (overdue
  included) until an admin **posts** it with the real amount or **skips** it (the date
  goes into `skipped`).
- Posting creates a ledger entry with `schedule_id` + `due_date`; for kind `allocation`
  it creates an allocation move instead. A partial unique index allows only one live
  entry per occurrence and account.
- Nothing is due for an allocation schedule while its allocation is closed.

## Allocations (money set aside)

`fund_allocations` earmark money for a future cost (bed maintenance, the Christmas
party). **The money stays in the accounts it came from**; it just stops being
"available".

- One allocation can hold money from **several accounts** (0010). `account_id` is the
  main account, the default for new money and spending.
- `fund_allocation_moves`: + sets money aside in an account, − releases it back.
  You can only set aside up to the account's available amount, never in petty cash.
- **Spend**: pays for something from the money set aside. It is an `out` ledger entry
  with `allocation_id` from one of the accounts holding it, and it lowers what is set
  aside there.
- Set aside in an account = its moves − what was spent from it.
- **Close**: whatever is left is released back to each account. **Reopen** opens it again;
  the released money stays free until set aside again.
- Optional `target_amount` and `target_date` show progress.

## Salary payouts

`POST /branches/{id}/pay/payouts` (admin) pays each therapist's weekly total from
[[Therapist Pay]] (commission + allowance + bonus) out of one account at that branch:
one `out` entry per therapist in the "Salaries" category, with `therapist_id` +
`pay_week_start`. Therapists already paid for that week are skipped; a unique index
stops paying twice. Void the entry to redo it.

## Dashboard

`GET /fund-dashboard?branch_id=&date_from=&date_to=` (accountant, admin). Default period
is this month so far. Returns:

- now: total balance, allocated, available, unverified, and each account's balance,
  allocated and available;
- for the period: sales, other income, expenses, net, money in/out per day, expenses by
  category;
- recurring: overdue count and amount, due in the next 7 days;
- open allocations with progress.

## Endpoints

| Method and path | Role |
| --- | --- |
| `GET /accounts` | any (desk roles see only their petty cash) |
| `POST /accounts`, `PUT /accounts/{id}` | admin |
| `GET /fund-categories` | any |
| `POST /fund-categories`, `PUT /fund-categories/{id}` | admin |
| `GET /fund-entries` | any (filtered by role) |
| `POST /fund-transactions` | admin; desk/manager for petty cash out |
| `POST /fund-transfers` | admin |
| `POST /fund-transactions/{id}/void` | admin; desk/manager for their own petty cash entry today |
| `GET /fund-schedules`, `GET /fund-due` | accountant, admin |
| `POST /fund-schedules`, `PUT /fund-schedules/{id}`, `POST .../{id}/post`, `POST .../{id}/skip` | admin |
| `GET /fund-allocations`, `GET /fund-allocations/{id}/history` | accountant, admin |
| `POST /fund-allocations`, `PUT /fund-allocations/{id}`, `POST .../{id}/moves`, `.../spend`, `.../close`, `.../reopen` | admin |
| `GET /branches/{id}/pay/payouts` | accountant, admin |
| `POST /branches/{id}/pay/payouts` | admin |
| `GET /fund-dashboard` | accountant, admin |
