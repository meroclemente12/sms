// Photos and PDFs waiting to be sent. Every file goes through here, online or not: it is
// made smaller, kept on this computer (IndexedDB) and sent as soon as the server can be
// reached and the payment or entry it belongs to is there. A photo taken offline for
// petty cash, say, waits until that expense has been sent, then follows it.
//
// Sending a file takes three steps (see backend app/api/attachments.py): ask for an upload
// link, PUT the file straight to storage, then tell the server it is done.

import { useSyncExternalStore } from 'react'
import { api, ApiError, OfflineError } from '../api'
import type { Attachment, AttachmentOwner, UploadOut } from '../api'
import * as idb from '../offline/idb'
import { newId, onSynced } from '../offline/outbox'
import { isNetworkError, isOffline, markOffline, subscribe as onConnection } from '../offline/status'

const KEY = 'attachments'

export interface Pending {
  id: string
  ownerType: AttachmentOwner
  ownerId: string
  blob: Blob
  contentType: string
  filename: string
  /** Replace this file (with a note, once the payment is verified). */
  replacesId?: string
  note?: string
  at: string
  userId: string
  tenantId: string
  /** 'waiting': the payment or entry is not on the server yet. */
  state: 'pending' | 'waiting' | 'failed'
  message?: string
}

interface State {
  items: Pending[]
  loaded: boolean
}

let state: State = { items: [], loaded: false }
const listeners = new Set<() => void>()
const sentListeners = new Set<(ownerId: string) => void>()
let me: { id: string; tenant_id: string } | null = null

function emit(patch: Partial<State>) {
  state = { ...state, ...patch }
  for (const l of listeners) l()
}

async function save() {
  await idb.set(KEY, state.items)
}

async function load() {
  if (state.loaded) return
  const items = (await idb.get<Pending[]>(KEY)) ?? []
  emit({ items: [...items, ...state.items.filter((i) => !items.some((x) => x.id === i.id))], loaded: true })
}

export function setAttachmentUser(user: { id: string; tenant_id: string } | null): void {
  me = user
  if (user) void flushAttachments()
}

function mine(p: Pending): boolean {
  return !!me && p.userId === me.id && p.tenantId === me.tenant_id
}

// --- Making photos smaller ---------------------------------------------------------------

const MAX_SIDE = 1600
const TARGET_BYTES = 300 * 1024
export const MAX_BYTES = 10 * 1024 * 1024
const ACCEPTED = ['image/jpeg', 'image/png', 'image/webp', 'application/pdf']
export const ACCEPT = 'image/*,application/pdf'

function decode(file: Blob): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file)
    const img = new Image()
    img.onload = () => {
      URL.revokeObjectURL(url)
      resolve(img)
    }
    img.onerror = () => {
      URL.revokeObjectURL(url)
      reject(new Error('This photo could not be opened here. Save it as JPEG (or take a screenshot of it) and try again.'))
    }
    img.src = url
  })
}

function toJpeg(canvas: HTMLCanvasElement, quality: number): Promise<Blob> {
  return new Promise((resolve, reject) =>
    canvas.toBlob((b) => (b ? resolve(b) : reject(new Error('The photo could not be made smaller'))), 'image/jpeg', quality),
  )
}

/** A photo becomes a JPEG of at most 1600 px a side, about 300 KB; a PDF is kept as is. */
export async function shrink(file: File): Promise<{ blob: Blob; contentType: string; filename: string }> {
  const name = file.name || 'photo.jpg'
  if (file.type === 'application/pdf') {
    if (file.size > MAX_BYTES) throw new Error('This PDF is too big. The limit is 10 MB.')
    return { blob: file, contentType: file.type, filename: name }
  }
  if (file.type && !file.type.startsWith('image/')) throw new Error('Only photos and PDF files can be attached')
  const img = await decode(file)
  const scale = Math.min(1, MAX_SIDE / Math.max(img.naturalWidth, img.naturalHeight))
  const canvas = document.createElement('canvas')
  canvas.width = Math.max(1, Math.round(img.naturalWidth * scale))
  canvas.height = Math.max(1, Math.round(img.naturalHeight * scale))
  const ctx = canvas.getContext('2d')
  if (!ctx) throw new Error('The photo could not be made smaller')
  // White behind see-through PNGs, which JPEG cannot keep.
  ctx.fillStyle = '#fff'
  ctx.fillRect(0, 0, canvas.width, canvas.height)
  ctx.drawImage(img, 0, 0, canvas.width, canvas.height)
  let blob = await toJpeg(canvas, 0.82)
  for (const q of [0.7, 0.6, 0.5]) {
    if (blob.size <= TARGET_BYTES) break
    blob = await toJpeg(canvas, q)
  }
  // Already a small JPEG / PNG / WebP: keep the original if it is smaller still.
  if (ACCEPTED.includes(file.type) && file.size <= blob.size && scale === 1) {
    return { blob: file, contentType: file.type, filename: name }
  }
  return { blob, contentType: 'image/jpeg', filename: name.replace(/\.[^.]+$/, '') + '.jpg' }
}

