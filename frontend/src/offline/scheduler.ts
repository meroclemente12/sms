// Free times offline: the same rules the server uses (backend/app/scheduling.py), run on
// the offline pack and the bookings saved on this computer. The server checks every
// offline booking again when it syncs, so a clash with a change made elsewhere is caught.

import type { Board, BoardItem, BookingType, GuestWish, PairRef, Service, Slot, Therapist } from '../api'
import { addDays, businessDayOf, businessToday, minutesOf, zonedIso } from '../time'
import type { OfflinePack, PackBed } from './types'
import { ACTIVE } from './types'

export class NotAvailable extends Error {}

const MIN = 60_000
const STEP_MIN = 15
const MAX_GROUP = 12

interface Window {
  start: number
  end: number
  blockedFrom: number
  blockedUntil: number
}

/** Everything a search needs: the pack, and the boards of the days around it. */
export interface Ctx {
  pack: OfflinePack
  boards: Map<string, Board>
  excludeBookingId?: string | null
}

/** The booking window (app.scheduling.check_book_ahead): from today up to the branch's
 * days ahead. `fromDay`: the day a booking being moved is on now; it may stay there. */
export function checkBookAhead(pack: OfflinePack, day: string, fromDay?: string | null): void {
  if (fromDay && day === fromDay) return
  const { timezone, day_starts_at } = pack.branch
  const n = pack.branch.book_ahead_days ?? 7
  const last = addDays(businessToday(timezone, day_starts_at), n)
  if (day > last) {
    const ahead = n === 0 ? 'today only' : `up to ${n} day${n === 1 ? '' : 's'} ahead`
    throw new NotAvailable(`Bookings can be made ${ahead}: the last day is ${last}`)
  }
}

function gap(a: string, b: string): number {
  return (((minutesOf(b) - minutesOf(a)) % 1440) + 1440) % 1440
}

/** When the branch opens and closes on a business day (closing may be after midnight). */
export function openingHours(pack: OfflinePack, day: string): [number, number] {
  const { timezone, opens_at, closes_at, day_starts_at } = pack.branch
  const begin = Date.parse(zonedIso(day, day_starts_at.slice(0, 5), timezone))
  const opens = begin + gap(day_starts_at, opens_at) * MIN
  const length = gap(opens_at, closes_at) || 1440
  return [opens, opens + length * MIN]
}

export function variantOf(pack: OfflinePack, variantId: string) {
  for (const s of pack.services) {
    const v = s.variants.find((x) => x.id === variantId)
    if (v) return { service: s, variant: v }
  }
  return null
}

function windowFor(service: Service, duration: number, start: number): Window {
  const end = start + duration * MIN
  return {
    start,
    end,
    blockedFrom: start - service.buffer_before_min * MIN,
    blockedUntil: end + service.buffer_after_min * MIN,
  }
}

const overlaps = (a0: number, a1: number, b0: number, b1: number) => a0 < b1 && a1 > b0

function dayOf(ctx: Ctx, t: number): string {
  const { timezone, day_starts_at } = ctx.pack.branch
  return businessDayOf(new Date(t).toISOString(), timezone, day_starts_at)
}

/** Booking items and blocks near a moment (its business day and the days either side). */
function near(ctx: Ctx, t: number) {
  const day = dayOf(ctx, t)
  const seen = new Set<string>()
  const items = []
  const blocks = []
  for (const d of [addDays(day, -1), day, addDays(day, 1)]) {
    const b = ctx.boards.get(d)
    if (!b) continue
    for (const it of b.items) {
      if (seen.has(it.id) || !ACTIVE.has(it.status) || it.booking_id === ctx.excludeBookingId) continue
      seen.add(it.id)
      items.push(it)
    }
    for (const bl of b.blocks) {
      if (seen.has(bl.id)) continue
      seen.add(bl.id)
      blocks.push(bl)
    }
  }
  return { items, blocks, board: ctx.boards.get(day) }
}

