import { useState } from 'react'
import type { FormEvent } from 'react'
import { api, realServices } from '../../api'
import { DEFAULT_COMMISSION } from '../../api'
import type { BedType, MembershipSettings, Price, Service, Variant } from '../../api'
import { useAuth } from '../../auth'
import { Card, Empty, ErrorNote, Field, ReadOnlyNote, StatusPill } from '../../components/ui'
import { useAction, useLoad } from '../../components/hooks'

const peso = (v: string | number) =>
  Number(v).toLocaleString('en-PH', { style: 'currency', currency: 'PHP', maximumFractionDigits: 2 })

/** Empty commission box: the server fills in the default for the length. */
const commissionJson = (c: string) => (c.trim() === '' ? null : c)
/** Empty member price box: members pay the normal price. */
const memberJson = (c: string) => (c.trim() === '' ? null : c)
const commissionHint = (minutes: number) =>
  DEFAULT_COMMISSION[minutes] !== undefined ? `₱${DEFAULT_COMMISSION[minutes]} comm.` : 'Commission'

function ServiceForm({ initial, bedTypes, onDone }: { initial?: Service; bedTypes: BedType[]; onDone: () => void }) {
  const [name, setName] = useState(initial?.name ?? '')
  const [category, setCategory] = useState(initial?.category ?? '')
  const [description, setDescription] = useState(initial?.description ?? '')
  const [chosenBedType, setBedType] = useState(initial?.bed_type_id ?? '')
  // Bed types may finish loading after the form opens; default to the first one.
  const bedType = chosenBedType || bedTypes[0]?.id || ''
  const [before, setBefore] = useState(initial?.buffer_before_min ?? 0)
  const [after, setAfter] = useState(initial?.buffer_after_min ?? 20)
  const [couples, setCouples] = useState(initial?.guest_count === 2)
  const [home, setHome] = useState(initial?.home_service ?? false)
  const [travel, setTravel] = useState(initial?.travel_min ?? 60)
  const [active, setActive] = useState(initial?.active ?? true)
  // A new service is created with its first option in one step.
  const [label, setLabel] = useState('60 min')
  const [minutes, setMinutes] = useState(60)
  const [price, setPrice] = useState('')
  const [memberPrice, setMemberPrice] = useState('')
  const [commission, setCommission] = useState('')
  const { busy, error, run } = useAction()

  async function submit(e: FormEvent) {
    e.preventDefault()
    const json = {
      name,
      category: category || null,
      description: description.trim() || null,
      bed_type_id: bedType,
      buffer_before_min: before,
      buffer_after_min: after,
      guest_count: couples && !home ? 2 : 1,
      home_service: home,
      travel_min: travel,
      active,
    }
    const ok = await run(async () => {
      if (initial) {
        await api(`/services/${initial.id}`, { method: 'PUT', json })
      } else {
        const svc = await api<Service>('/services', { method: 'POST', json })
        await api(`/services/${svc.id}/variants`, {
          method: 'POST',
          json: {
            label,
            duration_min: minutes,
            default_price: price,
            member_price: memberJson(memberPrice),
            commission: commissionJson(commission),
          },
        })
      }
    })
    if (ok) onDone()
  }

  return (
    <form className="inline-form" onSubmit={submit}>
      <Field label="Service name">
        <input value={name} onChange={(e) => setName(e.target.value)} required />
      </Field>
      <Field label="Category">
        <input value={category} onChange={(e) => setCategory(e.target.value)} placeholder="Massage" list="service-categories" />
      </Field>
      <Field label="Description" hint="Shown to the front desk when they choose this service" className="field-wide">
        <textarea
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          maxLength={1000}
          rows={2}
          placeholder="What the service is and what's included"
        />
      </Field>
      <label className="check">
        <input type="checkbox" checked={home} onChange={(e) => setHome(e.target.checked)} /> Home service (the therapist goes to
        the client, no room)
      </label>
      {home ? (
        <Field label="Travel each way (min)" hint="The therapist is away this long before and after">
          <input type="number" min={0} max={240} value={travel} onChange={(e) => setTravel(Number(e.target.value))} />
        </Field>
      ) : (
        <>
          <Field label="Needs bed type">
            <select value={bedType} onChange={(e) => setBedType(e.target.value)} required>
              {bedTypes.map((t) => (
                <option key={t.id} value={t.id}>
                  {t.name}
                </option>
              ))}
            </select>
          </Field>
          <Field label="Prep before (min)">
            <input type="number" min={0} max={120} value={before} onChange={(e) => setBefore(Number(e.target.value))} />
          </Field>
          <Field label="Cleanup after (min)">
            <input type="number" min={0} max={120} value={after} onChange={(e) => setAfter(Number(e.target.value))} />
          </Field>
          <label className="check">
            <input type="checkbox" checked={couples} onChange={(e) => setCouples(e.target.checked)} /> Couples service (2
            guests, couples room)
          </label>
        </>
      )}
      <label className="check">
        <input type="checkbox" checked={active} onChange={(e) => setActive(e.target.checked)} /> Active
      </label>
      {!initial && (
        <>
          <Field label="First option">
            <input value={label} onChange={(e) => setLabel(e.target.value)} required />
          </Field>
          <Field label="Minutes">
            <input type="number" min={5} max={600} value={minutes} onChange={(e) => setMinutes(Number(e.target.value))} required />
          </Field>
          <Field label="Default price (₱)">
            <input type="number" min={0} step="0.01" value={price} onChange={(e) => setPrice(e.target.value)} required />
          </Field>
          <Field label="Member price (₱)" hint="Leave empty if members pay the same">
            <input type="number" min={0} step="0.01" value={memberPrice} onChange={(e) => setMemberPrice(e.target.value)} />
          </Field>
          <Field label="Therapist commission (₱)" hint="Leave empty to use the standard amount for the length">
            <input
              type="number"
              min={0}
              step="0.01"
              value={commission}
              onChange={(e) => setCommission(e.target.value)}
              placeholder={DEFAULT_COMMISSION[minutes] !== undefined ? String(DEFAULT_COMMISSION[minutes]) : '0'}
            />
          </Field>
        </>
      )}
      <div className="form-actions">
        <button className="primary" disabled={busy || !bedType}>
          Save
        </button>
        <button type="button" onClick={onDone}>
          Cancel
        </button>
      </div>
      <ErrorNote message={error} />
    </form>
  )
}

