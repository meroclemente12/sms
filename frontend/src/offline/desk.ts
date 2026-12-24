// Front desk changes that keep working offline. Each one goes straight to the server when
// it can be reached; offline (or while earlier offline changes are still waiting), it is
// saved on this computer, shown at once, and sent later in order.

import { api, isMember, OfflineError, priceAt } from '../api'
import { MIXED_OFFLINE, mixed, mixedBooking } from './mixed'
import type { Booking, BookingStatus, BookingType, Client, GuestWish, PairRef, PaymentLineIn, PreferredGender } from '../api'
import { businessDayOf } from '../time'
import { activeOps, enqueue, hasWaiting, newId } from './outbox'
import { bookingFromView, overlayBooking } from './overlay'
import { getPack } from './pack'
import { boardsAround } from './local'
import { bookingTypeFor, checkBookAhead, NotAvailable, pickPairs, timesFor } from './scheduler'
import { isOffline } from './status'
import type { GuestView, OfflinePack, OpKind, OpView } from './types'

const STATUS_VERB: Partial<Record<BookingStatus, string>> = {
  confirmed: 'Confirm',
  checked_in: 'Check in',
  in_service: 'Start service for',
  completed: 'Check out',
  cancelled: 'Cancel',
  no_show: 'No-show for',
}

async function write<T>(online: () => Promise<T>, offline: () => Promise<T>): Promise<T> {
  if (!isOffline() && !hasWaiting()) {
    try {
      return await online()
    } catch (e) {
      if (!(e instanceof OfflineError)) throw e
    }
  }
  return offline()
}

async function needPack(branchId: string): Promise<OfflinePack> {
  const pack = await getPack(branchId)
  if (!pack) throw new OfflineError('No internet connection, and this computer has not saved the branch yet. Connect once to get it ready for offline use.')
  return pack
}

function queue(kind: OpKind, branchId: string, payload: Record<string, unknown>, view: OpView, bookingId?: string) {
  return enqueue({ kind, branchId, payload, view, bookingId })
}

// --- Clock in / out ----------------------------------------------------------------------

export function clockTherapist(branchId: string, therapist: { id: string; name: string }, clockIn: boolean): Promise<unknown> {
  const action = clockIn ? 'clock-in' : 'clock-out'
  return write(
    () => api(`/therapists/${therapist.id}/${action}`, { method: 'POST' }),
    () =>
      queue(clockIn ? 'therapist.clock_in' : 'therapist.clock_out', branchId, { therapist_id: therapist.id }, {
        label: `${clockIn ? 'Clock in' : 'Clock out'} ${therapist.name}`,
      }),
  )
}

// --- Clients -----------------------------------------------------------------------------

export function addClient(json: { name: string; mobile: string | null; email: string | null; allergies: string | null }, branchId: string): Promise<Client> {
  const body = { id: newId(), ...json }
  return write(
    () => api<Client>('/clients', { method: 'POST', json: body }),
    async () => {
      // A mobile number already on file is that client, as the server would say.
      const pack = await getPack(branchId)
      const digits = (json.mobile ?? '').replace(/\D/g, '').slice(-10)
      const known = digits.length >= 7 ? pack?.clients.find((c) => (c.mobile ?? '').replace(/\D/g, '').slice(-10) === digits) : undefined
      if (known) throw new Error(`This mobile number already belongs to ${known.name}`)
      await queue('client.create', branchId, body, { label: `Add client ${json.name}` })
      return { ...body, gender: null, notes: null } as Client
    },
  )
}

// --- Bookings ----------------------------------------------------------------------------

/** Each guest's price, as the server works it out: members pay the member price (see
 * app.scheduling.guest_charges). `couples`: a couples service, whose one price covers both
 * guests (a couple booked on a one-guest service pays per guest). */