function freeTherapists(ctx: Ctx, service: Service, w: Window, therapistId?: string | null, gender?: string | null): Therapist[] {
  const { items, blocks, board } = near(ctx, w.start)
  const { timezone, day_starts_at } = ctx.pack.branch
  const today = dayOf(ctx, w.start) === businessToday(timezone, day_starts_at)
  const onBoard = new Map((board?.therapists ?? []).map((t) => [t.id, t]))
  const load = (id: string) => items.filter((it) => it.therapist_id === id && Math.abs(Date.parse(it.starts_at) - w.start) < 24 * 60 * MIN).length
  return ctx.pack.therapists
    .filter((t) => {
      if (!t.active || (!service.placeholder && !t.skill_service_ids.includes(service.id))) return false
      if (therapistId && t.id !== therapistId) return false
      if (gender && t.gender !== gender) return false
      const bt = onBoard.get(t.id)
      if (!bt) return false
      const onDuty = today
        ? Boolean(bt.clocked_in_at)
        : bt.shifts.some((s) => Date.parse(s.starts_at) <= w.start && Date.parse(s.ends_at) >= w.end)
      if (!onDuty) return false
      // A home service keeps the therapist away for the travel there and back too.
      const away = (it: BoardItem) => (it.travel_min ?? 0) * 60000
      if (items.some((it) => it.therapist_id === t.id && overlaps(Date.parse(it.starts_at) - away(it), Date.parse(it.ends_at) + away(it), w.start, w.end)))
        return false
      if (blocks.some((bl) => bl.therapist_id === t.id && overlaps(Date.parse(bl.starts_at), Date.parse(bl.ends_at), w.start, w.end))) return false
      return true
    })
    .sort((a, b) => load(a.id) - load(b.id) || a.name.localeCompare(b.name))
}

/** Items holding a room during the window (cleanup included), by room. */
function roomUse(ctx: Ctx, w: Window) {
  const { items } = near(ctx, w.start)
  const roomOf = new Map(ctx.pack.beds.map((b) => [b.id, b.room_id]))
  const busy = new Set<string>()
  const joined = new Set<string>() // rooms with a couple booking in them
  for (const it of items) {
    if (!overlaps(Date.parse(it.blocked_from), Date.parse(it.blocked_until), w.blockedFrom, w.blockedUntil)) continue
    if (!it.bed_id) continue // a home service holds no room
    const room = roomOf.get(it.bed_id)
    if (!room) continue
    busy.add(room)
    if (it.couples) joined.add(room)
  }
  return { busy, joined }
}

/** Single-guest order: plain single rooms, then a linked room whose partner is in use, then
 *  a linked room whose partner is free, couples rooms last (as the server does). */
function singleOrder(ctx: Ctx, beds: PackBed[], w: Window): PackBed[] {
  const { busy } = roomUse(ctx, w)
  const rank = (b: PackBed) => (b.room_type === 'couples' ? 3 : !b.linked_room_id ? 0 : busy.has(b.linked_room_id) ? 1 : 2)
  return [...beds].sort((a, b) => rank(a) - rank(b))
}

function freeBeds(ctx: Ctx, service: Service, w: Window, roomType?: string): PackBed[] {
  const { items, blocks } = near(ctx, w.start)
  const { joined } = roomUse(ctx, w)
  return ctx.pack.beds
    .filter(
      (b) =>
        b.bed_type_id === service.bed_type_id &&
        (!roomType || b.room_type === roomType) &&
        // Two linked rooms joined for a couple booking are one room until it ends.
        !(b.linked_room_id && (joined.has(b.room_id) || joined.has(b.linked_room_id))) &&
        !items.some((it) => it.bed_id === b.id && overlaps(Date.parse(it.blocked_from), Date.parse(it.blocked_until), w.blockedFrom, w.blockedUntil)) &&
        !blocks.some((bl) => bl.bed_id === b.id && overlaps(Date.parse(bl.starts_at), Date.parse(bl.ends_at), w.blockedFrom, w.blockedUntil)),
    )
    .sort((a, b) => a.room_name.localeCompare(b.room_name) || a.label.localeCompare(b.label))
}

