import { useSyncExternalStore } from 'react'
import { BASE } from './base'

const DEMO = 'https://example.com/demo/'

/** Address to show a picture from. The pictures of the demo come with the panel, so the demo works without internet. */
export const pictureSrc = (url: string): string => url.startsWith(DEMO) ? `${BASE}demo/${url.slice(DEMO.length)}` : url

/** The host that would learn the address of this person when the picture loads; null for pictures of the panel itself. */
export function foreignHost(url: string): string | null {
  const source = new URL(pictureSrc(url), window.location.href)
  return source.origin === window.location.origin || source.protocol === 'data:' ? null : source.host
}

/** Pictures a person has agreed to load. Forgotten when the page is loaded again. */
const agreed = new Set<string>()
const watchers = new Set<() => void>()
const watch = (watcher: () => void) => { watchers.add(watcher); return () => { watchers.delete(watcher) } }
export function showPicture(url: string): void {
  agreed.add(url)
  for (const watcher of [...watchers]) watcher()
}
export function useAgreed(url: string): boolean {
  const read = () => agreed.has(url)
  return useSyncExternalStore(watch, read, read)
}
