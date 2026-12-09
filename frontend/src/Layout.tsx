import { useEffect, useRef, useState } from 'react'
import { NavLink, Outlet } from 'react-router-dom'
import { useAuth } from './auth'
import OfflineBar from './desk/OfflineBar'

const SETUP_LINKS = [
  { to: '/setup/branches', label: 'Branches and rooms' },
  { to: '/setup/services', label: 'Services and prices' },
  { to: '/setup/addons', label: 'Add-ons' },
  { to: '/setup/therapists', label: 'Therapists' },
  { to: '/setup/schedule', label: 'Shifts and time off' },
  { to: '/setup/channels', label: 'Booking channels' },
  { to: '/setup/discount-codes', label: 'Discount codes' },
  { to: '/setup/pay', label: 'Pay rules' },
]

const NAV_KEY = 'banahaw.sidebar'

function readSidebar(): boolean {
  try {
    return localStorage.getItem(NAV_KEY) !== 'hidden'
  } catch {
    return true
  }
}

export default function Layout() {
  const { me, branch, setBranchId, logout, isAdmin, canManage, isAccountant, canCheckPayments, canDoAccounts } = useAuth()
  const [navOpen, setNavOpen] = useState(readSidebar)
  const appRef = useRef<HTMLDivElement>(null)
  const topRef = useRef<HTMLDivElement>(null)

  // The top bar stays put while the page scrolls. Its height changes when it wraps on a
  // narrow window or the offline bar shows, so keep --top-h current for things that sit
  // just under it (the side menu).
  useEffect(() => {
    const top = topRef.current
    const app = appRef.current
    if (!top || !app) return
    const update = () => app.style.setProperty('--top-h', `${top.offsetHeight}px`)
    update()
    const ro = new ResizeObserver(update)
    ro.observe(top)
    return () => ro.disconnect()
  }, [me])

  if (!me) return null

  function toggleNav() {
    setNavOpen((open) => {
      try {
        localStorage.setItem(NAV_KEY, open ? 'hidden' : 'shown')
      } catch {
        // Blocked storage: the choice just won't be remembered.
      }
      return !open
    })
  }

  return (
    <div className="app" ref={appRef}>
      <div className="app-top" ref={topRef}>
        <header className="topbar">
          <button
            className="nav-toggle"
            onClick={toggleNav}
            aria-expanded={navOpen}
            aria-controls="sidenav"
            aria-label={navOpen ? 'Hide menu' : 'Show menu'}
            title={navOpen ? 'Hide menu' : 'Show menu'}
          >
            <span aria-hidden="true">☰</span>
          </button>
          <div className="brand">
            <strong>{me.tenant_name}</strong>
            <span className="muted">{isAccountant ? 'Accounts' : 'Front desk'}</span>
          </div>
          {/* Someone in only one branch has nothing to pick: just show where they are. */}
          {me.branches.length === 1 && (
            <div className="branch-picker">
              <span className="muted">Branch</span>
              <span className="branch-name">{me.branches[0].name}</span>
            </div>
          )}
          {me.branches.length > 1 && (
            <div className="branch-picker">
              <label className="muted" htmlFor="branch-picker">
                Branch
              </label>
              <select id="branch-picker" value={branch?.id ?? ''} onChange={(e) => setBranchId(e.target.value)}>
                {me.branches.map((b) => (
                  <option key={b.id} value={b.id}>
                    {b.name}
                  </option>
                ))}
              </select>
            </div>
          )}
          <div className="who">
            <span>
              {me.name} <span className="muted">· {me.role.replace('_', ' ')}</span>
            </span>
            <button onClick={logout}>Sign out</button>
          </div>
        </header>
        <OfflineBar />
      </div>
      <div className="body">
        <nav id="sidenav" className="sidenav" aria-label="Sections" hidden={!navOpen}>
          {!isAccountant && (
            <>
              <NavLink to="/" end>
                Day board
              </NavLink>
              <NavLink to="/clients">Clients</NavLink>
              <NavLink to="/petty-cash">Petty cash</NavLink>
            </>
          )}
          {canCheckPayments && <NavLink to="/payments">Payments</NavLink>}
          {canCheckPayments && <NavLink to="/pay">Therapist pay</NavLink>}
          {canDoAccounts && (
            <>
              <NavLink to="/accounting" end>
                Accounting
              </NavLink>
              <NavLink to="/accounting/dashboard" className="nav-sub">
                Dashboard
              </NavLink>
              <NavLink to="/accounting/recurring" className="nav-sub">
                Recurring
              </NavLink>
              <NavLink to="/accounting/allocations" className="nav-sub">
                Allocations
              </NavLink>
            </>
          )}
          {canManage && (
            <>
              <p className="nav-group">Setup</p>
              {SETUP_LINKS.map((l) => (
                <NavLink key={l.to} to={l.to}>
                  {l.label}
                </NavLink>
              ))}
              {isAdmin && <NavLink to="/setup/accounts">Accounts and payment methods</NavLink>}
              {isAdmin && <NavLink to="/setup/staff">Staff accounts</NavLink>}
            </>
          )}
        </nav>
        <main className="content">
          <Outlet />
        </main>
      </div>
    </div>
  )
}