function pair(t: Therapist, b: PackBed): PairRef {
  return { therapist_id: t.id, bed_id: b.id, room_id: b.room_id }
}

function lookup(ctx: Ctx, variantId: string) {
  const found = variantOf(ctx.pack, variantId)
  if (!found || !found.variant.active) throw new NotAvailable('Unknown service')
  return found
}

/** The bed is the one the desk asked for (if any) and in the room it asked for (if any). */
function fits(wish: GuestWish, bed: { id?: string; bed_id?: string; room_id: string }): boolean {
  const id = bed.bed_id ?? bed.id
  return (!wish.bed_id || id === wish.bed_id) && (!wish.room_id || bed.room_id === wish.room_id)
}

function findPairs(ctx: Ctx, variantId: string, start: number, wish: GuestWish): PairRef[] {
  const { service, variant } = lookup(ctx, variantId)
  const w = windowFor(service, variant.duration_min, start)
  const therapists = freeTherapists(ctx, service, w, wish.therapist_id, wish.preferred_gender)
  // Single-guest services keep couples space free when a single room will do.
  const beds = singleOrder(ctx, freeBeds(ctx, service, w), w)
  return therapists.flatMap((t) => beds.map((b) => pair(t, b)))
}

/** Where a couple can lie side by side, best first: two free beds in one couples room, else
 *  one bed in each room of a linked pair that can be joined (nothing booked in either). */
function coupleSpaces(ctx: Ctx, service: Service, w: Window): [PackBed, PackBed][] {
  const byRoom = new Map<string, PackBed[]>()
  for (const b of freeBeds(ctx, service, w)) byRoom.set(b.room_id, [...(byRoom.get(b.room_id) ?? []), b])
  const out: [PackBed, PackBed][] = []
  for (const beds of byRoom.values()) {
    if (beds[0].room_type !== 'couples') continue
    for (let i = 0; i < beds.length; i++) for (let j = i + 1; j < beds.length; j++) out.push([beds[i], beds[j]])
  }
  const { busy } = roomUse(ctx, w)
  const seen = new Set<string>()
  for (const [room, beds] of [...byRoom.entries()].sort((a, b) => a[1][0].room_name.localeCompare(b[1][0].room_name))) {
    const partner = beds[0].linked_room_id
    if (!partner || seen.has(room) || !byRoom.has(partner)) continue
    seen.add(room).add(partner)
    if (busy.has(room) || busy.has(partner)) continue
    for (const a of beds) for (const b of byRoom.get(partner)!) out.push([a, b])
  }
  return out
}

