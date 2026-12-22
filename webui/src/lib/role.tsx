/** What the key behind this panel may do. The server is the real guard; pages ask here so as not to offer what it refuses. */
import { createContext, useContext, type ReactNode } from 'react'
import { ApiError, call } from '../client'
import { usePolling } from '../ui/hooks'
import { useResource } from './data'

const ROLES = ['viewer', 'operator', 'editor', 'owner'] as const
export type RoleName = (typeof ROLES)[number]
/** GET /me */
interface Me { name: string; role: RoleName }

export interface Role {
  /** The name of the key; null when the server did not say who signed in. */
  name: string | null
  role: RoleName
  /** Answers people, keeps their tags and details, decides about hidden comments. */
  canAnswer: boolean
  /** Changes flows, broadcasts, sequences and settings. */
  canEdit: boolean
  owner: boolean
}

function roleOf({ name, role }: { name: string | null; role: RoleName }): Role {
  const level = ROLES.indexOf(role)
  return { name, role: level < 0 ? 'viewer' : role, canAnswer: level >= 1, canEdit: level >= 2, owner: level === 3 }
}
const VIEWER = roleOf({ name: null, role: 'viewer' })

const RoleContext = createContext<Role>(VIEWER)
export const useRole = () => useContext(RoleContext)

/** `children` wait for the answer, so that no button appears only to vanish. */
export function RoleProvider({ waiting, children }: { waiting: ReactNode; children: ReactNode }) {
  const { data, error, reload } = useResource('me', (signal) => call<Me>('/me', { signal }).then(roleOf, (reason: unknown) => {
    // An older server does not have this route, and its panel showed everything to every key.
    if (reason instanceof ApiError && reason.status === 404) return roleOf({ name: null, role: 'owner' })
    throw reason
  }))
  usePolling(reload, 10_000, !data && error !== undefined)
  if (!data && error === undefined) return waiting
  return <RoleContext.Provider value={data ?? VIEWER}>{children}</RoleContext.Provider>
}