function VariantRow({ v, canEdit, onChange }: { v: Variant; canEdit: boolean; onChange: () => void }) {
  const [edit, setEdit] = useState(false)
  const [label, setLabel] = useState(v.label)
  const [minutes, setMinutes] = useState(v.duration_min)
  const [price, setPrice] = useState(v.default_price)
  const [memberPrice, setMemberPrice] = useState(v.member_price ?? '')
  const [commission, setCommission] = useState(v.commission)
  const [active, setActive] = useState(v.active)
  const { busy, error, run } = useAction()

  async function save(e: FormEvent) {
    e.preventDefault()
    const ok = await run(() =>
      api(`/variants/${v.id}`, {
        method: 'PUT',
        json: {
          label,
          duration_min: minutes,
          default_price: price,
          member_price: memberJson(memberPrice),
          commission: commissionJson(commission),
          active,
        },
      }),
    )
    if (ok) {
      setEdit(false)
      onChange()
    }
  }

  if (!edit)
    return (
      <li className="variant">
        <span>{v.label}</span>
        {v.label !== `${v.duration_min} min` && <span className="muted">{v.duration_min} min</span>}
        <span>{peso(v.default_price)}</span>
        {v.member_price !== null && (
          <span className="member-price" title="What members pay">
            Member {peso(v.member_price)}
          </span>
        )}
        <span className="muted" title="Therapist commission per guest">
          Commission {peso(v.commission)}
        </span>
        {!v.active && <StatusPill active={false} />}
        {canEdit && <button onClick={() => setEdit(true)}>Edit</button>}
      </li>
    )
  return (
    <li>
      <form className="inline-form compact" onSubmit={save}>
        <input value={label} onChange={(e) => setLabel(e.target.value)} aria-label="Option name" required />
        <input type="number" min={5} value={minutes} onChange={(e) => setMinutes(Number(e.target.value))} aria-label="Minutes" />
        <input type="number" min={0} step="0.01" value={price} onChange={(e) => setPrice(e.target.value)} aria-label="Default price" />
        <input
          type="number"
          min={0}
          step="0.01"
          value={memberPrice}
          onChange={(e) => setMemberPrice(e.target.value)}
          placeholder="Member price"
          title="What members pay. Leave empty if members pay the same."
          aria-label="Member price"
        />
        <input
          type="number"
          min={0}
          step="0.01"
          value={commission}
          onChange={(e) => setCommission(e.target.value)}
          placeholder={commissionHint(minutes)}
          title="Therapist commission per guest"
          aria-label="Therapist commission"
        />
        <label className="check">
          <input type="checkbox" checked={active} onChange={(e) => setActive(e.target.checked)} /> Active
        </label>
        <button className="primary" disabled={busy}>
          Save
        </button>
        <button type="button" onClick={() => setEdit(false)}>
          Cancel
        </button>
        <ErrorNote message={error} />
      </form>
    </li>
  )
}

