import { useState } from 'react'
import { api, isMember } from '../api'
import type { Client, MembershipSale, MembershipSettings } from '../api'
import { useAuth } from '../auth'
import { ErrorNote, Field } from '../components/ui'
import { useAction, useLoad } from '../components/hooks'
import { addDays, businessToday, clockIn, dayLabel, dayOf, longDayLabel, peso } from '../time'
import { newId } from '../offline/outbox'
import { useConnection } from '../offline/status'
import { FilesButton } from '../attachments/Attachments'
import { LineFields, PaymentBadge, PaymentForm } from './Payments'
import { missingRef, toJson, useMethods } from './paymentLines'
import type { Line } from './paymentLines'
import type { Payment } from '../api'

/** The same day ``months`` later (the 29th to 31st fall back to the month's last day). */
function addMonths(day: string, months: number): string {
  const [y, m, d] = day.split('-').map(Number)
  const total = m - 1 + months
  const year = y + Math.floor(total / 12)
  const month = (total % 12) + 1
  const last = new Date(Date.UTC(year, month, 0)).getUTCDate()
  return `${year}-${String(month).padStart(2, '0')}-${String(Math.min(d, last)).padStart(2, '0')}`
}

/** What the sale will do: join today, or renew from the day after the current membership. */
function preview(client: Client, today: string, months: number): { renewal: boolean; starts: string; until: string } {
  const renewal = isMember(client, today)
  const starts = renewal && client.member_until ? addDays(client.member_until, 1) : today
  return { renewal, starts, until: addDays(addMonths(starts, months), -1) }
}

/** The client's membership in one line: number and until when, or why not. */
export function MembershipLine({ client, today }: { client: Pick<Client, 'membership_no' | 'member_until'>; today: string }) {
  if (!client.membership_no) return <span className="muted">Not a member</span>
  const active = isMember(client, today)
  return (
    <span>
      <span className={active ? 'badge member' : 'badge member-ended'}>{active ? 'Member' : 'Ended'}</span> No.{' '}
      <strong className="mono">{client.membership_no}</strong>
      {client.member_until
        ? active
          ? ` · good until ${longDayLabel(client.member_until)}`
          : ` · ended ${longDayLabel(client.member_until)}`
        : ' · no end date'}
    </span>
  )
}

/** Sell a membership to a client (or renew theirs), paid like a check-out. */
export function SellMembership({ client, onCancel, onSold }: { client: Client; onCancel: () => void; onSold: (s: MembershipSale) => void }) {
  const { branch } = useAuth()
  const branchId = branch?.id ?? ''
  const conn = useConnection()
  const settings = useLoad(() => api<MembershipSettings>(`/branches/${branchId}/membership`), [branchId])
  const methodsLoad = useMethods(branchId)
  const methods = (methodsLoad.data ?? []).filter((m) => m.active)
  const [number, setNumber] = useState('')
  const [lines, setLines] = useState<Line[] | null>(null)
  const { busy, error, run } = useAction()
  const s = settings.data
  if (!branch) return null
  if (settings.error || methodsLoad.error) return <ErrorNote message={settings.error ?? methodsLoad.error} />
  if (!s) return null
  if (s.fee === null)
    return (
      <div className="inline-form column">
        <p className="note">Memberships are not sold at {branch.name} yet. A manager sets the fee in Setup › Services and prices.</p>
        <div className="form-actions">
          <button onClick={onCancel}>Back</button>
        </div>
      </div>
    )
  const fee = Number(s.fee)
  const today = businessToday(branch.timezone, branch.day_starts_at.slice(0, 5))
  const what = preview(client, today, s.months)
  const current: Line[] = lines ?? (methods.length && fee > 0 ? [{ method_id: methods[0].id, amount: String(fee), reference: '' }] : [])
  const paid = current.reduce((sum, l) => sum + (Number(l.amount) || 0), 0)
  const invalid = paid !== fee || current.some((l) => !(Number(l.amount) > 0) || missingRef(l, methods))

  return (
    <div className="inline-form column membership-sale">
      <h3>{what.renewal ? 'Renew membership' : 'Sell a membership'}</h3>
      <p>
        {what.renewal ? 'Adds' : 'Good for'} {s.months} months: {dayLabel(what.starts)} to <strong>{longDayLabel(what.until)}</strong>.
        Fee <strong>{peso(s.fee)}</strong>.
      </p>
      <Field
        label="Membership no."
        hint={client.membership_no ? 'Keep it, or type the number of a new card' : `Empty = the next number, ${s.next_number}`}
      >
        <input
          value={number}
          onChange={(e) => setNumber(e.target.value)}
          placeholder={client.membership_no ?? s.next_number}
          maxLength={30}
          className="mono"
        />
      </Field>
      {current.map((l, i) => (
        <LineFields
          key={i}
          line={l}
          methods={methods}
          onChange={(x) => setLines(current.map((y, n) => (n === i ? x : y)))}
          onRemove={current.length > 1 ? () => setLines(current.filter((_, n) => n !== i)) : undefined}
        />
      ))}
      {methods.length > 0 && fee > 0 && (
        <button
          type="button"
          className="ghost add-line"
          onClick={() => {
            const rest = Math.max(fee - paid, 0)
            const cashless = methods.find((m) => m.kind === 'cashless') ?? methods[0]
            setLines([...current, { method_id: cashless.id, amount: rest ? String(rest) : '', reference: '' }])
          }}
        >
          + Split the payment
        </button>
      )}
      <p className="muted small">
        Fee {peso(s.fee)} · paid {peso(String(paid))}
        {paid !== fee && <strong className="warn"> · {paid < fee ? `${peso(String(fee - paid))} short` : `${peso(String(paid - fee))} over`}</strong>}
      </p>
      {!conn.online && <p className="note">Memberships can only be sold while the desk is online.</p>}
      <div className="form-actions">
        <button
          className="primary"
          disabled={busy || invalid || !conn.online}
          onClick={() =>
            void run(async () => {
              const sale = await api<MembershipSale>(`/clients/${client.id}/memberships`, {
                method: 'POST',
                json: {
                  id: newId(),
                  branch_id: branchId,
                  membership_no: number.trim() || null,
                  payments: toJson(current).map((p) => ({ ...p, id: newId() })),
                },
              })
              onSold(sale)
            })
          }
        >
          {what.renewal ? 'Renew' : 'Sell membership'}
        </button>
        <button onClick={onCancel}>Back</button>
      </div>
      <ErrorNote message={error} />
    </div>
  )
}

