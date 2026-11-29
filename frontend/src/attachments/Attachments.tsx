import { useEffect, useRef, useState } from 'react'
import type { ChangeEvent, FormEvent } from 'react'
import { api } from '../api'
import type { Attachment, AttachmentList, AttachmentOwner } from '../api'
import { useAttachmentsOn } from './config'
import { Drawer, ErrorNote } from '../components/ui'
import { useAction, useLoad } from '../components/hooks'
import { ACCEPT, attachFile, dropAttachment, onAttachmentSent, retryAttachment, usePendingAttachments } from './queue'
import type { Pending } from './queue'
import { isOffline } from '../offline/status'

function isImage(type: string): boolean {
  return type.startsWith('image/')
}

/** A local preview of a file on this computer (revoked when no longer shown). */
function useBlobUrl(blob: Blob | null): string | null {
  const [url, setUrl] = useState<string | null>(null)
  useEffect(() => {
    if (!blob) return
    const u = URL.createObjectURL(blob)
    setUrl(u)
    return () => URL.revokeObjectURL(u)
  }, [blob])
  return url
}

function Thumb({ type, url, name }: { type: string; url: string | null; name: string }) {
  if (url && isImage(type)) return <img className="att-thumb" src={url} alt={name} loading="lazy" />
  return (
    <span className="att-thumb att-doc" aria-hidden="true">
      {type === 'application/pdf' ? 'PDF' : 'File'}
    </span>
  )
}

/** Files picked in a form before the payment or entry exists; sent right after it is saved. */
export function PhotoPicker({ files, onChange, label = 'Attach receipt photo' }: { files: File[]; onChange: (f: File[]) => void; label?: string }) {
  const on = useAttachmentsOn()
  const input = useRef<HTMLInputElement>(null)
  if (!on) return null
  function picked(e: ChangeEvent<HTMLInputElement>) {
    const more = [...(e.target.files ?? [])]
    e.target.value = ''
    onChange([...files, ...more].slice(0, 10))
  }
  return (
    <div className="att-picker">
      <input ref={input} type="file" accept={ACCEPT} multiple hidden onChange={picked} />
      <button type="button" className="ghost" onClick={() => input.current?.click()}>
        📎 {label}
      </button>
      {files.length > 0 && (
        <ul className="att-picked">
          {files.map((f, i) => (
            <PickedFile key={`${f.name}-${i}`} file={f} onRemove={() => onChange(files.filter((_, n) => n !== i))} />
          ))}
        </ul>
      )}
    </div>
  )
}

function PickedFile({ file, onRemove }: { file: File; onRemove: () => void }) {
  const url = useBlobUrl(file)
  return (
    <li>
      <Thumb type={file.type} url={url} name={file.name} />
      <button type="button" className="ghost small-btn" onClick={onRemove} aria-label={`Do not attach ${file.name}`}>
        ✕
      </button>
    </li>
  )
}

/** "📎 2" on a row; opens the files of that payment or entry. */
export function FilesButton({
  ownerType,
  ownerId,
  count,
  title,
  onChanged,
}: {
  ownerType: AttachmentOwner
  ownerId: string
  count: number
  title: string
  onChanged?: () => void
}) {
  const on = useAttachmentsOn()
  const [open, setOpen] = useState(false)
  const waiting = usePendingAttachments(ownerId).length
  // A photo for this row was just sent: show the new count.
  useEffect(() => onAttachmentSent((id) => id === ownerId && onChanged?.()), [ownerId, onChanged])
  if (!on && count === 0) return null
  const n = count + waiting
  return (
    <>
      <button
        type="button"
        className={`ghost att-button ${n ? 'has-files' : ''}`}
        onClick={() => setOpen(true)}
        aria-label={n ? `${n} photo${n === 1 ? '' : 's'} attached` : 'Attach a photo'}
        title={n ? 'Photos and receipts' : 'Attach a photo'}
      >
        📎{n > 0 ? ` ${n}` : ''}
        {waiting > 0 && <span className="att-dot" aria-hidden="true" />}
      </button>
      {open && (
        <Drawer title={title} onClose={() => setOpen(false)}>
          <AttachmentsPanel ownerType={ownerType} ownerId={ownerId} onChanged={onChanged} />
        </Drawer>
      )}
    </>
  )
}

