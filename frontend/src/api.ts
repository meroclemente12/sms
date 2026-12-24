// Thin client for the Banahaw Reservations API.
//
// Offline: every page of data (GET) the server sends is also saved on this computer.
// When the server cannot be reached, the saved copy is shown instead, with the changes
// still waiting to be sent laid on top (see src/offline). Changes themselves go through
// deskWrite(), which queues them while offline.

import { setCached } from './offline/cache'
import { localGet, localPost } from './offline/local'
import { activeOps, setSender } from './offline/outbox'
import type { SyncResult } from './offline/outbox'
import { overlay, overlayBooking } from './offline/overlay'
import { API_URL as SERVER, isNetworkError, isOffline, markOffline, markOnline } from './offline/status'

export const API_URL: string = SERVER

const TOKEN_KEY = 'banahaw.token'

export function getToken(): string | null {
  try {
    return localStorage.getItem(TOKEN_KEY)
  } catch {
    return null
  }
}

export function setToken(token: string | null): void {
  try {
    if (token) localStorage.setItem(TOKEN_KEY, token)
    else localStorage.removeItem(TOKEN_KEY)
  } catch {
    // Private mode or blocked storage: the session simply won't survive a reload.
  }
}

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

/** The server could not be reached, and this computer has nothing saved for the request. */
export class OfflineError extends Error {
  constructor(message = 'No internet connection. This will work again once the internet is back.') {
    super(message)
  }
}

let onUnauthorized: () => void = () => {}
export function setUnauthorizedHandler(fn: () => void): void {
  onUnauthorized = fn
}

function messageFrom(status: number, body: unknown): string {
  if (body && typeof body === 'object' && 'detail' in body) {
    const detail = (body as { detail: unknown }).detail
    if (typeof detail === 'string') return detail
    if (Array.isArray(detail) && detail.length > 0) {
      const first = detail[0] as { loc?: unknown[]; msg?: string }
      const field = first.loc ? String(first.loc[first.loc.length - 1]) : ''
      return field ? `${field}: ${first.msg}` : (first.msg ?? 'Invalid input')
    }
  }
  return `Request failed (${status})`
}

/** POSTs that only look things up, which the desk can answer offline. */
function readsOnly(method: string, path: string): boolean {
  return method === 'GET' || (method === 'POST' && /^\/branches\/[^/]+\/slots$/.test(path))
}

async function offlineRead<T>(method: string, path: string, json: unknown): Promise<T> {
  if (method === 'GET') {
    const hit = await localGet(path)
    if (!hit) throw new OfflineError("No internet connection, and this page wasn't saved on this computer yet.")
    return overlay(path, hit.data as T, activeOps())
  }
  const answer = await localPost(path, json)
  if (answer === undefined) throw new OfflineError()
  return answer as T
}

export async function api<T>(path: string, init: RequestInit & { json?: unknown } = {}): Promise<T> {
  const method = (init.method ?? 'GET').toUpperCase()
  if (readsOnly(method, path)) {
    // Known to be offline: answer from this computer straight away.
    if (isOffline()) return offlineRead<T>(method, path, init.json)
    // Booked on this computer and not sent yet: the server does not know it.
    const own = method === 'GET' && path.match(/^\/bookings\/([^/?]+)$/)
    if (own && activeOps().some((o) => o.kind === 'booking.create' && o.bookingId === own[1]))
      return overlayBooking(null, own[1], activeOps()) as T
  }
  const headers = new Headers(init.headers)
  const token = getToken()
  if (token) headers.set('Authorization', `Bearer ${token}`)
  let body = init.body
  if (init.json !== undefined) {
    headers.set('Content-Type', 'application/json')
    body = JSON.stringify(init.json)
  }
  let res: Response
  try {
    res = await fetch(`${API_URL}${path}`, { ...init, headers, body })
  } catch (e) {
    if (!isNetworkError(e)) throw e
    markOffline()
    if (readsOnly(method, path)) return offlineRead<T>(method, path, init.json)
    throw new OfflineError()
  }
  markOnline()
  if (res.status === 204) return undefined as T
  const data: unknown = await res.json().catch(() => null)
  if (!res.ok) {
    if (res.status === 401 && token) onUnauthorized()
    throw new ApiError(res.status, messageFrom(res.status, data))
  }
  if (method === 'GET') {
    void setCached(path, data)
    return overlay(path, data as T, activeOps())
  }
  return data as T
}

