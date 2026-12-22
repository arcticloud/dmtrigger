/** Where this panel lives. Panels of several accounts may share one origin under different paths: /shop/, /telegram/. */
export const BASE = new URL('.', window.location.href).pathname

/** The browser keeps things per origin, so what belongs to one account is named after its path. */
export const ownName = (name: string): string => BASE === '/' ? name : `${name}@${BASE}`
