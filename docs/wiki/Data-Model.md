# Data model

All models are in `backend/app/models.py`. Conventions:

- Primary keys are UUIDs (`uuid4`).
- **Every table has `tenant_id`** (FK to `tenants`, `ON DELETE CASCADE`, indexed). Row-level
  security filters on it; see [[Multi-tenancy and Security]].
- Most tables have `created_at`, `updated_at` (`timestamptz`) and an `attributes` JSONB
  column for future fields (`TimestampMixin`).
- Enum-like columns are `String` plus a `CHECK ... IN (...)` constraint (`_enum_check`).
- Money is `Numeric(12, 2)`, pesos. Times are `timestamptz`; dates that mean "business
  day" are plain `date` (see [[Business Day]]).
- Things are switched off with `active = false` rather than deleted, because history
  points at them.

## Overview

```mermaid
erDiagram
    tenants ||--o{ branches : has
    tenants ||--o{ users : has
    tenants ||--o{ clients : has
    tenants ||--o{ services : has
    tenants ||--o{ bed_types : has
    tenants ||--o{ booking_channels : has
    branches ||--o{ rooms : has
    rooms ||--o{ beds : has
    bed_types ||--o{ beds : "type of"
    bed_types ||--o{ services : "needs"
    services ||--o{ service_variants : "options (length, price)"
    service_variants ||--o{ branch_service_prices : "per-branch price"
    branches ||--o{ therapists : employs
    therapists ||--o{ therapist_skills : has
    services ||--o{ therapist_skills : ""
    therapists ||--o{ shifts : works
    therapists ||--o{ therapist_attendance : "clocks in"
    branches ||--o{ bookings : at
    clients ||--o{ bookings : makes
    booking_channels ||--o{ bookings : via
    bookings ||--o{ booking_items : "one per guest"
    booking_items }o--|| therapists : ""
    booking_items }o--|| beds : ""
    booking_items }o--|| service_variants : ""
    bookings ||--o{ booking_events : history
    bookings ||--o{ payments : "paid by"
    payment_methods ||--o{ payments : ""
    fund_accounts ||--o| payment_methods : "linked"
    bookings ||--o| discount_redemptions : ""
    discount_codes ||--o{ discount_redemptions : ""
    branches ||--o{ fund_accounts : has
    fund_accounts ||--o{ fund_transactions : ledger
    fund_categories ||--o{ fund_transactions : ""
    fund_schedules ||--o{ fund_transactions : "posted from"
    fund_allocations ||--o{ fund_allocation_moves : ""
    fund_allocations ||--o{ fund_transactions : "spent from"
```

## Tenancy and staff

| Table | Purpose | Notable columns / rules |
| --- | --- | --- |
| `tenants` | A spa business | `slug` (sign-in "spa code", unique), `plan`, `active`, `default_timezone`, `currency` |
| `branches` | A location | `timezone` (default `Asia/Manila`), `opens_at`, `closes_at`, `day_starts_at` (0007), `active` |
| `users` | Staff accounts | unique (`tenant_id`, `email`); `role` in `front_desk`, `manager`, `admin`, `accountant`; Argon2 `password_hash` |
| `user_branches` | Branches a non-admin user may work in | admins can access every branch |

## Rooms, beds and services

| Table | Purpose | Notable columns / rules |
| --- | --- | --- |
| `bed_types` | Kind of station (massage bed, foot spa chair, tub) | unique name per tenant |
| `rooms` | Room in a branch | `room_type` in `single`, `couples`, `wet`; `linked_room_id` = the single room it can join into a couples room (both point at each other) |
| `beds` | A station in a room | `bed_type_id`, `label` |
| `services` | Menu item, spa-wide | `bed_type_id` it needs, `buffer_before_min` (0), `buffer_after_min` (20, cleanup), `guest_count` 1 or 2 (2 = couples), `category` |
| `service_variants` | Bookable option of a service | `label`, `duration_min`, `default_price`, `commission` (therapist pay, 0006) |
| `branch_service_prices` | Branch override | unique (`branch_id`, `service_variant_id`); `price` (null = default), `offered` (false hides it at that branch) |

## Therapists and time

| Table | Purpose | Notable columns / rules |
| --- | --- | --- |
| `therapists` | Works at one branch | `gender`, `employment_status`, `display_colour` |
| `therapist_skills` | Services a therapist can do | unique (`therapist_id`, `service_id`), optional `level` |
| `shifts` | Scheduled working time | `work_date`, `starts_at`, `ends_at` |
| `time_blocks` | Unavailable time for a therapist **or** a bed | break, leave, maintenance; `reason` |
| `therapist_attendance` | Clock in/out from the day board (0006) | at most one open row per therapist; `work_date` is the business date |

## Clients and bookings

