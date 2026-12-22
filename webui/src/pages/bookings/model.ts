/** Services, bookings and the calendar address: the calls and the clock of a service. */
import { useEffect } from 'react'
import { call, callList, callPage, request } from '../../client'
import { useResource } from '../../lib/data'
import type { Booking, BookingFeed, BookingNotice, BookingService, BookingServiceInput } from '../../types'

const SERVICES = '/booking-services'
const CHANGED = 'booking-services'
/** The menu shows bookings from the first service on and as long as there are any, so it hears about every change. */
const changed = <T>(answer: T): T => { window.dispatchEvent(new Event(CHANGED)); return answer }

export function useServices() {
  const { data, ...services } = useResource('booking-services', (signal) => callList<BookingService, { has_bookings: boolean }>(SERVICES, { signal }))
  const { reload } = services
  useEffect(() => {
    window.addEventListener(CHANGED, reload)
    return () => window.removeEventListener(CHANGED, reload)
  }, [reload])
  return { ...services, data: data?.rows, history: !!data?.meta.has_bookings }
}
export const saveService = (id: string | null, body: BookingServiceInput) =>
  request<BookingService>(id ? 'PUT' : 'POST', id ? `${SERVICES}/${encodeURIComponent(id)}` : SERVICES, { body }).then(changed)
export const deleteService = (id: string) => request<{ deleted: boolean }>('DELETE', `${SERVICES}/${encodeURIComponent(id)}`).then(changed)

const FEED = '/bookings/feed'
export const loadFeed = (signal?: AbortSignal) => call<BookingFeed>(FEED, { signal })
export const newFeed = () => request<BookingFeed>('POST', FEED)
export const dropFeed = () => request<BookingFeed>('DELETE', FEED)

export const PAGE = 200
/** The first `count` bookings and whether there are more. */
export async function loadBookings(query: { from: number; to: number; service?: string; state: string; order?: 'desc' }, count: number, signal?: AbortSignal): Promise<{ rows: Booking[]; more: boolean }> {
  const rows = new Map<number, Booking>()        // a booking made between two pages moves the rest on by one
  for (let offset = 0; ;) {
    const page = await callPage<Booking>('/bookings', { query: { ...query, limit: PAGE, offset }, signal })
    page.rows.forEach((row) => rows.set(row.id, row))
    offset += page.rows.length
    if (page.rows.length < PAGE || offset >= count) return { rows: [...rows.values()], more: offset < page.total }
  }
}
export const countWaiting = (signal?: AbortSignal) => {
  const now = Math.floor(Date.now() / 1000)
  return callPage<Booking>('/bookings', { query: { from: now, to: LATEST, state: 'pending', limit: 1 }, signal }).then(({ total }) => total)
}
/** `starts_at` and `ends_at` are Unix time or the wall clock of the service, 2026-12-31T14:00. */
export const addBooking = (body: { service: string; starts_at: string | number; ends_at?: string | number; contact_id?: string; note?: string }) => request<Booking>('POST', '/bookings', { body })
export const decide = (id: number, what: 'confirm' | 'cancel') => request<Booking & { notice: BookingNotice }>('POST', `/bookings/${id}/${what}`)

export const DAY = 86_400
/** The year 3000, where the calendar of the server ends. */
export const LATEST = 32_503_680_000

/** Undefined, which is the zone of the browser, when the browser does not know this one. */
function known(zone: string): string | undefined {
  try { new Intl.DateTimeFormat('en', { timeZone: zone }); return zone } catch { return undefined }
}
export const timeAt = (at: number, zone: string, lang: string) => new Date(at * 1000).toLocaleTimeString(lang, { timeZone: known(zone), hour: lang === 'en' ? 'numeric' : '2-digit', minute: '2-digit' })
/** 2026-12-31 */
export const dayOf = (at: number, zone: string) => new Date(at * 1000).toLocaleDateString('sv', { timeZone: known(zone) })
export const shortDay = (at: number, zone: string, lang: string) => new Date(at * 1000).toLocaleDateString(lang, { timeZone: known(zone), day: 'numeric', month: 'short' })
/** What a `datetime-local` field holds. */
export const wallAt = (at: number, zone: string) => `${dayOf(at, zone)}T${timeAt(at, zone, 'sv')}`
/** What a field with a suggested time stands for. In autumn the clock shows one hour twice, so an untouched suggestion goes as the moment it is. */
export const momentOf = (wall: string, suggested: number, zone: string | null | undefined) => wallAt(suggested, zone ?? 'UTC') === wall ? suggested : wall
export const zoneName = (zone: string) => zone.replaceAll('_', ' ')
