// The offline pack: a copy of what the desk needs to keep booking without the server,
// refreshed every few minutes while online. It also fills the saved-pages cache, so the
// screens open offline even if nobody looked at them today.

import * as idb from './idb'
import { setCached } from './cache'
import { isOffline } from './status'
import type { OfflinePack } from './types'

const REFRESH_MS = 5 * 60_000
const memory = new Map<string, OfflinePack>()

type Loader = <T>(path: string) => Promise<T>

export async function getPack(branchId: string): Promise<OfflinePack | null> {
  const hit = memory.get(branchId)
  if (hit) return hit
  const saved = await idb.get<OfflinePack>(`pack:${branchId}`)
  if (saved) memory.set(branchId, saved)
  return saved ?? null
}

/** Download a fresh pack and save it, with the pages it covers. */
export async function refreshPack(branchId: string, load: Loader): Promise<OfflinePack> {
  const pack = await load<OfflinePack>(`/branches/${branchId}/offline-pack?days=7`)
  memory.set(branchId, pack)
  await idb.set(`pack:${branchId}`, pack)
  const at = Date.parse(pack.generated_at) || Date.now()
  const pages: [string, unknown][] = [
    ['/channels', pack.channels],
    [`/branches/${branchId}/prices`, pack.prices],
    ['/services', pack.services],
    [`/branches/${branchId}/therapists`, pack.therapists],
    [`/branches/${branchId}/payment-methods`, pack.payment_methods],
    ...pack.boards.map((b): [string, unknown] => [`/branches/${branchId}/board?date=${b.date}&include_cancelled=false`, b]),
  ]
  for (const [path, data] of pages) await setCached(path, data, at)
  // Petty cash: its balance and the desk's expense categories (saved as they load).
  await Promise.all([load(`/accounts?branch_id=${branchId}`), load('/fund-categories')]).catch(() => {})
  for (const b of pack.bookings) {
    const old = await idb.get<{ at: number; data: { events?: unknown[] } }>(`get:/bookings/${b.id}`)
    // A booking opened earlier also has its history; keep that if it is as new.
    if (!old || old.at < at) await setCached(`/bookings/${b.id}`, { ...b, events: old?.data.events ?? [] }, at)
  }
  return pack
}

let timer: number | null = null
let current: string | null = null

/** Keep this branch's pack fresh while the app is open. */
export function keepPackFresh(branchId: string | null, load: Loader, onError?: (e: unknown) => void): void {
  if (timer !== null) window.clearInterval(timer)
  timer = null
  current = branchId
  if (!branchId) return
  const tick = () => {
    if (isOffline() || current !== branchId) return
    refreshPack(branchId, load).catch((e) => onError?.(e))
  }
  tick()
  timer = window.setInterval(tick, REFRESH_MS)
}

export function forgetPacks(): void {
  memory.clear()
}
