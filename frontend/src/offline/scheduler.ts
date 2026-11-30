// Free times offline: the same rules the server uses (backend/app/scheduling.py), run on
// the offline pack and the bookings saved on this computer. The server checks every
// offline booking again when it syncs, so a clash with a change made elsewhere is caught.

import type { Board, GuestWish, PairRef, Service, Slot, Therapist } from '../api'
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

function variantOf(pack: OfflinePack, variantId: string) {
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
      if (!t.active || !t.skill_service_ids.includes(service.id)) return false
      if (therapistId && t.id !== therapistId) return false
      if (gender && t.gender !== gender) return false
      const bt = onBoard.get(t.id)
      if (!bt) return false
      const onDuty = today
        ? Boolean(bt.clocked_in_at)
        : bt.shifts.some((s) => Date.parse(s.starts_at) <= w.start && Date.parse(s.ends_at) >= w.end)
      if (!onDuty) return false
      if (items.some((it) => it.therapist_id === t.id && overlaps(Date.parse(it.starts_at), Date.parse(it.ends_at), w.start, w.end))) return false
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
  const joined = new Set<string>() // rooms with a couples booking in them
  for (const it of items) {
    if (!overlaps(Date.parse(it.blocked_from), Date.parse(it.blocked_until), w.blockedFrom, w.blockedUntil)) continue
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
        // Two linked rooms joined for a couples booking are one room until it ends.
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

function findPairs(ctx: Ctx, variantId: string, start: number, wish: GuestWish): PairRef[] {
  const { service, variant } = lookup(ctx, variantId)
  const w = windowFor(service, variant.duration_min, start)
  const therapists = freeTherapists(ctx, service, w, wish.therapist_id, wish.preferred_gender)
  // Single-guest services keep couples space free when a single room will do.
  const beds = singleOrder(ctx, freeBeds(ctx, service, w), w)
  return therapists.flatMap((t) => beds.map((b) => pair(t, b)))
}

function findCouples(ctx: Ctx, variantId: string, start: number, wishes: GuestWish[]): PairRef[] {
  const { service, variant } = lookup(ctx, variantId)
  const w = windowFor(service, variant.duration_min, start)
  const byRoom = new Map<string, PackBed[]>()
  for (const b of freeBeds(ctx, service, w, 'couples')) byRoom.set(b.room_id, [...(byRoom.get(b.room_id) ?? []), b])
  const room = [...byRoom.values()].find((beds) => beds.length >= 2) ?? linkedPairsFree(ctx, service, w)[0]
  if (!room) throw new NotAvailable('No couples room with two free beds at that time')
  const first = freeTherapists(ctx, service, w, wishes[0].therapist_id, wishes[0].preferred_gender)
  const second = freeTherapists(ctx, service, w, wishes[1].therapist_id, wishes[1].preferred_gender)
  for (const t1 of first) for (const t2 of second) if (t1.id !== t2.id) return [pair(t1, room[0]), pair(t2, room[1])]
  throw new NotAvailable('Not enough free therapists for a couples booking')
}

/** Linked room pairs that can be joined into a couples room: nothing booked in either room
 *  and a free bed of the right type in each. */
function linkedPairsFree(ctx: Ctx, service: Service, w: Window): PackBed[][] {
  const free = new Map<string, PackBed>()
  for (const b of freeBeds(ctx, service, w)) if (!free.has(b.room_id)) free.set(b.room_id, b)
  const { busy } = roomUse(ctx, w)
  const seen = new Set<string>()
  const out: PackBed[][] = []
  for (const [room, bed] of [...free.entries()].sort((a, b) => a[1].room_name.localeCompare(b[1].room_name))) {
    const partner = bed.linked_room_id
    if (!partner || seen.has(room) || !free.has(partner)) continue
    seen.add(room).add(partner)
    if (busy.has(room) || busy.has(partner)) continue
    out.push([bed, free.get(partner)!])
  }
  return out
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
  const bedOrder = [...wishes.keys()].sort((i, j) => Number(!wishes[i].bed_id) - Number(!wishes[j].bed_id))
  const claimedB = new Set(wishes.map((x) => x.bed_id).filter(Boolean))
  for (const i of bedOrder) {
    const options = beds
      .filter((b) => !usedB.has(b.id) && (!wishes[i].bed_id || b.id === wishes[i].bed_id))
      .sort((a, b) => Number(claimedB.has(a.id)) - Number(claimedB.has(b.id)))
    if (options.length === 0) throw new NotAvailable('The requested bed is not free at that time')
    chosenB[i] = options[0]
    usedB.add(options[0].id)
  }
  return wishes.map((_, i) => pair(chosenT[i], chosenB[i]))
}

/** The best therapist and bed for each guest at `start`, honouring each guest's wishes. */
export function pickPairs(ctx: Ctx, variantId: string, start: number, wishes: GuestWish[]): PairRef[] {
  const { service } = lookup(ctx, variantId)
  if (service.guest_count === 1) {
    if (wishes.length < 1 || wishes.length > MAX_GROUP) throw new NotAvailable(`Book 1 to ${MAX_GROUP} guests for ${service.name}`)
  } else if (wishes.length !== service.guest_count) throw new NotAvailable(`${service.name} needs ${service.guest_count} guest(s)`)
  if (service.guest_count === 1 && wishes.length > 1) return findGroup(ctx, variantId, start, wishes)
  if (wishes.length === 2) return findCouples(ctx, variantId, start, wishes)
  const wish = wishes[0]
  let pairs = findPairs(ctx, variantId, start, wish)
  if (wish.bed_id) pairs = pairs.filter((p) => p.bed_id === wish.bed_id)
  if (pairs.length === 0) throw new NotAvailable('No free therapist and bed at that time')
  return [pairs[0]]
}

/** Free start times on one business day (or from `after`), earliest first. */
export function findSlots(
  ctx: Ctx,
  variantId: string,
  wishes: GuestWish[],
  opts: { day?: string | null; after?: string | null; limit?: number },
): Slot[] {
  const { variant } = lookup(ctx, variantId)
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
      out.push({ starts_at: new Date(t).toISOString(), pairs: pickPairs(ctx, variantId, t, wishes) })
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
