// Answers the app gets while offline, from what this computer saved: the last copy of
// each page, the offline pack, and the changes waiting to be sent.

import type { Board, Booking, Client, FundEntryList, BookingType, GuestWish } from '../api'
import { addDays, businessDayOf } from '../time'
import { getCached } from './cache'
import { activeOps } from './outbox'
import { overlay, overlayBooking, clientMatches } from './overlay'
import { getPack } from './pack'
import { checkBookAhead, findSlots, NotAvailable, variantOf } from './scheduler'
import { MIXED_OFFLINE, mixed } from './mixed'
import type { Ctx } from './scheduler'

const BOARD = /^\/branches\/([^/]+)\/board\?date=([\d-]+)&include_cancelled=(true|false)$/

let lastBranch: string | null = null

/** The branch the desk is working in (the offline pack to use). */
export function setLocalBranch(id: string | null): void {
  lastBranch = id
}

/** The saved board for a day: the newer of the last one seen and the pack's. */
async function savedBoard(branchId: string, day: string): Promise<{ at: number; data: Board } | undefined> {
  const exact = await getCached<Board>(`/branches/${branchId}/board?date=${day}&include_cancelled=false`)
  const pack = await getPack(branchId)
  const fromPack = pack?.boards.find((b) => b.date === day)
  const packAt = pack ? Date.parse(pack.generated_at) : 0
  if (fromPack && (!exact || exact.at < packAt)) return { at: packAt, data: fromPack }
  return exact
}

/** The boards around a day, with the waiting changes on them (for free-time searches). */
export async function boardsAround(branchId: string, day: string): Promise<Map<string, Board>> {
  const out = new Map<string, Board>()
  const ops = activeOps(branchId)
  for (const d of [addDays(day, -1), day, addDays(day, 1)]) {
    const saved = await savedBoard(branchId, d)
    if (saved) out.set(d, overlay(`/branches/${branchId}/board?date=${d}&include_cancelled=false`, saved.data, ops))
  }
  return out
}

/** The saved answer for a GET, or undefined if this computer has none. */
export async function localGet(path: string): Promise<{ data: unknown; at: number } | undefined> {
  const m = path.match(BOARD)
  if (m) {
    const saved = await savedBoard(m[1], m[2])
    if (saved) return saved
  }
  const exact = await getCached(path)
  if (exact) return exact

  const booking = path.match(/^\/bookings\/([^/?]+)$/)
  if (booking && lastBranch) {
    const pack = await getPack(lastBranch)
    const fromPack = pack?.bookings.find((b) => b.id === booking[1])
    if (fromPack) return { data: fromPack, at: Date.parse(pack!.generated_at) }
    // Booked on this computer and not sent yet.
    const made = overlayBooking(null, booking[1], activeOps())
    if (made) return { data: made, at: Date.now() }
  }

  const clients = path.match(/^\/clients\?(.*)$/)
  if (clients && lastBranch) {
    const q = new URLSearchParams(clients[1])
    const term = q.get('q') ?? ''
    const limit = Number(q.get('limit') ?? 20)
    const pack = await getPack(lastBranch)
    const found: Client[] = (pack?.clients ?? []).filter((c) => clientMatches(c, term)).slice(0, limit)
    return { data: found, at: pack ? Date.parse(pack.generated_at) : Date.now() }
  }

  if (path.startsWith('/fund-entries?')) {
    const q = new URLSearchParams(path.split('?')[1])
    const empty: FundEntryList = {
      date_from: q.get('date_from') ?? '',
      date_to: q.get('date_to') ?? '',
      items: [],
      money_in: '0',
      money_out: '0',
      opening_balance: null,
      closing_balance: null,
    }
    return { data: empty, at: Date.now() }
  }
  if (/^\/branches\/[^/]+\/conflicts$/.test(path)) return { data: [], at: Date.now() }
  return undefined
}

interface SlotsBody {
  variant_id: string
  date: string | null
  after: string | null
  guests: GuestWish[]
  exclude_booking_id: string | null
  limit: number
  booking_type?: BookingType | null
}

/** Answers to the few POSTs that only read (free-time search), worked out offline. */
export async function localPost(path: string, json: unknown): Promise<unknown> {
  const slots = path.match(/^\/branches\/([^/]+)\/slots$/)
  if (slots) {
    const branchId = slots[1]
    const body = json as SlotsBody
    if (mixed(body.variant_id, body.guests)) throw new Error(MIXED_OFFLINE)
    const pack = await getPack(branchId)
    if (!pack) return undefined
    if (variantOf(pack, body.variant_id)?.service.home_service) throw new Error('Free times for a home service need the internet.')
    const tz = pack.branch.timezone
    const day = body.after ? businessDayOf(body.after, tz, pack.branch.day_starts_at) : (body.date ?? pack.business_today)
    const boards = await boardsAround(branchId, day)
    // A booking being moved may stay on its own day, even past the window.
    const moving = [...boards.values()]
      .flatMap((b) => b.items)
      .filter((i) => body.exclude_booking_id && i.booking_id === body.exclude_booking_id)
      .map((i) => i.starts_at)
      .sort()[0]
    try {
      checkBookAhead(pack, day, moving ? businessDayOf(moving, tz, pack.branch.day_starts_at) : null)
    } catch (e) {
      if (e instanceof NotAvailable) throw new Error(e.message)
      throw e
    }
    const ctx: Ctx = { pack, boards, excludeBookingId: body.exclude_booking_id }
    return findSlots(ctx, body.variant_id, body.guests, { day: body.date, after: body.after, limit: body.limit, bookingType: body.booking_type })
  }
  return undefined
}

/** A booking as this computer knows it (saved copy or the pack), with waiting changes. */
export async function localBooking(id: string): Promise<Booking | null> {
  const saved = await localGet(`/bookings/${id}`)
  return overlayBooking((saved?.data as Booking) ?? null, id, activeOps())
}
