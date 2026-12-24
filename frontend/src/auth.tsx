import { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react'
import type { ReactNode } from 'react'
import { api, getToken, OfflineError, setToken, setUnauthorizedHandler } from './api'
import { clearCache, setCached } from './offline/cache'
import { setLocalBranch } from './offline/local'
import { loadOutbox, setOutboxUser } from './offline/outbox'
import { setAttachmentUser } from './attachments/queue'
import { forgetPacks, keepPackFresh } from './offline/pack'
import type { BranchRef, Me } from './api'
import { addDays, businessDayOf, businessToday } from './time'

interface AuthState {
  me: Me | null
  loading: boolean
  branch: BranchRef | null
  setBranchId: (id: string) => void
  login: (spa: string, email: string, password: string) => Promise<void>
  logout: () => void
  refresh: () => Promise<void>
  canManage: boolean
  isAdmin: boolean
  /** Accountants only check payments: no day board, bookings or setup. */
  isAccountant: boolean
  /** May see the payments list and verify or flag cashless payments. */
  canCheckPayments: boolean
  canDoAccounts: boolean
}

const AuthContext = createContext<AuthState | null>(null)
const BRANCH_KEY = 'banahaw.branch'

function readBranch(): string | null {
  try {
    return localStorage.getItem(BRANCH_KEY)
  } catch {
    return null
  }
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [me, setMe] = useState<Me | null>(null)
  const [loading, setLoading] = useState(Boolean(getToken()))
  const [branchId, setBranchIdState] = useState<string | null>(readBranch())

  const logout = useCallback(() => {
    setToken(null)
    setMe(null)
    // The next person on this computer should not see this spa's saved pages. Changes
    // still waiting to be sent are kept, and go out when their author signs in again.
    forgetPacks()
    void clearCache()
  }, [])

  const refresh = useCallback(async () => {
    if (!getToken()) return
    try {
      // Offline, this is the copy saved at the last sign-in check.
      setMe(await api<Me>('/auth/me'))
    } catch (e) {
      // Offline with nothing saved: keep the sign-in for when the internet is back.
      if (!(e instanceof OfflineError)) logout()
    } finally {
      setLoading(false)
    }
  }, [logout])

  useEffect(() => {
    setUnauthorizedHandler(logout)
    void refresh()
  }, [logout, refresh])

  const login = useCallback(async (spa: string, email: string, password: string) => {
    const res = await api<{ access_token: string; user: Me }>('/auth/login', {
      method: 'POST',
      json: { spa, email, password },
    })
    setToken(res.access_token)
    setMe(res.user)
    // Saved so the app can open signed in when there is no internet.
    void setCached('/auth/me', res.user)
  }, [])

  const setBranchId = useCallback((id: string) => {
    setBranchIdState(id)
    try {
      localStorage.setItem(BRANCH_KEY, id)
    } catch {
      // ignore
    }
  }, [])

  // Offline mode: whose changes to send, and which branch to keep ready.
  const branches = me?.branches ?? []
  const current = branches.find((b) => b.id === branchId) ?? branches[0] ?? null
  const deskBranch = me && me.role !== 'accountant' ? (current?.id ?? null) : null
  useEffect(() => {
    void loadOutbox().then(() => setOutboxUser(me ? { id: me.id, name: me.name, tenant_id: me.tenant_id } : null))
    setAttachmentUser(me ? { id: me.id, tenant_id: me.tenant_id } : null)
  }, [me])
  useEffect(() => {
    setLocalBranch(deskBranch)
    keepPackFresh(deskBranch, (path) => api(path))
  }, [deskBranch])

  const value = useMemo<AuthState>(() => {
    const branch = current
    return {
      me,
      loading,
      branch,
      setBranchId,
      login,
      logout,
      refresh,
      canManage: me?.role === 'admin' || me?.role === 'manager',
      isAdmin: me?.role === 'admin',
      isAccountant: me?.role === 'accountant',
      canCheckPayments: me?.role === 'admin' || me?.role === 'manager' || me?.role === 'accountant',
      canDoAccounts: me?.role === 'admin' || me?.role === 'accountant',
    }
  }, [me, loading, current, setBranchId, login, logout, refresh])

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

// eslint-disable-next-line react-refresh/only-export-components
export function useAuth(): AuthState {
  const ctx = useContext(AuthContext)
  if (!ctx) throw new Error('useAuth must be used inside AuthProvider')
  return ctx
}

/**
 * Business dates at the current branch: a branch open past midnight keeps its night
 * on the day it opened, until its business day starts (e.g. 6 AM).
 */
// eslint-disable-next-line react-refresh/only-export-components
export function useBusinessDay() {
  const { branch } = useAuth()
  const tz = branch?.timezone ?? 'Asia/Manila'
  const dayStart = branch?.day_starts_at ?? '00:00'
  const aheadDays = branch?.book_ahead_days ?? 7
  return useMemo(
    () => ({
      dayStart,
      today: () => businessToday(tz, dayStart),
      dayOf: (iso: string) => businessDayOf(iso, tz, dayStart),
      /** How many days ahead the desk can book, and the last date it can book. */
      aheadDays,
      lastBookable: () => addDays(businessToday(tz, dayStart), aheadDays),
    }),
    [tz, dayStart, aheadDays],
  )
}
