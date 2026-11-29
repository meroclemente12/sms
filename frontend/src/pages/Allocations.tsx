import { useState } from 'react'
import type { FormEvent } from 'react'
import { api } from '../api'
import type { AllocationHistoryLine, FundAccount, FundAllocation, FundCategory, FundScheduleIn } from '../api'
import { useAuth, useBusinessDay } from '../auth'
import { Card, Empty, ErrorNote, Field } from '../components/ui'
import { useAction, useLoad } from '../components/hooks'
import { dayLabel, pesoExact } from '../time'
import { every } from '../accounting/every'

const KIND_LABEL: Record<AllocationHistoryLine['kind'], string> = {
  set_aside: 'Set aside',
  released: 'Released',
  spent: 'Spent',
}

type Panel = null | 'add' | 'release' | 'spend' | 'repeat' | 'history'

interface SourceRow {
  account_id: string
  amount: string
}

/** Accounts money can be set aside in: bank, cash and e-wallets of the branch. */
function holders(accounts: FundAccount[], branchId?: string) {
  return accounts.filter((a) => a.active && a.kind !== 'petty_cash' && (!branchId || a.branch_id === branchId))
}

/** One or more "account + amount" lines, for money set aside from several places. */
function SourcesEditor({
  rows,
  accounts,
  onChange,
  required = true,
}: {
  rows: SourceRow[]
  accounts: FundAccount[]
  onChange: (rows: SourceRow[]) => void
  required?: boolean
}) {
  const used = new Set(rows.map((r) => r.account_id))
  const total = rows.reduce((s, r) => s + (Number(r.amount) || 0), 0)
  function set(i: number, patch: Partial<SourceRow>) {
    onChange(rows.map((r, j) => (j === i ? { ...r, ...patch } : r)))
  }
  return (
    <div className="alloc-sources">
      {rows.map((r, i) => {
        const chosen = accounts.find((a) => a.id === r.account_id)
        return (
          <div className="alloc-source" key={i}>
            <Field label={i === 0 ? 'From' : 'And from'} hint={chosen ? `${pesoExact(chosen.available)} free` : undefined}>
              <select value={r.account_id} onChange={(e) => set(i, { account_id: e.target.value })} required={required}>
                <option value="">Pick…</option>
                {accounts
                  .filter((a) => a.id === r.account_id || !used.has(a.id))
                  .map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.name}
                    </option>
                  ))}
              </select>
            </Field>
            <Field label="Amount (₱)">
              <input
                type="number"
                step="0.01"
                min="0.01"
                value={r.amount}
                onChange={(e) => set(i, { amount: e.target.value })}
                required={required}
              />
            </Field>
            {rows.length > 1 && (
              <button
                type="button"
                className="ghost alloc-source-remove"
                aria-label="Remove this account"
                onClick={() => onChange(rows.filter((_, j) => j !== i))}
              >
                ×
              </button>
            )}
          </div>
        )
      })}
      <div className="alloc-sources-foot">
        {rows.length < accounts.length && (
          <button type="button" className="ghost" onClick={() => onChange([...rows, { account_id: '', amount: '' }])}>
            + Another account
          </button>
        )}
        {rows.length > 1 && <span className="muted small">Total {pesoExact(total)}</span>}
      </div>
    </div>
  )
}