// --- Queue -------------------------------------------------------------------------------

/** Keep a picked file to be sent for this payment / entry, and send it when possible. */
export async function attachFile(
  ownerType: AttachmentOwner,
  ownerId: string,
  file: File,
  extra: { replacesId?: string; note?: string } = {},
): Promise<void> {
  if (!me) throw new Error('Sign in first')
  const small = await shrink(file)
  await load()
  const item: Pending = {
    id: newId(),
    ownerType,
    ownerId,
    ...small,
    ...extra,
    at: new Date().toISOString(),
    userId: me.id,
    tenantId: me.tenant_id,
    state: 'pending',
  }
  emit({ items: [...state.items, item] })
  await save()
  void flushAttachments()
}

/** Files picked in a form, sent once the payment or entry has its id. */
export async function attachAll(ownerType: AttachmentOwner, ownerId: string, files: File[]): Promise<string | null> {
  const problems: string[] = []
  for (const f of files) {
    try {
      await attachFile(ownerType, ownerId, f)
    } catch (e) {
      problems.push(`${f.name}: ${e instanceof Error ? e.message : String(e)}`)
    }
  }
  return problems.length ? problems.join('; ') : null
}

async function sendOne(p: Pending): Promise<Attachment> {
  const up = await api<UploadOut>('/attachments', {
    method: 'POST',
    json: {
      id: p.id,
      owner_type: p.ownerType,
      owner_id: p.ownerId,
      content_type: p.contentType,
      size_bytes: p.blob.size,
      filename: p.filename,
      replaces_id: p.replacesId ?? null,
      note: p.note ?? null,
    },
  })
  if (up.upload_url) {
    let res: Response
    try {
      // Straight to storage: no sign-in header (the link itself is the permission).
      res = await fetch(up.upload_url, { method: 'PUT', headers: up.upload_headers, body: p.blob })
    } catch (e) {
      if (isNetworkError(e)) throw new OfflineError()
      throw e
    }
    if (!res.ok) throw new ApiError(res.status, `The photo could not be sent (${res.status}). It will be tried again.`)
  }
  return api<Attachment>(`/attachments/${p.id}/done`, { method: 'POST' })
}

let flushing: Promise<void> | null = null

export function flushAttachments(): Promise<void> {
  if (!flushing) flushing = doFlush().finally(() => (flushing = null))
  return flushing
}

async function doFlush(): Promise<void> {
  await load()
  if (isOffline() || !me) return
  for (const p of state.items.filter((i) => i.state !== 'failed' && mine(i))) {
    try {
      await sendOne(p)
      emit({ items: state.items.filter((i) => i.id !== p.id) })
      await save()
      for (const fn of sentListeners) fn(p.ownerId)
    } catch (e) {
      if (e instanceof OfflineError || isNetworkError(e)) {
        markOffline()
        return
      }
      if (e instanceof ApiError && e.status === 404 && !p.replacesId) {
        // The payment or entry was made offline and is not on the server yet.
        update(p.id, { state: 'waiting', message: 'Waiting for the entry to be sent first' })
        continue
      }
      if (e instanceof ApiError && (e.status >= 500 || e.status === 409 || e.status === 403)) {
        // Server trouble, or the file did not arrive: try again on the next round.
        update(p.id, { state: 'pending', message: e.message })
        continue
      }
      update(p.id, { state: 'failed', message: e instanceof Error ? e.message : String(e) })
    }
  }
  await save()
}

function update(id: string, patch: Partial<Pending>) {
  emit({ items: state.items.map((i) => (i.id === id ? { ...i, ...patch } : i)) })
}

export async function retryAttachment(id: string): Promise<void> {
  update(id, { state: 'pending', message: undefined })
  await save()
  void flushAttachments()
}

export async function dropAttachment(id: string): Promise<void> {
  emit({ items: state.items.filter((i) => i.id !== id) })
  await save()
}

/** Run `fn` with the owner's id each time one of its files has been sent. */
export function onAttachmentSent(fn: (ownerId: string) => void): () => void {
  sentListeners.add(fn)
  return () => sentListeners.delete(fn)
}

function subscribe(fn: () => void): () => void {
  listeners.add(fn)
  return () => listeners.delete(fn)
}

/** Files on this computer not sent yet, for one payment / entry (or all). */
export function usePendingAttachments(ownerId?: string): Pending[] {
  const s = useSyncExternalStore(subscribe, () => state)
  return ownerId ? s.items.filter((i) => i.ownerId === ownerId) : s.items
}

// Back online, or offline changes were just sent: send what waited.
onConnection(() => {
  if (!isOffline()) void flushAttachments()
})
onSynced(() => void flushAttachments())
if (typeof window !== 'undefined') {
  void load()
  window.setInterval(() => {
    if (!isOffline() && state.items.some((i) => i.state !== 'failed' && mine(i))) void flushAttachments()
  }, 30_000)
}
