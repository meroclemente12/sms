import { useCallback, useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../api'
import type { Booking } from '../api'
import { useAuth } from '../auth'
import { Drawer } from '../components/ui'
import { dismissNotice, dismissOp, onSynced, retry, useOutbox } from '../offline/outbox'
import { getPack } from '../offline/pack'
import { subscribe as onConnection, useConnection } from '../offline/status'
import { clockIn, dayLabel, dayOf } from '../time'

interface Clash {
  booking: Booking
  problems: string[]
}

/** Bookings that clashed when they synced, kept current. */
function useClashes(branchId: string | null) {
  const [clashes, setClashes] = useState<Clash[]>([])
  const load = useCallback(() => {
    if (!branchId) return
    api<Clash[]>(`/branches/${branchId}/conflicts`)
      .then(setClashes)
      .catch(() => {})
  }, [branchId])
  useEffect(() => {
    load()
    const t = window.setInterval(load, 60_000)
    const off = onSynced(load)
    const offConn = onConnection(load)
    return () => {
      window.clearInterval(t)
      off()
      offConn()
    }
  }, [load])
  return { clashes, reload: load }
}

/** Under the top bar: offline or not, changes waiting to be sent, and what needs a look. */
export default function OfflineBar() {
  const { me, branch, isAccountant } = useAuth()
  const conn = useConnection()
  const { ops, notices, sending } = useOutbox()
  const deskBranch = !isAccountant && branch ? branch.id : null
  const { clashes, reload } = useClashes(deskBranch)
  const [open, setOpen] = useState(false)
  const [savedAt, setSavedAt] = useState<string | null>(null)
  const navigate = useNavigate()
  const tz = branch?.timezone ?? 'Asia/Manila'

  useEffect(() => {
    if (!deskBranch) return
    const read = () => void getPack(deskBranch).then((p) => setSavedAt(p?.generated_at ?? null))
    read()
    const t = window.setInterval(read, 30_000)
    return () => window.clearInterval(t)
  }, [deskBranch, conn.online])

  if (!me || !deskBranch) return null
  const mine = ops.filter((o) => o.userId === me.id && o.tenantId === me.tenant_id)
  const waiting = mine.filter((o) => o.state !== 'failed')
  const failed = mine.filter((o) => o.state === 'failed')
  const others = ops.filter((o) => o.userId !== me.id && o.state !== 'failed')
  const attention = clashes.length + failed.length + notices.length
  const count = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`

  function openBooking(b: { id: string; starts_at: string }) {
    setOpen(false)
    navigate(`/?booking=${b.id}&day=${dayOf(b.starts_at, tz)}`)
  }

  let text: string | null = null
  let kind = 'info'
  if (!conn.online) {
    kind = 'offline'
    text =
      `Offline since ${clockIn(new Date(conn.since ?? Date.now()).toISOString(), tz)}. ` +
      'You can keep booking, checking in and out, clocking therapists and using petty cash: it is saved on this computer and sent when the internet is back.'
    if (savedAt) text += ` Board as of ${dayLabel(dayOf(savedAt, tz))} ${clockIn(savedAt, tz)}.`
  } else if (waiting.length > 0) {
    text = sending ? `Sending ${count(waiting.length, 'change')} made offline…` : `${count(waiting.length, 'change')} made offline still to send.`
  }
  if (!text && others.length === 0 && attention === 0) return null

  return (
    <div className={`offline-bar ${kind}`} role="status">
      {text && <span>{text}</span>}
      {!conn.online && waiting.length > 0 && <strong className="offline-count">{count(waiting.length, 'change')} waiting</strong>}
      {others.length > 0 && (
        <span className="muted">
          {count(others.length, 'change')} made offline by {[...new Set(others.map((o) => o.userName))].join(', ')} will be sent when they sign in.
        </span>
      )}
      {attention > 0 && (
        <button className="attention-btn" onClick={() => setOpen(true)}>
          {count(attention, 'thing needs', 'things need')} attention
        </button>
      )}
      {open && (
        <Drawer title="Needs attention" onClose={() => setOpen(false)}>
          {clashes.length > 0 && (
            <section>
              <h3>Booking clashes</h3>
              <p className="muted small">Booked while offline, but the therapist or bed was taken by the time it was sent. Open one to pick a fix.</p>
              <ul className="attention-list">
                {clashes.map((c) => (
                  <li key={c.booking.id}>
                    <div>
                      <strong>{c.booking.client.name}</strong> · {dayLabel(dayOf(c.booking.starts_at, tz))} {clockIn(c.booking.starts_at, tz)} ·{' '}
                      {c.booking.service_name} {c.booking.variant_label}
                      <ul className="clash-problems">
                        {c.problems.map((p) => (
                          <li key={p}>{p}</li>
                        ))}
                      </ul>
                    </div>
                    <button className="primary" onClick={() => openBooking(c.booking)}>
                      Fix
                    </button>
                  </li>
                ))}
              </ul>
            </section>
          )}
          {notices.length > 0 && (
            <section>
              <h3>Moved automatically</h3>
              <ul className="attention-list">
                {notices.map((n) => (
                  <li key={n.id}>
                    <div>
                      <strong>{n.title}</strong>
                      <p className="muted small">{n.message}</p>
                    </div>
                    <div className="form-actions">
                      <button onClick={() => void dismissNotice(n.id)}>OK</button>
                    </div>
                  </li>
                ))}
              </ul>
            </section>
          )}
          {failed.length > 0 && (
            <section>
              <h3>Not accepted by the server</h3>
              <p className="muted small">These changes were made offline but could not be saved. Do them again if still needed, or dismiss them.</p>
              <ul className="attention-list">
                {failed.map((o) => (
                  <li key={o.id}>
                    <div>
                      <strong>{o.view.label}</strong> <span className="muted small">{clockIn(o.at, tz)}</span>
                      <p className="error small">{o.message}</p>
                    </div>
                    <div className="form-actions">
                      <button onClick={() => void retry(o.id)}>Try again</button>
                      <button className="ghost" onClick={() => void dismissOp(o.id)}>
                        Dismiss
                      </button>
                    </div>
                  </li>
                ))}
              </ul>
            </section>
          )}
          <button className="ghost" onClick={reload}>
            Refresh
          </button>
        </Drawer>
      )}
    </div>
  )
}