function AllocationCard({
  a,
  accounts,
  categories,
  today,
  onDone,
}: {
  a: FundAllocation
  accounts: FundAccount[]
  categories: FundCategory[]
  today: string
  onDone: () => void
}) {
  const { isAdmin } = useAuth()
  const [panel, setPanel] = useState<Panel>(null)
  const [amount, setAmount] = useState('')
  const [note, setNote] = useState('')
  const [categoryId, setCategoryId] = useState('')
  const [reference, setReference] = useState('')
  const [day, setDay] = useState(today)
  const [sources, setSources] = useState<SourceRow[]>([{ account_id: a.account_id, amount: '' }])
  const holding = a.accounts.filter((x) => Number(x.balance) > 0)
  const [fromId, setFromId] = useState('')
  const [dayOfMonth, setDayOfMonth] = useState(1)
  const { busy, error, run } = useAction()
  const history = useLoad(
    () =>
      panel === 'history' ? api<AllocationHistoryLine[]>(`/fund-allocations/${a.id}/history`) : Promise.resolve(null),
    [panel, a.id],
  )
  const here = holders(accounts, a.branch_id)
  const pct = a.target_amount && Number(a.target_amount) > 0 ? Math.min(100, (Number(a.balance) / Number(a.target_amount)) * 100) : null
  const from = fromId || holding[0]?.account_id || a.account_id

  function open(p: Panel) {
    setPanel(panel === p ? null : p)
    setFromId('')
    setAmount('')
  }

  async function submit(e: FormEvent) {
    e.preventDefault()
    let ok = false
    if (panel === 'spend') {
      ok = await run(() =>
        api(`/fund-allocations/${a.id}/spend`, {
          method: 'POST',
          json: {
            amount,
            account_id: from,
            category_id: categoryId,
            business_date: day,
            description: note.trim() || null,
            reference: reference.trim() || null,
          },
        }),
      )
    } else if (panel === 'release') {
      ok = await run(() =>
        api(`/fund-allocations/${a.id}/moves`, {
          method: 'POST',
          json: { amount: `-${amount}`, account_id: from, business_date: day, note: note.trim() || null },
        }),
      )
    } else if (panel === 'add') {
      ok = await run(() =>
        api(`/fund-allocations/${a.id}/moves`, {
          method: 'POST',
          json: { sources, business_date: day, note: note.trim() || null },
        }),
      )
    } else if (panel === 'repeat') {
      const json: FundScheduleIn = {
        branch_id: a.branch_id,
        name: `${a.name} fund`,
        kind: 'allocation',
        account_id: fromId || a.account_id,
        to_account_id: null,
        category_id: null,
        allocation_id: a.id,
        amount,
        frequency: 'monthly',
        weekday: 0,
        day_of_month: dayOfMonth,
        starts_on: null,
        ends_on: a.target_date,
        description: null,
        active: true,
      }
      ok = await run(() => api('/fund-schedules', { method: 'POST', json }))
    }
    if (ok) {
      setAmount('')
      setNote('')
      setReference('')
      setSources([{ account_id: a.account_id, amount: '' }])
      setPanel(null)
      onDone()
    }
  }
  async function close() {
    if (await run(() => api(`/fund-allocations/${a.id}/close`, { method: 'POST' }))) onDone()
  }
  async function reopen() {
    if (await run(() => api(`/fund-allocations/${a.id}/reopen`, { method: 'POST' }))) onDone()
  }

  const split = a.accounts.filter((x) => Number(x.balance) !== 0)

  return (
    <section className={a.closed ? 'card alloc-card alloc-closed' : 'card alloc-card'}>
      <header className="card-head">
        <h2>{a.name}</h2>
        <span className="muted small">
          {a.branch_name}
          {a.closed && (
            <>
              {' '}
              · <span className="pill">Closed</span>
            </>
          )}
        </span>
      </header>
      <p className="fund-amount">{pesoExact(a.balance)}</p>
      <p className="muted small">
        {a.target_amount && <>Goal {pesoExact(a.target_amount)} </>}
        {a.target_date && <>by {dayLabel(a.target_date)} </>}· set aside {pesoExact(a.put_in)} · spent {pesoExact(a.used)}
      </p>
      {pct !== null && (
        <div className="alloc-bar" role="img" aria-label={`${Math.round(pct)}% of the goal`}>
          <span style={{ width: `${pct}%` }} />
        </div>
      )}
      {split.length > 0 ? (
        <ul className="alloc-split small">
          {split.map((x) => (
            <li key={x.account_id}>
              <span>{x.account_name}</span>
              <span className="num">{pesoExact(x.balance)}</span>
            </li>
          ))}
        </ul>
      ) : (
        <p className="muted small">Kept in {a.account_name}</p>
      )}
      {a.recurring.length > 0 && (
        <ul className="alloc-recurring small">
          {a.recurring.map((r) => (
            <li key={r.schedule_id} className={r.active ? '' : 'muted'}>
              ↻ {every(r)}: {pesoExact(r.amount)} from {r.account_name}
              {!r.active && ' (paused)'}
            </li>
          ))}
        </ul>
      )}
      {a.notes && <p className="small">{a.notes}</p>}
      <div className="toolbar">
        {isAdmin && !a.closed && (
          <>
            <button className={panel === 'add' ? 'primary' : ''} onClick={() => open('add')}>
              Set aside more
            </button>
            <button className={panel === 'spend' ? 'primary' : ''} onClick={() => open('spend')}>
              Pay from it
            </button>
            <button className={panel === 'release' ? 'primary' : ''} onClick={() => open('release')}>
              Release
            </button>
            <button className={panel === 'repeat' ? 'primary' : ''} onClick={() => open('repeat')}>
              Repeat monthly
            </button>
          </>
        )}
        <button className={panel === 'history' ? 'primary' : 'ghost'} onClick={() => open('history')}>
          History
        </button>
        {isAdmin && !a.closed && (
          <button className="ghost" disabled={busy} onClick={() => void close()}>
            Close
          </button>
        )}
        {isAdmin && a.closed && (
          <button className="primary" disabled={busy} onClick={() => void reopen()}>
            Reopen
          </button>
        )}
      </div>
      {panel && panel !== 'history' && (
        <form className="inline-form" onSubmit={submit}>
          {panel === 'add' && <SourcesEditor rows={sources} accounts={here} onChange={setSources} />}
          {(panel === 'spend' || panel === 'release') && (
            <Field label="From">
              <select value={from} onChange={(e) => setFromId(e.target.value)} required>
                {(holding.length ? holding : a.accounts.slice(0, 1)).map((x) => (
                  <option key={x.account_id} value={x.account_id}>
                    {x.account_name} · {pesoExact(x.balance)}
                  </option>
                ))}
              </select>
            </Field>
          )}
          {panel === 'repeat' && (
            <Field label="From" hint="Kept in this account">
              <select value={fromId || a.account_id} onChange={(e) => setFromId(e.target.value)} required>
                {here.map((x) => (
                  <option key={x.id} value={x.id}>
                    {x.name}
                  </option>
                ))}
              </select>
            </Field>
          )}
          {panel !== 'add' && (
            <Field label={panel === 'repeat' ? 'Each month (₱)' : 'Amount (₱)'}>
              <input type="number" step="0.01" min="0.01" value={amount} onChange={(e) => setAmount(e.target.value)} required autoFocus />
            </Field>
          )}
          {panel === 'spend' && (
            <Field label="For">
              <select value={categoryId} onChange={(e) => setCategoryId(e.target.value)} required>
                <option value="">Pick…</option>
                {categories
                  .filter((c) => c.active && c.direction === 'out')
                  .map((c) => (
                    <option key={c.id} value={c.id}>
                      {c.name}
                    </option>
                  ))}
              </select>
            </Field>
          )}
          {panel === 'repeat' ? (
            <Field label="Day of month" hint="Shows as Due that day">
              <input type="number" min={1} max={31} value={dayOfMonth} onChange={(e) => setDayOfMonth(Number(e.target.value))} required />
            </Field>
          ) : (
            <>
              <Field label="Date">
                <input type="date" value={day} onChange={(e) => setDay(e.target.value)} required />
              </Field>
              <Field label="Note">
                <input value={note} onChange={(e) => setNote(e.target.value)} placeholder={panel === 'add' ? 'e.g. From November sales' : ''} />
              </Field>
            </>
          )}
          {panel === 'spend' && (
            <Field label="Ref no.">
              <input value={reference} onChange={(e) => setReference(e.target.value)} />
            </Field>
          )}
          {panel === 'repeat' && (
            <p className="muted small alloc-form-note">
              Each month it shows as Due on the Accounting page; post it to set the money aside, or skip it.
              {a.target_date && <> It stops after {dayLabel(a.target_date)}.</>} Change or pause it under Recurring.
            </p>
          )}
          <div className="form-actions">
            <button className="primary" disabled={busy}>
              Save
            </button>
          </div>
        </form>
      )}
      <ErrorNote message={error} />
      {panel === 'history' && history.data && (
        <div className="table-scroll">
          <table className="table alloc-history">
            <tbody>
              {history.data.map((h, i) => (
                <tr key={i} className={h.voided ? 'voided' : ''}>
                  <td>{dayLabel(h.business_date)}</td>
                  <td>
                    {KIND_LABEL[h.kind]}
                    {h.voided && ' (voided)'}
                  </td>
                  <td className="num">{pesoExact(h.amount)}</td>
                  <td className="small">{h.account_name}</td>
                  <td className="small">{h.note}</td>
                  <td className="small muted">{h.by}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  )
}

function NewAllocation({ accounts, onDone }: { accounts: FundAccount[]; onDone: () => void }) {
  const usable = holders(accounts)
  const [accountId, setAccountId] = useState('')
  const [name, setName] = useState('')
  const [target, setTarget] = useState('')
  const [targetDate, setTargetDate] = useState('')
  const [sources, setSources] = useState<SourceRow[]>([{ account_id: '', amount: '' }])
  const { busy, error, run } = useAction()
  const chosen = usable.find((a) => a.id === accountId)
  const here = chosen ? holders(accounts, chosen.branch_id) : []
  const filled = sources.filter((s) => s.amount && Number(s.amount) > 0)
  function pickMain(id: string) {
    setAccountId(id)
    // The first source follows the main account until it is changed.
    if (!sources[0].account_id || sources[0].account_id === accountId)
      setSources([{ ...sources[0], account_id: id }, ...sources.slice(1)])
  }
  async function submit(e: FormEvent) {
    e.preventDefault()
    const json = {
      account_id: accountId,
      name: name.trim(),
      target_amount: target || null,
      target_date: targetDate || null,
      sources: filled.map((s) => ({ account_id: s.account_id || accountId, amount: s.amount })),
    }
    if (await run(() => api('/fund-allocations', { method: 'POST', json }))) {
      setName('')
      setTarget('')
      setTargetDate('')
      setSources([{ account_id: accountId, amount: '' }])
      onDone()
    }
  }
  return (
    <form className="inline-form" onSubmit={submit}>
      <Field label="For">
        <input value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Christmas party" required />
      </Field>
      <Field label="Main account" hint={chosen ? `${pesoExact(chosen.available)} free` : 'Where new money goes by default'}>
        <select value={accountId} onChange={(e) => pickMain(e.target.value)} required>
          <option value="">Pick…</option>
          {usable.map((a) => (
            <option key={a.id} value={a.id}>
              {a.name}
            </option>
          ))}
        </select>
      </Field>
      <Field label="Goal (₱, optional)">
        <input type="number" step="0.01" min="0" value={target} onChange={(e) => setTarget(e.target.value)} />
      </Field>
      <Field label="Needed by (optional)">
        <input type="date" value={targetDate} onChange={(e) => setTargetDate(e.target.value)} />
      </Field>
      {chosen && (
        <div className="alloc-form-wide">
          <p className="field-label">Set aside now (optional)</p>
          <SourcesEditor rows={sources} accounts={here} onChange={setSources} required={false} />
        </div>
      )}
      <div className="form-actions">
        <button className="primary" disabled={busy}>
          Add
        </button>
      </div>
      <ErrorNote message={error} />
    </form>
  )
}

export default function Allocations() {
  const { branch, isAdmin } = useAuth()
  const business = useBusinessDay()
  const [showClosed, setShowClosed] = useState(false)
  // The branch picked at the top of the screen.
  const branchId = branch?.id ?? ''
  const list = useLoad(
    () =>
      branchId
        ? api<FundAllocation[]>(`/fund-allocations?include_closed=${showClosed}&branch_id=${branchId}`)
        : Promise.resolve([]),
    [showClosed, branchId],
  )
  const accounts = useLoad(
    () => (branchId ? api<FundAccount[]>(`/accounts?branch_id=${branchId}`) : Promise.resolve([])),
    [branchId],
  )
  const categories = useLoad(() => api<FundCategory[]>('/fund-categories'), [])
  function changed() {
    void list.reload()
    void accounts.reload()
  }
  const total = (list.data ?? []).filter((a) => !a.closed).reduce((s, a) => s + Number(a.balance), 0)

  return (
    <div className="stack">
      <div className="board-toolbar">
        <h1>
          Allocations · {branch?.name} · {pesoExact(total)} set aside
        </h1>
        <label className="check">
          <input type="checkbox" checked={showClosed} onChange={(e) => setShowClosed(e.target.checked)} /> Show closed
        </label>
      </div>
      <p className="muted">
        Money put aside for future costs. It stays in the accounts it came from, but each account&apos;s &ldquo;free&rdquo;
        balance leaves it out, so it isn&apos;t spent by mistake. One allocation can hold money from several accounts.
      </p>
      {isAdmin && accounts.data && (
        <Card title="Set money aside for something new">
          <NewAllocation accounts={accounts.data} onDone={changed} />
        </Card>
      )}
      <ErrorNote message={list.error} />
      {list.data && list.data.length === 0 && <Empty>Nothing set aside yet.</Empty>}
      <div className="alloc-grid">
        {list.data?.map((a) => (
          <AllocationCard
            key={a.id}
            a={a}
            accounts={accounts.data ?? []}
            categories={categories.data ?? []}
            today={business.today()}
            onDone={changed}
          />
        ))}
      </div>
    </div>
  )
}
