import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, priceAt } from '../api'
import type { Booking, BookingEvent, BookingItem, BookingStatus, BranchAddon, Channel, Price, Room, Service, Slot, Therapist } from '../api'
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
// Add-ons can be added or taken off until check-out.
const ADDON_OPEN: BookingStatus[] = ['booked', 'confirmed', 'checked_in', 'in_service']

/** A guest's add-ons, with remove buttons and a picker while the booking is open. */
function ItemAddons({
  booking,
  item,
  offered,
  canEdit,
  onChanged,
}: {
  booking: Booking
  item: BookingItem
  offered: BranchAddon[]
  canEdit: boolean
  onChanged: (b: Booking) => void
}) {
  const { busy, error, run } = useAction()
  const lines = item.addons ?? []
  const choices = offered.filter((a) => a.active && a.offered)
  if (lines.length === 0 && (!canEdit || choices.length === 0)) return null
  return (
    <div className="item-addons">
      <div className="addon-chips">
        {lines.map((l) => (
          <span key={l.id} className="chip">
            + {l.name} · {l.duration_min} min · {peso(l.price)}
            {canEdit && (
              <button
                type="button"
                aria-label={`Remove ${l.name}`}
                disabled={busy}
                onClick={() => void run(async () => onChanged(await api<Booking>(`/bookings/${booking.id}/addons/${l.id}`, { method: 'DELETE' })))}
              >
                ×
              </button>
            )}
          </span>
        ))}
        {canEdit && choices.length > 0 && (
          <select
            value=""
            disabled={busy}
            aria-label="Add an add-on"
            onChange={(e) => {
              const addonId = e.target.value
              if (addonId)
                void run(async () =>
                  onChanged(await api<Booking>(`/bookings/${booking.id}/items/${item.id}/addons`, { method: 'POST', json: { addon_id: addonId } })),
                )
            }}
          >
            <option value="">+ Add-on…</option>
            {choices.map((a) => (
              <option key={a.addon_id} value={a.addon_id}>
                {a.name} · {a.duration_min} min · {peso(a.branch_price ?? a.default_price)}
              </option>
            ))}
          </select>
        )}
      </div>
      <ErrorNote message={error} />
    </div>
  )
}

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
  const [mode, setMode] = useState<'view' | 'move' | 'edit' | 'cancel' | 'checkout' | 'checkin' | 'swap'>('view')
  const action = useAction()
  const addons = useLoad(
    () => (b ? api<BranchAddon[]>(`/branches/${b.branch_id}/addons`).catch(() => [] as BranchAddon[]) : Promise.resolve([] as BranchAddon[])),
    [b?.branch_id],
  )
  // Guests with their own service or start time: show each guest's.
  const mixed = b ? b.items.some((i) => (i.variant_id && i.variant_id !== b.variant_id) || i.starts_at !== b.starts_at) : false
  // Once its offline changes are sent, show the booking as the server has it.
  useEffect(() => onSynced(() => void reload()), [reload])

  function updated(next: Booking) {
    setData(next)
    setMode('view')
    onChanged()
  }

  async function setStatus(to: BookingStatus, body?: Parameters<typeof setBookingStatus>[2], current?: Booking): Promise<boolean> {
    const target = current ?? b
    if (!target) return false
    const clash = target.status === 'conflict'
    return action.run(async () => {
      updated(await setBookingStatus(target, to, body ?? {}))
      // Cancelled instead of fixed: what waited on it (a check-in, say) is dropped.
      if (clash) await releaseHeld(target.id, true)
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
              {b.service_name}
              {b.variant_label && ` · ${b.variant_label}`}
              {b.booking_type === 'couple' && <span className="tag">Couple</span>}
              {b.booking_type !== 'couple' && b.guest_count > 1 && <span className="tag">Group of {b.guest_count}</span>}
            </dd>
            {b.items.map((i, n) => (
              <div key={i.id} className="facts-row">
                <dt>{b.items.length > 1 ? `Guest ${n + 1}` : 'Therapist'}</dt>
                <dd>
                  {b.items.length > 1 && <>{n === 0 ? b.client.name : (i.guest_name ?? 'Guest')}: </>}
                  {mixed && (
                    <>
                      {i.service_name} · {i.variant_label}
                      {i.starts_at !== b.starts_at && <span className="tag">from {clockIn(i.starts_at, tz)}</span>}
                      <br />
                    </>
                  )}
                  <strong>{i.therapist_name}</strong>
                  {i.therapist_requested && <span className="tag">requested</span>}
                  {i.preferred_gender && <span className="tag">{i.preferred_gender} preferred</span>}
                  <br />
                  <span className="muted">
                    {i.bed_id ? (
                      <>
                        {i.room_name} · {i.bed_label}
                      </>
                    ) : (
                      <>Home service · away {i.travel_min ?? 0} min before and after for travel</>
                    )}
                  </span>
                  <ItemAddons
                    booking={b}
                    item={i}
                    offered={addons.data ?? []}
                    canEdit={ADDON_OPEN.includes(b.status) && mode === 'view'}
                    onChanged={updated}
                  />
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
              {Number(b.transport_fee ?? 0) > 0 && <span className="muted"> · incl. transport {peso(b.transport_fee!)}</span>}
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
            {b.home_service && (
              <>
                <dt>Address</dt>
                <dd>{b.address}</dd>
              </>
            )}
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
                  // Checking in first shows the therapist and room, so the desk can change them.
                  onClick={() => (n.to === 'checked_in' ? setMode('checkin') : void setStatus(n.to))}
                >
                  {n.label}
                </button>
              ))}
              {b.status === 'in_service' && (
                <button className="primary" onClick={() => setMode('checkout')}>
                  Complete and check out
                </button>
              )}
              {MOVABLE.includes(b.status) && <button onClick={() => setMode('swap')}>Change therapist, room or service</button>}
              {MOVABLE.includes(b.status) && <button onClick={() => setMode('move')}>Change time</button>}
              {b.status !== 'cancelled' && b.status !== 'conflict' && (
                <button onClick={() => setMode('edit')}>{b.home_service ? 'Edit address, notes or channel' : 'Edit notes or channel'}</button>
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
            <CancelForm
              busy={action.busy}
              deposit={Number(b.deposit_held ?? 0)}
              onBack={() => setMode('view')}
              onCancel={(reason, deposit) => void setStatus('cancelled', { reason: reason || null, ...(deposit ? { deposit } : {}) })}
            />
          )}
          {mode === 'edit' && <EditForm booking={b} onBack={() => setMode('view')} onSaved={updated} />}
          {(mode === 'checkin' || mode === 'swap') && (
            <SwapForm
              booking={b}
              checkIn={mode === 'checkin'}
              onBack={() => setMode('view')}
              onDone={async (next) => {
                if (mode === 'checkin') {
                  setData(next)
                  await setStatus('checked_in', undefined, next)
                } else updated(next)
              }}
            />
          )}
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

          <History events={b.events} items={b.items} tz={tz} names={names} />
        </div>
      )}
    </Drawer>
  )
}

