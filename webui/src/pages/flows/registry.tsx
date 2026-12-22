/** Names of tags, fields, sequences and flows, shared by cards and forms. */
import { createContext, useCallback, useContext, useMemo, type ReactNode } from 'react'
import { call, request } from '../../client'
import { useResource, type Resource } from '../../lib/data'
import type { BookingService, Connection, Field, Flow, FlowSpec, Sequence, Tag } from '../../types'
import { loadProducts } from '../../lib/payments'
import { useDescriber, type Describe, type Names } from './describe'
import { freshId, linkButtons } from './spec'

interface Registry { names: Names; describe: Describe; createTag: (name: string, key?: string) => Promise<string>; createField: (name: string, type: Field['type'], key?: string) => Promise<string> }
const Context = createContext<Registry | null>(null)
export function useRegistry(): Registry {
  const value = useContext(Context)
  if (!value) throw new Error('RegistryProvider is missing')
  return value
}

const LETTERS: Record<string, string> = {
  а: 'a', б: 'b', в: 'v', г: 'g', д: 'd', е: 'e', ё: 'e', ж: 'zh', з: 'z', и: 'i', й: 'y', к: 'k', л: 'l', м: 'm', н: 'n', о: 'o', п: 'p', р: 'r', с: 's', т: 't', у: 'u',
  ф: 'f', х: 'h', ц: 'c', ч: 'ch', ш: 'sh', щ: 'sch', ъ: '', ы: 'y', ь: '', э: 'e', ю: 'yu', я: 'ya',
}
export function keyFrom(name: string, taken: string[]): string {
  const plain = [...name.toLowerCase()].map((char) => LETTERS[char] ?? char).join('').normalize('NFKD').replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 30)
  return plain && !taken.includes(plain) ? plain : freshId(plain || 'item', (key) => taken.includes(key))
}

const everything = (signal: AbortSignal, path: string) => call<never[]>(path, { query: { limit: 200 }, signal }).catch(() => [])

export function RegistryProvider({ children, flows }: { children: ReactNode; flows?: Flow[] }) {
  const tags: Resource<Tag[]> = useResource<Tag[]>('tags', (signal) => everything(signal, '/tags'))
  const fields: Resource<Field[]> = useResource<Field[]>('fields', (signal) => everything(signal, '/fields'))
  const sequences = useResource<Sequence[]>('sequences', (signal) => everything(signal, '/sequences'))
  const loaded = useResource<Flow[]>(flows ? null : 'flows', (signal) => everything(signal, '/flows'))
  const products = useResource('payment-products', (signal) => loadProducts(signal).catch(() => []))
  const services = useResource<BookingService[]>('booking-services', (signal) => call<BookingService[]>('/booking-services', { signal }).catch(() => []))
  const all = flows ?? loaded.data
  const names = useMemo<Names>(() => ({
    tags: tags.data ?? [], fields: fields.data ?? [], sequences: (sequences.data ?? []).map(({ key, name }) => ({ key, name })), flows: (all ?? []).map(({ id, name }) => ({ key: id, name })), links: [],
    products: (products.data ?? []).map(({ id, title, link }) => ({ key: id, name: title, link })),
    services: (services.data ?? []).map(({ id, title, confirm }) => ({ key: id, name: title, confirm })),
  }), [tags.data, fields.data, sequences.data, all, products.data, services.data])
  const describe = useDescriber(names)
  const setTags = tags.setData
  const setFields = fields.setData
  const createTag = useCallback(async (name: string, key?: string) => {
    const tag = await request<Tag>('POST', '/tags', { body: { key: key ?? keyFrom(name, names.tags.map((item) => item.key)), name } })
    setTags((current) => [...current ?? [], tag])
    return tag.key
  }, [names.tags, setTags])
  const createField = useCallback(async (name: string, type: Field['type'], key?: string) => {
    const field = await request<Field>('POST', '/fields', { body: { key: key ?? keyFrom(name, names.fields.map((item) => item.key)), name, type } })
    setFields((current) => [...current ?? [], field])
    return field.key
  }, [names.fields, setFields])
  const value = useMemo(() => ({ names, describe, createTag, createField }), [names, describe, createTag, createField])
  return <Context.Provider value={value}>{children}</Context.Provider>
}

/** Inside one flow: also knows its buttons with links, so that a condition can call them by their titles. */
export function LinkNames({ spec, children }: { spec: FlowSpec; children: ReactNode }) {
  const outer = useRegistry()
  // The cards are drawn again only when a title has changed, not with every move.
  const said = useMemo(() => JSON.stringify(linkButtons(spec).map(({ key, title }) => ({ key, name: title || '…' }))), [spec])
  const names = useMemo<Names>(() => ({ ...outer.names, links: JSON.parse(said) as Names['links'] }), [outer.names, said])
  const describe = useDescriber(names)
  const value = useMemo(() => ({ ...outer, names, describe }), [outer, names, describe])
  return <Context.Provider value={value}>{children}</Context.Provider>
}

/** Whether this server counts opened links; undefined until it has answered. */
export const useCountsLinks = (needed = true) =>
  useResource(needed ? 'counted-links' : null, (signal) => call<Connection>('/connection', { signal }).then((link) => link.track_links === true)).data