function AddVariant({ service, onDone }: { service: Service; onDone: () => void }) {
  const [label, setLabel] = useState('90 min')
  const [minutes, setMinutes] = useState(90)
  const [price, setPrice] = useState('')
  const [memberPrice, setMemberPrice] = useState('')
  const [commission, setCommission] = useState('')
  const { busy, error, run } = useAction()

  async function submit(e: FormEvent) {
    e.preventDefault()
    const ok = await run(() =>
      api(`/services/${service.id}/variants`, {
        method: 'POST',
        json: {
          label,
          duration_min: minutes,
          default_price: price,
          member_price: memberJson(memberPrice),
          commission: commissionJson(commission),
        },
      }),
    )
    if (ok) {
      setPrice('')
      setMemberPrice('')
      setCommission('')
      onDone()
    }
  }

  return (
    <form className="inline-form compact" onSubmit={submit}>
      <input value={label} onChange={(e) => setLabel(e.target.value)} aria-label="New option name" placeholder="Option name" required />
      <input type="number" min={5} value={minutes} onChange={(e) => setMinutes(Number(e.target.value))} aria-label="Minutes" />
      <input type="number" min={0} step="0.01" value={price} onChange={(e) => setPrice(e.target.value)} placeholder="Price" aria-label="Price" required />
      <input
        type="number"
        min={0}
        step="0.01"
        value={memberPrice}
        onChange={(e) => setMemberPrice(e.target.value)}
        placeholder="Member price"
        title="What members pay. Leave empty if members pay the same."
        aria-label="Member price"
      />
      <input
        type="number"
        min={0}
        step="0.01"
        value={commission}
        onChange={(e) => setCommission(e.target.value)}
        placeholder={commissionHint(minutes)}
        title="Therapist commission per guest. Leave empty for the standard amount for the length."
        aria-label="Therapist commission"
      />
      <button disabled={busy}>Add option</button>
      <ErrorNote message={error} />
    </form>
  )
}

