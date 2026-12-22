/** Working hours: the calls, the form and its checks. The server applies the same rules (src/dmtrigger/hours.py). */
import { call, request } from '../../client'
import type { Hours, HoursInput, Weekday } from '../../types'

export const DRAFT = 'working-hours'
export const DAYS: Weekday[] = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun']
export const SPANS_MAX = 3

/** A time field cannot hold 24:00, so in the form midnight at the end of a day is 00:00. */
export interface Span { from: string; to: string }
/** A closed day keeps its times in the form, so that switching it back on brings them back. */
export interface Draft { timezone: string; days: Record<Weekday, { on: boolean; spans: Span[] }> }

const PATH = '/hours'
export const loadHours = (signal?: AbortSignal) => call<Hours | null>(PATH, { signal })
export const saveHours = (draft: Draft) => request<Hours>('PUT', PATH, { body: toInput(draft) })
export const deleteHours = () => request<{ deleted: boolean }>('DELETE', PATH)

/** Browsers still report some zones by names that newer servers have dropped. */
const RENAMED: Record<string, string> = {
  'Africa/Asmera': 'Africa/Asmara', 'America/Buenos_Aires': 'America/Argentina/Buenos_Aires', 'America/Catamarca': 'America/Argentina/Catamarca',
  'America/Coral_Harbour': 'America/Atikokan', 'America/Cordoba': 'America/Argentina/Cordoba', 'America/Godthab': 'America/Nuuk',
  'America/Indianapolis': 'America/Indiana/Indianapolis', 'America/Jujuy': 'America/Argentina/Jujuy', 'America/Louisville': 'America/Kentucky/Louisville',
  'America/Mendoza': 'America/Argentina/Mendoza', 'Asia/Calcutta': 'Asia/Kolkata', 'Asia/Katmandu': 'Asia/Kathmandu', 'Asia/Rangoon': 'Asia/Yangon',
  'Asia/Saigon': 'Asia/Ho_Chi_Minh', 'Atlantic/Faeroe': 'Atlantic/Faroe', 'Europe/Kiev': 'Europe/Kyiv', 'Pacific/Enderbury': 'Pacific/Kanton',
  'Pacific/Ponape': 'Pacific/Pohnpei', 'Pacific/Truk': 'Pacific/Chuuk',
}
const current = (zone: string) => RENAMED[zone] ?? zone
export const browserZone = () => current(Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC')
export const zonesWith = (...more: string[]) => [...new Set([...Intl.supportedValuesOf('timeZone').map(current), 'UTC', ...more])].sort()

/** The clock on the wall there, or null when this browser does not know the zone. */
export function timeIn(zone: string, lang: string): string | null {
  const now = new Date()
  try { return `${now.toLocaleDateString(lang, { timeZone: zone, weekday: 'long' })}, ${now.toLocaleTimeString(lang, { timeZone: zone, hour: '2-digit', minute: '2-digit' })}` } catch { return null }
}

export const usual = (): Span[] => [{ from: '10:00', to: '19:00' }]
export const fresh = (): Draft => ({
  timezone: browserZone(), days: Object.fromEntries(DAYS.map((day) => [day, { on: day !== 'sat' && day !== 'sun', spans: usual() }])) as Draft['days'],
})
export const toForm = ({ timezone, days }: Pick<Hours, 'timezone' | 'days'>): Draft => ({
  timezone, days: Object.fromEntries(DAYS.map((day) => {
    const spans = toSpans(days[day] ?? [])
    return [day, { on: spans.length > 0, spans: spans.length ? spans : usual() }]
  })) as Draft['days'],
})
export const sameHours = (a: Hours, b: Hours) => JSON.stringify(toForm(a)) === JSON.stringify(toForm(b))
export const toPairs = (spans: Span[]): string[][] => spans.map(({ from, to }) => [from, to === '00:00' ? '24:00' : to])
export const toSpans = (pairs: [string, string][]): Span[] => pairs.map(([from, to]) => ({ from, to: to === '24:00' ? '00:00' : to }))
export const toInput = ({ timezone, days }: Draft): HoursInput => ({
  timezone, days: Object.fromEntries(DAYS.map((day) => [day, days[day].on ? toPairs(days[day].spans) : []])),
})

const minutes = (time: string) => Number(time.slice(0, 2)) * 60 + Number(time.slice(3))
/** `next`: the end is on the following morning. `whole`: the interval is the entire day. */
export function reach({ from, to }: Span): 'next' | 'whole' | null {
  if (!from || !to) return null
  if (to === '00:00') return from === '00:00' ? 'whole' : null
  return minutes(to) < minutes(from) ? 'next' : null
}

export type DayProblem = 'needTime' | 'sameTime' | 'overlap'
export function dayProblem({ on, spans }: Draft['days'][Weekday]): DayProblem | null {
  if (!on) return null
  if (spans.some(({ from, to }) => !from || !to)) return 'needTime'
  if (spans.some(({ from, to }) => from === to && to !== '00:00')) return 'sameTime'
  const sorted = spans.map(({ from, to }) => [minutes(from), minutes(to) > minutes(from) ? minutes(to) : minutes(to) + 1440]).sort((a, b) => a[0] - b[0])
  return sorted.some(([start], index) => index > 0 && start < sorted[index - 1][1]) ? 'overlap' : null
}