// Changes made offline are sent with the same sign-in.
setSender(async (ops) => (await api<{ results: SyncResult[] }>('/sync', { method: 'POST', json: { ops } })).results)

// --- Types mirrored from the API ------------------------------------------------------

export type Role = 'admin' | 'manager' | 'front_desk' | 'accountant'

export interface BranchRef {
  id: string
  name: string
  timezone: string
  /** When the business day starts ("06:00:00"); before it, it is still the day before. */
  day_starts_at: string
  /** The desk books from today up to this many days ahead. */
  book_ahead_days: number
}

export interface Me {
  id: string
  name: string
  email: string
  role: Role
  tenant_id: string
  tenant_name: string
  branches: BranchRef[]
}

export interface Branch {
  id: string
  name: string
  address: string | null
  timezone: string
  opens_at: string
  closes_at: string
  day_starts_at: string
  active: boolean
  /** Offline booking clashes are fixed by the server when it safely can. */
  auto_fix_clashes: boolean
  /** The desk books from today up to this many days ahead (0 = today only). */
  book_ahead_days: number
}

export interface BedType {
  id: string
  name: string
}

export interface Bed {
  id: string
  room_id: string
  label: string
  bed_type_id: string
  active: boolean
}

export type RoomType = 'single' | 'couples' | 'wet'

export interface Room {
  id: string
  branch_id: string
  name: string
  room_type: RoomType
  active: boolean
  /** The single room this one can be joined with into a couples room (both point at each other). */
  linked_room_id: string | null
  beds: Bed[]
}

export interface Variant {
  id: string
  service_id: string
  label: string
  duration_min: number
  default_price: string
  /** What members pay. Null = members pay the normal price. */
  member_price: string | null
  /** Paid to the therapist for each guest served with this option. */
  commission: string
  active: boolean
}

/** Banahaw's commission by service length; the server uses it when none is typed. */
export const DEFAULT_COMMISSION: Record<number, number> = { 60: 120, 75: 140, 90: 192, 100: 224, 130: 272, 165: 296, 180: 368 }

export interface Service {
  id: string
  name: string
  category: string | null
  /** Shown to the desk when choosing the service. */
  description: string | null
  bed_type_id: string
  buffer_before_min: number
  buffer_after_min: number
  guest_count: 1 | 2
  active: boolean
  /** The hidden "Service to be chosen": books a time slot, the service is picked at check-in. */
  placeholder?: boolean
  /** Done at the client's place: a therapist only, no room. */
  home_service?: boolean
  /** Home service: therapist away this long before and after. */
  travel_min?: number
  variants: Variant[]
}

/** Leaves out the hidden "Service to be chosen" (Setup screens). */
export const realServices = (ss: Service[]) => ss.filter((s) => !s.placeholder)

export interface Price {
  service_id: string
  service_name: string
  variant_id: string
  variant_label: string
  default_price: string
  branch_price: string | null
  /** The option's member price, and this branch's own (null = use the option's). */
  default_member_price: string | null
  branch_member_price: string | null
  offered: boolean
  /** "Service to be chosen": a time slot only. */
  placeholder?: boolean
  home_service?: boolean
}

/** Price and member price at a branch (member price null = members pay the normal price). */
export function priceAt(p: Price): { price: string; member: string | null } {
  return { price: p.branch_price ?? p.default_price, member: p.branch_member_price ?? p.default_member_price }
}

export type Gender = 'female' | 'male' | 'other'

export interface Therapist {
  id: string
  branch_id: string
  name: string
  gender: Gender
  employment_status: string
  display_colour: string | null
  active: boolean
  skill_service_ids: string[]
  /** Clocked in at the desk right now (available for booking today). */
  clocked_in: boolean
}

export interface Shift {
  id: string
  therapist_id: string
  work_date: string
  starts_at: string
  ends_at: string
}

