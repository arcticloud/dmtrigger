/** The profile in front of the accounts: one sign-in by e-mail (docs/profile.md). A panel without a key sends the person there. */
import { useEffect, useState } from 'react'
import { BASE, webPage } from './base'
import { within } from './deadline'

const DOOR_WITHIN_MS = 6000

/** The address of this panel as account.toml writes it: without a slash at the end. */
export const ownAddress = (): string => `${window.location.origin}${BASE}`.replace(/\/+$/, '')

/** The profile address a server has named: a plain web page that is not this panel, or nothing. */
export function profilePage(named: unknown): string | null {
  const address = typeof named === 'string' ? webPage(named)?.replace(/\/+$/, '') : undefined
  return address && !/[?#\s\\@]/.test(address) && address !== ownAddress() ? address : null
}

/** The page of the profile that leads back here after the sign-in. */
export const doorTo = (profile: string): string => `${profile}/#switch=${encodeURIComponent(ownAddress())}`

let known: Promise<string | null> | undefined

/** What the list of accounts has already said, so that signing out does not have to ask. */
export function rememberDoor(named: string | null | undefined): void {
  if (named !== undefined) known = Promise.resolve(profilePage(named))
}

/** GET /accounts/door. No key goes with it. An older server answers 401 or 404, which is "no profile"; so is silence,
 *  but that is asked again the next time. */
export function askDoor(): Promise<string | null> {
  known ??= within(async (signal) => {
    const answer = await fetch(`${BASE}api/v1/accounts/door`, { credentials: 'omit', referrerPolicy: 'no-referrer', redirect: 'error', signal })
    if (answer.status >= 500) throw new Error('no answer')
    if (!answer.ok) return null
    return profilePage((await answer.json() as { data?: { profile?: unknown } }).data?.profile)
  }, undefined, DOOR_WITHIN_MS).catch(() => { known = undefined; return null })
  return known
}

/** For the screen with the key: sends the person to the profile unless `stay` says that the form is wanted here.
 *  While `asking`, nothing of the form shows, or it would flash before the page changes. */
export function useDoor(stay: boolean): { profile: string | null; asking: boolean } {
  const [state, setState] = useState<{ profile: string | null; asking: boolean }>({ profile: null, asking: !stay })
  useEffect(() => {
    let gone = false
    void askDoor().then((profile) => {
      if (gone) return
      if (profile && !stay) window.location.replace(doorTo(profile))
      else setState({ profile, asking: false })
    })
    return () => { gone = true }
  }, [stay])
  return state
}
