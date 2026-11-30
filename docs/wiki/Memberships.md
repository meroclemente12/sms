# Memberships

Members pay a service's **member price**. The front desk sells (and renews) memberships
from a client's page; the sale is paid like a check-out and its payments go through the
accountant's check and into the accounts like any other sale.

## Data (migration 0015)

| Where | What |
| --- | --- |
| `clients.membership_no` | Number on the member's card; unique per spa (case-insensitive). Set = enrolled. |
| `clients.member_until` | Last day the membership is good for. Empty = no end date (cards from before the system). |
| `service_variants.member_price` | Member price of an option. Empty = members pay the normal price. |
| `branch_service_prices.member_price` | A branch's own member price. Empty = the option's. |
| `booking_items.at_member_price` | The guest was charged the member price. |
| `branches.membership_fee` | What a membership costs at the branch. Empty = not sold there. |
| `membership_sales` | One row per sale or renewal: number, fee, start, end, who sold it. |
| `payments.membership_sale_id` | A payment for a membership sale. Exactly one of `booking_id` / `membership_sale_id` is set. |

## Rules

- A client is a member on a day when they have a number and `member_until` is empty or on/after that day.
- A membership is good for **12 months** (`app.memberships.MEMBERSHIP_MONTHS`). Renewing
  while still a member adds 12 months after the current end date.
- New members get the next all-digit number (`00001`, `00002`...) unless the desk types the card's number.
- The payments must add up to the branch's fee exactly. Selling needs the desk to be online.
- Pricing (`app.scheduling.guest_charges`): a couples service's price is for the pair, so
  it is the member price when the client who booked is a member. Otherwise each guest is
  priced alone: a named guest client who is a member gets it; the first unnamed guest is
  the client who booked; other unnamed guests pay the normal price.
- Prices are fixed when booked. They are worked out again when the booking's client
  changes, when a membership is sold or edited (the client's bookings not yet checked
  out), and when the service length changes.
- Discount codes still apply on top of the member price. Therapist sales (for the weekly
  bonus) count the price charged, so a member's visit counts at the member price.
- A manager can enter or fix a client's number and end date by hand (`PUT /clients/{id}/membership`).

## API

- `GET/PUT /branches/{id}/membership`: fee (manager to change), months, next number.
- `POST /clients/{id}/memberships`: sell or renew (`payments`, optional `membership_no`).
- `GET /clients/{id}/memberships`: sales with their payments.
- `PUT /clients/{id}/membership`: manager sets number / end date.