function guestPrices(
  pack: OfflinePack,
  variantId: string,
  guestClientIds: (string | null)[],
  couples: boolean,
  client: Pick<Client, 'id' | 'membership_no' | 'member_until'>,
  startsAt: string,
): string[] {
  const p = pack.prices.find((x) => x.variant_id === variantId)
  const { price, member } = p ? priceAt(p) : { price: '0', member: null }
  const day = businessDayOf(startsAt, pack.branch.timezone, pack.branch.day_starts_at.slice(0, 5))
  const memberOn = (id: string | null) => {
    if (!id) return false
    const c = id === client.id ? client : pack.clients.find((x) => x.id === id)
    return isMember(c, day)
  }
  let bookerSeen = guestClientIds.includes(client.id)
  const flags = couples
    ? guestClientIds.map(() => memberOn(client.id))
    : guestClientIds.map((g) => {
        if (!g && !bookerSeen) {
          bookerSeen = true
          return memberOn(client.id)
        }
        return memberOn(g)
      })
  const charge = (f: boolean) => Number(member !== null && f ? member : price)
  if (!couples) return flags.map((f) => charge(f).toFixed(2))
  const total = charge(flags[0])
  const guests = flags.length
  const share = Math.floor((total / guests) * 100) / 100
  return [(total - share * (guests - 1)).toFixed(2), ...Array(guests - 1).fill(share.toFixed(2))]
}

function guestViews(
  pack: OfflinePack,
  pairs: { therapist_id: string; bed_id: string }[],
  extra: { guest_name?: string | null; therapist_requested?: boolean; preferred_gender?: PreferredGender | null }[],
  prices: string[],
): GuestView[] {
  return pairs.map((p, i) => {
    const t = pack.therapists.find((x) => x.id === p.therapist_id)
    const b = pack.beds.find((x) => x.id === p.bed_id)
    return {
      therapist_id: p.therapist_id,
      therapist_name: t?.name ?? 'Therapist',
      bed_id: p.bed_id,
      bed_label: b?.label ?? '',
      room_id: b?.room_id ?? '',
      room_name: b?.room_name ?? '',
      guest_name: extra[i]?.guest_name ?? null,
      price: prices[i] ?? '0',
      therapist_requested: Boolean(extra[i]?.therapist_requested),
      preferred_gender: extra[i]?.preferred_gender ?? null,
    }
  })
}

export interface NewBookingIn {
  branch_id: string
  client_id: string
  channel_id: string
  variant_id: string
  starts_at: string
  guests: {
    therapist_id: string
    bed_id: string
    therapist_requested: boolean
    preferred_gender: PreferredGender | null
    guest_name: string | null
    guest_client_id: string | null
    variant_id?: string | null
    offset_min?: number
    addon_ids?: string[]
  }[]
  notes: string | null
  check_in_now: boolean
  booking_type: BookingType
  /** Home service only. */
  address?: string
  transport_fee?: string
}

/** Refuse a start past the branch's booking window (a moved booking may keep its day). */
function inWindow(pack: OfflinePack, startsAt: string, fromStartsAt?: string) {
  const { timezone, day_starts_at } = pack.branch
  try {
    checkBookAhead(
      pack,
      businessDayOf(startsAt, timezone, day_starts_at),
      fromStartsAt ? businessDayOf(fromStartsAt, timezone, day_starts_at) : null,
    )
  } catch (e) {
    if (e instanceof NotAvailable) throw new Error(e.message)
    throw e
  }
}

export function createBooking(json: NewBookingIn, client: Client): Promise<Booking> {
  const body = { id: newId(), ...json }
  return write(
    () => api<Booking>('/bookings', { method: 'POST', json: body }),
    async () => {
      if (mixed(json.variant_id, json.guests)) throw new Error(MIXED_OFFLINE)
      if (json.address !== undefined) throw new Error('A home service booking needs the internet. Try again when it is back.')
      const pack = await needPack(json.branch_id)
      inWindow(pack, json.starts_at)
      const t = timesFor(pack, json.variant_id, json.starts_at)
      const couples = t.service.guest_count === 2
      const kind = bookingTypeFor(t.service, json.guests.length, json.booking_type)
      const view: OpView = {
        label: `${json.check_in_now ? 'Walk-in' : 'Booking'} for ${client.name}`,
        client: {
          id: client.id,
          name: client.name,
          mobile: client.mobile,
          notes: client.notes,
          allergies: client.allergies,
          membership_no: client.membership_no ?? null,
          member_until: client.member_until ?? null,
        },
        channel_name: pack.channels.find((c) => c.id === json.channel_id)?.name ?? '',
        service_id: t.service.id,
        service_name: t.service.name,
        variant_label: t.variant.label,
        booking_type: kind,
        couples: kind === 'couple',
        starts_at: json.starts_at,
        ends_at: t.ends_at,
        blocked_from: t.blocked_from,
        blocked_until: t.blocked_until,
        notes: json.notes,
        guests: guestViews(pack, json.guests, json.guests, guestPrices(
            pack,
            json.variant_id,
            json.guests.map((g) => g.guest_client_id),
            couples,
            client,
            json.starts_at,
          ),),
      }
      const op = await queue('booking.create', json.branch_id, body, view, body.id)
      return bookingFromView(op)
    },
  )
}

