# Add-ons

Code: `backend/app/addons.py` (rules), `backend/app/api/addons.py` (API),
`frontend/src/pages/setup/AddonsPage.tsx` (Setup → Add-ons), `NewBooking.tsx` and
`BookingDrawer.tsx` (desk). Migration 0019.

An add-on is an extra on one guest's service, such as Ventosa 30 min. The guest can have
as many as they like (the same one twice too).

## Rules (confirmed with the owner, Dec 2026)

- The **same therapist** does it **right after the service**, so the guest's item gets
  longer: `ends_at` and the bed's `blocked_until` (cleanup) move later by its minutes.
  The database guards then cover the extra time; an add-on that runs into the
  therapist's or bed's next booking (or a time block) is refused with a message to move
  that booking first.
- Each add-on has its own **commission** (Setup), paid each time. Its **price counts in
  the therapist's weekly sales** for bonus levels (`app/pay.py`).
- One price per add-on, with an optional **branch price** or "not offered" per branch
  (`branch_addon_prices`). **No member price**, and **discount codes do not apply** to
  add-ons (the discount is worked out on item prices only).
- Added when booking, at check-in or during the service, until check-out (statuses
  booked, confirmed, checked in, in service).

## Data

| Table | What |
| --- | --- |
| `addons` | name, description, `duration_min`, `price`, `commission`, `sort_order`, `active` |
| `branch_addon_prices` | `branch_id`, `addon_id`, `price` (empty = default), `offered` |
| `booking_item_addons` | `booking_item_id`, `addon_id`, and copies of name, minutes, price and commission taken when added, so a later change in Setup does not rewrite the bill or past pay |

A booking's `subtotal`/`total` include add-on prices. Moving a booking keeps each
guest's add-on time (`layout` reads it back as `extra_min`).

## API

| Endpoint | Who | What |
| --- | --- | --- |
| `GET /addons` | staff | All add-ons |
| `POST /addons`, `PUT /addons/{id}` | admin | Create, edit, switch off |
| `GET /branches/{id}/addons` | staff | Add-ons with this branch's price and offered flag |
| `PUT /branches/{id}/addons/{addon_id}` | manager | Branch price / offered |
| `POST /bookings` guests[].`addon_ids` | desk | Book with add-ons |
| `POST /bookings/{id}/items/{item_id}/addons` | desk | Add one to a guest |
| `DELETE /bookings/{id}/addons/{line_id}` | desk | Take one off |
| `POST /branches/{id}/slots` guests[].`extra_min` | staff | Search with add-on time |

History events: `addon.added`, `addon.removed`.

## Offline

Add-ons need the internet: bookings with add-ons are not made or moved offline (see
`frontend/src/offline/mixed.ts`).
