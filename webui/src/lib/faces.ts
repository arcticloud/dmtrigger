/** Photos from Instagram for the circles with a letter. The server asks Instagram and hands the picture over as `data:`. */
import { useEffect, useRef, useState, type RefObject } from 'react'
import { ApiError, call } from '../client'

type Photo = { photo: string | null; named?: boolean }
/** A person by the id of the contact, this account (`own`), or another account of the owner by the address of its panel.
 *  A page that talks to another server says itself how it asks: `at` names the photo. */
export type Face = { person: string } | 'own' | { panel: string } | { at: string; ask: () => Promise<Photo> }

const AT_ONCE = 4
const loaded = new Map<string, Promise<string | null>>()
const waiting: (() => void)[] = []
let running = 0

const listeners = new Set<() => void>()
let telling = 0
/** Somebody got a name while the photo was asked for. Several come together, so the lists load again once. */
function learned(): void {
  window.clearTimeout(telling)
  telling = window.setTimeout(() => { for (const listener of [...listeners]) listener() }, 800)
}
export function useNames(reload: () => void): void {
  const latest = useRef(reload)
  latest.current = reload
  useEffect(() => {
    const listener = () => latest.current()
    listeners.add(listener)
    return () => { listeners.delete(listener) }
  }, [])
}

async function inTurn<T>(work: () => Promise<T>): Promise<T> {
  if (running >= AT_ONCE) await new Promise<void>((go) => waiting.push(go))
  else running++
  try { return await work() } finally {
    const next = waiting.shift()
    if (next) next()
    else running--
  }
}

function load(path: string, ask?: () => Promise<Photo>): Promise<string | null> {
  const known = loaded.get(path)
  if (known) return known
  const answer = inTurn(ask ?? (() => call<Photo>(path))).then(({ photo, named }) => {
    if (named) learned()
    return photo
  }).catch((reason: unknown) => {
    // a letter stays; anything but "there is no such person" may be better the next time
    if (!(reason instanceof ApiError && reason.status === 404)) loaded.delete(path)
    return null
  })
  loaded.set(path, answer)
  return answer
}

/** The photo, or null while it loads and when there is none. It is asked for when the circle comes into view. */
export function useFace(face: Face | undefined): { ref: RefObject<HTMLSpanElement | null>; photo: string | null } {
  const ref = useRef<HTMLSpanElement>(null)
  const path = !face ? null : face === 'own' ? '/account/photo'
    : 'at' in face ? face.at
    : 'person' in face ? `/contacts/${encodeURIComponent(face.person)}/photo` : `/accounts/photo?url=${encodeURIComponent(face.panel)}`
  const ask = useRef<(() => Promise<Photo>) | undefined>(undefined)
  ask.current = face && face !== 'own' && 'ask' in face ? face.ask : undefined
  const [found, setFound] = useState<{ path: string; photo: string | null } | null>(null)
  useEffect(() => {
    const circle = ref.current
    if (!path || !circle) return
    let gone = false
    const show = () => void load(path, ask.current).then((photo) => { if (!gone) setFound({ path, photo }) })
    if (loaded.has(path)) { show(); return () => { gone = true } }
    const view = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) { view.disconnect(); show() }
    }, { rootMargin: '200px' })
    view.observe(circle)
    return () => { gone = true; view.disconnect() }
  }, [path])
  return { ref, photo: found && found.path === path ? found.photo : null }
}
