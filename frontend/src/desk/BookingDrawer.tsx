import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, priceAt } from '../api'
import type { Booking, BookingEvent, BookingStatus, Channel, Price, Slot } from '../api'
import { Drawer, ErrorNote, Field, StatusBadge } from '../components/ui'
import { useAction, useLoad } from '../components/hooks'
import { useBusinessDay } from '../auth'
import { clockIn, dayOf, longDayLabel, peso, timeIn } from '../time'
import SlotPicker from './SlotPicker'
import { BookingPayments, Checkout } from './Payments'
import ClashFix from './ClashFix'
import { editBooking, moveBooking, setBookingStatus } from '../offline/desk'
import { onSynced, releaseHeld } from '../offline/outbox'
import { attachAll } from '../attachments/queue'
import type { Names } from './SlotPicker'

// Next steps the desk can take from each status (the API enforces the same rules).
const NEXT: Record<BookingStatus, { to: BookingStatus; label: string; primary?: boolean }[]> = {
  booked: [
    { to: 'confirmed', label: 'Confirm' },
    { to: 'checked_in', label: 'Check in', primary: true },
  ],
  confirmed: [{ to: 'checked_in', label: 'Check in', primary: true }],
  checked_in: [{ to: 'in_service', label: 'Start service', primary: true }],
  in_service: [],
  completed: [],
  cancelled: [],
  no_show: [],
  conflict: [],
}

const MOVABLE: BookingStatus[] = ['booked', 'confirmed', 'checked_in']

