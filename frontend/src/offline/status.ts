// Is the server reachable? The desk is "offline" as soon as a request cannot reach the
// server (or the browser says the network is gone), and "online" again once a quick
// check of the server answers. The browser's own online flag alone is not trusted: a
// connected Wi-Fi with no internet still says online.

import { useSyncExternalStore } from 'react'

export const API_URL: string = import.meta.env.VITE_API_URL ?? 'http://localhost:8000'

export interface Connection {
  online: boolean
  /** When the desk went offline (ms), while offline. */
  since: number | null
}

let state: Connection = { online: true, since: null }
const listeners = new Set<() => void>()
let pinger: number | null = null
const PING_MS = 10_000

function emit(next: Connection) {
  state = next
  for (const l of listeners) l()
}

export function isOffline(): boolean {
  return !state.online
}

export function markOffline(): void {
  if (!state.online) return
  emit({ online: false, since: Date.now() })
  startPinging()
}

export function markOnline(): void {
  if (state.online) return
  emit({ online: true, since: null })
  stopPinging()
}

/** Ask the server if it is there. */
export async function ping(): Promise<boolean> {
  try {
    const res = await fetch(`${API_URL}/health`, { cache: 'no-store' })
    if (res.ok) {
      markOnline()
      return true
    }
  } catch {
    // still offline
  }
  markOffline()
  return false
}

function startPinging() {
  if (pinger !== null || typeof window === 'undefined') return
  pinger = window.setInterval(() => void ping(), PING_MS)
}

function stopPinging() {
  if (pinger !== null) window.clearInterval(pinger)
  pinger = null
}

if (typeof window !== 'undefined') {
  window.addEventListener('offline', () => markOffline())
  window.addEventListener('online', () => void ping())
}

export function subscribe(fn: () => void): () => void {
  listeners.add(fn)
  return () => listeners.delete(fn)
}

export function useConnection(): Connection {
  return useSyncExternalStore(subscribe, () => state)
}

/** True for the error fetch() throws when the request never reached the server. */
export function isNetworkError(e: unknown): boolean {
  return e instanceof TypeError || (e instanceof DOMException && e.name === 'AbortError')
}
