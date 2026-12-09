import type { Booking } from '../api'

/** Guests with their own service or start time are booked online only (the offline
 *  scheduler books every guest on one service at one time). */
export const MIXED_OFFLINE = 'Add-ons, or different services or start times per guest, need the internet. Book without them for now and add them later, or wait until you are back online.'

export function mixed(
  variantId: string,
  guests: { variant_id?: string | null; offset_min?: number; extra_min?: number; addon_ids?: string[] }[],
): boolean {
  return guests.some(
    (g) => (g.variant_id && g.variant_id !== variantId) || (g.offset_min ?? 0) > 0 || (g.extra_min ?? 0) > 0 || (g.addon_ids?.length ?? 0) > 0,
  )
}

/** A booking whose guests have different services or start times. */
export function mixedBooking(b: Booking): boolean {
  return b.items.some((i) => (i.variant_id && i.variant_id !== b.variant_id) || i.starts_at !== b.items[0].starts_at || (i.addons?.length ?? 0) > 0)
}
