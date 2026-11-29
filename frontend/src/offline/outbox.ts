// Changes made while offline wait here, on this computer, and are sent to the server in
// the order they were made as soon as it can be reached. Each change has its own id, so
// sending one twice (say the answer was lost) does not apply it twice.

import { useSyncExternalStore } from 'react'
import * as idb from './idb'
import { isNetworkError, isOffline, markOffline, subscribe as onConnection } from './status'
import { setCached } from './cache'
import type { Notice, Op, OpKind, OpView } from './types'

const OPS_KEY = 'outbox'
const NOTICES_KEY = 'notices'
const BATCH = 25

export interface Me {
  id: string
  name: string
  tenant_id: string
}

type Sender = (ops: { id: string; kind: OpKind; at: string; payload: unknown }[]) => Promise<SyncResult[]>

export interface SyncResult {
  id: string
  outcome: 'ok' | 'conflict' | 'held' | 'failed'
  message: string | null
  data: Record<string, unknown> | null
}

interface State {
  ops: Op[]
  notices: Notice[]
  sending: boolean
  loaded: boolean
}

let state: State = { ops: [], notices: [], sending: false, loaded: false }
const listeners = new Set<() => void>()
let me: Me | null = null
let send: Sender | null = null
let afterSync: (() => void)[] = []

function emit(patch: Partial<State>) {
  state = { ...state, ...patch }
  for (const l of listeners) l()
}

async function save() {
  await idb.set(OPS_KEY, state.ops)
  await idb.set(NOTICES_KEY, state.notices)
}

export async function loadOutbox(): Promise<void> {
  if (state.loaded) return
  const [ops, notices] = await Promise.all([idb.get<Op[]>(OPS_KEY), idb.get<Notice[]>(NOTICES_KEY)])
  emit({ ops: ops ?? [], notices: notices ?? [], loaded: true })
}

/** Who is signed in: only their own changes are sent with their sign-in. */
export function setOutboxUser(user: Me | null): void {
  me = user
  if (user) void flush()
}

export function setSender(fn: Sender): void {
  send = fn
}

/** Run `fn` after each round of sending (to reload the board, the clash list...). */
export function onSynced(fn: () => void): () => void {
  afterSync.push(fn)
  return () => {
    afterSync = afterSync.filter((f) => f !== fn)
  }
}

function mine(op: Op): boolean {
  return !!me && op.userId === me.id && op.tenantId === me.tenant_id
}

/** Changes that still count on this computer (shown on the board until sent). */
export function activeOps(branchId?: string): Op[] {
  return state.ops.filter((o) => o.state !== 'failed' && (!branchId || o.branchId === branchId))
}

/** True while changes are waiting to be sent: new ones then queue behind them. */
export function hasWaiting(): boolean {
  return state.ops.some((o) => o.state === 'pending' && mine(o))
}