/** The files of one payment or ledger entry: see, add, remove or replace them. */
export function AttachmentsPanel({ ownerType, ownerId, onChanged }: { ownerType: AttachmentOwner; ownerId: string; onChanged?: () => void }) {
  const [showRemoved, setShowRemoved] = useState(false)
  const list = useLoad(
    () => api<AttachmentList>(`/attachments?owner_type=${ownerType}&owner_id=${ownerId}&include_removed=${showRemoved}`),
    [ownerType, ownerId, showRemoved],
  )
  const pending = usePendingAttachments(ownerId)
  const { busy, error, run } = useAction()
  const input = useRef<HTMLInputElement>(null)
  const reload = list.reload

  useEffect(
    () =>
      onAttachmentSent((id) => {
        if (id !== ownerId) return
        void reload()
        onChanged?.()
      }),
    [ownerId, reload, onChanged],
  )

  async function add(e: ChangeEvent<HTMLInputElement>) {
    const files = [...(e.target.files ?? [])]
    e.target.value = ''
    await run(async () => {
      for (const f of files) await attachFile(ownerType, ownerId, f)
    })
  }

  const data = list.data
  const items = data?.items ?? []
  const live = items.filter((a) => !a.removed)
  // Offline the list cannot load, but a photo can still be taken: it is sent later.
  const canAdd = data ? data.can_add : isOffline()
  return (
    <div className="att-panel stack">
      {list.error && !data && isOffline() ? (
        <p className="note small">Offline. Photos added now are sent when the internet is back.</p>
      ) : (
        <ErrorNote message={list.error} />
      )}
      {data && !data.enabled && <p className="muted">Photo storage is not set up yet. Ask an admin.</p>}
      {data?.locked_because && (
        <p className="note small">{data.locked_because}. Photos can no longer be removed, only replaced with a note.</p>
      )}
      {data && live.length === 0 && pending.length === 0 && <p className="muted">No photos yet.</p>}
      <ul className="att-list">
        {pending.map((p) => (
          <PendingRow key={p.id} p={p} />
        ))}
        {items.map((a) => (
          <FileRow key={a.id} a={a} locked={!!data?.locked_because} onChanged={() => void reload().then(() => onChanged?.())} />
        ))}
      </ul>
      {canAdd && (
        <div>
          <input ref={input} type="file" accept={ACCEPT} multiple hidden onChange={(e) => void add(e)} />
          <button className="primary" disabled={busy} onClick={() => input.current?.click()}>
            📎 Add a photo or PDF
          </button>
          <p className="muted small">On a phone this opens the camera. Photos are made smaller before sending.</p>
        </div>
      )}
      <ErrorNote message={error} />
      {data && (
        <label className="check-row small">
          <input type="checkbox" checked={showRemoved} onChange={(e) => setShowRemoved(e.target.checked)} /> Show removed and replaced
        </label>
      )}
    </div>
  )
}

function PendingRow({ p }: { p: Pending }) {
  const url = useBlobUrl(p.blob)
  return (
    <li className={`att-item ${p.state === 'failed' ? 'flagged' : ''}`}>
      <Thumb type={p.contentType} url={url} name={p.filename} />
      <div className="att-meta">
        <strong>{p.filename}</strong>
        <div className="muted small">
          {p.state === 'failed' ? 'Not sent' : 'Not sent yet'}
          {p.message && ` · ${p.message}`}
        </div>
        {p.state === 'failed' && (
          <div>
            <button className="ghost small-btn" onClick={() => void retryAttachment(p.id)}>
              Try again
            </button>{' '}
            <button className="ghost small-btn" onClick={() => void dropAttachment(p.id)}>
              Discard
            </button>
          </div>
        )}
      </div>
    </li>
  )
}

function FileRow({ a, locked, onChanged }: { a: Attachment; locked: boolean; onChanged: () => void }) {
  const [mode, setMode] = useState<'view' | 'remove' | 'replace'>('view')
  const [note, setNote] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const { busy, error, run } = useAction()
  const name = a.filename ?? (a.content_type === 'application/pdf' ? 'Document.pdf' : 'Photo')

  async function submit(e: FormEvent) {
    e.preventDefault()
    const ok = await run(async () => {
      if (mode === 'remove') await api(`/attachments/${a.id}/remove`, { method: 'POST', json: { note: note.trim() } })
      else if (file) await attachFile(a.owner_type, a.owner_id, file, { replacesId: a.id, note: note.trim() || undefined })
    })
    if (ok) {
      setMode('view')
      setNote('')
      setFile(null)
      if (mode === 'remove') onChanged()
    }
  }

  return (
    <li className={`att-item ${a.removed ? 'voided' : ''}`}>
      {a.url ? (
        <a href={a.url} target="_blank" rel="noreferrer" aria-label={`Open ${name}`}>
          <Thumb type={a.content_type} url={a.url} name={name} />
        </a>
      ) : (
        <Thumb type={a.content_type} url={null} name={name} />
      )}
      <div className="att-meta">
        {a.url ? (
          <a href={a.url} target="_blank" rel="noreferrer">
            {name}
          </a>
        ) : (
          <strong>{name}</strong>
        )}
        <div className="muted small">
          {a.uploaded_by_name && `By ${a.uploaded_by_name}`}
          {a.replaces_id && ' · replaces an earlier photo'}
        </div>
        {a.removed && (
          <div className="small">
            <span className="pill pill-void">{a.remove_note ?? 'Removed'}</span>
            {a.removed_by_name && <span className="muted"> by {a.removed_by_name}</span>}
          </div>
        )}
        {!a.removed && mode === 'view' && (
          <div>
            {a.can_remove && (
              <button className="ghost small-btn" onClick={() => setMode('remove')}>
                Remove
              </button>
            )}{' '}
            <button className="ghost small-btn" onClick={() => setMode('replace')}>
              Replace
            </button>
          </div>
        )}
        {mode !== 'view' && (
          <form className="inline-form compact column" onSubmit={submit}>
            {mode === 'replace' && (
              <input type="file" accept={ACCEPT} aria-label="New photo" onChange={(e) => setFile(e.target.files?.[0] ?? null)} required />
            )}
            <input
              value={note}
              onChange={(e) => setNote(e.target.value)}
              placeholder={mode === 'remove' ? 'Why? e.g. wrong photo' : locked ? 'Why replace it? (required)' : 'Why? (optional)'}
              aria-label="Note"
              required={mode === 'remove' || locked}
              maxLength={500}
            />
            <div className="form-actions">
              <button className={mode === 'remove' ? 'danger' : 'primary'} disabled={busy}>
                {mode === 'remove' ? 'Remove' : 'Replace'}
              </button>
              <button type="button" className="ghost" onClick={() => setMode('view')}>
                Back
              </button>
            </div>
          </form>
        )}
        <ErrorNote message={error} />
      </div>
    </li>
  )
}