export type BlockReason = 'break' | 'leave' | 'maintenance' | 'other'

export interface TimeBlock {
  id: string
  therapist_id: string | null
  bed_id: string | null
  starts_at: string
  ends_at: string
  reason: BlockReason
}

export interface Channel {
  id: string
  code: string
  name: string
  active: boolean
}

export interface StaffUser {
  id: string
  email: string
  name: string
  role: Role
  active: boolean
  branch_ids: string[]
}

// --- Front desk ------------------------------------------------------------------------

export type BookingStatus =
  | 'booked'
  | 'confirmed'
  | 'checked_in'
  | 'in_service'
  | 'completed'
  | 'cancelled'
  | 'no_show'
  /** Made offline; its therapist or bed was taken by the time it synced. */
  | 'conflict'

export const STATUS_LABEL: Record<BookingStatus, string> = {
  booked: 'Booked',
  confirmed: 'Confirmed',
  checked_in: 'Checked in',
  in_service: 'In service',
  completed: 'Completed',
  cancelled: 'Cancelled',
  no_show: 'No-show',
  conflict: 'Clash',
}

export type PreferredGender = 'female' | 'male'

export interface Client {
  id: string
  name: string
  mobile: string | null
  email: string | null
  gender: Gender | null
  notes: string | null
  allergies: string | null
  /** Last address used for a home service. */
  address?: string | null
  /** Enrolled in the membership program: the number on their card. */
  membership_no?: string | null
  /** Last day the membership is good for (null = no end date). */
  member_until?: string | null
}

/** A member on ``day`` (YYYY-MM-DD): has a number and the membership has not ended. */
export function isMember(c: Pick<Client, 'membership_no' | 'member_until'> | null | undefined, day: string): boolean {
  return !!c?.membership_no && (!c.member_until || c.member_until >= day)
}

export interface MembershipSettings {
  branch_id: string
  /** Null = memberships are not sold at this branch. */
  fee: string | null
  months: number
  next_number: string
}

export interface MembershipSale {
  id: string
  branch_id: string
  branch_name: string
  client_id: string
  membership_no: string
  fee: string
  renewal: boolean
  starts_on: string
  member_until: string
  business_date: string
  sold_by_name: string | null
  sold_at: string
  notes: string | null
  payments: Payment[]
}

export interface Visit {
  booking_id: string
  branch_name: string
  starts_at: string
  service_name: string
  variant_label: string
  therapist_name: string
  status: BookingStatus
  price: string
}

export interface ClientDetail extends Client {
  visits: Visit[]
}

export interface PairRef {
  therapist_id: string
  bed_id: string
  room_id: string
}

export interface Slot {
  starts_at: string
  pairs: PairRef[]
}

/** single: one guest. couple: two guests side by side in a couples room or a joined linked
 *  pair. group: 2 to 12 guests, each with their own therapist and bed, in any rooms. */
export type BookingType = 'single' | 'couple' | 'group'

export interface GuestWish {
  therapist_id?: string | null
  preferred_gender?: PreferredGender | null
  bed_id?: string | null
  /** Any free bed in this room. */
  room_id?: string | null
  /** This guest's own service option (default: the booking's). */
  variant_id?: string | null
  /** Starts this many minutes after the booking. */
  offset_min?: number
  /** Add-on minutes after the service (for the free-time search). */
  extra_min?: number
}

export interface BookingItem {
  id: string
  /** This guest's own service (guests of one booking may differ). Missing on bookings made offline. */
  service_id?: string
  service_name?: string
  variant_id?: string
  variant_label?: string
  therapist_id: string
  therapist_name: string
  /** Empty for a home service (no room or bed). */
  bed_id: string | null
  bed_label: string | null
  room_id: string | null
  room_name: string | null
  travel_min?: number
  guest_name: string | null
  starts_at: string
  ends_at: string
  blocked_until: string
  price: string
  /** Charged the member price. */
  at_member_price?: boolean
  therapist_requested: boolean
  preferred_gender: PreferredGender | null
  /** Missing on bookings made offline. */
  addons?: AddonLine[]
}

