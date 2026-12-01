// Changes waiting to be sent are shown on top of the last data from the server, so the
// board, the booking panel and the lists look as if they had already synced.

import type {
  Board,
  BoardItem,
  Booking,
  BookingStatus,
  Client,
  FundAccount,
  FundEntry,
  FundEntryList,
  Payment,
  Therapist,
} from '../api'
import { businessDayOf, businessToday } from '../time'
import type { Op } from './types'

type Json = Record<string, unknown>

const BOARD = /^\/branches\/([^/]+)\/board\?date=([\d-]+)&include_cancelled=(true|false)$/
const BOOKING = /^\/bookings\/([^/?]+)$/
const THERAPISTS = /^\/branches\/([^/]+)\/therapists$/
const ACCOUNTS = /^\/accounts\?branch_id=([^&]+)$/
const ENTRIES = /^\/fund-entries\?(.*)$/
const CLIENTS = /^\/clients\?(.*)$/

/** The data for `path` with the waiting changes applied. */
export function overlay<T>(path: string, data: T, ops: Op[]): T {
  if (ops.length === 0) return data
  let m: RegExpMatchArray | null
  if ((m = path.match(BOARD))) return overlayBoard(data as Board, ops, m[3] === 'true') as T
  if ((m = path.match(BOOKING))) return (overlayBooking(data as Booking | null, m[1], ops) ?? data) as T
  if ((m = path.match(THERAPISTS))) return overlayTherapists(data as Therapist[], ops) as T
  if ((m = path.match(ACCOUNTS))) return overlayAccounts(data as FundAccount[], ops) as T
  if ((m = path.match(ENTRIES))) return overlayEntries(data as FundEntryList, new URLSearchParams(m[1]), ops) as T
  if ((m = path.match(CLIENTS))) return overlayClients(data as Client[], new URLSearchParams(m[1]), ops) as T
  return data
}

const GONE: BookingStatus[] = ['cancelled', 'no_show']

function itemsFromView(op: Op, status: BookingStatus): BoardItem[] {
  const v = op.view
  const bookingId = op.bookingId ?? String(op.payload.id)
  return (v.guests ?? []).map((g, i) => ({
    id: `${bookingId}:${i}`,
    booking_id: bookingId,
    therapist_id: g.therapist_id,
    bed_id: g.bed_id,
    starts_at: v.starts_at ?? '',
    ends_at: v.ends_at ?? '',
    blocked_from: v.blocked_from ?? v.starts_at ?? '',
    blocked_until: v.blocked_until ?? v.ends_at ?? '',
    status,
    client_name: v.client?.name ?? 'Guest',
    guest_name: i > 0 ? g.guest_name : null,
    service_name: v.service_name ?? '',
    variant_label: v.variant_label ?? '',
    channel_name: v.channel_name ?? '',
    therapist_requested: g.therapist_requested,
    preferred_gender: g.preferred_gender,
    guest_count: v.guests?.length ?? 1,
    booking_type: v.booking_type,
    couples: Boolean(v.couples),
    has_notes: Boolean(v.notes),
    unsynced: true,
  }))
}

export function overlayBoard(board: Board, ops: Op[], includeCancelled: boolean): Board {
  const onThisDay = (iso: string) => businessDayOf(iso, board.timezone, board.day_starts_at) === board.date
  const isToday = board.date === businessToday(board.timezone, board.day_starts_at)
  let items = [...board.items]
  let therapists = board.therapists
  for (const op of ops) {
    const id = op.bookingId
    const mark = (it: BoardItem) => ({ ...it, unsynced: true })
    switch (op.kind) {
      case 'booking.create': {
        if (!id || items.some((it) => it.booking_id === id) || !op.view.starts_at || !onThisDay(op.view.starts_at)) break
        items.push(...itemsFromView(op, op.payload.check_in_now ? 'checked_in' : 'booked'))
        break
      }
      case 'booking.status': {
        const to = op.payload.to as BookingStatus
        items = items.map((it) => (it.booking_id === id ? { ...mark(it), status: to } : it))
        if (!includeCancelled && GONE.includes(to)) items = items.filter((it) => it.booking_id !== id)
        break
      }
      case 'booking.reschedule': {
        const v = op.view
        const current = items.filter((it) => it.booking_id === id)
        const status = current[0]?.status ?? 'booked'
        items = items.filter((it) => it.booking_id !== id)
        if (v.starts_at && onThisDay(v.starts_at)) {
          const moved = itemsFromView(op, status)
          // Keep the board's own item ids where there were some.
          items.push(...moved.map((it, i) => ({ ...it, id: current[i]?.id ?? it.id })))
        }
        break
      }
      case 'booking.edit':
        if ('notes' in op.view) items = items.map((it) => (it.booking_id === id ? { ...mark(it), has_notes: Boolean(op.view.notes) } : it))
        break
      case 'therapist.clock_in':
      case 'therapist.clock_out': {
        if (!isToday) break
        const tid = String(op.payload.therapist_id)
        const inNow = op.kind === 'therapist.clock_in'
        therapists = therapists.map((t) => (t.id === tid ? { ...t, clocked_in_at: inNow ? (t.clocked_in_at ?? op.at) : null } : t))
        break
      }
    }
  }
  return { ...board, items, therapists }
}

