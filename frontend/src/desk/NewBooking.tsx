import { useMemo, useState } from 'react'
import type { FormEvent } from 'react'
import { api, isMember, priceAt } from '../api'
import type { Booking, BookingType, BranchAddon, Channel, Client, GuestWish, PreferredGender, Price, Room, Service, Slot, Therapist } from '../api'
import { Drawer, ErrorNote, Field } from '../components/ui'
import { useAction, useLoad } from '../components/hooks'
import { useBusinessDay } from '../auth'
import { createBooking } from '../offline/desk'
import { dayLabel, longDayLabel, peso } from '../time'
import ClientPicker from './ClientPicker'
import SlotPicker from './SlotPicker'
import type { Names } from './SlotPicker'

export interface BookingStart {
  walkIn: boolean
  day: string
  time?: string | null
  therapistId?: string | null
  bedId?: string | null
}

interface GuestForm {
  therapistId: string
  gender: '' | PreferredGender
  name: string
  /** The room the desk picked; empty = any. */
  roomId: string
  /** This guest's own service option; empty = the booking's. */
  variantId: string
  /** Minutes after the booking's start (Multiple only). */
  offset: number
  /** Add-ons right after this guest's service (the same one may be added twice). */
  addonIds: string[]
}

const NO_GUEST: GuestForm = { therapistId: '', gender: '', name: '', roomId: '', variantId: '', offset: 0, addonIds: [] }

/** An add-on's price at this branch. */
const addonPrice = (a: BranchAddon) => Number(a.branch_price ?? a.default_price)

/** The add-ons picked for one guest, each removable, and a picker to add more. */
function AddonPicker({ offered, value, onChange }: { offered: BranchAddon[]; value: string[]; onChange: (ids: string[]) => void }) {
  const byId = new Map(offered.map((a) => [a.addon_id, a]))
  return (
    <div className="field addon-picker">
      <span className="field-label">Add-ons</span>
      <div className="addon-chips">
        {value.map((id, n) => {
          const a = byId.get(id)
          if (!a) return null
          return (
            <span key={`${id}-${n}`} className="chip">
              {a.name} · {a.duration_min} min · {peso(addonPrice(a))}
              <button type="button" aria-label={`Remove ${a.name}`} onClick={() => onChange(value.filter((_, j) => j !== n))}>
                ×
              </button>
            </span>
          )
        })}
        <select value="" aria-label="Add an add-on" onChange={(e) => e.target.value && onChange([...value, e.target.value])}>
          <option value="">+ Add-on…</option>
          {offered.map((a) => (
            <option key={a.addon_id} value={a.addon_id}>
              {a.name} · {a.duration_min} min · {peso(addonPrice(a))}
            </option>
          ))}
        </select>
      </div>
    </div>
  )
}

/** "Starts" choices for a guest of a Multiple booking: with the group, or up to 3 h later. */
const OFFSETS = [0, 15, 30, 45, 60, 75, 90, 105, 120, 150, 180]

function offsetLabel(m: number): string {
  if (m === 0) return 'With the group'
  const h = Math.floor(m / 60)
  const rest = m % 60
  return `${h ? `${h} h ` : ''}${rest ? `${rest} min ` : ''}later`
}

/** Where a couple can go: a couples room, or two linked single rooms joined into one. */
interface CoupleSpace {
  key: string
  label: string
  rooms: [string, string]
}

function coupleSpaces(rooms: Room[]): CoupleSpace[] {
  const active = rooms.filter((r) => r.active && r.beds.some((b) => b.active))
  const byId = new Map(active.map((r) => [r.id, r]))
  const out: CoupleSpace[] = active
    .filter((r) => r.room_type === 'couples')
    .map((r) => ({ key: r.id, label: r.name, rooms: [r.id, r.id] }))
  for (const r of active) {
    const partner = r.linked_room_id ? byId.get(r.linked_room_id) : undefined
    if (partner && partner.linked_room_id === r.id && r.name.localeCompare(partner.name) < 0) {
      out.push({ key: `${r.id}+${partner.id}`, label: `${r.name} + ${partner.name} (joined)`, rooms: [r.id, partner.id] })
    }
  }
  return out
}
const MAX_GROUP = 12
/** Optgroup for services without a category in Setup. */
const UNCATEGORISED = 'Other services'

type GenderFilter = '' | PreferredGender