export interface Addon {
  id: string
  name: string
  description: string | null
  duration_min: number
  price: string
  commission: string
  sort_order: number
  active: boolean
}

/** An add-on as offered at one branch. */
export interface BranchAddon {
  addon_id: string
  name: string
  description: string | null
  duration_min: number
  default_price: string
  branch_price: string | null
  offered: boolean
  active: boolean
}

/** An add-on on a guest's service (name, minutes and price as when it was added). */
export interface AddonLine {
  id: string
  addon_id: string
  name: string
  duration_min: number
  price: string
}

export interface BookingEvent {
  event_type: string
  payload: Record<string, unknown>
  user_name: string | null
  occurred_at: string
}

export interface BookingDiscount {
  code_id: string
  code: string
  description: string | null
  amount: string
}

export interface Booking {
  id: string
  branch_id: string
  status: BookingStatus
  client: Pick<Client, 'id' | 'name' | 'mobile' | 'notes' | 'allergies' | 'membership_no' | 'member_until'>
  channel_id: string
  channel_name: string
  service_id: string
  service_name: string
  variant_id: string
  variant_label: string
  /** Missing on a booking saved on this computer before booking types existed. */
  booking_type?: BookingType
  guest_count: number
  starts_at: string
  ends_at: string
  /** Menu prices of all items. */
  subtotal: string
  discount: BookingDiscount | null
  /** What the guest pays: subtotal minus the discount. */
  total: string
  notes: string | null
  /** At the client's place: no room or bed. */
  home_service?: boolean
  address?: string | null
  /** Home service: added to the total. */
  transport_fee?: string
  amount_paid: string | null
  /** Deposits taken before the visit and not given back. */
  deposit_held?: string
  cancel_reason: string | null
  created_at: string
  items: BookingItem[]
  payments: Payment[]
  events: BookingEvent[]
  /** Changed on this computer and not sent to the server yet. */
  unsynced?: boolean
}

export interface Span {
  starts_at: string
  ends_at: string
}

export interface BoardTherapist {
  id: string
  name: string
  gender: Gender
  colour: string | null
  shifts: Span[]
  /** Set only on today's board, when the therapist is clocked in. */
  clocked_in_at: string | null
}

export interface BoardBed {
  id: string
  label: string
  room_id: string
  room_name: string
  room_type: RoomType
  /** The room this one can be joined with into a couples room. */
  linked_room_id?: string | null
}

export interface BoardBlock extends Span {
  id: string
  therapist_id: string | null
  bed_id: string | null
  reason: BlockReason
}

export interface BoardItem extends Span {
  id: string
  booking_id: string
  therapist_id: string
  /** Empty for a home service. */
  bed_id: string | null
  /** Home service: the therapist is away this long before and after. */
  travel_min?: number
  address?: string | null
  blocked_from: string
  blocked_until: string
  status: BookingStatus
  client_name: string
  guest_name: string | null
  service_name: string
  variant_label: string
  channel_name: string
  therapist_requested: boolean
  preferred_gender: PreferredGender | null
  /** Add-on names on this guest. */
  addons?: string[]
  guest_count: number
  booking_type?: BookingType
  /** A couple booking: its rooms are joined for it. */
  couples: boolean
  has_notes: boolean
  /** Booked or changed on this computer and not sent to the server yet. */
  unsynced?: boolean
}

export interface Board {
  date: string
  timezone: string
  opens_at: string
  closes_at: string
  /** The board runs from this time until the same time the next morning. */
  day_starts_at: string
  therapists: BoardTherapist[]
  beds: BoardBed[]
  blocks: BoardBlock[]
  items: BoardItem[]
}

// --- Attachments -----------------------------------------------------------------------

export type AttachmentOwner = 'payment' | 'fund_transaction'

export interface Attachment {
  id: string
  owner_type: AttachmentOwner
  owner_id: string
  content_type: string
  size_bytes: number
  filename: string | null
  status: 'uploading' | 'ready'
  uploaded_by_name: string | null
  uploaded_at: string | null
  /** Opens the file; valid for a few minutes. */
  url: string | null
  replaces_id: string | null
  removed: boolean
  removed_at: string | null
  removed_by_name: string | null
  remove_note: string | null
  can_remove: boolean
}