/** A manager enters or fixes a client's membership by hand (cards from before the system). */
export function EditMembership({ client, onCancel, onSaved }: { client: Client; onCancel: () => void; onSaved: () => void }) {
  const [number, setNumber] = useState(client.membership_no ?? '')
  const [until, setUntil] = useState(client.member_until ?? '')
  const { busy, error, run } = useAction()
  return (
    <form
      className="inline-form"
      onSubmit={(e) => {
        e.preventDefault()
        void run(async () => {
          await api(`/clients/${client.id}/membership`, {
            method: 'PUT',
            json: { membership_no: number.trim() || null, member_until: until || null },
          })
          onSaved()
        })
      }}
    >
      <Field label="Membership no." hint="Empty = not a member">
        <input value={number} onChange={(e) => setNumber(e.target.value)} maxLength={30} className="mono" />
      </Field>
      <Field label="Good until" hint="Empty = no end date">
        <input type="date" value={until} onChange={(e) => setUntil(e.target.value)} disabled={!number.trim()} />
      </Field>
      <div className="form-actions">
        <button className="primary" disabled={busy}>
          Save
        </button>
        <button type="button" onClick={onCancel}>
          Cancel
        </button>
      </div>
      <ErrorNote message={error} />
    </form>
  )
}

/** Memberships sold to the client, with their payments. */
export function MembershipHistory({ client, tz, version, onChanged }: { client: Client; tz: string; version: number; onChanged: () => void }) {
  const { data, error, reload } = useLoad(() => api<MembershipSale[]>(`/clients/${client.id}/memberships`), [client.id, version])
  const { isAccountant } = useAuth()
  const [fixing, setFixing] = useState<{ sale: MembershipSale; payment: Payment } | null>(null)
  if (error) return <ErrorNote message={error} />
  if (!data || data.length === 0) return null
  return (
    <>
      <h3 className="spaced">Memberships bought</h3>
      <ul className="pay-list">
        {data.map((s) => (
          <li key={s.id}>
            <div className="pay-main">
              <strong>{s.renewal ? 'Renewal' : 'New membership'}</strong> No. <span className="mono">{s.membership_no}</span> ·{' '}
              {peso(s.fee)} · {dayLabel(s.starts_on)} to {dayLabel(s.member_until)}
            </div>
            <div className="muted small">
              Sold at {s.branch_name} {dayLabel(dayOf(s.sold_at, tz))} {clockIn(s.sold_at, tz)}
              {s.sold_by_name && ` by ${s.sold_by_name}`}
            </div>
            {s.payments.map((p) => (
              <div key={p.id} className="small">
                {peso(p.amount)} {p.method_name}
                {p.reference && <span className="muted"> · ref {p.reference}</span>} <PaymentBadge status={p.status} />
                <FilesButton
                  ownerType="payment"
                  ownerId={p.id}
                  count={p.attachments}
                  title={`Membership ${p.method_name} ${peso(p.amount)} · ${client.name}`}
                  onChanged={onChanged}
                />
                {p.status === 'flagged' && p.check_note && <p className="flag-note">Accountant: {p.check_note}</p>}
                {p.status !== 'verified' && !isAccountant && fixing === null && (
                  <button
                    className={p.status === 'flagged' ? 'primary small-btn' : 'ghost small-btn'}
                    onClick={() => setFixing({ sale: s, payment: p })}
                  >
                    {p.status === 'flagged' ? 'Fix it' : 'Correct'}
                  </button>
                )}
              </div>
            ))}
            {fixing?.sale.id === s.id && (
              <PaymentForm
                branchId={s.branch_id}
                payment={fixing.payment}
                onBack={() => setFixing(null)}
                onSaved={() => {
                  setFixing(null)
                  void reload()
                }}
              />
            )}
          </li>
        ))}
      </ul>
    </>
  )
}