function MenuCard({ bedTypes, onChanged }: { bedTypes: BedType[]; onChanged: () => void }) {
  const { isAdmin } = useAuth()
  const { data, error, reload } = useLoad(() => api<Service[]>('/services').then(realServices), [])
  const [editing, setEditing] = useState<string | 'new' | null>(null)
  const done = () => {
    setEditing(null)
    void reload()
    onChanged()
  }

  return (
    <Card
      title="Service menu"
      actions={isAdmin && editing === null ? <button onClick={() => setEditing('new')}>Add service</button> : undefined}
    >
      <p className="muted">
        The menu is shared by all branches. Each branch can change its own prices below. A member price is what members pay; leave it
        empty if members pay the same.
      </p>
      {/* Suggests existing categories, so the booking screen's groups stay tidy. */}
      <datalist id="service-categories">
        {[...new Set((data ?? []).map((s) => s.category).filter((c): c is string => Boolean(c)))].sort().map((c) => (
          <option key={c} value={c} />
        ))}
      </datalist>
      {isAdmin && bedTypes.length === 0 && <p className="note">Add a bed type on the Branches page first.</p>}
      <ErrorNote message={error} />
      {editing === 'new' && <ServiceForm bedTypes={bedTypes} onDone={done} />}
      {data && data.length === 0 && <Empty>No services yet.</Empty>}
      <div className="service-list">
        {data?.map((s) =>
          editing === s.id ? (
            <ServiceForm key={s.id} initial={s} bedTypes={bedTypes} onDone={done} />
          ) : (
            <div key={s.id} className="service">
              <div className="service-head">
                <strong>{s.name}</strong>
                {s.category && <span className="muted">{s.category}</span>}
                {s.guest_count === 2 && <span className="pill">Couples</span>}
                {s.home_service && <span className="pill">Home service</span>}
                <StatusPill active={s.active} />
                {isAdmin && <button onClick={() => setEditing(s.id)}>Edit</button>}
              </div>
              {s.description && <p className="service-desc">{s.description}</p>}
              <p className="muted small">
                {s.home_service ? (
                  `At the client's place · ${s.travel_min ?? 60} min travel each way`
                ) : (
                  <>
                    {bedTypes.find((t) => t.id === s.bed_type_id)?.name ?? 'Bed'} · {s.buffer_after_min} min cleanup
                    {s.buffer_before_min > 0 && ` · ${s.buffer_before_min} min prep`}
                  </>
                )}
              </p>
              <ul className="variants">
                {s.variants.map((v) => (
                  <VariantRow key={v.id} v={v} canEdit={isAdmin} onChange={done} />
                ))}
              </ul>
              {isAdmin && <AddVariant service={s} onDone={done} />}
            </div>
          ),
        )}
      </div>
    </Card>
  )
}

function PriceRow({ p, branchId, canEdit, onChange }: { p: Price; branchId: string; canEdit: boolean; onChange: () => void }) {
  const [price, setPrice] = useState(p.branch_price ?? '')
  const [member, setMember] = useState(p.branch_member_price ?? '')
  const { busy, error, run } = useAction()
  const changed = price !== (p.branch_price ?? '') || member !== (p.branch_member_price ?? '')

  async function save(next: { price: string; member: string; offered: boolean }) {
    const ok = await run(() =>
      api(`/branches/${branchId}/prices/${p.variant_id}`, {
        method: 'PUT',
        json: { price: next.price === '' ? null : next.price, member_price: next.member === '' ? null : next.member, offered: next.offered },
      }),
    )
    if (ok) onChange()
  }

  const memberDefault = p.default_member_price ? `${Number(p.default_member_price)}` : '–'
  return (
    <tr>
      <td>
        {p.service_name} <span className="muted">· {p.variant_label}</span>
      </td>
      <td>
        {peso(p.default_price)}
        {p.default_member_price && <div className="muted small">Member {peso(p.default_member_price)}</div>}
      </td>
      <td>
        {canEdit ? (
          <form
            className="inline-form compact"
            onSubmit={(e) => {
              e.preventDefault()
              void save({ price, member, offered: p.offered })
            }}
          >
            <input
              type="number"
              min={0}
              step="0.01"
              value={price}
              placeholder="Default"
              onChange={(e) => setPrice(e.target.value)}
              aria-label={`Branch price for ${p.service_name} ${p.variant_label}`}
              title="Price at this branch. Empty = the default price."
            />
            <input
              type="number"
              min={0}
              step="0.01"
              value={member}
              placeholder={`Member: ${memberDefault}`}
              onChange={(e) => setMember(e.target.value)}
              aria-label={`Member price for ${p.service_name} ${p.variant_label}`}
              title="Member price at this branch. Empty = the default member price."
            />
            <button disabled={busy || !changed}>Save</button>
          </form>
        ) : (
          <>
            {p.branch_price ? peso(p.branch_price) : <span className="muted">Same as default</span>}
            {p.branch_member_price && <div className="muted small">Member {peso(p.branch_member_price)}</div>}
          </>
        )}
        <ErrorNote message={error} />
      </td>
      <td>
        <label className="check">
          <input
            type="checkbox"
            checked={p.offered}
            disabled={!canEdit || busy}
            onChange={(e) => void save({ price: p.branch_price ?? '', member: p.branch_member_price ?? '', offered: e.target.checked })}
          />{' '}
          Offered here
        </label>
      </td>
    </tr>
  )
}