export function newId(): string {
  const c: Crypto = globalThis.crypto
  if (typeof c.randomUUID === 'function') return c.randomUUID()
  // Pages not served over HTTPS have no randomUUID: make a random v4 UUID by hand.
  const b = c.getRandomValues(new Uint8Array(16))
  b[6] = (b[6] & 0x0f) | 0x40
  b[8] = (b[8] & 0x3f) | 0x80
  const h = [...b].map((x) => x.toString(16).padStart(2, '0')).join('')
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`
}

export async function enqueue(spec: {
  kind: OpKind
  payload: Record<string, unknown>
  view: OpView
  branchId: string
  bookingId?: string
}): Promise<Op> {
  if (!me) throw new Error('Sign in first')
  await loadOutbox()
  const op: Op = {
    id: newId(),
    at: new Date().toISOString(),
    userId: me.id,
    userName: me.name,
    tenantId: me.tenant_id,
    state: 'pending',
    ...spec,
  }
  emit({ ops: [...state.ops, op] })
  await save()
  if (!isOffline()) void flush()
  return op
}

let flushing: Promise<void> | null = null

/** Send waiting changes now (no-op while offline or already sending). */
export function flush(): Promise<void> {
  if (!flushing) flushing = doFlush().finally(() => (flushing = null))
  return flushing
}

async function doFlush(): Promise<void> {
  await loadOutbox()
  if (isOffline() || !send || !me) return
  let sentAny = false
  emit({ sending: true })
  try {
    for (;;) {
      const batch = state.ops.filter((o) => (o.state === 'pending' || o.state === 'held') && mine(o)).slice(0, BATCH)
      if (batch.length === 0) break
      let results: SyncResult[]
      try {
        results = await send(batch.map(({ id, kind, at, payload }) => ({ id, kind, at, payload })))
      } catch (e) {
        if (isNetworkError(e)) markOffline()
        break // signed out, or the server failed: try again later
      }
      sentAny = true
      const progressed = apply(results)
      await save()
      // Only changes waiting on a clash are left: stop until the clash is fixed.
      if (!progressed) break
    }
  } finally {
    emit({ sending: false })
  }
  if (sentAny) for (const fn of afterSync) fn()
}

/** Apply the server's answers. Returns false when nothing moved forward. */
function apply(results: SyncResult[]): boolean {
  let ops = [...state.ops]
  const notices = [...state.notices]
  let progressed = false
  for (const r of results) {
    const op = ops.find((o) => o.id === r.id)
    if (!op) continue
    if (r.outcome === 'held') {
      ops = ops.map((o) => (o.id === r.id ? { ...o, state: 'held' } : o))
      continue
    }
    progressed = true
    if (r.outcome === 'failed') {
      ops = ops.map((o) => (o.id === r.id ? { ...o, state: 'failed', message: r.message ?? 'Not accepted' } : o))
      continue
    }
    ops = ops.filter((o) => o.id !== r.id)
    const data = r.data ?? {}
    if (op.kind === 'booking.create' && r.outcome === 'ok') {
      void setCached(`/bookings/${String(data.id)}`, data)
      if (data.auto_fixed) {
        const items = (data.items as { therapist_name: string; room_name: string; bed_label: string }[]) ?? []
        notices.push({
          id: op.id,
          at: new Date().toISOString(),
          bookingId: String(data.id),
          title: `${op.view.client?.name ?? 'A booking'} was moved automatically`,
          message: `${String(data.auto_fixed)}. Now with ${items.map((i) => `${i.therapist_name} in ${i.room_name} · ${i.bed_label}`).join(' and ')}.`,
        })
      }
    }
    if (op.kind === 'client.create' && r.outcome === 'ok' && data.id && data.id !== op.payload.id) {
      // That mobile number was already a client's: later changes use that client.
      const from = String(op.payload.id)
      const to = String(data.id)
      ops = ops.map((o) => (o.kind === 'booking.create' ? { ...o, payload: swapClient(o.payload, from, to) } : o))
    }
  }
  emit({ ops, notices })
  return progressed
}

function swapClient(p: Record<string, unknown>, from: string, to: string): Record<string, unknown> {
  const guests = ((p.guests as Record<string, unknown>[]) ?? []).map((g) => (g.guest_client_id === from ? { ...g, guest_client_id: to } : g))
  return { ...p, client_id: p.client_id === from ? to : p.client_id, guests }
}

/** The booking's clash was fixed (or it was cancelled): send what waited on it. */
export async function releaseHeld(bookingId: string, drop = false): Promise<void> {
  const ops = drop
    ? state.ops.filter((o) => !(o.bookingId === bookingId && o.state === 'held'))
    : state.ops.map((o) => (o.bookingId === bookingId && o.state === 'held' ? { ...o, state: 'pending' as const } : o))
  emit({ ops })
  await save()
  void flush()
}

export async function retry(opId: string): Promise<void> {
  emit({ ops: state.ops.map((o) => (o.id === opId ? { ...o, state: 'pending', message: undefined } : o)) })
  await save()
  void flush()
}

export async function dismissOp(opId: string): Promise<void> {
  emit({ ops: state.ops.filter((o) => o.id !== opId) })
  await save()
}

export async function dismissNotice(id: string): Promise<void> {
  emit({ notices: state.notices.filter((n) => n.id !== id) })
  await save()
}

export function subscribe(fn: () => void): () => void {
  listeners.add(fn)
  return () => listeners.delete(fn)
}

export function useOutbox(): State {
  return useSyncExternalStore(subscribe, () => state)
}

// Back online: send what waited.
onConnection(() => {
  if (!isOffline()) void flush()
})
if (typeof window !== 'undefined') {
  window.setInterval(() => {
    if (!isOffline() && hasWaiting()) void flush()
  }, 30_000)
}
