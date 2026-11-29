import type { Frequency } from '../api'

export const WEEKDAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']

/** "Every Monday", "Monthly on day 1". */
export function every(s: { frequency: Frequency; weekday: number; day_of_month: number }): string {
  if (s.frequency === 'weekly') return `Every ${WEEKDAYS[s.weekday]}`
  return s.day_of_month >= 29 ? `Monthly on the ${s.day_of_month}th (or last day)` : `Monthly on day ${s.day_of_month}`
}

/** What a recurring entry does, in a few words: "Rent · BPI", "BPI → Petty cash". */
export function scheduleWhat(s: {
  kind: string
  account_name: string
  to_account_name: string | null
  category_name: string | null
  allocation_name: string | null
}): string {
  if (s.kind === 'transfer') return `${s.account_name} → ${s.to_account_name}`
  if (s.kind === 'allocation') return `Set aside for ${s.allocation_name} · in ${s.account_name}`
  return `${s.category_name} · ${s.account_name}`
}
