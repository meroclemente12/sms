import { useState } from 'react'
import { api } from '../api'
import type { Booking, Slot } from '../api'
import { ErrorNote } from '../components/ui'
import { useAction, useLoad } from '../components/hooks'
import { releaseHeld } from '../offline/outbox'
import { clockIn, longDayLabel, dayOf } from '../time'
import SlotPicker from './SlotPicker'
import type { Names } from './SlotPicker'

interface Suggestions {
  problems: string[]
  same_time: Slot[]
  nearby: Slot[]
}

/** A booking made offline whose therapist or bed was taken by the time it synced:
 * say what is in the way and offer the free choices closest to what was booked. */
export default function ClashFix({
  booking,
  tz,
  names,
  onFixed,
  onCancel,
}: {
  booking: Booking
  tz: string
  names: Names
  onFixed: (b: Booking) => void
  onCancel: () => void
}) {
  const s = useLoad(() => api<Suggestions>(`/bookings/${booking.id}/suggestions`), [booking.id])
  const [other, setOther] = useState(false)
  const [slot, setSlot] = useState<Slot | null>(null)
  const { busy, error, run } = useAction()
  const day = dayOf(booking.starts_at, tz)
  const requested = booking.items.some((i) => i.therapist_requested)

  function choose(choice: Slot) {
    void run(async () => {
      const fixed = await api<Booking>(`/bookings/${booking.id}/resolve`, {
        method: 'POST',
        json: { starts_at: choice.starts_at, guests: choice.pairs.map((p) => ({ therapist_id: p.therapist_id, bed_id: p.bed_id })) },
      })
      // Check-ins and check-outs made offline for this booking can go through now.
      await releaseHeld(booking.id)
      onFixed(fixed)
    })
  }

  const who = (p: Slot['pairs'][number]) => `${names.therapist(p.therapist_id)} in ${names.bed(p.bed_id)}`
  const line = (choice: Slot) => choice.pairs.map(who).join(' and ')
  const sameTherapists = (choice: Slot) => choice.pairs.every((p, i) => p.therapist_id === booking.items[i]?.therapist_id)

  return (
    <section className="clash" aria-label="Booking clash">
      <h3>This booking clashes</h3>
      <p className="muted small">
        It was made while this computer was offline, and by the time it was sent the therapist or bed was taken.
        Pick a fix, or cancel it and call the client{booking.client.mobile ? ` (${booking.client.mobile})` : ''}.
      </p>
      <ErrorNote message={s.error} />
      {s.data && (
        <>
          <ul className="clash-problems">
            {s.data.problems.map((p) => (
              <li key={p}>{p}</li>
            ))}
          </ul>
          {s.data.same_time.length > 0 && (
            <div className="clash-options">
              <p className="field-label">Same time, {clockIn(booking.starts_at, tz)}</p>
              {s.data.same_time.map((choice) => (
                <button key={line(choice)} className="primary clash-choice" disabled={busy} onClick={() => choose(choice)}>
                  {sameTherapists(choice) ? `Keep ${choice.pairs.map((p) => names.therapist(p.therapist_id)).join(' and ')}, move to ${choice.pairs.map((p) => names.bed(p.bed_id)).join(' and ')}` : `Switch to ${line(choice)}`}
                </button>
              ))}
              {requested && !s.data.same_time.some(sameTherapists) && (
                <p className="muted small">The client asked for {booking.items.map((i) => i.therapist_name).join(' and ')}. Check with them before switching.</p>
              )}
            </div>
          )}
          {s.data.nearby.length > 0 && (
            <div className="clash-options">
              <p className="field-label">Closest free times{requested ? ' with the requested therapist' : ''}</p>
              {s.data.nearby.map((choice) => (
                <button key={choice.starts_at} className="clash-choice" disabled={busy} onClick={() => choose(choice)}>
                  {clockIn(choice.starts_at, tz)} · {line(choice)}
                </button>
              ))}
            </div>
          )}
          {s.data.same_time.length === 0 && s.data.nearby.length === 0 && (
            <p className="note">Nothing is free near {clockIn(booking.starts_at, tz)} on {longDayLabel(day)}.</p>
          )}
        </>
      )}
      <div className="form-actions">
        <button className="ghost" onClick={() => setOther((o) => !o)}>
          {other ? 'Hide other times' : 'Pick another day or time'}
        </button>
        <button className="danger" onClick={onCancel}>
          Cancel booking
        </button>
      </div>
      {other && <OtherTime booking={booking} tz={tz} names={names} slot={slot} setSlot={setSlot} busy={busy} onPick={choose} />}
      <ErrorNote message={error} />
    </section>
  )
}

function OtherTime({
  booking,
  tz,
  names,
  slot,
  setSlot,
  busy,
  onPick,
}: {
  booking: Booking
  tz: string
  names: Names
  slot: Slot | null
  setSlot: (s: Slot | null) => void
  busy: boolean
  onPick: (s: Slot) => void
}) {
  const [day, setDay] = useState(dayOf(booking.starts_at, tz))
  const guests = booking.items.map((i) => ({ preferred_gender: i.preferred_gender }))
  return (
    <div className="inline-form column">
      <input type="date" value={day} onChange={(e) => e.target.value && setDay(e.target.value)} aria-label="Day" />
      <SlotPicker branchId={booking.branch_id} tz={tz} variantId={booking.variant_id} day={day} guests={guests} value={slot} onChange={setSlot} names={names} />
      <button className="primary" disabled={busy || !slot} onClick={() => slot && onPick(slot)}>
        Book this time
      </button>
    </div>
  )
}
