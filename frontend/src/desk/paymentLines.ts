// Payment lines the desk fills in (check-out, a membership sale): shared helpers.

import { api } from '../api'
import type { PaymentLineIn, PaymentMethod } from '../api'
import { useLoad } from '../components/hooks'

// `auto`: the amount is still the rest of the bill, filled in for the desk.
export type Line = { method_id: string; amount: string; reference: string; auto?: boolean; photos?: File[] }

export function useMethods(branchId: string) {
  return useLoad(() => api<PaymentMethod[]>(`/branches/${branchId}/payment-methods`), [branchId])
}

export function missingRef(line: Line, methods: PaymentMethod[]): boolean {
  const m = methods.find((x) => x.id === line.method_id)
  return !!m && m.kind === 'cashless' && m.needs_reference && !line.reference.trim()
}

export function toJson(lines: Line[]): PaymentLineIn[] {
  return lines.map((l) => ({ method_id: l.method_id, amount: l.amount, reference: l.reference.trim() || null }))
}