/** Two therapists and two beds side by side (any service), as the server's find_couples. */
function findCouples(ctx: Ctx, variantId: string, start: number, wishes: GuestWish[], prefer?: PairRef[]): PairRef[] {
  const { service, variant } = lookup(ctx, variantId)
  const w = windowFor(service, variant.duration_min, start)
  const [b0, b1] = [wishes[0].bed_id ?? null, wishes[1].bed_id ?? null]
  const [r0, r1] = [wishes[0].room_id ?? null, wishes[1].room_id ?? null]
  const spaces: [PackBed, PackBed][] = []
  for (const [a, b] of coupleSpaces(ctx, service, w)) {
    for (const [first, second] of [[a, b], [b, a]] as [PackBed, PackBed][]) {
      if ((b0 && first.id !== b0) || (b1 && second.id !== b1)) continue
      if ((r0 && first.room_id !== r0) || (r1 && second.room_id !== r1)) continue
      spaces.push([first, second])
      if (!b0 && !b1 && !r0 && !r1) break
    }
  }
  if (spaces.length === 0) {
    if (b0 || b1) throw new NotAvailable('Those beds are not a free couples room at that time')
    if (r0 || r1) throw new NotAvailable('That room is not free for a couple at that time')
    throw new NotAvailable('No couple-compatible room free at that time')
  }
  if (prefer) {
    const mine = new Set(prefer.map((p) => p.bed_id))
    spaces.sort((x, y) => y.filter((b) => mine.has(b.id)).length - x.filter((b) => mine.has(b.id)).length)
  }
  const [bed0, bed1] = spaces[0]
  const first = freeTherapists(ctx, service, w, wishes[0].therapist_id, wishes[0].preferred_gender)
  const second = freeTherapists(ctx, service, w, wishes[1].therapist_id, wishes[1].preferred_gender)
  if (prefer?.length === 2) {
    first.sort((x, y) => Number(x.id !== prefer[0].therapist_id) - Number(y.id !== prefer[0].therapist_id))
    second.sort((x, y) => Number(x.id !== prefer[1].therapist_id) - Number(y.id !== prefer[1].therapist_id))
  }
  for (const t1 of first) for (const t2 of second) if (t1.id !== t2.id) return [pair(t1, bed0), pair(t2, bed1)]
  throw new NotAvailable('Not enough free therapists for a couple booking')
}

function findGroup(ctx: Ctx, variantId: string, start: number, wishes: GuestWish[]): PairRef[] {
  const { service, variant } = lookup(ctx, variantId)
  const w = windowFor(service, variant.duration_min, start)
  const therapists = freeTherapists(ctx, service, w)
  const beds = singleOrder(ctx, freeBeds(ctx, service, w), w)
  const n = wishes.length
  if (beds.length < n) throw new NotAvailable(`Only ${beds.length} free bed(s) at that time for ${n} guests`)
  const order = [...wishes.keys()].sort(
    (i, j) => Number(!wishes[i].therapist_id) - Number(!wishes[j].therapist_id) || Number(!wishes[i].preferred_gender) - Number(!wishes[j].preferred_gender),
  )
  const claimed = new Set(wishes.map((x) => x.therapist_id).filter(Boolean))
  const usedT = new Set<string>()
  const chosenT: Therapist[] = []
  for (const i of order) {
    const wish = wishes[i]
    const options = therapists
      .filter((t) => !usedT.has(t.id) && (!wish.therapist_id || t.id === wish.therapist_id) && (!wish.preferred_gender || t.gender === wish.preferred_gender))
      .sort((a, b) => Number(claimed.has(a.id)) - Number(claimed.has(b.id)))
    if (options.length === 0) {
      if (wish.therapist_id) throw new NotAvailable('The requested therapist is not free at that time')
      if (wish.preferred_gender) {
        const want = wishes.filter((x) => x.preferred_gender === wish.preferred_gender && !x.therapist_id).length
        throw new NotAvailable(`Not enough free ${wish.preferred_gender} therapists for ${want} guest(s)`)
      }
      throw new NotAvailable(`Not enough free therapists for ${n} guests`)
    }
    chosenT[i] = options[0]
    usedT.add(options[0].id)
  }
  const usedB = new Set<string>()
  const chosenB: PackBed[] = []
  const bedOrder = [...wishes.keys()].sort(
    (i, j) => Number(!wishes[i].bed_id) - Number(!wishes[j].bed_id) || Number(!wishes[i].room_id) - Number(!wishes[j].room_id),
  )
  const claimedB = new Set(wishes.map((x) => x.bed_id).filter(Boolean))
  for (const i of bedOrder) {
    const options = beds
      .filter((b) => !usedB.has(b.id) && fits(wishes[i], b))
      .sort((a, b) => Number(claimedB.has(a.id)) - Number(claimedB.has(b.id)))
    if (options.length === 0) {
      throw new NotAvailable(wishes[i].bed_id ? 'The requested bed is not free at that time' : 'The requested room is not free at that time')
    }
    chosenB[i] = options[0]
    usedB.add(options[0].id)
  }
  return wishes.map((_, i) => pair(chosenT[i], chosenB[i]))
}

