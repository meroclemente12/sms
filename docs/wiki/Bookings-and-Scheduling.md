# Bookings and scheduling

Code: `backend/app/scheduling.py` (availability engine, create, reschedule),
`backend/app/lifecycle.py` (statuses), `backend/app/api/bookings.py` (HTTP).

## Concepts

- A **booking** belongs to a branch, a client and a booking channel.
- A booking has one **booking item per guest**: service variant, therapist, bed, start and
  end, price and status.
- A **service** needs a bed type and has buffers: `buffer_before_min` (default 0) and
  `buffer_after_min` (default 20, bed cleanup). An item's `blocked_from`/`blocked_until`
  is the service time widened by the buffers.
- Every booking has a **type** (`bookings.booking_type`, chosen on New Booking):
  - **single**: one guest;
  - **couple**: two guests side by side, two therapists, same start and end, only in one
    couples room or a linked room pair joined into one (never two unrelated rooms; the
    server refuses it). Works with any service: on a one-guest service each guest pays
    the menu price; a **couples service** (`guest_count = 2`) is always a couple and its
    menu price covers both (split across the two items, odd centavo to the first guest);
  - **group** ("Multiple" on screen): 2 to 12 guests (`MAX_GROUP`) on a one-guest
    service, all starting together, each with their own therapist and bed in any rooms,
    each charged the menu price.
  Left out (older clients), the type follows the guests and service. A moved booking
  keeps its type rules.
- Each guest may carry a **wish**: a specific therapist, a preferred gender (`female` or
  `male`) or a bed.

## Hard rules of the availability engine

For a time window, a therapist is free when they are:

1. active and at this branch;
2. skilled in the service (`therapist_skills`);
3. on duty: their shift covers the whole service time (buffers excluded, cleanup is bed
   work). **For today, being clocked in on the day board replaces the shift** (see
   [[Therapist Pay]]);
4. not booked on another active item overlapping the service time;
5. not covered by a time block.

A bed is free when it is active, in an active room of the branch, of the service's bed
type, and not booked or blocked during the window **including buffers**.

Ordering ("best first"):

- Therapists: least busy that day first (count of active items), then by name, so work
  spreads evenly.
- Beds: single-guest services prefer plain single rooms, then linked rooms (one whose
  partner is already in use first), and couples rooms last, keeping couples space free.
- **Linked rooms** (`rooms.linked_room_id`, set in Setup under "Can join with"): two
  single rooms that can be joined into one couples room. At any time the pair is two
  singles or one couples room, never both: a couples booking across the pair holds every
  bed in both rooms (cleanup included), and anything booked in either room keeps the pair
  from being joined. Couples searches use a real couples room first, then a free linked
  pair. `check_linked_rooms` re-checks after every insert or move under a per-pair
  advisory lock, so two desks racing for the pair get `SlotTaken` (409). The offline
  scheduler applies the same rules, and offline clashes explain a joined pair.

Main functions:

| Function | Use |
| --- | --- |
| `find_pairs` | Valid (therapist, bed) pairs for one guest at one start time |
| `find_couples` | Two therapists + two beds in one couples room, or in a free linked room pair (couple bookings, any service) |
| `find_group` | One pair per guest for a group, all starting together |
| `pick_pairs` | Best pair per guest honouring wishes; `prefer` keeps a moved booking on its current therapist/bed when still free |
| `find_slots` | Start times from `after` (rounded up to `SLOT_STEP_MIN`, 15 min) whose service ends by closing, each with its pairs, earliest first |
| `create_booking` | Inserts a booking and its items atomically |
| `reschedule` | Moves all guests of a booking together to a new time, therapist, bed or length |
| `without_booking` | Context in which a booking's own slots count as free (used while moving it) |

The free-time search covers one **business day** from opening until closing, which may be
after midnight (see [[Business Day]]).

## The double-booking guard

The engine's checks are only a search. The real guarantee is in the database
(migration 0001):

```sql
ALTER TABLE booking_items ADD COLUMN during tstzrange
  GENERATED ALWAYS AS (tstzrange(blocked_from, blocked_until, '[)')) STORED;

ALTER TABLE booking_items ADD CONSTRAINT no_overlap_therapist_id
  EXCLUDE USING gist (therapist_id WITH =, during WITH &&)
  WHERE (status IN ('booked','confirmed','checked_in','in_service','completed'));
-- and the same for bed_id
```

If two desks book the same therapist or bed at the same moment, one insert fails with an
`IntegrityError`, which `create_booking`/`reschedule` turn into `SlotTaken` and the API
into a conflict message ("That therapist or bed was just booked by someone else").
`btree_gist` is enabled by the migration.

### Known issue

The therapist constraint uses `during`, which includes the bed cleanup buffer, while the
search checks therapists against service time only. So the search can offer a
therapist back to back (for example 10:00 right after a 9:00-10:00 service), and the
insert is then refused. Fixing it needs a migration (a separate therapist range without
buffers).

## Status lifecycle

```mermaid
stateDiagram-v2
    [*] --> booked
    booked --> confirmed
    booked --> checked_in
    booked --> cancelled
    booked --> no_show
    confirmed --> checked_in
    confirmed --> cancelled
    confirmed --> no_show
    checked_in --> in_service
    checked_in --> cancelled
    in_service --> completed
    completed --> [*]
    cancelled --> [*]
    no_show --> [*]
```

`lifecycle.transition()` moves the booking **and all its items** together, writes a
`booking_events` row (`booking.<status>`, with `from`/`to` and any note such as a cancel
reason or the amount paid), and on `completed` copies each item's commission from its
service variant (`pay.fix_commission`). Any other move raises `InvalidTransition` (HTTP
409). Cancelled and no-show items stop counting in the exclusion constraints, freeing
the slot.

Check-out is `POST /bookings/{id}/status/completed` with the payment lines in the body
(see [[Payments and Discounts]]). Walk-ins are booked from now and checked in at once.

## Day board

`GET /branches/{id}/board?date=YYYY-MM-DD` returns everything the board draws for one
business day: therapists with shifts and clock-in state, beds, time blocks, and the
day's items with client, service and payment state. The web app refreshes it every 20
seconds (there is no push channel yet).

## Endpoints

| Method and path | Role | What |
| --- | --- | --- |
| `GET /branches/{id}/availability` | any | Pairs for one guest at `starts_at` (`variant_id`, optional `therapist_id`, `gender`) |
| `POST /branches/{id}/slots` | any | Free start times for `variant_id`, `guests` (wishes), `date` or `after`, `exclude_booking_id`, `limit` |
| `POST /bookings` | desk | Create a booking |
| `GET /bookings/{id}` | any | Booking with items, payments, discount and history |
| `PATCH /bookings/{id}` | desk | Edit notes, channel, client |
| `POST /bookings/{id}/reschedule` | desk | New time, therapist, bed or length |
| `POST /bookings/{id}/status/{to}` | desk | Status change (cancel/no-show reason, payments on completion) |
| `GET /branches/{id}/board` | any | Day board data |

"desk" = front desk, manager or admin; see [[Multi-tenancy and Security]].