function CancelForm({
  busy,
  deposit,
  onBack,
  onCancel,
}: {
  busy: boolean
  /** Deposit held on the booking: the desk gives it back or keeps it. */
  deposit: number
  onBack: () => void
  onCancel: (r: string, deposit?: 'refund' | 'keep') => void
}) {
  const [reason, setReason] = useState('')
  const [choice, setChoice] = useState<'refund' | 'keep' | null>(null)
  return (
    <div className="inline-form column">
      <Field label="Reason (optional)">
        <input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Client called to cancel" autoFocus />
      </Field>
      {deposit > 0 && (
        <fieldset className="deposit-choice">
          <legend>Deposit of {peso(String(deposit))}</legend>
          <label>
            <input type="radio" name="deposit" checked={choice === 'refund'} onChange={() => setChoice('refund')} /> Refund it to the client
            <span className="muted small"> (recorded as money out of the account it was paid into)</span>
          </label>
          <label>
            <input type="radio" name="deposit" checked={choice === 'keep'} onChange={() => setChoice('keep')} /> Keep the deposit
            <span className="muted small"> (stays as income)</span>
          </label>
        </fieldset>
      )}
      <div className="form-actions">
        <button className="danger solid" disabled={busy || (deposit > 0 && !choice)} onClick={() => onCancel(reason.trim(), choice ?? undefined)}>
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
  const [address, setAddress] = useState(booking.address ?? '')
  const [fee, setFee] = useState(String(Number(booking.transport_fee ?? 0) || ''))
  const home = Boolean(booking.home_service)
  const { busy, error, run } = useAction()
  return (
    <div className="inline-form column">
      {home && (
        <>
          <Field label="Client's address">
            <textarea rows={2} value={address} onChange={(e) => setAddress(e.target.value)} />
          </Field>
          <Field label="Transport fee (₱, optional)">
            <input type="number" min="0" step="1" value={fee} onChange={(e) => setFee(e.target.value)} />
          </Field>
        </>
      )}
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
          disabled={busy || (home && !address.trim())}
          onClick={() =>
            void run(async () =>
              onSaved(
                await editBooking(booking, {
                  channel_id: channelId,
                  notes: notes.trim() || null,
                  ...(home ? { address: address.trim(), transport_fee: String(Number(fee) || 0) } : {}),
                }),
              ),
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

/** At check-in (or any time before the service starts): the same time, another therapist
 *  or room. Unchanged guests keep their therapist and bed. */
function SwapForm({
  booking,
  checkIn,
  onBack,
  onDone,
}: {
  booking: Booking
  checkIn: boolean
  onBack: () => void
  onDone: (b: Booking) => Promise<void> | void
}) {
  const business = useBusinessDay()
  const setup = useLoad(async () => {
    const [therapists, rooms, prices, services] = await Promise.all([
      api<Therapist[]>(`/branches/${booking.branch_id}/therapists`),
      api<Room[]>(`/branches/${booking.branch_id}/rooms`).catch(() => [] as Room[]),
      api<Price[]>(`/branches/${booking.branch_id}/prices`),
      api<Service[]>('/services'),
    ])
    return { therapists, rooms: rooms.filter((r) => r.active && r.beds.some((x) => x.active)), prices: prices.filter((p) => p.offered), services }
  }, [booking.branch_id])
  const variantOf = (i: BookingItem) => i.variant_id ?? booking.variant_id
  const [picked, setPicked] = useState(() =>
    booking.items.map((i) => ({ therapistId: i.therapist_id, roomId: i.room_id, variantId: variantOf(i) })),
  )
  const { busy, error, run } = useAction()
  const couple = booking.booking_type === 'couple'
  const today = business.dayOf(booking.starts_at) === business.today()
  const prices = setup.data?.prices ?? []
  const isOpen = (variantId: string) => prices.some((p) => p.variant_id === variantId && p.placeholder)
  const guestsOf = (serviceId: string) => setup.data?.services.find((x) => x.id === serviceId)?.guest_count ?? 1
  // A couples service is one service for both guests: it is not changed guest by guest.
  const couplesService = guestsOf(booking.service_id) === 2
  // A home service changes only to another home service, and a spa service to a spa one.
  const home = Boolean(booking.home_service)
  const menu = prices.filter((p) => !p.placeholder && guestsOf(p.service_id) === 1 && Boolean(p.home_service) === home)
  const changed = picked.some(
    (p, n) => p.therapistId !== booking.items[n].therapist_id || p.roomId !== booking.items[n].room_id || p.variantId !== variantOf(booking.items[n]),
  )
  const stillOpen = setup.data ? picked.some((p) => isOpen(p.variantId)) : false
  const overruled = booking.items.filter((i, n) => i.therapist_requested && picked[n].therapistId !== i.therapist_id)

  function set(n: number, patch: Partial<(typeof picked)[number]>) {
    setPicked((ps) => ps.map((p, j) => (j === n ? { ...p, ...patch } : p)))
  }

  function skilledIn(variantId: string) {
    const serviceId = prices.find((p) => p.variant_id === variantId)?.service_id
    return (t: Therapist) => !serviceId || isOpen(variantId) || t.skill_service_ids.includes(serviceId)
  }

  function chooseService(n: number, variantId: string) {
    const current = setup.data?.therapists.find((t) => t.id === picked[n].therapistId)
    // The therapist stays if they can do it; otherwise any free therapist who can.
    set(n, { variantId, therapistId: current && skilledIn(variantId)(current) ? current.id : '' })
  }

  async function save() {
    await run(async () => {
      if (!changed) return void (await onDone(booking))
      const next = await moveBooking(booking, {
        starts_at: booking.starts_at,
        guests: booking.items.map((i, n) => {
          const roomChanged = picked[n].roomId !== i.room_id
          return {
            therapist_id: picked[n].therapistId || null,
            bed_id: roomChanged ? null : i.bed_id,
            room_id: roomChanged ? picked[n].roomId : null,
            variant_id: picked[n].variantId !== variantOf(i) ? picked[n].variantId : null,
          }
        }),
      })
      await onDone(next)
    })
  }

  return (
    <div className="inline-form column">
      <h3>{checkIn ? 'Check in' : 'Change therapist, room or service'}</h3>
      {checkIn && (
        <p className="muted small">
          {stillOpen ? 'Choose the service the guest wants, then check in.' : 'Change the therapist, room or service if needed, then check in.'}
        </p>
      )}
      {setup.data &&
        booking.items.map((i, n) => {
          const fits = skilledIn(picked[n].variantId)
          // Today only clocked-in therapists can take a guest; the current one always shows.
          const choices = setup.data!.therapists.filter(
            (t) => (t.id === i.therapist_id && fits(t)) || (t.active && fits(t) && (!today || t.clocked_in)),
          )
          const open = isOpen(picked[n].variantId)
          return (
            <div key={i.id} className="swap-guest">
              {booking.items.length > 1 && <p className="guest-title">Guest {n + 1}</p>}
              <div className="pair">
                {!couplesService && (
                  <Field label="Service">
                    <select value={open ? '' : picked[n].variantId} onChange={(e) => chooseService(n, e.target.value)} required={open}>
                      {open && <option value="">Choose the service…</option>}
                      {menu.map((p) => (
                        <option key={p.variant_id} value={p.variant_id}>
                          {p.service_name} · {p.variant_label} · {peso(priceAt(p).price)}
                        </option>
                      ))}
                    </select>
                  </Field>
                )}
                <Field label="Therapist">
                  <select value={picked[n].therapistId} onChange={(e) => set(n, { therapistId: e.target.value })}>
                    <option value="">Any free therapist</option>
                    {choices.map((t) => (
                      <option key={t.id} value={t.id}>
                        {t.name} ({t.gender === 'female' ? 'F' : t.gender === 'male' ? 'M' : '–'})
                        {t.id === i.therapist_id ? ' · booked' : ''}
                      </option>
                    ))}
                  </select>
                </Field>
                {!couple && !home && setup.data!.rooms.length > 0 && (
                  <Field label="Room">
                    <select value={picked[n].roomId ?? ''} onChange={(e) => set(n, { roomId: e.target.value })}>
                      {setup.data!.rooms.map((r) => (
                        <option key={r.id} value={r.id}>
                          {r.name}
                          {r.id === i.room_id ? ` · ${i.bed_label}` : ''}
                        </option>
                      ))}
                    </select>
                  </Field>
                )}
              </div>
            </div>
          )
        })}
      {overruled.length > 0 && (
        <p className="note">
          The client asked for {overruled.map((i) => i.therapist_name).join(' and ')}. Changing is allowed; it will no longer show as requested.
        </p>
      )}
      <div className="form-actions">
        <button className="primary" disabled={busy || !setup.data || (!checkIn && !changed) || (checkIn && stillOpen)} onClick={() => void save()}>
          {checkIn ? (changed ? 'Change and check in' : 'Check in') : 'Save'}
        </button>
        <button onClick={onBack}>Back</button>
      </div>
      <ErrorNote message={error ?? setup.error} />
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
  // Each guest keeps their own service and start (minutes after the booking's start).
  const mixed = booking.variant_label === ''
  const guests = booking.items.map((i) => ({
    therapist_id: keep ? i.therapist_id : null,
    variant_id: mixed ? (i.variant_id ?? null) : null,
    offset_min: Math.round((Date.parse(i.starts_at) - Date.parse(booking.starts_at)) / 60000),
    extra_min: (i.addons ?? []).reduce((m, x) => m + x.duration_min, 0),
  }))

  return (
    <div className="inline-form column">
      <h3>Change time</h3>
      <div className="pair">
        <Field label="Date">
          <input type="date" value={day} onChange={(e) => setDay(e.target.value)} />
        </Field>
        {options.length > 1 && booking.variant_label !== '' && (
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
                  // Guests with different options keep their own.
                  variant_id: booking.variant_label !== '' ? variantId : undefined,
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

function History({ events, items, tz, names }: { events: BookingEvent[]; items: BookingItem[]; tz: string; names: Names }) {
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
            <strong>{eventText(e, tz, names, items)}</strong>
            {e.user_name && <span className="muted"> by {e.user_name}</span>}
          </li>
        ))}
      </ol>
    </section>
  )
}

function eventText(e: BookingEvent, tz: string, names: Names, items: BookingItem[]): string {
  const p = e.payload
  if (e.event_type === 'booking.clash_fixed') {
    const to = p.to as { starts_at: string; therapists: string[] }
    return `Clash fixed: ${longDayLabel(dayOf(to.starts_at, tz))} ${clockIn(to.starts_at, tz)} with ${to.therapists
      .map((t) => names.therapist(t))
      .join(' and ')}`
  }
  if (e.event_type === 'booking.rescheduled') {
    const to = p.to as { starts_at: string; therapists: string[]; beds?: string[]; variants?: string[]; starts?: string[] }
    const from = p.from as { starts_at: string; therapists: string[]; beds?: string[]; variants?: string[]; starts?: string[] } | undefined
    // Only some guests of a couple or group were moved (dragged one by one).
    if (from?.starts && to.starts && from.starts.length === to.starts.length && to.starts.length > 1) {
      const moved = to.starts.map((_, n) => n).filter((n) => Date.parse(to.starts![n]) !== Date.parse(from.starts![n]) || to.therapists[n] !== from.therapists[n])
      if (moved.length && moved.length < to.starts.length)
        return moved
          .map((n) => `Moved guest ${n + 1} to ${clockIn(to.starts![n], tz)} with ${names.therapist(to.therapists[n])}`)
          .join('; ')
    }
    if (from && Date.parse(from.starts_at) === Date.parse(to.starts_at)) {
      const parts: string[] = []
      if (to.variants && from.variants && from.variants.join() !== to.variants.join()) {
        const label = (v: string) => {
          const i = items.find((x) => x.variant_id === v)
          return i?.service_name ? `${i.service_name} · ${i.variant_label}` : null
        }
        const changed = to.variants.filter((v, n) => v !== from.variants![n]).map(label)
        parts.push(changed.every(Boolean) ? `service to ${[...new Set(changed)].join(' and ')}` : 'service')
      }
      if (from.therapists.join() !== to.therapists.join()) parts.push(`therapist to ${to.therapists.map((t) => names.therapist(t)).join(' and ')}`)
      if (to.beds && from.beds?.join() !== to.beds.join()) parts.push(`bed to ${to.beds.map((x) => names.bed(x)).join(' and ')}`)
      if (parts.length) return `Changed ${parts.join(', ')}`
    }
    return `Moved to ${longDayLabel(dayOf(to.starts_at, tz))} ${clockIn(to.starts_at, tz)} with ${to.therapists
      .map((t) => names.therapist(t))
      .join(' and ')}`
  }
  if (EVENT_LABEL[e.event_type]) return EVENT_LABEL[e.event_type]
  if (e.event_type === 'addon.added') return `Add-on ${String(p.name)} (${String(p.minutes)} min, ${peso(String(p.price))})`
  if (e.event_type === 'addon.removed') return `Add-on ${String(p.name)} removed`
  if (e.event_type === 'deposit.refunded') return `Deposit refunded: ${peso(String(p.amount))} ${String(p.method)}`
  if (e.event_type === 'deposit.kept') return `Deposit of ${peso(String(p.amount))} kept`
  if (e.event_type === 'discount.applied') return `Discount ${String(p.code)}: −${peso(String(p.amount))}`
  if (e.event_type === 'discount.removed') return `Discount ${String(p.code)} removed`
  if (e.event_type.startsWith('payment.')) {
    const what = p.deposit ? 'Deposit taken' : (PAYMENT_EVENT[e.event_type] ?? 'Payment changed')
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
