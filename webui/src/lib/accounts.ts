/** The other accounts of the same owner. Each has its own server and its own keys; the browser carries a ticket over. */
import { ApiError, call, getToken, request, setToken } from '../client'
import { usePolling } from '../ui/hooks'
import { BASE, ownName } from './base'
import { useResource } from './data'

/** GET /accounts */
export interface Accounts {
  current: { name: string; url: string | null; channel: string; title: string }
  accounts: { name: string; url: string }[]
  /** Keys can work in all accounts here. Only a key that does creates another one. */
  can_share: boolean
  /** The key of this tab is such a key. */
  shared: boolean
  /** The name of the account this tab came from. */
  signed_in_from: string | null
}

export function useAccounts(): Accounts | undefined {
  const { data, error, reload } = useResource('accounts', (signal) => call<Accounts>('/accounts', { signal }).catch((reason: unknown) => {
    if (reason instanceof ApiError && reason.status === 404) return undefined      // an older server
    throw reason
  }))
  usePolling(reload, 30_000, !data && error !== undefined)
  return data
}

/** The panel where the person signed in with a shared key. Only that one can write tickets, so it sends them further too. */
const HOME = ownName('dmtrigger-home')

/** What another panel put into the address: `#ticket=...&from=...`, or `#switch=...` for the panel that writes tickets.
 *  `#token=...` is the key of the demo. Nothing of it stays in the address bar, also when it is refused. */
function takeArrival(): { ticket?: string; from?: string; next?: string; token?: string } {
  const { hash, pathname, search } = window.location
  if (!/^#(ticket|switch|token)=/.test(hash)) return {}
  window.history.replaceState(null, '', `${pathname}${search}#/`)
  const match = /^#(ticket|switch|token)=([^&]+)(?:&from=([^&]+))?$/.exec(hash)
  if (!match) return {}
  try {
    const value = decodeURIComponent(match[2])
    if (match[1] === 'token') return /^[\w-]+$/.test(value) ? { token: value } : {}
    return match[1] === 'switch' ? { next: value } : { ticket: value, from: match[3] && decodeURIComponent(match[3]) }
  } catch { return {} }
}
const arrival = takeArrival()

/** The key this tab got for a ticket, and whose ticket it was. */
interface Session { token: string; holder: string | null; expires_at: number }
const SESSION = ownName('dmtrigger-session')
function openSession(): Session | null {
  try {
    const kept = JSON.parse(sessionStorage.getItem(SESSION) ?? 'null') as Session | null
    return kept && kept.token === getToken() ? kept : null
  } catch { return null }
}

/** Ends the key this tab got for a ticket; undefined when it has none. Only an owner may close keys, so for the other
 *  roles the server refuses and the key ends by itself after a few hours. */
export function closeSession(): Promise<void> | undefined {
  const session = openSession()
  if (!session) return undefined
  const options = { headers: { Authorization: `Bearer ${session.token}` }, signal: AbortSignal.timeout(3000) }
  return call<{ id: number; expires_at: number | null; signed_in_from: string | null }[]>('/tokens', options).then(async (keys) => {
    // The server does not say which key is asking. The moment it ends is its own, down to the microsecond.
    const own = keys.filter((key) => key.signed_in_from !== null && key.expires_at === session.expires_at)
    if (own.length === 1) await request('DELETE', `/tokens/${own[0].id}`, options)
  }).catch(() => {})
}

/** The key in the other panel that the ticket was written for. The server checks the signature when the ticket is used. */
function holderOf(ticket: string): string | null {
  try {
    const { issuer, key } = JSON.parse(atob(ticket.split('.')[1].replace(/-/g, '+').replace(/_/g, '/'))) as { issuer?: unknown; key?: unknown }
    return typeof issuer === 'string' && typeof key === 'number' ? `${key}@${issuer}` : null
  } catch { return null }
}

/** The name of the account that is open in this tab, null when its key has ended, '' when the server does not tell. */
async function openName(): Promise<string | null> {
  try {
    return (await call<Accounts>('/accounts')).current.name
  } catch (reason) {
    return reason instanceof ApiError && reason.status === 401 ? null : ''
  }
}

/** `kept`: nothing has changed, whoever was signed in stays. */
export type Entered = 'opened' | 'refused' | 'kept'
type Ask = (account: string) => Promise<boolean>

async function enter(ticket: string, ask: Ask): Promise<Entered> {
  const holder = holderOf(ticket)
  // Anybody with a key can send such a link, so it does not replace the open session of another key without a question.
  if (getToken() !== null && (holder === null || openSession()?.holder !== holder)) {
    const name = await openName()
    if (name === null) setToken(null)
    else if (!await ask(name)) return 'kept'
  }
  try {
    const { token, expires_at } = await call<{ token: string; expires_at: number }>('/accounts/enter', { body: { ticket } })
    setToken(token)
    sessionStorage.setItem(SESSION, JSON.stringify({ token, holder, expires_at } satisfies Session))
  } catch { return 'refused' }
  if (arrival.from) sessionStorage.setItem(HOME, arrival.from)
  else sessionStorage.removeItem(HOME)
  return 'opened'
}

/** Only the demo prints links with a key inside. Any other server refuses them, or a stranger could sign a person in. */
async function enterDemo(token: string): Promise<Entered> {
  if (getToken() !== null) return 'kept'
  try {
    const answer = await fetch(`${BASE}health`, { credentials: 'omit', redirect: 'error', signal: AbortSignal.timeout(10_000) })
    if (!answer.ok || (await answer.json() as { demo?: unknown }).demo !== true) return 'kept'
  } catch { return 'kept' }
  setToken(token)
  return 'opened'
}

/** The address brought a ticket or a key. */
export const arrives = !!(arrival.ticket || arrival.token)
let entered: Promise<Entered> | undefined
/** Uses what the address brought. A ticket works once, so everybody who asks gets the same answer. */
export function enterFromLink(ask: Ask): Promise<Entered> {
  entered ??= arrival.ticket ? enter(arrival.ticket, ask) : arrival.token ? enterDemo(arrival.token) : Promise.resolve('kept' as const)
  return entered
}

/** The account a person wants to reach through this panel. */
export function takeNext(): string | undefined {
  const next = arrival.next
  arrival.next = undefined
  return next
}

/** The panel that can open the others without asking for a key, when it is not this one. */
export function homeOf({ accounts, signed_in_from }: Accounts): string | undefined {
  const home = signed_in_from === null ? null : sessionStorage.getItem(HOME)
  return accounts.find((account) => account.url === home)?.url
}

/** Goes to another account. `replace` leaves no step in the history, for a panel that only passes the person on. */
export async function openAccount(here: Accounts, url: string, replace = false): Promise<void> {
  if (!here.accounts.some((account) => account.url === url)) return
  const home = homeOf(here)
  let hash = ''
  if (here.shared) {
    const { ticket } = await call<{ ticket: string }>('/accounts/ticket', { body: { url } })
    hash = `#ticket=${encodeURIComponent(ticket)}&from=${encodeURIComponent(here.current.url ?? '')}`
  } else if (home && home !== url) {
    hash = `#switch=${encodeURIComponent(url)}`
    url = home
  }
  window.location[replace ? 'replace' : 'assign'](`${url}/${hash}`)
}