export default function BookingDrawer({
  bookingId,
  tz,
  names,
  onClose,
  onChanged,
}: {
  bookingId: string
  tz: string
  names: Names
  onClose: () => void
  onChanged: () => void
}) {
  const { data: b, error, setData, reload } = useLoad(() => api<Booking>(`/bookings/${bookingId}`), [bookingId])
  const [mode, setMode] = useState<'view' | 'move' | 'edit' | 'cancel' | 'checkout'>('view')
  const action = useAction()
  // Once its offline changes are sent, show the booking as the server has it.
  useEffect(() => onSynced(() => void reload()), [reload])

  function updated(next: Booking) {
    setData(next)
    setMode('view')
    onChanged()
  }

  async function setStatus(to: BookingStatus, body?: Parameters<typeof setBookingStatus>[2]): Promise<boolean> {
    if (!b) return false
    const clash = b.status === 'conflict'
    return action.run(async () => {
      updated(await setBookingStatus(b, to, body ?? {}))
      // Cancelled instead of fixed: what waited on it (a check-in, say) is dropped.
      if (clash) await releaseHeld(b.id, true)
    })
  }

  return (
    <Drawer title={b ? b.client.name : 'Booking'} onClose={onClose}>
      <ErrorNote message={error} />
      {b && (
        <div className="booking-detail">
          <div className="detail-head">
            <StatusBadge status={b.status} />
            {b.unsynced && (
              <span className="tag" title="Saved on this computer. It is sent when the internet is back.">
                not sent yet
              </span>
            )}
            <span className="muted">
              {b.channel_name} · booked {longDayLabel(dayOf(b.created_at, tz))}
            </span>
          </div>

          <dl className="facts">
            <dt>When</dt>
            <dd>
              {longDayLabel(dayOf(b.starts_at, tz))}
              <br />
              {clockIn(b.starts_at, tz)} – {clockIn(b.ends_at, tz)}
            </dd>
            <dt>Service</dt>
            <dd>
              {b.service_name} · {b.variant_label}
              {b.booking_type === 'couple' && <span className="tag">Couple</span>}
              {b.booking_type !== 'couple' && b.guest_count > 1 && <span className="tag">Group of {b.guest_count}</span>}
            </dd>
            {b.items.map((i, n) => (
              <div key={i.id} className="facts-row">
                <dt>{b.items.length > 1 ? `Guest ${n + 1}` : 'Therapist'}</dt>
                <dd>
                  {b.items.length > 1 && <>{n === 0 ? b.client.name : (i.guest_name ?? 'Guest')}: </>}
                  <strong>{i.therapist_name}</strong>
                  {i.therapist_requested && <span className="tag">requested</span>}
                  {i.preferred_gender && <span className="tag">{i.preferred_gender} preferred</span>}
                  <br />
                  <span className="muted">
                    {i.room_name} · {i.bed_label}
                  </span>
                </dd>
              </div>
            ))}
            <dt>Price</dt>
            <dd>
              {b.discount && (
                <>
                  <s className="muted">{peso(b.subtotal)}</s>{' '}
                </>
              )}
              {peso(b.total)}
              {b.items.some((i) => i.at_member_price) && (
                <span className="tag member" title="Charged the member price">
                  member price{b.items.length > 1 && b.guest_count > 1 && b.items.some((i) => !i.at_member_price) ? ' (member only)' : ''}
                </span>
              )}
              {b.discount && <span className="tag">{b.discount.code}</span>}
              {b.amount_paid !== null && <span className="muted"> · paid {peso(b.amount_paid)}</span>}
            </dd>
            <dt>Client</dt>
            <dd>
              <Link to={`/clients/${b.client.id}`}>{b.client.name}</Link>{' '}
              <span className="muted">{b.client.mobile}</span>
              {b.client.membership_no && <span className="badge member">Member no. {b.client.membership_no}</span>}
              {b.client.allergies && <p className="allergy">Allergies: {b.client.allergies}</p>}
              {b.client.notes && <p className="muted small">{b.client.notes}</p>}
            </dd>
            {b.notes && (
              <>
                <dt>Notes</dt>
                <dd>{b.notes}</dd>
              </>
            )}
            {b.cancel_reason && (
              <>
                <dt>Reason</dt>
                <dd>{b.cancel_reason}</dd>
              </>
            )}
          </dl>

          {b.status === 'conflict' && mode === 'view' && (
            <ClashFix
              booking={b}
              tz={tz}
              names={names}
              onFixed={updated}
              onCancel={() => setMode('cancel')}
            />
          )}

          {mode === 'view' && (
            <div className="status-actions">
              {NEXT[b.status].map((n) => (
                <button
                  key={n.to}
                  className={n.primary ? 'primary' : ''}
                  disabled={action.busy}
                  onClick={() => void setStatus(n.to)}
                >
                  {n.label}
                </button>
              ))}
              {b.status === 'in_service' && (
                <button className="primary" onClick={() => setMode('checkout')}>
                  Complete and check out
                </button>
              )}
              {MOVABLE.includes(b.status) && <button onClick={() => setMode('move')}>Change time or therapist</button>}
              {b.status !== 'cancelled' && b.status !== 'conflict' && (
                <button onClick={() => setMode('edit')}>Edit notes or channel</button>
              )}
              {(b.status === 'booked' || b.status === 'confirmed' || b.status === 'checked_in') && (
                <button className="danger" onClick={() => setMode('cancel')}>
                  Cancel booking
                </button>
              )}
              {(b.status === 'booked' || b.status === 'confirmed') && (
                <button disabled={action.busy} onClick={() => void setStatus('no_show')}>
                  No-show
                </button>
              )}
            </div>
          )}
          <ErrorNote message={action.error} />

          {mode === 'checkout' && (
            <Checkout
              booking={b}
              busy={action.busy}
              onCancel={() => setMode('view')}
              onDone={(payments, photos) =>
                void setStatus('completed', { payments }).then(async (ok) => {
                  if (!ok) return
                  const problems = (await Promise.all(photos.map((p) => attachAll('payment', p.paymentId, p.files)))).filter(Boolean)
                  if (problems.length) action.setError(`Checked out, but a photo could not be attached: ${problems.join('; ')}`)
                })
              }
              onBooking={(next) => {
                setData(next)
                onChanged()
              }}
            />
          )}
          {mode === 'cancel' && (
            <CancelForm busy={action.busy} onBack={() => setMode('view')} onCancel={(reason) => void setStatus('cancelled', { reason: reason || null })} />
          )}
          {mode === 'edit' && <EditForm booking={b} onBack={() => setMode('view')} onSaved={updated} />}
          {mode === 'move' && <MoveForm booking={b} tz={tz} names={names} onBack={() => setMode('view')} onMoved={updated} />}

          {mode === 'view' && (
            <BookingPayments
              booking={b}
              tz={tz}
              onChanged={() => {
                void reload()
                onChanged()
              }}
            />
          )}

          <History events={b.events} tz={tz} names={names} />
        </div>
      )}
    </Drawer>
  )
}

