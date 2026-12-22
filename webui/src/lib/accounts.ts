/** The other accounts of the same owner. Each has its own server and its own keys; the browser carries a ticket over. */
import { ApiError, call, setToken } from '../client'
import { usePolling } from '../ui/hooks'
import { ownName } from './base'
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

/** What another panel put into the address: `#ticket=...&from=...`, or `#switch=...` for the panel that writes tickets. */
function takeArrival(): { ticket?: string; from?: string; next?: string } {
  const match = /^#(ticket|switch)=([^&]+)(?:&from=([^&]+))?$/.exec(window.location.hash)
  if (!match) return {}
  window.history.replaceState(null, '', window.location.pathname + '#/')
  try {
    const value = decodeURIComponent(match[2])
    return match[1] === 'switch' ? { next: value } : { ticket: value, from: match[3] && decodeURIComponent(match[3]) }
  } catch { return {} }
}
const arrival = takeArrival()

async function enter(ticket: string): Promise<boolean> {
  try {
    setToken((await call<{ token: string }>('/accounts/enter', { body: { ticket } })).token)
  } catch { return false }
  if (arrival.from) sessionStorage.setItem(HOME, arrival.from)
  else sessionStorage.removeItem(HOME)
  return true
}
/** Whether the ticket in the address opened this panel; null when there was none. It works once, so it is asked for once. */
export const entering: Promise<boolean> | null = arrival.ticket ? enter(arrival.ticket) : null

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
