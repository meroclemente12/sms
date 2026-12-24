import type {
  Board,
  Booking,
  BookingStatus,
  BookingType,
  Channel,
  Client,
  PaymentKind,
  PaymentMethod,
  PreferredGender,
  Price,
  RoomType,
  Service,
  Therapist,
} from '../api'

export interface PackBed {
  id: string
  label: string
  room_id: string
  room_name: string
  room_type: RoomType
  bed_type_id: string
  /** The room this one can be joined with into a couples room. */
  linked_room_id?: string | null
}

export interface PackCode {
  id: string
  code: string
  description: string | null
  kind: 'percent' | 'fixed'
  value: string
  starts_on: string | null
  ends_on: string | null
  service_ids: string[]
  uses_left: number | null
  once_per_client: boolean
}

/** What the desk keeps on this computer to work offline (GET /branches/{id}/offline-pack). */
export interface OfflinePack {
  generated_at: string
  business_today: string
  branch: {
    id: string
    name: string
    timezone: string
    opens_at: string
    closes_at: string
    day_starts_at: string
    auto_fix_clashes: boolean
    /** Missing in a pack saved before the booking window existed. */
    book_ahead_days?: number
  }
  services: Service[]
  prices: Price[]
  therapists: Therapist[]
  beds: PackBed[]
  channels: Channel[]
  payment_methods: PaymentMethod[]
  discount_codes: PackCode[]
  boards: Board[]
  bookings: Booking[]
  clients: Client[]
}

export type OpKind =
  | 'client.create'
  | 'booking.create'
  | 'booking.status'
  | 'booking.reschedule'
  | 'booking.edit'
  | 'booking.discount'
  | 'therapist.clock_in'
  | 'therapist.clock_out'
  | 'petty_cash.expense'

/** One guest of a booking as the desk saw it, so the board can show it before it syncs. */
export interface GuestView {
  therapist_id: string
  therapist_name: string
  bed_id: string
  bed_label: string
  room_id: string
  room_name: string
  guest_name: string | null
  price: string
  therapist_requested: boolean
  preferred_gender: PreferredGender | null
}

/** Names and times worked out when the change was made, for showing it locally. */
export interface OpView {
  client?: Pick<Client, 'id' | 'name' | 'mobile' | 'notes' | 'allergies' | 'membership_no' | 'member_until'>
  channel_name?: string
  service_id?: string
  service_name?: string
  variant_label?: string
  booking_type?: BookingType
  /** A couple booking: its rooms are joined for it. */
  couples?: boolean
  starts_at?: string
  ends_at?: string
  blocked_from?: string
  blocked_until?: string
  guests?: GuestView[]
  /** booking.status to completed: the payment lines, with their method names. */
  payments?: { id?: string; method_id: string; method_name: string; kind: PaymentKind; amount: string; reference: string | null }[]
  /** booking.discount: what the code takes off, as worked out offline. */
  discount?: { code: string; description: string | null; amount: string } | null
  /** booking.edit */
  channel_id?: string
  notes?: string | null
  /** petty_cash.expense */
  category_name?: string
  account_name?: string
  business_date?: string
  /** A short line for the "Needs attention" list, e.g. "Check in Maria Santos". */
  label: string
}

export type OpState = 'pending' | 'held' | 'failed'

/** A change made while offline (or while earlier changes were still waiting to be sent). */
export interface Op {
  id: string
  kind: OpKind
  /** When the desk made it. */
  at: string
  payload: Record<string, unknown>
  view: OpView
  userId: string
  userName: string
  tenantId: string
  branchId: string
  bookingId?: string
  state: OpState
  message?: string
}

/** Something the desk should know about after syncing (a booking moved automatically). */
export interface Notice {
  id: string
  at: string
  bookingId: string
  title: string
  message: string
}

export const ACTIVE: ReadonlySet<BookingStatus> = new Set(['booked', 'confirmed', 'checked_in', 'in_service', 'completed'])
