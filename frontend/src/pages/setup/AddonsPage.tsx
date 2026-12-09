import { useState } from 'react'
import type { FormEvent } from 'react'
import { api } from '../../api'
import type { Addon, BranchAddon } from '../../api'
import { useAuth } from '../../auth'
import { Card, ErrorNote, Field } from '../../components/ui'
import { useAction, useLoad } from '../../components/hooks'
import { peso } from '../../time'

const EMPTY = { name: '', duration_min: '30', price: '', commission: '0', description: '' }

/** One add-on: name, minutes, price, commission (admin), and this branch's price (manager). */
function AddonRow({
  a,
  here,
  branchId,
  isAdmin,
  onChange,
}: {
  a: Addon
  here: BranchAddon | undefined
  branchId: string | undefined
  isAdmin: boolean
  onChange: () => void
}) {
  const [edit, setEdit] = useState(false)
  const [form, setForm] = useState({
    name: a.name,
    duration_min: String(a.duration_min),
    price: a.price,
    commission: a.commission,
    description: a.description ?? '',
  })
  const [branchPrice, setBranchPrice] = useState(here?.branch_price ?? '')
  const { busy, error, run } = useAction()

  async function save(e: FormEvent) {
    e.preventDefault()
    const ok = await run(() =>
      api(`/addons/${a.id}`, {
        method: 'PUT',
        json: { ...form, duration_min: Number(form.duration_min), description: form.description.trim() || null, sort_order: a.sort_order, active: a.active },
      }),
    )
    if (ok) {
      setEdit(false)
      onChange()
    }
  }

  async function setActive(active: boolean) {
    if (await run(() => api(`/addons/${a.id}`, { method: 'PUT', json: { ...a, active } }))) onChange()
  }

  async function saveBranch(offered: boolean, price: string) {
    if (!branchId) return
    if (await run(() => api(`/branches/${branchId}/addons/${a.id}`, { method: 'PUT', json: { price: price === '' ? null : price, offered } })))
      onChange()
  }

  if (edit)
    return (
      <tr>
        <td colSpan={6}>
          <form className="inline-form" onSubmit={save}>
            <Field label="Name">
              <input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} required />
            </Field>
            <Field label="Minutes">
              <input type="number" min={0} max={240} value={form.duration_min} onChange={(e) => setForm({ ...form, duration_min: e.target.value })} required />
            </Field>
            <Field label="Price">
              <input type="number" min={0} step="0.01" value={form.price} onChange={(e) => setForm({ ...form, price: e.target.value })} required />
            </Field>
            <Field label="Commission">
              <input type="number" min={0} step="0.01" value={form.commission} onChange={(e) => setForm({ ...form, commission: e.target.value })} required />
            </Field>
            <Field label="Description (optional)">
              <input value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} />
            </Field>
            <div className="form-actions">
              <button className="primary" disabled={busy}>
                Save
              </button>
              <button type="button" onClick={() => setEdit(false)}>
                Cancel
              </button>
            </div>
            <ErrorNote message={error} />
          </form>
        </td>
      </tr>
    )

  return (
    <tr className={a.active ? '' : 'muted'}>
      <td>
        <strong>{a.name}</strong>
        {a.description && <div className="muted small">{a.description}</div>}
      </td>
      <td>{a.duration_min} min</td>
      <td>{peso(a.price)}</td>
      <td>{peso(a.commission)}</td>
      <td>
        {branchId && here && (
          <div className="pair">
            <input
              type="number"
              min={0}
              step="0.01"
              className="narrow"
              value={branchPrice}
              placeholder="Same"
              aria-label={`Branch price for ${a.name}`}
              title="Price at this branch. Empty = the default price."
              onChange={(e) => setBranchPrice(e.target.value)}
              onBlur={() => branchPrice !== (here.branch_price ?? '') && void saveBranch(here.offered, branchPrice)}
            />
            <label className="check">
              <input type="checkbox" checked={here.offered} disabled={busy} onChange={(e) => void saveBranch(e.target.checked, branchPrice)} /> Offered
            </label>
          </div>
        )}
        <ErrorNote message={error} />
      </td>
      <td>
        {isAdmin && (
          <div className="pair">
            <button type="button" onClick={() => setEdit(true)}>
              Edit
            </button>
            <label className="check">
              <input type="checkbox" checked={a.active} disabled={busy} onChange={(e) => void setActive(e.target.checked)} /> In use
            </label>
          </div>
        )}
      </td>
    </tr>
  )
}

export default function AddonsPage() {
  const { isAdmin, branch } = useAuth()
  const branchId = branch?.id
  const addons = useLoad(() => api<Addon[]>('/addons'), [])
  const here = useLoad(() => (branchId ? api<BranchAddon[]>(`/branches/${branchId}/addons`) : Promise.resolve([])), [branchId])
  const [form, setForm] = useState(EMPTY)
  const add = useAction()

  function reload() {
    void addons.reload()
    void here.reload()
  }

  async function submit(e: FormEvent) {
    e.preventDefault()
    const ok = await add.run(() =>
      api('/addons', {
        method: 'POST',
        json: {
          name: form.name.trim(),
          duration_min: Number(form.duration_min),
          price: form.price,
          commission: form.commission || '0',
          description: form.description.trim() || null,
          sort_order: addons.data?.length ?? 0,
        },
      }),
    )
    if (ok) {
      setForm(EMPTY)
      reload()
    }
  }

  return (
    <div className="stack">
      <h1>Add-ons</h1>
      <Card title="Extras a guest can add">
        <p className="muted">
          The same therapist does an add-on right after the service, so it makes the booking longer. The commission is paid to the therapist
          each time, and the price counts toward their weekly sales. Discount codes and member prices do not apply to add-ons.
          {branch && ` Prices and "Offered" in the branch column are for ${branch.name}.`}
        </p>
        <ErrorNote message={addons.error ?? here.error} />
        <table className="table">
          <thead>
            <tr>
              <th>Add-on</th>
              <th>Minutes</th>
              <th>Price</th>
              <th>Commission</th>
              <th>{branch ? `At ${branch.name}` : 'Branch'}</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {addons.data?.map((a) => (
              <AddonRow
                key={`${a.id}-${a.price}-${a.name}-${a.active}-${here.data?.find((h) => h.addon_id === a.id)?.branch_price ?? ''}`}
                a={a}
                here={here.data?.find((h) => h.addon_id === a.id)}
                branchId={branchId}
                isAdmin={isAdmin}
                onChange={reload}
              />
            ))}
            {addons.data?.length === 0 && (
              <tr>
                <td colSpan={6} className="muted">
                  No add-ons yet.
                </td>
              </tr>
            )}
          </tbody>
        </table>
        {isAdmin && (
          <form className="inline-form" onSubmit={submit}>
            <Field label="New add-on" hint="For example Ventosa">
              <input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} required />
            </Field>
            <Field label="Minutes">
              <input type="number" min={0} max={240} value={form.duration_min} onChange={(e) => setForm({ ...form, duration_min: e.target.value })} required />
            </Field>
            <Field label="Price">
              <input type="number" min={0} step="0.01" value={form.price} onChange={(e) => setForm({ ...form, price: e.target.value })} required />
            </Field>
            <Field label="Commission">
              <input type="number" min={0} step="0.01" value={form.commission} onChange={(e) => setForm({ ...form, commission: e.target.value })} />
            </Field>
            <div className="form-actions">
              <button className="primary" disabled={add.busy}>
                Add
              </button>
            </div>
            <ErrorNote message={add.error} />
          </form>
        )}
      </Card>
    </div>
  )
}
