/** The other accounts of the same owner. Each has its own server and its own keys; the browser carries a ticket over. */
import { ApiError, call, getToken, leaveKeyAt, request, setToken } from '../client'
import { usePolling } from '../ui/hooks'
import { BASE, ownName, webPage } from './base'
import { useResource } from './data'
import { NoAnswer, within } from './deadline'
import { rememberDoor } from './door'
export { accountLabels, accountNames, usernameIn } from './names'

/** GET /accounts */
export interface Accounts {
  current: { name: string; url: string | null; channel: string; title: string }
  accounts: { name: string; url: string }[]
  /** Keys can work in all accounts here. Only a key that does creates another one. */
  can_share: boolean
  /** The key of this tab is such a key. */
  shared: boolean
  /** The key works in chosen accounts only, so it cannot give all of them. */
  limited: boolean
  /** The name of the account this tab came from. */
  signed_in_from: string | null
  /** The owner may ask for another account; missing on an older server. */
  can_add?: boolean
  /** Accounts the owner asked for that are not set up yet. */
  wanted?: Wanted[]
  /** The page where a person signs in by e-mail and sees their accounts; null or missing when there is none. */
  profile?: string | null
}
export interface Wanted { username: string; at: number }

export function useAccountList() {
  const { data, error, reload, setData } = useResource('accounts', (signal) => within((own) => call<Accounts>('/accounts', { signal: own }), signal).then((list) => {
    rememberDoor(list.profile)
    return list
  }, (reason: unknown) => {
    if (reason instanceof ApiError && reason.status === 404) return undefined      // an older server
    throw reason
  }))
  usePolling(reload, 30_000, !data && error !== undefined)
  return { here: data, setHere: setData }
}
export const useAccounts = (): Accounts | undefined => useAccountList().here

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
/** A ticket stood in the address, also one that nothing could be read from. */
const broughtTicket = /^#ticket=/.test(window.location.hash)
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

/** What a ticket says. The server checks the signature when the ticket is used. */
function claimsOf(ticket: string): { issuer?: unknown; key?: unknown; audience?: unknown } {
  try {
    return JSON.parse(atob(ticket.split('.')[1].replace(/-/g, '+').replace(/_/g, '/'))) ?? {}
  } catch { return {} }
}

/** The key in the other panel that the ticket was written for. */
function holderOf(ticket: string): string | null {
  const { issuer, key } = claimsOf(ticket)
  return typeof issuer === 'string' && typeof key === 'number' ? `${key}@${issuer}` : null
}

/** The account this tab came from with its ticket, for a screen that cannot open the panel. */
export function cameFrom(): string | undefined {
  return openSession() ? webPage(sessionStorage.getItem(HOME)) : undefined
}

/** The ways on after a ticket that was late or got no answer. It works once, so it is not sent again: `again` opens the account that
 *  wrote it and asks there for a new one to here. */
export function afterSilence(): { back: string; again: string } | undefined {
  const from = webPage(arrival.from)
  const here = arrival.ticket ? claimsOf(arrival.ticket).audience : undefined
  return from && typeof here === 'string' ? { back: `${from}/`, again: `${from}/#switch=${encodeURIComponent(here)}` } : undefined
}

/** The name of the account that is open in this tab, null when its key has ended, '' when the server does not tell. */
async function openName(): Promise<string | null> {
  try {
    // With a deadline: the ticket is used only after this, and no answer means asking without the name.
    return (await within((signal) => call<Accounts>('/accounts', { signal }))).current.name
  } catch (reason) {
    return reason instanceof ApiError && reason.status === 401 ? null : ''
  }
}

/** `kept`: nothing has changed, whoever was signed in stays. `unanswered`: the server took too long to say. */
export type Entered = 'opened' | 'refused' | 'unanswered' | 'kept'
type Ask = (account: string) => Promise<boolean>

/** A ticket opened this page, and its key has not worked yet. If it never does, the next ticket would end the same way. */
let unproven = false
export function keyWorks(): void { unproven = false }

/** Whether a panel without a key stays at its form and does not send the person to the profile: after a ticket that did
 *  not help, which would otherwise go round for ever, and when the address says `#key`. */
export function keepsKeyForm(): boolean {
  return (broughtTicket && !arrival.ticket) || unproven || /^#key$/.test(window.location.hash)
}

async function enter(ticket: string, ask: Ask, from = arrival.from): Promise<Entered> {
  const holder = holderOf(ticket)
  // Anybody with a key can send such a link, so it does not replace the open session of another key without a question.
  if (getToken() !== null && (holder === null || openSession()?.holder !== holder)) {
    const name = await openName()
    if (name === null) setToken(null)
    else if (!await ask(name)) return 'kept'
  }
  try {
    const { token, expires_at } = await within((signal) => call<{ token: string; expires_at: number }>('/accounts/enter', { body: { ticket }, signal }))
    setToken(token)
    unproven = true
    sessionStorage.setItem(SESSION, JSON.stringify({ token, holder, expires_at } satisfies Session))
  } catch (reason) { return reason instanceof NoAnswer ? 'unanswered' : 'refused' }
  if (from) sessionStorage.setItem(HOME, from)
  else sessionStorage.removeItem(HOME)
  return 'opened'
}

/** Signs in here with the key that another account of the list gave out for all of them. False when none knows it. */
export async function enterWithKeyOfAnother(key: string): Promise<boolean> {
  let found: { ticket: string; from: string }
  try {
    found = await within((signal) => call<{ ticket: string; from: string }>('/accounts/key', { body: { key }, signal }))
  } catch (reason) {
    if (reason instanceof ApiError && [401, 403, 404].includes(reason.status)) return false   // 401, 404: an older server
    throw reason
  }
  const entered = await enter(found.ticket, () => Promise.resolve(true), found.from)
  if (entered === 'unanswered') throw new NoAnswer('', 'no answer in time')
  if (entered !== 'opened') return false
  leaveKeyAt(found.from, key)
  return true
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

/** The panel or the profile that can open the others without asking for a key, when it is not this one. */
export function homeOf({ accounts, signed_in_from, profile }: Accounts): string | undefined {
  const home = signed_in_from === null ? null : sessionStorage.getItem(HOME)
  const page = webPage(profile)?.replace(/\/+$/, '')
  if (page && home?.replace(/\/+$/, '') === page) return page
  return accounts.find((account) => account.url === home)?.url
}

/** Goes to another account. `replace` leaves no step in the history, for a panel that only passes the person on. */
export async function openAccount(here: Accounts, url: string, replace = false): Promise<void> {
  if (!here.accounts.some((account) => account.url === url)) return
  const home = homeOf(here)
  let hash = ''
  if (here.shared) {
    const { ticket } = await within((signal) => call<{ ticket: string }>('/accounts/ticket', { body: { url }, signal }))
    hash = `#ticket=${encodeURIComponent(ticket)}&from=${encodeURIComponent(here.current.url ?? '')}`
  } else if (home && home !== url) {
    hash = `#switch=${encodeURIComponent(url)}`
    url = home
  }
  window.location[replace ? 'replace' : 'assign'](`${url}/${hash}`)
}
