/** The requests of the profile page (docs/profile.md). The session is a cookie, so `client.ts`,
 *  which sends none, does not serve here. */
import { ApiError, MalformedResponseError, NetworkError } from '../client'
import { BASE, webPage } from '../lib/base'
import { within } from '../lib/deadline'

export const ROLES = ['owner', 'editor', 'operator', 'viewer'] as const
export type Role = (typeof ROLES)[number]
export interface Account { name: string; url: string; role: string }
export interface Me { email: string; accounts: Account[]; wanted: { username: string; at: number }[] }
export interface Person { email: string; role: string; you: boolean; by_key?: boolean }

/** `DELETE` and `POST` carry a JSON body; without one it is a `GET`. `ms` is longer where the server asks other accounts. */
export function ask<T>(path: string, { method, body, ms }: { method?: 'DELETE'; body?: object; ms?: number } = {}): Promise<T> {
  return within(async (signal) => {
    let status: number, text: string
    try {
      const answer = await fetch(`${BASE}api/profile${path}`, {
        method: method ?? (body ? 'POST' : 'GET'), credentials: 'same-origin', redirect: 'error', referrerPolicy: 'no-referrer', signal,
        ...(body && { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
      })
      status = answer.status
      text = await answer.text()
    } catch (reason) { throw new NetworkError(path, reason) }
    let said: { ok?: unknown; data?: unknown; error?: { code?: unknown } } | null = null
    try { said = JSON.parse(text) } catch { /* judged below */ }
    if (status >= 200 && status < 300 && said?.ok === true) return said.data as T
    if (status >= 200 && status < 300) throw new MalformedResponseError(path, text)
    throw new ApiError(status, String(said?.error?.code ?? ''), '', [], path)
  }, undefined, ms)
}

/** What the address asked for: to pass on to an account, or to sign out. */
export type Intent = { switch: string } | { leave: true } | null

/** Reads the hash and removes it from the address bar, whatever it was. */
export function takeIntent(): Intent {
  const { hash, pathname, search } = window.location
  if (!hash) return null
  window.history.replaceState(null, '', `${pathname}${search}`)
  if (hash === '#leave') return { leave: true }
  const match = /^#switch=([^&]+)$/.exec(hash)
  if (!match) return null
  try { return { switch: decodeURIComponent(match[1]) } } catch { return null }
}

const trimmed = (url: string) => url.replace(/\/+$/, '')

/** The form for an access key at the account somebody came from, for a person who has a key and no e-mail here. Only on
 *  this origin: a link must not be able to put a foreign page behind this one. */
export function keyForm(intent: Intent): string | undefined {
  if (!intent || !('switch' in intent)) return undefined
  try {
    const { origin, pathname } = new URL(intent.switch)
    return origin === window.location.origin && trimmed(pathname) ? `${origin}${trimmed(pathname)}/#key` : undefined
  } catch { return undefined }
}

/** The account of the person's own list that `url` names, spelled as the list spells it. An address that came in a link
 *  is only compared, never opened. */
export const listed = (me: Me, url: string): string | undefined =>
  me.accounts.find((account) => webPage(account.url) && trimmed(account.url) === trimmed(url))?.url

/** The address that signs the person in to this account of the list: a ticket works once and for a short time. */
export async function openAddress(url: string): Promise<string> {
  const { ticket, from } = await ask<{ ticket: string; from: string }>('/open', { body: { url } })
  return `${trimmed(url)}/#ticket=${encodeURIComponent(ticket)}&from=${encodeURIComponent(from)}`
}

/** What happens once it is known who is signed in: `go` leaves the page, `leave` asks about signing out, `missed`
 *  says that the account somebody came for is not in this profile. */
export async function arrive(me: Me, intent: Intent): Promise<{ go?: string; leave?: true; missed?: true }> {
  if (!intent) return {}
  if ('leave' in intent) return { leave: true }
  const url = listed(me, intent.switch)
  return url ? { go: await openAddress(url) } : { missed: true }
}
