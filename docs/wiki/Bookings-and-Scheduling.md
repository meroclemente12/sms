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
  - **couple**: two guests side by side, two therapists, only in one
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
  `male`), a room (`room_id`: any free bed in it) or a bed. New Booking has a Room picker
  per guest (default "Any room"); for a couple it lists couples rooms and joined linked
  pairs. A chosen room overrides the single-room-first ordering, so a single guest can be
  put in a couples room on purpose.
- **Per-guest service and start time**: in a Multiple booking each guest after the first
  can have their own service (`variant_id` on the guest) and start later (`offset_min`,
  minutes after the booking's start, up to 12 h; the screen offers up to 3 h). A Couple
  (not a couples service) can mix services too (same bed type). Couple guests may also
  start at different times (dragged one by one on the board); both beds are then held
  from the first start to the last end plus cleanup (`hold_room`), so the room stays theirs.
  When moving, an empty `offset_min` keeps the guest's current offset; 0 means "starts
  with the booking". A couples service is never mixed. Each guest pays their own
  service's price (member price for the client who booked, as before). Two guests of the
  same group share a therapist or bed only if their times do not overlap.
  `plan_guests` turns wishes into one `GuestPlan` (option + window) per guest; `layout`
  reads them back from a booking so moves and clash fixes keep each guest's service,
  offset and extra time. Moving a mixed booking cannot set one length for everyone.
  Offline, mixed bookings cannot be made or moved (the offline scheduler books one
  service at one time); the desk is told to wait for the internet.
- Guests keep their order: `booking_items.position` (0 = the client who booked).
  Requests and responses list guests in that order.
- **Changing therapist or room at check-in**: "Check in" in the booking drawer first
  shows each guest's therapist and room. Changing them is a `reschedule` at the same start
  time (unchanged guests keep their bed). If the new therapist differs from a requested
  one, `therapist_requested` is cleared. "Change therapist or room" does the same without
  checking in, until the service starts.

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
(migrations 0001 and 0017):

```sql
-- beds: service time plus buffers (cleanup)
ALTER TABLE booking_items ADD COLUMN during tstzrange
  GENERATED ALWAYS AS (tstzrange(blocked_from, blocked_until, '[)')) STORED;
ALTER TABLE booking_items ADD CONSTRAINT no_overlap_bed_id
  EXCLUDE USING gist (bed_id WITH =, during WITH &&)
  WHERE (status IN ('booked','confirmed','checked_in','in_service','completed'));

-- therapists: service time only (0017)
ALTER TABLE booking_items ADD COLUMN serving tstzrange
  GENERATED ALWAYS AS (tstzrange(starts_at, ends_at, '[)')) STORED;
ALTER TABLE booking_items ADD CONSTRAINT no_overlap_therapist_id
  EXCLUDE USING gist (therapist_id WITH =, serving WITH &&)
  WHERE (status IN (...same...));
```

If two desks book the same therapist or bed at the same moment, one insert fails with an
`IntegrityError`, which `create_booking`/`reschedule` turn into `SlotTaken` and the API
into a conflict message ("That therapist or bed was just booked by someone else").
`btree_gist` is enabled by the migration.

Until 0017 the therapist guard used `during` (cleanup included) while the search did
not, so a back-to-back therapist could be offered and then refused. That is fixed.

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

## Booking window

Each branch has `book_ahead_days` (Setup → Branches, default 7). A booking, a slot search
or a move to another day must start on a business date from today up to today + that many
days (`scheduling.check_book_ahead`; 0 = today only). Bookings already further out are kept
and can still change time or therapist on their own day, or be brought nearer. The offline
scheduler applies the same rule (`checkBookAhead` in `frontend/src/offline/scheduler.ts`).

## Home service

A service flagged `services.home_service` is done at the client's place (Setup ›
Services › "Home service", with `travel_min`, default 60). Such a booking:

- holds a **therapist only**: `booking_items.bed_id` is empty, no room or cleanup;
- keeps the therapist away `travel_min` before and after. `booking_items.serving` (the
  therapist's busy range that the `no_overlap_therapist_id` exclusion constraint guards)
  is kept by the trigger `booking_item_serving` as
  `tstzrange(starts_at - travel, ends_at + travel)` (migration 0022; it used to be a
  generated column). The search (`free_therapists`) uses the same range both ways, so a
  spa booking can't land in a home visit's travel and vice versa;
- needs `bookings.address` (also saved to `clients.address` for next time) and may have
  `bookings.transport_fee`, added to the total, with no commission and not in weekly sales;
- can be one guest or Multiple (one therapist each), never Couple, never mixed with spa
  services, and never a walk-in. It can't be booked, moved or searched offline.

On New Booking, **Home service** is a fourth booking type beside Single, Couple and
Multiple (desk only, not a stored type). Choosing it lists only services flagged
`home_service` (one-guest services), with a Guests count of 1 to 12; it is saved as
`single` (1 guest) or `group` (2+). The other types list only spa services. It is hidden
on Walk-in and when the branch offers no home service.

The board shows travel as dashed bands before and after the block (Therapists view).

## Reservations without a service (time slot only)

Some callers only want to hold a time. Every tenant has one hidden service flagged
`services.placeholder = true`, named "Service to be chosen", with 60, 90 and 120 min
options at ₱0 (migration 0020; `scheduling.ensure_placeholder()` recreates it for new
tenants when beds or prices are first set up). The desk books it like any service from
the "Not decided yet" group on New Booking (not for walk-ins). It holds a therapist and a
bed; the skill check is skipped, so any therapist can be held.

- Setup screens, discount codes and therapist skills never list it (`realServices()`).
- Check-in is refused while any guest still has it (`SERVICE_NEEDED`, HTTP 409). The
  check-in panel asks for a service per guest and reschedules at the same start time
  with the chosen service, so the price, length and therapist skill are checked then.
  If the real service is longer and the time is free the booking just grows; otherwise
  the desk gets the usual "taken" message and must pick another therapist, room or time.
- Reschedule history (`booking.rescheduled`) records each guest's `variants` so the
  drawer can show "Changed service to Hilot · 90 min".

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