| Table | Purpose | Notable columns / rules |
| --- | --- | --- |
| `clients` | Guest, shared across branches | `mobile` (indexed), `email`, `gender`, `notes`, `allergies` |
| `booking_channels` | Phone call, Email, Walk-in, ... | unique (`tenant_id`, `code`) |
| `bookings` | One reservation | `branch_id`, `client_id`, `channel_id`, `status`, `notes`, `created_by` |
| `booking_items` | One service for one guest | `therapist_id`, `bed_id`, `service_variant_id`, `starts_at`/`ends_at`, `blocked_from`/`blocked_until` (with buffers), generated `during tstzrange`, `price`, `status`, `therapist_requested`, `preferred_gender`, `guest_name`/`guest_client_id`, `commission` (copied at completion) |
| `booking_events` | Append-only history | `event_type` (e.g. `booking.checked_in`), `payload` JSONB, `user_id`, `occurred_at` |

`booking_items` constraints: `ends_at > starts_at`; buffers contain the service time;
`preferred_gender` is null, `female` or `male`; and two **exclusion constraints**
`no_overlap_therapist_id` and `no_overlap_bed_id` (`EXCLUDE USING gist (x WITH =, during
WITH &&) WHERE status IN (active statuses)`). See [[Bookings and Scheduling]].

Booking statuses: `booked`, `confirmed`, `checked_in`, `in_service`, `completed`,
`cancelled`, `no_show`. The first five are "active" and occupy the therapist and bed.

## Payments and discounts

| Table | Purpose | Notable columns / rules |
| --- | --- | --- |
| `payment_methods` | How guests pay at a branch (0004) | unique (`branch_id`, `name`); `kind` `cash`/`cashless`; `needs_reference`; `account_id` links to a fund account (0008) |
| `payments` | Money received for a booking | `amount`, `reference`, `status` `not_needed`/`pending`/`verified`/`flagged`, `recorded_by/at`, `checked_by/at`, `check_note` |
| `discount_codes` | Codes typed at check-out (0005) | unique (`tenant_id`, `code`); `kind` `percent`/`fixed`, `value`, `starts_on`/`ends_on`, `max_uses`, `once_per_client`, `branch_ids[]`, `service_ids[]` (empty = all) |
| `discount_redemptions` | A code used on a booking | unique `booking_id` (one code per booking); `amount` |

## Therapist pay

| Table | Purpose | Notable columns / rules |
| --- | --- | --- |
| `pay_settings` | Spa-wide pay rules (0006), one row per tenant | `daily_allowance`, `quota_basis` (pesos of sales or number of services), `quota_tiers` JSONB, `week_starts_on` |

## Accounting

| Table | Purpose | Notable columns / rules |
| --- | --- | --- |
| `fund_accounts` | Where money sits (0008) | per branch, unique (`branch_id`, `name`); `kind` `cash`/`bank`/`ewallet`/`petty_cash`; `opening_balance`, `opening_date`; `accepts_payments`, `needs_reference` |
| `fund_categories` | What money was for | unique name per tenant; `direction` in/out; `desk_can_use` |
| `fund_transactions` | The ledger: one movement in one account | `direction` `in`/`out`, `amount > 0`, `business_date`, `category_id`, `transfer_id` (pairs the two rows of a transfer), void fields; links: `schedule_id`+`due_date` (recurring, 0009), `allocation_id` (spent from an allocation), `therapist_id`+`pay_week_start` (salary payout) |
| `fund_schedules` | Recurring entry (0009) | `kind` `expense`/`income`/`transfer`/`allocation` (0010), `frequency` weekly/monthly, `weekday`, `day_of_month`, `starts_on`/`ends_on`, `skipped[]` dates |
| `fund_allocations` | Money set aside (0009) | `account_id` (main account), `target_amount`, `target_date`, `closed`; unique name per account |
| `fund_allocation_moves` | Money put aside (+) or released (−) | `amount <> 0`, `account_id` (0010), `schedule_id`+`due_date` when posted from a recurring entry |

Partial unique indexes stop double posting: `uq_fund_transactions_occurrence`
(one live entry per schedule, due date and account) and `uq_fund_transactions_payout`
(one live payout per therapist and pay week).

Business rules for these tables are on [[Accounting]].

## Attachments

| Table | Purpose | Notable columns / rules |
| --- | --- | --- |
| `attachments` | A photo or PDF on a payment or ledger entry (0012). The file is in storage, not the database | exactly one of `payment_id` / `fund_transaction_id`; `branch_id`; `object_key` (unique); `content_type`, `size_bytes > 0`, `filename`; `status` `uploading`/`ready`; `uploaded_by/at`; `replaces_id`; `removed_at/by`, `remove_note` |

See [[Attachments]].