export function bookingFromView(op: Op): Booking {
  const v = op.view
  const p = op.payload as Json
  const guests = v.guests ?? []
  const subtotal = guests.reduce((s, g) => s + Number(g.price), 0)
  const id = String(p.id)
  return {
    id,
    branch_id: String(p.branch_id),
    status: p.check_in_now ? 'checked_in' : 'booked',
    client: v.client ?? { id: String(p.client_id), name: 'Guest', mobile: null, notes: null, allergies: null },
    channel_id: String(p.channel_id),
    channel_name: v.channel_name ?? '',
    service_id: v.service_id ?? '',
    service_name: v.service_name ?? '',
    variant_id: String(p.variant_id),
    variant_label: v.variant_label ?? '',
    booking_type: v.booking_type,
    guest_count: guests.length,
    starts_at: v.starts_at ?? String(p.starts_at),
    ends_at: v.ends_at ?? '',
    subtotal: subtotal.toFixed(2),
    discount: null,
    total: subtotal.toFixed(2),
    notes: (p.notes as string | null) ?? null,
    amount_paid: null,
    cancel_reason: null,
    created_at: op.at,
    items: guests.map((g, i) => ({
      id: `${id}:${i}`,
      therapist_id: g.therapist_id,
      therapist_name: g.therapist_name,
      bed_id: g.bed_id,
      bed_label: g.bed_label,
      room_id: g.room_id,
      room_name: g.room_name,
      guest_name: g.guest_name,
      starts_at: v.starts_at ?? '',
      ends_at: v.ends_at ?? '',
      blocked_until: v.blocked_until ?? '',
      price: g.price,
      therapist_requested: g.therapist_requested,
      preferred_gender: g.preferred_gender,
    })),
    payments: [],
    events: [{ event_type: 'booking.created', payload: {}, user_name: `${op.userName} (offline)`, occurred_at: op.at }],
    unsynced: true,
  }
}

export function overlayBooking(data: Booking | null, bookingId: string, ops: Op[]): Booking | null {
  let b = data
  for (const op of ops) {
    if (op.bookingId !== bookingId) continue
    if (op.kind === 'booking.create') {
      if (!b) b = bookingFromView(op)
      continue
    }
    if (!b) continue
    const v = op.view
    const event = (event_type: string, payload: Json = {}) => ({
      event_type,
      payload,
      user_name: `${op.userName} (offline)`,
      occurred_at: op.at,
    })
    switch (op.kind) {
      case 'booking.status': {
        const to = op.payload.to as BookingStatus
        const next: Booking = { ...b, status: to, unsynced: true, events: [...b.events, event(`booking.${to}`)] }
        if (op.payload.reason) next.cancel_reason = String(op.payload.reason)
        if (to === 'completed' && v.payments) {
          const payments: Payment[] = v.payments.map((l, i) => ({
            id: l.id ?? `${op.id}:${i}`,
            booking_id: b!.id,
            method_id: l.method_id,
            method_name: l.method_name,
            kind: l.kind,
            amount: l.amount,
            reference: l.reference,
            status: l.kind === 'cashless' ? 'pending' : 'not_needed',
            recorded_by_name: `${op.userName} (not sent yet)`,
            recorded_at: op.at,
            checked_by_name: null,
            checked_at: null,
            check_note: null,
            attachments: 0,
          }))
          next.payments = [...b.payments, ...payments]
          next.amount_paid = next.payments.reduce((s, x) => s + Number(x.amount), 0).toFixed(2)
        }
        b = next
        break
      }
      case 'booking.reschedule':
        b = {
          ...b,
          unsynced: true,
          starts_at: v.starts_at ?? b.starts_at,
          ends_at: v.ends_at ?? b.ends_at,
          variant_id: String(op.payload.variant_id ?? b.variant_id),
          variant_label: v.variant_label ?? b.variant_label,
          items: b.items.map((it, i) => {
            const g = v.guests?.[i]
            return g
              ? {
                  ...it,
                  therapist_id: g.therapist_id,
                  therapist_name: g.therapist_name,
                  bed_id: g.bed_id,
                  bed_label: g.bed_label,
                  room_id: g.room_id,
                  room_name: g.room_name,
                  price: g.price,
                  starts_at: v.starts_at ?? it.starts_at,
                  ends_at: v.ends_at ?? it.ends_at,
                  blocked_until: v.blocked_until ?? it.blocked_until,
                }
              : it
          }),
          events: [...b.events, event('booking.rescheduled', { to: { starts_at: v.starts_at, therapists: (v.guests ?? []).map((g) => g.therapist_id) } })],
        }
        if (v.guests) {
          const subtotal = v.guests.reduce((s, g) => s + Number(g.price), 0)
          b = { ...b, subtotal: subtotal.toFixed(2), total: (subtotal - Number(b.discount?.amount ?? 0)).toFixed(2) }
        }
        break
      case 'booking.edit':
        b = {
          ...b,
          unsynced: true,
          notes: 'notes' in v ? (v.notes ?? null) : b.notes,
          channel_id: v.channel_id ?? b.channel_id,
          channel_name: v.channel_name ?? b.channel_name,
          events: [...b.events, event('booking.edited')],
        }
        break
      case 'booking.discount': {
        const d = v.discount
        const discount = d ? { code_id: '', code: d.code, description: d.description, amount: d.amount } : null
        b = {
          ...b,
          unsynced: true,
          discount,
          total: (Number(b.subtotal) - Number(d?.amount ?? 0)).toFixed(2),
          events: [...b.events, d ? event('discount.applied', { code: d.code, amount: d.amount }) : event('discount.removed', { code: b.discount?.code })],
        }
        break
      }
    }
  }
  return b
}