function CancelForm({ busy, onBack, onCancel }: { busy: boolean; onBack: () => void; onCancel: (r: string) => void }) {
  const [reason, setReason] = useState('')
  return (
    <div className="inline-form">
      <Field label="Reason (optional)">
        <input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Client called to cancel" autoFocus />
      </Field>
      <div className="form-actions">
        <button className="danger solid" disabled={busy} onClick={() => onCancel(reason.trim())}>
          Cancel booking
        </button>
        <button onClick={onBack}>Keep it</button>
      </div>
    </div>
  )
}

function EditForm({ booking, onBack, onSaved }: { booking: Booking; onBack: () => void; onSaved: (b: Booking) => void }) {
  const channels = useLoad(() => api<Channel[]>('/channels'), [])
  const [channelId, setChannelId] = useState(booking.channel_id)
  const [notes, setNotes] = useState(booking.notes ?? '')
  const { busy, error, run } = useAction()
  return (
    <div className="inline-form column">
      <Field label="Booking channel">
        <select value={channelId} onChange={(e) => setChannelId(e.target.value)}>
          {(channels.data ?? []).filter((c) => c.active || c.id === channelId).map((c) => (
            <option key={c.id} value={c.id}>
              {c.name}
            </option>
          ))}
        </select>
      </Field>
      <Field label="Notes">
        <textarea rows={3} value={notes} onChange={(e) => setNotes(e.target.value)} />
      </Field>
      <div className="form-actions">
        <button
          className="primary"
          disabled={busy}
          onClick={() =>
            void run(async () =>
              onSaved(await editBooking(booking, { channel_id: channelId, notes: notes.trim() || null })),
            )
          }
        >
          Save
        </button>
        <button onClick={onBack}>Back</button>
      </div>
      <ErrorNote message={error} />
    </div>
  )
}

function MoveForm({
  booking,
  tz,
  names,
  onBack,
  onMoved,
}: {
  booking: Booking
  tz: string
  names: Names
  onBack: () => void
  onMoved: (b: Booking) => void
}) {
  const prices = useLoad(() => api<Price[]>(`/branches/${booking.branch_id}/prices`), [booking.branch_id])
  const business = useBusinessDay()
  const bookedDay = business.dayOf(booking.starts_at)
  const [day, setDay] = useState(bookedDay)
  const [variantId, setVariantId] = useState(booking.variant_id)
  const [keep, setKeep] = useState(true)
  const [slot, setSlot] = useState<Slot | null>(null)
  const { busy, error, run } = useAction()
  const options = (prices.data ?? []).filter((p) => p.service_id === booking.service_id && p.offered)
  const guests = booking.items.map((i) => ({ therapist_id: keep ? i.therapist_id : null }))

  return (
    <div className="inline-form column">
      <h3>Change time or therapist</h3>
      <div className="pair">
        <Field label="Date">
          <input type="date" value={day} onChange={(e) => setDay(e.target.value)} />
        </Field>
        {options.length > 1 && (
          <Field label="Length">
            <select value={variantId} onChange={(e) => setVariantId(e.target.value)}>
              {options.map((p) => (
                <option key={p.variant_id} value={p.variant_id}>
                  {p.variant_label} · {peso(priceAt(p).price)}
                  {priceAt(p).member != null && ` (member ${peso(priceAt(p).member!)})`}
                </option>
              ))}
            </select>
          </Field>
        )}
      </div>
      <label className="check">
        <input type="checkbox" checked={keep} onChange={(e) => setKeep(e.target.checked)} />
        Keep the same therapist{booking.items.length > 1 ? 's' : ''} (
        {booking.items.map((i) => i.therapist_name).join(', ')})
      </label>
      <SlotPicker
        branchId={booking.branch_id}
        tz={tz}
        variantId={variantId}
        day={day}
        guests={guests}
        bookingType={booking.booking_type}
        excludeBookingId={booking.id}
        value={slot}
        onChange={setSlot}
        names={names}
        preferTime={day === bookedDay ? timeIn(booking.starts_at, tz) : null}
      />
      <div className="form-actions">
        <button
          className="primary"
          disabled={busy || !slot}
          onClick={() =>
            slot &&
            void run(async () =>
              onMoved(
                await moveBooking(booking, {
                  starts_at: slot.starts_at,
                  variant_id: variantId,
                  guests: slot.pairs.map((p) => ({ therapist_id: p.therapist_id, bed_id: p.bed_id })),
                }),
              ),
            )
          }
        >
          Move booking
        </button>
        <button onClick={onBack}>Back</button>
      </div>
      <ErrorNote message={error} />
    </div>
  )
}