export interface AttachmentList {
  items: Attachment[]
  can_add: boolean
  /** Why files can only be replaced now (the payment was verified...). */
  locked_because: string | null
  enabled: boolean
}

export interface UploadOut {
  attachment: Attachment
  /** PUT the file here, with these headers. Empty when the file is already in. */
  upload_url: string
  upload_headers: Record<string, string>
  expires_in: number
}

export interface AttachmentConfig {
  enabled: boolean
  max_bytes: number
  content_types: string[]
}

// --- Payments --------------------------------------------------------------------------

export type PaymentKind = 'cash' | 'cashless'

export interface PaymentMethod {
  id: string
  branch_id: string
  name: string
  kind: PaymentKind
  needs_reference: boolean
  sort_order: number
  active: boolean
}

export type PaymentStatus = 'not_needed' | 'pending' | 'verified' | 'flagged'

export const PAYMENT_STATUS_LABEL: Record<PaymentStatus, string> = {
  not_needed: 'Cash',
  pending: 'To check',
  verified: 'Verified',
  flagged: 'Flagged',
}

export interface Payment {
  id: string
  /** Null for a membership sale's payment. */
  booking_id: string | null
  membership_sale_id?: string | null
  method_id: string
  method_name: string
  kind: PaymentKind
  amount: string
  reference: string | null
  status: PaymentStatus
  recorded_by_name: string | null
  recorded_at: string
  checked_by_name: string | null
  checked_at: string | null
  check_note: string | null
  /** Taken before the visit: comes off the bill at check-out. */
  deposit?: boolean
  /** A deposit given back when the booking was cancelled. */
  refunded_at?: string | null
  /** Photos / PDFs attached. */
  attachments: number
}

export interface PaymentRow extends Payment {
  client_name: string
  service_name: string
  booking_starts_at: string
}

export interface MethodTotal {
  method_id: string
  method_name: string
  kind: PaymentKind
  count: number
  amount: string
}

export interface PaymentList {
  timezone: string
  date_from: string
  date_to: string
  items: PaymentRow[]
  totals: MethodTotal[]
  pending: number
  flagged: number
  verified: number
}

export interface PaymentLineIn {
  /** Chosen here, so photos can be attached to it (also offline). */
  id?: string
  method_id: string
  amount: string
  reference: string | null
}

export type DiscountKind = 'percent' | 'fixed'

export interface DiscountCodeIn {
  code: string
  description: string | null
  kind: DiscountKind
  value: string
  starts_on: string | null
  ends_on: string | null
  max_uses: number | null
  once_per_client: boolean
  /** Empty = every branch. */
  branch_ids: string[]
  /** Empty = every service. */
  service_ids: string[]
  active: boolean
}

export interface DiscountCode extends DiscountCodeIn {
  id: string
  uses: number
  discount_total: string
  created_at: string
}

export interface DiscountUse {
  booking_id: string
  booking_status: BookingStatus
  client_name: string
  branch_name: string
  amount: string
  redeemed_by_name: string | null
  redeemed_at: string
  counted: boolean
}

export interface DiscountQuote {
  code: string
  description: string | null
  eligible: string
  amount: string
}

export type QuotaBasis = 'sales' | 'services'

export interface QuotaTier {
  /** Days clocked in that week, at least. */
  min_days: number
  threshold: string
  bonus: string
}

export interface PaySettings {
  daily_allowance: string
  quota_basis: QuotaBasis
  quota_tiers: QuotaTier[]
  /** 0 = Monday ... 6 = Sunday */
  week_starts_on: number
}

export interface PayDay {
  date: string
  clocked_in: boolean
  services: number
  sales: string
  commission: string
}

export interface TherapistPay {
  therapist_id: string
  name: string
  services: number
  sales: string
  commission: string
  days_worked: number
  allowance: string
  quota_progress: string
  bonus: string
  bonus_threshold: string | null
  total: string
  days: PayDay[]
}

export interface WeekPay {
  week_start: string
  week_end: string
  settings: PaySettings
  therapists: TherapistPay[]
  total: string
}