/** The booking's type: the one the desk chose, else what the guests and service say. */
export function bookingTypeFor(service: Service, guests: number, bookingType?: BookingType | null): BookingType {
  if (!bookingType) return service.guest_count === 2 ? 'couple' : guests === 1 ? 'single' : 'group'
  if (service.guest_count === 2 && bookingType !== 'couple') throw new NotAvailable(`${service.name} is a couples service: book it as Couple`)
  return bookingType
}

function checkGuestCount(service: Service, guests: number, bookingType?: BookingType | null): BookingType {
  const kind = bookingTypeFor(service, guests, bookingType)
  if (kind === 'single' && guests !== 1) throw new NotAvailable('A single booking is for one guest')
  if (kind === 'couple' && guests !== 2) throw new NotAvailable('A couple booking is for two guests')
  if (kind === 'group' && (guests < 2 || guests > MAX_GROUP)) throw new NotAvailable(`A group booking is for 2 to ${MAX_GROUP} guests`)
  return kind
}

/** The best therapist and bed for each guest at `start`, honouring each guest's wishes.
 *  `prefer` keeps a moved booking where it is when it still fits. */
export function pickPairs(ctx: Ctx, variantId: string, start: number, wishes: GuestWish[], bookingType?: BookingType | null, prefer?: PairRef[]): PairRef[] {
  const { service } = lookup(ctx, variantId)
  const kind = checkGuestCount(service, wishes.length, bookingType)
  if (kind === 'group') return findGroup(ctx, variantId, start, wishes)
  if (kind === 'couple') return findCouples(ctx, variantId, start, wishes, prefer)
  const wish = wishes[0]
  let pairs = findPairs(ctx, variantId, start, wish)
  pairs = pairs.filter((p) => fits(wish, p))
  if (pairs.length === 0) throw new NotAvailable('No free therapist and bed at that time')
  return [pairs[0]]
}

/** Free start times on one business day (or from `after`), earliest first. */
export function findSlots(
  ctx: Ctx,
  variantId: string,
  wishes: GuestWish[],
  opts: { day?: string | null; after?: string | null; limit?: number; bookingType?: BookingType | null },
): Slot[] {
  const { service, variant } = lookup(ctx, variantId)
  checkGuestCount(service, wishes.length, opts.bookingType) // a wrong ask is an error, not "nothing free"
  const price = ctx.pack.prices.find((p) => p.variant_id === variantId)
  if (price && !price.offered) throw new NotAvailable('This service is not offered at this branch')
  const day = opts.after ? dayOf(ctx, Date.parse(opts.after)) : opts.day
  if (!day) throw new NotAvailable('Give a date or a start moment')
  const [opens, closes] = openingHours(ctx.pack, day)
  const from = opts.after ? Math.max(opens, Date.parse(opts.after)) : opens
  const step = STEP_MIN * MIN
  const limit = opts.limit ?? 12
  const out: Slot[] = []
  for (let t = Math.ceil(from / step) * step; t + variant.duration_min * MIN <= closes && out.length < limit; t += step) {
    try {
      out.push({ starts_at: new Date(t).toISOString(), pairs: pickPairs(ctx, variantId, t, wishes, opts.bookingType) })
    } catch (e) {
      if (!(e instanceof NotAvailable)) throw e
    }
  }
  return out
}

/** The service's times for a booking starting at `start`: end, and the bed's buffers. */
export function timesFor(pack: OfflinePack, variantId: string, startIso: string) {
  const found = variantOf(pack, variantId)
  if (!found) throw new NotAvailable('Unknown service')
  const w = windowFor(found.service, found.variant.duration_min, Date.parse(startIso))
  const iso = (t: number) => new Date(t).toISOString()
  return { service: found.service, variant: found.variant, ends_at: iso(w.end), blocked_from: iso(w.blockedFrom), blocked_until: iso(w.blockedUntil) }
}