/** What a membership costs at this branch. Empty = memberships are not sold here. */
function MembershipCard() {
  const { branch, canManage } = useAuth()
  const branchId = branch?.id
  const { data, error, reload } = useLoad(
    () => (branchId ? api<MembershipSettings>(`/branches/${branchId}/membership`) : Promise.resolve(null)),
    [branchId],
  )
  const [fee, setFee] = useState<string | null>(null)
  const { busy, error: saveError, run } = useAction()
  if (!branchId || !data) return <ErrorNote message={error} />
  const value = fee ?? data.fee ?? ''
  return (
    <Card title={`Membership at ${branch?.name}`}>
      <p className="muted">
        The front desk sells memberships from a client's page. A membership is good for {data.months} months at every branch, and
        members pay the member price of each service. New members get the next number ({data.next_number}) unless the desk types the
        number on their card.
      </p>
      <ReadOnlyNote show={!canManage} />
      {canManage ? (
        <form
          className="inline-form"
          onSubmit={(e) => {
            e.preventDefault()
            void run(async () => {
              await api(`/branches/${branchId}/membership`, { method: 'PUT', json: { fee: value === '' ? null : value } })
              setFee(null)
              await reload()
            })
          }}
        >
          <Field label="Membership fee (₱)" hint="Leave empty if memberships are not sold at this branch">
            <input type="number" min={0} step="0.01" value={value} onChange={(e) => setFee(e.target.value)} placeholder="Not sold here" />
          </Field>
          <div className="form-actions">
            <button className="primary" disabled={busy || value === (data.fee ?? '')}>
              Save
            </button>
          </div>
          <ErrorNote message={saveError} />
        </form>
      ) : (
        <p>{data.fee ? `Fee ${peso(data.fee)}` : 'Memberships are not sold at this branch.'}</p>
      )}
    </Card>
  )
}

function PricesCard({ version }: { version: number }) {
  const { branch, canManage } = useAuth()
  const branchId = branch?.id
  const { data, error, reload } = useLoad(
    () => (branchId ? api<Price[]>(`/branches/${branchId}/prices`).then((ps) => ps.filter((p) => !p.placeholder)) : Promise.resolve([])),
    [branchId, version],
  )
  if (!branchId) return null
  return (
    <Card title={`Prices at ${branch?.name}`}>
      <ReadOnlyNote show={!canManage} />
      <ErrorNote message={error} />
      {data && data.length === 0 ? (
        <Empty>No active services yet.</Empty>
      ) : (
        <table className="table">
          <thead>
            <tr>
              <th>Service</th>
              <th>Default price</th>
              <th>Price at this branch (normal · member)</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {data?.map((p) => (
              <PriceRow key={p.variant_id} p={p} branchId={branchId} canEdit={canManage} onChange={() => void reload()} />
            ))}
          </tbody>
        </table>
      )}
    </Card>
  )
}

export default function ServicesPage() {
  const { data: bedTypes } = useLoad(() => api<BedType[]>('/bed-types'), [])
  const [version, setVersion] = useState(0)
  return (
    <div className="stack">
      <h1>Services and prices</h1>
      <MenuCard bedTypes={bedTypes ?? []} onChanged={() => setVersion((n) => n + 1)} />
      <PricesCard version={version} />
      <MembershipCard />
    </div>
  )
}
