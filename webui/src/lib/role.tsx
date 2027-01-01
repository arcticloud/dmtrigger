/** What the key behind this panel may do. The server is the real guard; pages ask here so as not to offer what it refuses. */
import { createContext, useContext, type ReactNode } from 'react'
import { ArrowLeft, LogOut } from 'lucide-react'
import { ApiError, call } from '../client'
import { messages, useCommon, useMessages } from '../i18n'
import { Button, Notice } from '../ui'
import { usePolling } from '../ui/hooks'
import { Mark } from '../ui/Mark'
import { cameFrom, keyWorks } from './accounts'
import { useErrorText, useResource } from './data'
import { within } from './deadline'

const ROLES = ['viewer', 'operator', 'editor', 'owner'] as const
export type RoleName = (typeof ROLES)[number]
/** GET /me. A newer server may name a role that this panel does not know. */
interface Me { name: string; role: string }

export interface Role {
  /** The name of the key; null when the server did not say who signed in. */
  name: string | null
  /** `agent`: the key of an AI agent, and every role this panel does not know. Less than a viewer, no panel at all. */
  role: RoleName | 'agent'
  /** Answers people, keeps their tags and details, decides about hidden comments. */
  canAnswer: boolean
  /** Changes flows, broadcasts, sequences and settings. */
  canEdit: boolean
  owner: boolean
}

export function roleOf({ name, role }: { name: string | null; role: string }): Role {
  const level = (ROLES as readonly string[]).indexOf(role)
  return { name, role: ROLES[level] ?? 'agent', canAnswer: level >= 1, canEdit: level >= 2, owner: level === 3 }
}
const VIEWER = roleOf({ name: null, role: 'viewer' })

const M = messages({
  en: { signOut: 'Sign out', back: 'Go back' },
  ru: { signOut: 'Выйти', back: 'Вернуться назад' },
})

const RoleContext = createContext<Role>(VIEWER)
export const useRole = () => useContext(RoleContext)

/** Whether the server takes the key of this tab. Not by `/health`: that refuses the key of an AI agent, which has a screen
 *  of its own. Only an older server has no `/me`. Each has a deadline, or the button of the form would stay busy. */
export function checkKey(): Promise<unknown> {
  return within((signal) => call('/me', { signal })).catch((reason: unknown) => {
    if (reason instanceof ApiError && reason.status === 404) return within((signal) => call('/health', { signal }))
    throw reason
  })
}

/** What stands on the screen, after what /me has said so far. A failure after an answer changes nothing. */
export function screenOf(data: Role | undefined, error: unknown): 'waiting' | 'failed' | 'outsider' | 'panel' {
  if (data) return data.role === 'agent' ? 'outsider' : 'panel'
  return error === undefined ? 'waiting' : 'failed'
}

/** GET /me with a deadline. It is asked like this until the first answer, so the panel never waits for ever. */
export function askRole(signal?: AbortSignal): Promise<Role> {
  return within((own) => call<Me>('/me', { signal: own }), signal).then((me) => {
    keyWorks()
    return roleOf(me)
  }, (reason: unknown) => {
    // An older server does not have this route, and its panel showed everything to every key.
    if (reason instanceof ApiError && reason.status === 404) return roleOf({ name: null, role: 'owner' })
    throw reason
  })
}

/** `children` wait for the answer, so that no button appears only to vanish. `outsider` stands in their place for a key
 *  that is not a person's: nothing of the panel mounts, so it asks the server for nothing. */
export function RoleProvider({ waiting, outsider, onSignOut, children }:
  { waiting: ReactNode; outsider: ReactNode; onSignOut: () => void; children: ReactNode }) {
  const { data, error, loading, reload } = useResource('me', askRole)
  const screen = screenOf(data, error)
  // Not while a request runs: a reload aborts it, so a slow server would never be heard.
  usePolling(reload, 10_000, screen === 'failed' && !loading)
  if (screen === 'waiting') return waiting
  if (screen === 'failed') return <Unanswered error={error} busy={loading} onRetry={reload} onSignOut={onSignOut} />
  if (screen === 'outsider') return outsider
  return <RoleContext.Provider value={data!}>{children}</RoleContext.Provider>
}

/** Instead of the panel while it is not known what the key may do. */
function Unanswered({ error, busy, onRetry, onSignOut }:
  { error: unknown; busy: boolean; onRetry: () => void; onSignOut: () => void }) {
  const t = useMessages(M)
  const common = useCommon()
  const errorText = useErrorText()
  const home = cameFrom()
  return (
    <div className="signin">
      <div className="signin__card">
        <Mark size={72} />
        <Notice tone="danger">{errorText(error)}</Notice>
        <Button variant="primary" busy={busy} onClick={onRetry}>{common.retry}</Button>
        {home && <Button icon={ArrowLeft} onClick={() => window.location.assign(`${home}/`)}>{t.back}</Button>}
        <Button variant="ghost" icon={LogOut} onClick={onSignOut}>{t.signOut}</Button>
      </div>
    </div>
  )
}
