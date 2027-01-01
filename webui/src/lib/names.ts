/** How accounts and usernames are read. On its own, so that the profile page takes it without the sign-in of a panel. */

const bare = (url: string) => url.replace(/^https?:\/\//, '')

interface Named { name: string; url: string | null }

/** What each account is called where a person tells them apart: two of one name get their address behind it. */
export function accountLabels({ current, accounts }: { current: Named; accounts: Named[] }): Map<string | null, string> {
  const all = [current, ...accounts]
  const twice = (name: string) => all.filter((one) => one.name === name).length > 1
  return new Map(all.map(({ name, url }) => [url, url && twice(name) ? `${name} (${bare(url)})` : name]))
}

/** The names behind the panel addresses of a key; an address the list does not know stays an address. */
export function accountNames(here: { current: Named; accounts: Named[] } | undefined, addresses: string[]): string[] {
  const known = here && accountLabels(here)
  return addresses.map((url) => known?.get(url) ?? bare(url))
}

/** What people type or paste: a username, with @ or without, or the address of the profile. Null when it is neither. */
export function usernameIn(text: string): string | null {
  const name = text.trim().replace(/^(https?:\/\/)?(www\.|m\.)?instagram\.com\//i, '').replace(/[/?#].*$/, '').replace(/^@/, '').toLowerCase()
  return /^[a-z0-9_]([a-z0-9._]{0,28}[a-z0-9_])?$/.test(name) && !name.includes('..') ? name : null
}