/** What the desk picks: the three booking types, plus Home service (saved as single or group). */
type DeskType = BookingType | 'home'

const BOOKING_TYPES: [DeskType, string][] = [
  ['single', 'Single'],
  ['couple', 'Couple'],
  ['group', 'Multiple'],
  ['home', 'Home service'],
]

/** All / Male / Female: filters the therapist list and is the guest's gender wish. */
function GenderChoice({ value, onChange, label }: { value: GenderFilter; onChange: (g: GenderFilter) => void; label: string }) {
  const options: [GenderFilter, string][] = [
    ['', 'All'],
    ['male', 'Male'],
    ['female', 'Female'],
  ]
  return (
    <div className="field">
      <span className="field-label">{label}</span>
      <div className="segmented-buttons" role="group" aria-label={label}>
        {options.map(([g, text]) => (
          <button type="button" key={text} className={value === g ? 'on' : ''} aria-pressed={value === g} onClick={() => onChange(g)}>
            {text}
          </button>
        ))}
      </div>
    </div>
  )
}

function Count({ label, value, max, onChange }: { label: string; value: number; max: number; onChange: (n: number) => void }) {
  return (
    <Field label={label}>
      <input
        type="number"
        inputMode="numeric"
        min={0}
        max={max}
        value={value}
        onChange={(e) => onChange(Math.max(0, Math.min(max, Math.floor(Number(e.target.value) || 0))))}
      />
    </Field>
  )
}

/** New booking (phone, email) or walk-in, in one panel. */
/** An option's price in the menu: the member price for a member, when it has one. */
function optionPrice(p: Price, member: boolean): string {
  const { price, member: m } = priceAt(p)
  return member && m != null ? `${peso(m)} member` : peso(price)
}

