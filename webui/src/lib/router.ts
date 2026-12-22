/** Hash routing: `#/flows/guide` -> ['flows', 'guide']. Static hosting needs no rewrite rules. */
import { useMemo, useSyncExternalStore } from 'react'

const subscribe = (changed: () => void) => {
  window.addEventListener('hashchange', changed)
  return () => window.removeEventListener('hashchange', changed)
}

export function useRoute(): { path: string[]; query: URLSearchParams } {
  const hash = useSyncExternalStore(subscribe, () => window.location.hash)
  return useMemo(() => {
    const [path, query = ''] = hash.replace(/^#\/?/, '').split('?')
    return {
      path: path.split('/').filter(Boolean).map((part) => { try { return decodeURIComponent(part) } catch { return part } }),
      query: new URLSearchParams(query),
    }
  }, [hash])
}

export const href = (...path: (string | number)[]) => `#/${path.map((part) => encodeURIComponent(part)).join('/')}`
export const go = (...path: (string | number)[]) => { window.location.hash = href(...path) }