function overlayTherapists(list: Therapist[], ops: Op[]): Therapist[] {
  let out = list
  for (const op of ops) {
    if (op.kind !== 'therapist.clock_in' && op.kind !== 'therapist.clock_out') continue
    const tid = String(op.payload.therapist_id)
    out = out.map((t) => (t.id === tid ? { ...t, clocked_in: op.kind === 'therapist.clock_in' } : t))
  }
  return out
}

function expenses(ops: Op[]): Op[] {
  return ops.filter((o) => o.kind === 'petty_cash.expense')
}

function overlayAccounts(list: FundAccount[], ops: Op[]): FundAccount[] {
  const out = expenses(ops)
  if (out.length === 0) return list
  return list.map((a) => {
    const spent = out.filter((o) => o.payload.account_id === a.id).reduce((s, o) => s + Number(o.payload.amount), 0)
    return spent ? { ...a, balance: (Number(a.balance) - spent).toFixed(2), available: (Number(a.available) - spent).toFixed(2) } : a
  })
}

function overlayEntries(list: FundEntryList, q: URLSearchParams, ops: Op[]): FundEntryList {
  const account = q.get('account_id')
  const from = q.get('date_from') ?? ''
  const to = q.get('date_to') ?? '9999-12-31'
  const mine = expenses(ops).filter(
    (o) =>
      o.payload.account_id === account &&
      (o.view.business_date ?? '') >= from &&
      (o.view.business_date ?? '') <= to &&
      !list.items.some((e) => e.id === o.payload.id),
  )
  if (mine.length === 0) return list
  const extra: FundEntry[] = mine.map((o) => ({
    kind: 'transaction',
    id: String(o.payload.id),
    account_id: String(o.payload.account_id),
    account_name: o.view.account_name ?? '',
    branch_id: o.branchId,
    branch_name: null,
    business_date: o.view.business_date ?? '',
    at: o.at,
    direction: 'out',
    amount: Number(o.payload.amount).toFixed(2),
    category_id: (o.payload.category_id as string) ?? null,
    category_name: o.view.category_name ?? null,
    description: (o.payload.description as string) ?? null,
    reference: (o.payload.reference as string) ?? null,
    recorded_by_name: `${o.userName} (not sent yet)`,
    other_account_name: null,
    booking_id: null,
    client_name: null,
    payment_status: null,
    voided: false,
    void_reason: null,
    can_void: false,
    attachments: 0,
  }))
  const out = extra.reduce((s, e) => s + Number(e.amount), 0)
  return {
    ...list,
    items: [...extra.reverse(), ...list.items],
    money_out: (Number(list.money_out) + out).toFixed(2),
    closing_balance: list.closing_balance === null ? null : (Number(list.closing_balance) - out).toFixed(2),
  }
}

/** Clients added offline, found by the same search the server does (name or mobile). */
export function clientMatches(c: Pick<Client, 'name' | 'mobile'>, term: string): boolean {
  const t = term.trim().toLowerCase()
  if (!t) return true
  if (c.name.toLowerCase().includes(t)) return true
  const digits = t.replace(/\D/g, '')
  return digits.length >= 3 && (c.mobile ?? '').replace(/\D/g, '').includes(digits.replace(/^0+/, ''))
}

function overlayClients(list: Client[], q: URLSearchParams, ops: Op[]): Client[] {
  const term = q.get('q') ?? ''
  const added = ops
    .filter((o) => o.kind === 'client.create')
    .map((o) => ({ ...(o.payload as unknown as Client), email: (o.payload.email as string) ?? null, gender: null, notes: null }))
    .filter((c) => clientMatches(c, term) && !list.some((x) => x.id === c.id))
  return added.length ? [...added, ...list] : list
}