export default function NewBooking({
  branchId,
  tz,
  start,
  names,
  onClose,
  onBooked,
}: {
  branchId: string
  tz: string
  start: BookingStart
  names: Names
  onClose: () => void
  onBooked: (b: Booking) => void
}) {
  const setup = useLoad(
    async () => {
      const [channels, prices, services, therapists, rooms, addons] = await Promise.all([
        api<Channel[]>('/channels'),
        api<Price[]>(`/branches/${branchId}/prices`),
        api<Service[]>('/services'),
        api<Therapist[]>(`/branches/${branchId}/therapists`),
        // Offline with no saved copy: no room picker, the system picks the bed.
        api<Room[]>(`/branches/${branchId}/rooms`).catch(() => [] as Room[]),
        api<BranchAddon[]>(`/branches/${branchId}/addons`).catch(() => [] as BranchAddon[]),
      ])
      return {
        channels: channels.filter((c) => c.active),
        prices: prices.filter((p) => p.offered),
        services,
        therapists,
        rooms: rooms.filter((r) => r.active && r.beds.some((b) => b.active)),
        addons: addons.filter((a) => a.active && a.offered),
      }
    },
    [branchId],
  )

  const walkInChannel = setup.data?.channels.find((c) => c.code === 'walk_in')
  const [channelId, setChannelId] = useState('')
  const [client, setClient] = useState<Client | null>(null)
  const [variantId, setVariantId] = useState('')
  const business = useBusinessDay()
  const [day, setDay] = useState(start.walkIn ? business.today() : start.day)
  const [guests, setGuests] = useState<GuestForm[]>([{ ...NO_GUEST, therapistId: start.therapistId ?? '' }])
  const [chosenType, setChosenType] = useState<DeskType>('single')
  // Guests in a Multiple (group) booking: 2 to 12; in a home service 1 to 12.
  const [size, setSize] = useState(2)
  const [males, setMales] = useState(0)
  const [females, setFemales] = useState(0)
  const [slot, setSlot] = useState<Slot | null>(null)
  // Couple: the couples room or joined pair the desk picked ('' = any).
  const [spaceKey, setSpaceKey] = useState('')
  const [notes, setNotes] = useState('')
  // Home service: where the therapist goes ('' until typed: the client's saved address shows).
  const [addressText, setAddress] = useState<string | null>(null)
  const [transportFee, setTransportFee] = useState('')
  const { busy, error, run } = useAction()

  const channel = channelId || (start.walkIn ? walkInChannel?.id : setup.data?.channels.find((c) => c.code === 'phone')?.id) || ''
  const price = setup.data?.prices.find((p) => p.variant_id === variantId)
  const service = setup.data?.services.find((s) => s.id === price?.service_id)
  // A couples service (one price for two) is always booked as a Couple.
  const couplesService = service?.guest_count === 2
  // Home service: the therapist goes to the client's place (no room). Only services tagged
  // Home service in Setup are listed, and it is saved as a single or group booking.
  const isHome = chosenType === 'home'
  const bookingType: BookingType = couplesService ? 'couple' : chosenType === 'home' ? (size > 1 ? 'group' : 'single') : chosenType
  // Couple: two guests side by side in a couples room or two joined linked rooms.
  const couple = bookingType === 'couple'
  // Multiple: several guests, each with their own therapist and bed, all starting together.
  const group = bookingType === 'group'
  const guestCount = couple ? 2 : group ? size : 1
  const anyCount = Math.max(0, size - males - females)
  const isToday = day === business.today()
  const lastBookable = business.lastBookable()
  const tooFar = day > lastBookable
  // Guests of a Couple (not a couples service) or Multiple booking may each have their own service.
  const perGuest = (couple && !couplesService) || group
  const priceOf = (variant: string) => setup.data?.prices.find((p) => p.variant_id === variant)
  const guestVariant = (g: GuestForm | undefined) => (perGuest && g?.variantId && priceOf(g.variantId) ? g.variantId : variantId)
  // Today only therapists the desk has clocked in can take guests.
  const skilledFor = useMemo(() => {
    const all = (setup.data?.therapists ?? []).filter((t) => t.active && (!isToday || t.clocked_in))
    const open = new Set((setup.data?.services ?? []).filter((x) => x.placeholder).map((x) => x.id))
    // A time slot whose service is chosen later can go to any therapist.
    return (serviceId: string | undefined) => all.filter((t) => !serviceId || open.has(serviceId) || t.skill_service_ids.includes(serviceId))
  }, [setup.data, isToday])
  const skilled = useMemo(() => skilledFor(service?.id), [skilledFor, service])
  const clockedInCount = (setup.data?.therapists ?? []).filter((t) => t.active && t.clocked_in).length
  const shownGuests = useMemo(
    () =>
      Array.from({ length: guestCount }, (_, i) => {
        const picked = guests[i] ?? NO_GUEST
        const own = skilledFor(priceOf(guestVariant(picked))?.service_id ?? service?.id)
        // A therapist chosen earlier (or clicked on the board) who can't take this guest is dropped.
        const g0 = picked.therapistId && setup.data && !own.some((t) => t.id === picked.therapistId) ? { ...picked, therapistId: '' } : picked
        const g = { ...g0, variantId: perGuest ? g0.variantId : '', offset: group ? g0.offset : 0 }
        if (!group) return g
        // In a group the male / female counts decide each guest's therapist gender.
        const gender: GenderFilter = i < males ? 'male' : i < males + females ? 'female' : ''
        return { ...g, gender }
      }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [guests, guestCount, group, males, females, skilledFor, setup.data, perGuest, variantId, service],
  )
  const rooms = useMemo(() => setup.data?.rooms ?? [], [setup.data])
  const offeredAddons = useMemo(() => setup.data?.addons ?? [], [setup.data])
  const addonById = useMemo(() => new Map(offeredAddons.map((a) => [a.addon_id, a])), [offeredAddons])
  const spaces = useMemo(() => coupleSpaces(rooms), [rooms])
  const space = couple ? spaces.find((x) => x.key === spaceKey) : undefined
  const wishes: GuestWish[] = useMemo(
    () =>
      shownGuests.map((g, i) => {
        const roomId = couple ? (space?.rooms[i] ?? null) : g.roomId || null
        return {
          therapist_id: g.therapistId || null,
          preferred_gender: g.gender || null,
          // A bed clicked on the board, unless the desk then picked a room.
          bed_id: i === 0 && bookingType === 'single' && start.bedId && !roomId ? start.bedId : null,
          room_id: roomId,
          variant_id: g.variantId && g.variantId !== variantId ? g.variantId : null,
          offset_min: g.offset,
          extra_min: g.addonIds.reduce((m, id) => m + (addonById.get(id)?.duration_min ?? 0), 0),
        }
      }),
    [shownGuests, bookingType, start.bedId, couple, space, variantId, addonById],
  )
  // Members pay the member price (the client who booked; in a group, their own place).
  const member = isMember(client, day)
  const charge = price ? priceAt(price) : null
  const memberPrice = member && charge?.member != null ? Number(charge.member) : null
  const unitPrice = charge ? Number(charge.price) : 0
  // A couples service has one price for both; otherwise every guest pays their service's price
  // (the client who booked pays the member price when there is one).
  const addonsTotal = shownGuests.reduce(
    (sum, g) => sum + g.addonIds.reduce((s2, id) => s2 + (addonById.has(id) ? addonPrice(addonById.get(id)!) : 0), 0),
    0,
  )
  const fee = isHome ? Math.max(Number(transportFee) || 0, 0) : 0
  const total =
    fee +
    addonsTotal +
    (couplesService
      ? (memberPrice ?? unitPrice)
      : shownGuests.reduce((sum, g, i) => {
        const p = priceOf(guestVariant(g))
        if (!p) return sum
        const c = priceAt(p)
        return sum + Number(i === 0 && member && c.member != null ? c.member : c.price)
      }, 0))

  function chooseType(t: DeskType) {
    // Home and spa services are separate menus: a service from the other one is cleared.
    if ((t === 'home') !== isHome) setVariantId('')
    if (t === 'home') changeSize(1, 1)
    else if (t === 'group' && size < 2) changeSize(2)
    setChosenType(t)
    setSlot(null) // the desk picks a time again for the new type
  }

  function changeSize(n: number, min = isHome ? 1 : 2) {
    const next = Math.max(min, Math.min(MAX_GROUP, n))
    setSize(next)
    const m = Math.min(males, next)
    setMales(m)
    setFemales(Math.min(females, next - m))
  }

  function changeCount(which: 'male' | 'female', n: number) {
    if (which === 'male') {
      setMales(n)
      setFemales((f) => Math.min(f, size - n))
    } else {
      setFemales(n)
      setMales((m) => Math.min(m, size - n))
    }
    // A named therapist of the other gender no longer fits; let the system pick again.
    setGuests((gs) => gs.map((g) => ({ ...g, therapistId: '' })))
  }

  function chooseGender(i: number, gender: GenderFilter) {
    const current = skilled.find((t) => t.id === shownGuests[i].therapistId)
    setGuest(i, { gender, therapistId: current && gender && current.gender !== gender ? '' : (current?.id ?? '') })
  }

  function setGuest(i: number, patch: Partial<GuestForm>) {
    setGuests((gs) => {
      const next = Array.from({ length: Math.max(gs.length, i + 1) }, (_, j) => gs[j] ?? NO_GUEST)
      next[i] = { ...next[i], ...patch }
      return next
    })
  }

  // Group the menu by category ("Massage", "Packages"), A to Z, with services that have
  // no category last. Inside a category the options keep the menu's order (by name, length).
  const menu = useMemo(() => {
    const byId = new Map((setup.data?.services ?? []).map((s) => [s.id, s]))
    const groups = new Map<string, Price[]>()
    for (const p of setup.data?.prices ?? []) {
      if (p.placeholder || p.home_service) continue
      const category = byId.get(p.service_id)?.category?.trim() || ''
      groups.set(category, [...(groups.get(category) ?? []), p])
    }
    return [...groups.entries()]
      .sort(([a], [b]) => (a === '') !== (b === '') ? (a === '' ? 1 : -1) : a.localeCompare(b))
      .map(([category, options]) => [category || UNCATEGORISED, options] as const)
  }, [setup.data])
  const slotOnly = useMemo(() => (setup.data?.prices ?? []).filter((p) => p.placeholder), [setup.data])
  // Home service: only services tagged Home service in Setup, one guest each (no couples service).
  const homeMenu = useMemo(() => {
    const single = new Set((setup.data?.services ?? []).filter((x) => x.guest_count === 1).map((x) => x.id))
    return (setup.data?.prices ?? []).filter((p) => p.home_service && !p.placeholder && single.has(p.service_id))
  }, [setup.data])
  // A guest's own service stays the same kind: home with home, spa with spa.
  const guestMenu = isHome ? ([['Home service', homeMenu]] as const) : menu
  const address = addressText ?? client?.address ?? ''
  const guestCountOf = (serviceId: string) => setup.data?.services.find((x) => x.id === serviceId)?.guest_count ?? 1
  const descriptions = useMemo(
    () => new Map((setup.data?.services ?? []).map((s) => [s.id, s.description ?? ''])),
    [setup.data],
  )

  // Fixed when the panel opens: a new time on every render would restart the search.
  const after = useMemo(() => (start.walkIn && isToday ? new Date().toISOString() : null), [start.walkIn, isToday])

  async function submit(e: FormEvent) {
    e.preventDefault()
    if (!client || !slot || !price) return
    await run(async () => {
      const b = await createBooking(
        {
          branch_id: branchId,
          client_id: client.id,
          channel_id: channel,
          variant_id: price.variant_id,
          starts_at: slot.starts_at,
          guests: slot.pairs.map((p, i) => ({
            therapist_id: p.therapist_id,
            bed_id: p.bed_id,
            therapist_requested: Boolean(shownGuests[i].therapistId),
            preferred_gender: shownGuests[i].gender || null,
            guest_name: i > 0 ? shownGuests[i].name || null : null,
            guest_client_id: i === 0 ? client.id : null,
            variant_id: wishes[i].variant_id ?? null,
            offset_min: wishes[i].offset_min ?? 0,
            addon_ids: shownGuests[i].addonIds,
          })),
          notes: notes.trim() || null,
          check_in_now: start.walkIn,
          booking_type: bookingType,
          ...(isHome ? { address: address.trim(), transport_fee: String(fee) } : {}),
        },
        client,
      )
      onBooked(b)
    })
  }

  const title = start.walkIn ? 'Walk-in' : 'New booking'
  return (
    <Drawer title={title} onClose={onClose}>
      <ErrorNote message={setup.error} />
      {setup.data && (
        <form className="booking-form" onSubmit={submit}>
          {!start.walkIn && (
            <fieldset className="segmented">
              <legend>How did they book?</legend>
              {setup.data.channels
                .filter((c) => c.code !== 'walk_in')
                .sort((a, b) => Number(b.code === 'phone') - Number(a.code === 'phone'))
                .map((c) => (
                  <label key={c.id} className={channel === c.id ? 'seg on' : 'seg'}>
                    <input
                      type="radio"
                      name="channel"
                      value={c.id}
                      checked={channel === c.id}
                      onChange={() => setChannelId(c.id)}
                    />
                    {c.name}
                  </label>
                ))}
            </fieldset>
          )}

          <fieldset className="segmented booking-type">
            <legend>Booking type</legend>
            {BOOKING_TYPES.filter(([t]) => !(t === 'home' && (start.walkIn || homeMenu.length === 0))).map(([t, label]) => {
              const disabled = couplesService && t !== 'couple'
              return (
                <label
                  key={t}
                  className={`seg${chosenType === t || (couplesService && t === 'couple') ? ' on' : ''}${disabled ? ' off' : ''}`}
                  title={disabled ? `${service?.name} is a couples service` : undefined}
                >
                  <input
                    type="radio"
                    name="booking-type"
                    value={t}
                    checked={chosenType === t || (couplesService && t === 'couple')}
                    disabled={disabled}
                    onChange={() => chooseType(t)}
                  />
                  {label}
                </label>
              )
            })}
          </fieldset>
          {couple && (
            <p className="muted small booking-type-note">
              Two guests side by side, in a couples room or two linked rooms joined into one.
              {couplesService && ` ${service?.name} is a couples service.`}
            </p>
          )}
          {isHome && (
            <p className="muted small booking-type-note">
              The therapist goes to the client&apos;s place. Only services tagged Home service in Setup are listed.
            </p>
          )}

          <section>
            <h3>Client</h3>
            <ClientPicker value={client} onChange={setClient} autoFocus />
          </section>

          <section>
            <h3>Service</h3>
            <Field label="Service">
              <select
                value={variantId}
                onChange={(e) => {
                  setVariantId(e.target.value)
                  setSlot(null)
                }}
                required
              >
                <option value="">Choose a service…</option>
                {isHome
                  ? homeMenu.map((p) => (
                    <option key={p.variant_id} value={p.variant_id} title={descriptions.get(p.service_id) || undefined}>
                      {p.service_name} · {p.variant_label} · {optionPrice(p, member)}
                    </option>
                  ))
                  : (
                    <>
                      {menu.map(([category, options]) => (
                        <optgroup key={category} label={category}>
                          {options.map((p) => (
                            <option key={p.variant_id} value={p.variant_id} title={descriptions.get(p.service_id) || undefined}>
                              {p.service_name} · {p.variant_label} · {optionPrice(p, member)}
                            </option>
                          ))}
                        </optgroup>
                      ))}
                      {!start.walkIn && slotOnly.length > 0 && (
                        <optgroup label="Not decided yet">
                          {slotOnly.map((p) => (
                            <option key={p.variant_id} value={p.variant_id}>
                              Service to be chosen at check-in · {p.variant_label}
                            </option>
                          ))}
                        </optgroup>
                      )}
                    </>
                  )}
              </select>
            </Field>
            {price?.placeholder && (
              <p className="note">
                This holds a therapist and a bed for {price.variant_label}. Choose the service when the guest checks in; if it takes longer, the
                booking is made longer when the time is free.
              </p>
            )}
            {service?.description && <p className="service-description">{service.description}</p>}
            {isHome && (
              <>
                <p className="note">
                  The therapist goes to the client: no room is used, and the therapist is away {service?.travel_min ?? 60} min before and after for
                  travel.
                </p>
                <Field label="Client's address">
                  <textarea rows={2} value={address} onChange={(e) => setAddress(e.target.value)} placeholder="House no., street, barangay, city" required />
                </Field>
                <Field label="Transport fee (₱, optional)">
                  <input type="number" min="0" step="1" value={transportFee} onChange={(e) => setTransportFee(e.target.value)} placeholder="0" />
                </Field>
              </>
            )}
            {client && member && charge && (
              <p className="member-note">
                <span className="badge member">Member</span> {client.name} (no. {client.membership_no}){' '}
                {memberPrice !== null ? (
                  <>
                    pays the member price: <strong>{peso(memberPrice)}</strong> instead of {peso(unitPrice)}
                    {guestCount > 1 && !couplesService && ' (the other guests pay the normal price)'}.
                  </>
                ) : (
                  'is a member, but this service has no member price.'
                )}
              </p>
            )}
            {couple && spaces.length > 0 && (
              <Field label="Room">
                <select value={spaceKey} onChange={(e) => setSpaceKey(e.target.value)}>
                  <option value="">Any couples room</option>
                  {spaces.map((x) => (
                    <option key={x.key} value={x.key}>
                      {x.label}
                    </option>
                  ))}
                </select>
              </Field>
            )}
            {(group || isHome) && (
              <div className="group-size">
                <Count label="Guests" value={size} max={MAX_GROUP} onChange={changeSize} />
                {group && (
                  <>
                    <Count label="Male therapists" value={males} max={size} onChange={(n) => changeCount('male', n)} />
                    <Count label="Female therapists" value={females} max={size} onChange={(n) => changeCount('female', n)} />
                  </>
                )}
                {group && (
                  <p className="muted small group-any">
                    {anyCount === 0 ? 'Every guest has a gender set.' : `${anyCount} with any therapist.`}
                  </p>
                )}
              </div>
            )}
            {isToday && (
              <p className={clockedInCount === 0 ? 'note' : 'muted small'}>
                {clockedInCount === 0
                  ? 'No therapist is clocked in yet. Clock therapists in on the day board to book them today.'
                  : `Today only the ${clockedInCount} clocked-in therapist${clockedInCount === 1 ? '' : 's'} can be booked.`}
              </p>
            )}
            {shownGuests.map((g, i) => {
              const own = skilledFor(priceOf(guestVariant(g))?.service_id ?? service?.id)
              const choices = own.filter((t) => !g.gender || t.gender === g.gender || t.id === g.therapistId)
              return (
                <div className="guest-row" key={i}>
                  {guestCount > 1 && (
                    <p className="guest-title">
                      Guest {i + 1}
                      {i === 0 && client ? ` (${client.name})` : ''}
                      {group && <span className="tag">{g.gender ? `${g.gender} therapist` : 'any therapist'}</span>}
                    </p>
                  )}
                  {i > 0 && (
                    <Field label="Guest name">
                      <input value={g.name} onChange={(e) => setGuest(i, { name: e.target.value })} placeholder="Optional" />
                    </Field>
                  )}
                  {i > 0 && perGuest && price && (
                    <Field label="Service">
                      <select
                        value={g.variantId}
                        onChange={(e) => {
                          setGuest(i, { variantId: e.target.value })
                          setSlot(null)
                        }}
                      >
                        <option value="">Same: {price.service_name} · {price.variant_label}</option>
                        {guestMenu.map(([category, options]) => (
                          <optgroup key={category} label={category}>
                            {options
                              .filter((p) => p.variant_id !== variantId && guestCountOf(p.service_id) === 1)
                              .map((p) => (
                                <option key={p.variant_id} value={p.variant_id}>
                                  {p.service_name} · {p.variant_label} · {peso(priceAt(p).price)}
                                </option>
                              ))}
                          </optgroup>
                        ))}
                      </select>
                    </Field>
                  )}
                  {i > 0 && group && (
                    <Field label="Starts">
                      <select
                        value={g.offset}
                        onChange={(e) => {
                          setGuest(i, { offset: Number(e.target.value) })
                          setSlot(null)
                        }}
                      >
                        {OFFSETS.map((m) => (
                          <option key={m} value={m}>
                            {offsetLabel(m)}
                          </option>
                        ))}
                      </select>
                    </Field>
                  )}
                  {!group && <GenderChoice label="Therapist gender" value={g.gender} onChange={(gender) => chooseGender(i, gender)} />}
                  <>
                    <Field label="Therapist">
                      <select value={g.therapistId} onChange={(e) => setGuest(i, { therapistId: e.target.value })}>
                        <option value="">{g.gender ? `Any ${g.gender} therapist` : 'Any therapist'}</option>
                        {choices.map((t) => (
                          <option key={t.id} value={t.id}>
                            {t.name} ({t.gender === 'female' ? 'F' : t.gender === 'male' ? 'M' : '–'})
                          </option>
                        ))}
                      </select>
                    </Field>
                    {offeredAddons.length > 0 && (
                      <AddonPicker
                        offered={offeredAddons}
                        value={g.addonIds}
                        onChange={(ids) => {
                          setGuest(i, { addonIds: ids })
                          setSlot(null)
                        }}
                      />
                    )}
                    {!couple && !isHome && rooms.length > 0 && (
                      <Field label="Room">
                        <select value={g.roomId} onChange={(e) => setGuest(i, { roomId: e.target.value })}>
                          <option value="">{i === 0 && start.bedId && bookingType === 'single' ? `${names.bed(start.bedId)} (clicked)` : 'Any room'}</option>
                          {rooms.map((r) => (
                            <option key={r.id} value={r.id}>
                              {r.name}
                              {r.room_type === 'couples' ? ' (couples)' : ''}
                            </option>
                          ))}
                        </select>
                      </Field>
                    )}
                  </>
                </div>
              )
            })}
          </section>

          <section>
            <h3>{start.walkIn ? 'Earliest free times' : 'When'}</h3>
            {!start.walkIn && (
              <Field label="Date">
                <input
                  type="date"
                  value={day}
                  max={lastBookable}
                  onChange={(e) => setDay(e.target.value)}
                  required
                />
              </Field>
            )}
            {!start.walkIn && <p className="muted small">{longDayLabel(day)}</p>}
            {!start.walkIn && tooFar && (
              <p className="error small" role="alert">
                Bookings can be made {business.aheadDays === 0 ? 'for today only' : `up to ${business.aheadDays} days ahead`}. The last day
                is {dayLabel(lastBookable)}.
              </p>
            )}
            {tooFar && !start.walkIn ? null : variantId ? (
              <SlotPicker
                branchId={branchId}
                tz={tz}
                variantId={variantId}
                day={day}
                after={after}
                guests={wishes}
                bookingType={bookingType}
                preferTime={start.walkIn ? null : (start.time ?? null)}
                pickFirst={start.walkIn}
                limit={start.walkIn ? 8 : 60}
                value={slot}
                onChange={setSlot}
                names={names}
              />
            ) : (
              <p className="muted">Choose a service to see free times.</p>
            )}
          </section>

          <Field label="Notes (optional)">
            <textarea rows={2} value={notes} onChange={(e) => setNotes(e.target.value)} />
          </Field>

          <div className="form-actions sticky-actions">
            <button className="primary" disabled={busy || !client || !slot || !channel || (isHome && !address.trim()) || (!start.walkIn && tooFar)}>
              {start.walkIn ? 'Book and check in' : 'Book'}
              {group && ` ${size} guests`}
              {couple && ' couple'}
              {price && ` · ${peso(total)}`}
            </button>
            <button type="button" onClick={onClose}>
              Cancel
            </button>
          </div>
          {!client && <p className="muted small">Pick or add the client to book.</p>}
          <ErrorNote message={error} />
        </form>
      )}
    </Drawer>
  )
}