/** Check in, start, complete (with payments), cancel or no-show. */
export function setBookingStatus(
  booking: Booking,
  to: BookingStatus,
  body: { reason?: string | null; payments?: PaymentLineIn[]; deposit?: 'refund' | 'keep' } = {},
): Promise<Booking> {
  return write(
    () => api<Booking>(`/bookings/${booking.id}/status/${to}`, { method: 'POST', json: body }),
    async () => {
      if (booking.status === 'conflict' && to !== 'cancelled') throw new Error('Fix the clash first')
      const pack = await getPack(booking.branch_id)
      const view: OpView = { label: `${STATUS_VERB[to] ?? to} ${booking.client.name}` }
      if (body.payments?.length) {
        view.payments = body.payments.map((l) => {
          const m = pack?.payment_methods.find((x) => x.id === l.method_id)
          return { ...l, method_name: m?.name ?? 'Payment', kind: m?.kind ?? 'cash' }
        })
      }
      const op = await queue('booking.status', booking.branch_id, { booking_id: booking.id, to, ...body }, view, booking.id)
      return overlayBooking(booking, booking.id, [op]) ?? booking
    },
  )
}

/** Free therapist and bed per guest at a time, from this computer's copy (offline). */
export async function pickOffline(
  branchId: string,
  variantId: string,
  startsAt: string,
  wishes: GuestWish[],
  excludeBookingId?: string,
  bookingType?: BookingType | null,
  prefer?: PairRef[],
) {
  const pack = await needPack(branchId)
  const day = businessDayOf(startsAt, pack.branch.timezone, pack.branch.day_starts_at)
  try {
    return pickPairs({ pack, boards: await boardsAround(branchId, day), excludeBookingId }, variantId, Date.parse(startsAt), wishes, bookingType, prefer)
  } catch (e) {
    if (e instanceof NotAvailable) throw new Error(e.message)
    throw e
  }
}

/** Move a booking. `guests`: per guest a therapist and/or bed (empty = any). */
export function moveBooking(
  booking: Booking,
  json: { starts_at: string; variant_id?: string; guests: GuestWish[] },
): Promise<Booking> {
  return write(
    () => api<Booking>(`/bookings/${booking.id}/reschedule`, { method: 'POST', json }),
    async () => {
      if (mixedBooking(booking) || mixed(booking.variant_id, json.guests)) throw new Error(MIXED_OFFLINE)
      const pack = await needPack(booking.branch_id)
      const variantId = json.variant_id ?? booking.variant_id
      const wishes = booking.items.map((it, i) => ({
        therapist_id: json.guests[i]?.therapist_id ?? null,
        bed_id: json.guests[i]?.bed_id ?? null,
        room_id: json.guests[i]?.room_id ?? null,
        preferred_gender: json.guests[i]?.therapist_id ? null : it.preferred_gender,
      }))
      if (booking.home_service) throw new Error('Changing a home service needs the internet')
      inWindow(pack, json.starts_at, booking.starts_at)
      const current = booking.items.map((i) => ({ therapist_id: i.therapist_id, bed_id: i.bed_id ?? '', room_id: i.room_id ?? '' }))
      const pairs = await pickOffline(booking.branch_id, variantId, json.starts_at, wishes, booking.id, booking.booking_type, current)
      const t = timesFor(pack, variantId, json.starts_at)
      const kind = bookingTypeFor(t.service, booking.items.length, booking.booking_type)
      const prices =
        variantId === booking.variant_id
          ? booking.items.map((i) => i.price)
          : guestPrices(
              pack,
              variantId,
              booking.items.map(() => null),
              t.service.guest_count === 2,
              booking.client,
              json.starts_at,
            )
      const view: OpView = {
        label: `Move ${booking.client.name}`,
        client: booking.client,
        channel_name: booking.channel_name,
        service_id: booking.service_id,
        service_name: booking.service_name,
        variant_label: t.variant.label,
        booking_type: kind,
        couples: kind === 'couple',
        starts_at: json.starts_at,
        ends_at: t.ends_at,
        blocked_from: t.blocked_from,
        blocked_until: t.blocked_until,
        notes: booking.notes,
        guests: guestViews(pack, pairs, booking.items, prices),
      }
      const payload = { booking_id: booking.id, starts_at: json.starts_at, variant_id: variantId, guests: pairs.map((p) => ({ therapist_id: p.therapist_id, bed_id: p.bed_id })) }
      const op = await queue('booking.reschedule', booking.branch_id, payload, view, booking.id)
      return overlayBooking(booking, booking.id, [op]) ?? booking
    },
  )
}

