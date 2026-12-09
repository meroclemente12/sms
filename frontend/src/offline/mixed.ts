import type { Booking } from '../api'

/** Guests with their own service or start time are booked online only (the offline
 *  scheduler books every guest on one service at one time). */
export const MIXED_OFFLINE = 'Different services or start times per guest need the internet. Book them all the same for now, or wait until you are back online.'

export function mixed(variantId: string, guests: { variant_id?: string | null; offset_min?: number }[]): boolean {
  return guests.some((g) => (g.variant_id && g.variant_id !== variantId) || (g.offset_min ?? 0) > 0)
}

/** A booking whose guests have different services or start times. */
export function mixedBooking(b: Booking): boolean {
  return b.items.some((i) => (i.variant_id && i.variant_id !== b.variant_id) || i.starts_at !== b.items[0].starts_at)
}