const EVENT_LABEL: Record<string, string> = {
  'booking.created': 'Booked',
  'booking.edited': 'Edited',
  'booking.rescheduled': 'Moved',
}

const PAYMENT_EVENT: Record<string, string> = {
  'payment.recorded': 'Payment logged',
  'payment.corrected': 'Payment corrected',
  'payment.verified': 'Payment verified',
  'payment.flagged': 'Payment flagged',
  'payment.reopened': 'Payment check reopened',
}

function History({ events, tz, names }: { events: BookingEvent[]; tz: string; names: Names }) {
  if (events.length === 0) return null
  return (
    <section className="history">
      <h3>History</h3>
      <ol>
        {events.map((e, i) => (
          <li key={i}>
            <span className="muted small">
              {longDayLabel(dayOf(e.occurred_at, tz))} {clockIn(e.occurred_at, tz)}
            </span>{' '}
            <strong>{eventText(e, tz, names)}</strong>
            {e.user_name && <span className="muted"> by {e.user_name}</span>}
          </li>
        ))}
      </ol>
    </section>
  )
}

function eventText(e: BookingEvent, tz: string, names: Names): string {
  const p = e.payload
  if (e.event_type === 'booking.clash_fixed') {
    const to = p.to as { starts_at: string; therapists: string[] }
    return `Clash fixed: ${longDayLabel(dayOf(to.starts_at, tz))} ${clockIn(to.starts_at, tz)} with ${to.therapists
      .map((t) => names.therapist(t))
      .join(' and ')}`
  }
  if (e.event_type === 'booking.rescheduled') {
    const to = p.to as { starts_at: string; therapists: string[] }
    return `Moved to ${longDayLabel(dayOf(to.starts_at, tz))} ${clockIn(to.starts_at, tz)} with ${to.therapists
      .map((t) => names.therapist(t))
      .join(' and ')}`
  }
  if (EVENT_LABEL[e.event_type]) return EVENT_LABEL[e.event_type]
  if (e.event_type === 'discount.applied') return `Discount ${String(p.code)}: −${peso(String(p.amount))}`
  if (e.event_type === 'discount.removed') return `Discount ${String(p.code)} removed`
  if (e.event_type.startsWith('payment.')) {
    const what = PAYMENT_EVENT[e.event_type] ?? 'Payment changed'
    let text = `${what}: ${peso(String(p.amount))} ${String(p.method)}`
    if (p.reference) text += ` (ref ${String(p.reference)})`
    if (p.note) text += ` · ${String(p.note)}`
    return text
  }
  const status = e.event_type.replace('booking.', '').replace('_', ' ')
  let text = status.charAt(0).toUpperCase() + status.slice(1)
  if (p.cancel_reason) text += `: ${String(p.cancel_reason)}`
  if (p.amount_paid) text += ` · paid ${peso(String(p.amount_paid))}`
  return text
}