export function editBooking(
  booking: Booking,
  json: { channel_id: string; notes: string | null; address?: string | null; transport_fee?: string },
): Promise<Booking> {
  return write(
    () => api<Booking>(`/bookings/${booking.id}`, { method: 'PATCH', json }),
    async () => {
      const pack = await getPack(booking.branch_id)
      const view: OpView = {
        label: `Edit ${booking.client.name}'s booking`,
        channel_id: json.channel_id,
        channel_name: pack?.channels.find((c) => c.id === json.channel_id)?.name ?? booking.channel_name,
        notes: json.notes,
      }
      const op = await queue('booking.edit', booking.branch_id, { booking_id: booking.id, ...json }, view, booking.id)
      return overlayBooking(booking, booking.id, [op]) ?? booking
    },
  )
}

/** What a discount code takes off, worked out offline from the codes this computer has.
 * The server checks the code again when it syncs. */
export async function quoteOffline(booking: Booking, raw: string): Promise<{ code: string; description: string | null; amount: string }> {
  const pack = await needPack(booking.branch_id)
  const wanted = raw.replace(/\s+/g, '').toUpperCase()
  const code = pack.discount_codes.find((c) => c.code === wanted)
  if (!code) throw new Error('That discount code does not exist or is switched off')
  const day = businessDayOf(booking.starts_at, pack.branch.timezone, pack.branch.day_starts_at)
  if (code.starts_on && day < code.starts_on) throw new Error(`${code.code} starts on ${code.starts_on}`)
  if (code.ends_on && day > code.ends_on) throw new Error(`${code.code} ended on ${code.ends_on}`)
  if (code.uses_left !== null && code.uses_left <= 0) throw new Error(`${code.code} has been used up`)
  const eligible = code.service_ids.length === 0 || code.service_ids.includes(booking.service_id) ? Number(booking.subtotal) : 0
  if (eligible <= 0) throw new Error(`${code.code} does not cover the services in this booking`)
  const amount = code.kind === 'percent' ? Math.round(eligible * Number(code.value)) / 100 : Math.min(Number(code.value), eligible)
  if (amount <= 0) throw new Error(`${code.code} takes nothing off this booking`)
  return { code: code.code, description: code.description, amount: amount.toFixed(2) }
}

export function setDiscount(booking: Booking, code: string | null): Promise<Booking> {
  return write(
    () =>
      code
        ? api<Booking>(`/bookings/${booking.id}/discount`, { method: 'PUT', json: { code } })
        : api<Booking>(`/bookings/${booking.id}/discount`, { method: 'DELETE' }),
    async () => {
      const discount = code ? await quoteOffline(booking, code) : null
      const view: OpView = { label: code ? `Discount ${discount!.code} for ${booking.client.name}` : `Remove discount for ${booking.client.name}`, discount }
      const op = await queue('booking.discount', booking.branch_id, { booking_id: booking.id, code }, view, booking.id)
      return overlayBooking(booking, booking.id, [op]) ?? booking
    },
  )
}

// --- Petty cash --------------------------------------------------------------------------

export async function pettyExpense(
  branchId: string,
  json: { account_id: string; amount: string; category_id: string | null; description: string | null; reference: string | null },
  names: { account: string; category: string; today: string },
): Promise<{ id: string }> {
  // The id is chosen here, so receipt photos can be attached even before it is sent.
  const body = { id: newId(), direction: 'out', business_date: null, ...json }
  await write(
    () => api('/fund-transactions', { method: 'POST', json: body }),
    () =>
      queue('petty_cash.expense', branchId, body, {
        label: `Petty cash ₱${Number(json.amount).toLocaleString('en-PH')} · ${names.category}`,
        account_name: names.account,
        category_name: names.category,
        business_date: names.today,
      }),
  )
  return { id: body.id }
}

/** Waiting changes for one booking (to show "not sent yet"). */
export function waitingFor(bookingId: string) {
  return activeOps().filter((o) => o.bookingId === bookingId)
}