// --- Accounting -------------------------------------------------------------------------

export type AccountKind = 'cash' | 'bank' | 'ewallet' | 'petty_cash'

export const ACCOUNT_KIND_LABEL: Record<AccountKind, string> = {
  cash: 'Cash drawer',
  bank: 'Bank',
  ewallet: 'E-wallet',
  petty_cash: 'Petty cash',
}

export interface FundAccountIn {
  name: string
  kind: AccountKind
  branch_id: string
  account_number: string | null
  opening_balance: string
  opening_date: string | null
  accepts_payments: boolean
  needs_reference: boolean
  sort_order: number
  active: boolean
}

export interface FundAccount extends FundAccountIn {
  id: string
  branch_name: string
  opening_date: string
  balance: string
  /** Cashless guest payments not verified yet (already in the balance). */
  unverified: string
  /** Set aside in allocations, and what is left to spend. */
  allocated: string
  available: string
}

export type FundDirection = 'in' | 'out'

export interface FundCategory {
  id: string
  name: string
  direction: FundDirection
  desk_can_use: boolean
  sort_order: number
  active: boolean
}

export interface FundEntry {
  kind: 'transaction' | 'transfer' | 'payment'
  id: string
  account_id: string
  account_name: string
  branch_id: string | null
  branch_name: string | null
  business_date: string
  at: string
  direction: FundDirection
  amount: string
  category_id: string | null
  category_name: string | null
  description: string | null
  reference: string | null
  recorded_by_name: string | null
  other_account_name: string | null
  booking_id: string | null
  client_name: string | null
  payment_status: PaymentStatus | null
  /** A membership sale's payment (not a booking's). */
  membership?: boolean
  voided: boolean
  void_reason: string | null
  can_void: boolean
  /** Photos / PDFs attached. */
  attachments: number
}

export interface FundEntryList {
  date_from: string
  date_to: string
  items: FundEntry[]
  money_in: string
  money_out: string
  opening_balance: string | null
  closing_balance: string | null
}

export type ScheduleKind = 'expense' | 'income' | 'transfer' | 'allocation'
export type Frequency = 'weekly' | 'monthly'

export interface FundScheduleIn {
  branch_id: string
  name: string
  kind: ScheduleKind
  account_id: string
  to_account_id: string | null
  category_id: string | null
  /** kind allocation: the allocation money is set aside in (account_id: kept in). */
  allocation_id: string | null
  amount: string
  frequency: Frequency
  /** 0 = Monday ... 6 = Sunday */
  weekday: number
  day_of_month: number
  starts_on: string | null
  ends_on: string | null
  description: string | null
  active: boolean
}

export interface FundSchedule extends FundScheduleIn {
  id: string
  branch_name: string
  account_name: string
  to_account_name: string | null
  category_name: string | null
  allocation_name: string | null
  starts_on: string
  next_due: string | null
}

export interface FundDue {
  schedule: FundSchedule
  due_date: string
  overdue: boolean
}

export interface FundAllocation {
  id: string
  branch_id: string
  branch_name: string
  account_id: string
  account_name: string
  name: string
  target_amount: string | null
  target_date: string | null
  notes: string | null
  closed: boolean
  put_in: string
  used: string
  balance: string
  /** Where the money set aside is, per account (main account first). */
  accounts: { account_id: string; account_name: string; balance: string }[]
  /** Recurring entries that set money aside in it. */
  recurring: {
    schedule_id: string
    account_name: string
    amount: string
    frequency: Frequency
    weekday: number
    day_of_month: number
    active: boolean
  }[]
}

export interface AllocationHistoryLine {
  kind: 'set_aside' | 'released' | 'spent'
  business_date: string
  at: string
  amount: string
  account_name: string | null
  note: string | null
  by: string | null
  voided: boolean
  transaction_id: string | null
}

export interface PayoutLine {
  therapist_id: string
  name: string
  amount_due: string
  paid: boolean
  paid_amount: string | null
  paid_on: string | null
  paid_from: string | null
  transaction_id: string | null
}

export interface PayoutList {
  week_start: string
  items: PayoutLine[]
  to_pay: string
}
