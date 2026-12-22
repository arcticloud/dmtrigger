import { useEffect, useState, type FormEvent } from 'react'
import { Pencil, Plus, Trash2 } from 'lucide-react'
import { ApiError, callPage, request } from '../../client'
import { useCommon, useMessages } from '../../i18n'
import type { Contact, Field, Flow, Segment, Tag } from '../../types'
import { Button, Dialog, Field as FormField, IconButton, Input, Segmented, Select, Textarea, useFeedback } from '../../ui'
import { keyFor, loadAll, useProblem, type Registry } from '../inbox/api'
import { C } from './texts'

const TYPES: Field['type'][] = ['text', 'number', 'bool', 'date', 'enum']

/** Creates a field or edits `field`. */
export function FieldDialog({ open, field, registry, onClose }: { open: boolean; field?: Field; registry: Registry; onClose: () => void }) {
  const t = useMessages(C)
  const common = useCommon()
  const problem = useProblem()
  const [name, setName] = useState('')
  const [type, setType] = useState<Field['type']>('text')
  const [options, setOptions] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    if (!open) return
    setName(field?.name ?? '')
    setType(field?.type ?? 'text')
    setOptions(field?.options?.join('\n') ?? '')
    setError(null)
  }, [open, field])
  const list = [...new Set(options.split('\n').map((line) => line.trim()).filter(Boolean))]
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (type === 'enum' && !list.length) { setError(t.needOptions); return }
    setBusy(true)
    const body = { key: field?.key ?? keyFor(name, registry.fields.map((item) => item.key), 'field'), name: name.trim(), type, options: type === 'enum' ? list : [] }
    try {
      await request<Field>(field ? 'PUT' : 'POST', field ? `/fields/${field.key}` : '/fields', { body })
      registry.reload()
      onClose()
    } catch (reason) {
      setError(reason instanceof ApiError && reason.status === 409 ? (/enum/.test(reason.message) ? t.optionsUsed : /type/.test(reason.message) ? t.typeUsed : problem(reason)) : problem(reason))
    }
    setBusy(false)
  }
  return (
    <Dialog open={open} onClose={onClose} title={field ? t.editField : t.newField}
      footer={<><Button variant="ghost" onClick={onClose}>{common.cancel}</Button><Button variant="primary" type="submit" form="field-form" busy={busy} disabled={!name.trim()}>{field ? common.save : common.create}</Button></>}>
      <form id="field-form" className="form" onSubmit={(event) => void submit(event)}>
        <FormField label={t.fieldName}>{(props) => <Input {...props} autoFocus maxLength={120} value={name} onChange={(event) => setName(event.target.value)} />}</FormField>
        <FormField label={t.fieldType} error={type === 'enum' ? null : error}>
          {(props) => <Select {...props} value={type} onChange={(event) => { setType(event.target.value as Field['type']); setError(null) }}>{TYPES.map((item) => <option key={item} value={item}>{t[item]}</option>)}</Select>}
        </FormField>
        {type === 'enum' && <FormField label={t.options} hint={t.optionsHint} error={error}>{(props) => <Textarea {...props} rows={4} value={options} onChange={(event) => { setOptions(event.target.value); setError(null) }} />}</FormField>}
      </form>
    </Dialog>
  )
}

/** Whether a part of a flow mentions the tag or the field. */
function mentions(value: unknown, kind: 'tag' | 'field', key: string): boolean {
  if (typeof value === 'string') return kind === 'field' && new RegExp(`(^|[^\\w.])field\\.${key}($|[^\\w-])`).test(value)
  if (Array.isArray(value)) return value.some((item) => mentions(item, kind, key))
  if (value === null || typeof value !== 'object') return false
  const node = value as Record<string, unknown>
  if (node[kind] === key) return true
  if (kind === 'tag' && node.field === 'contact.tags' && [node.value].flat().includes(key)) return true
  return Object.values(node).some((item) => mentions(item, kind, key))
}

export function ManageDialog({ open, registry, onClose, onChanged }: { open: boolean; registry: Registry; onClose: () => void; onChanged: () => void }) {
  const t = useMessages(C)
  const common = useCommon()
  const problem = useProblem()
  const { toast, confirm } = useFeedback()
  const [kind, setKind] = useState<'tag' | 'field'>('tag')
  const [editing, setEditing] = useState<string | null>(null)
  const [name, setName] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [fieldForm, setFieldForm] = useState<{ field?: Field } | null>(null)
  useEffect(() => { setEditing(null); setError(null) }, [open, kind])

  const saveTag = async (event: FormEvent) => {
    event.preventDefault()
    const text = name.trim()
    if (!text) return
    setBusy('save')
    try {
      if (editing === '') await registry.createTag(text)
      else { await request<Tag>('PUT', `/tags/${editing}`, { body: { key: editing, name: text } }); registry.reload() }
      setEditing(null)
      setError(null)
    } catch (reason) { setError(problem(reason)) }
    setBusy(null)
  }
  const remove = async (item: Tag | Field) => {
    setBusy(item.key)
    try {
      const [flows, segments, holders] = await Promise.all([
        loadAll<Flow>('/flows'), loadAll<Segment>('/segments'),
        kind === 'tag' ? callPage<Contact>('/contacts', { query: { tag: item.key, limit: 1 } }) : null,
      ])
      const used = [
        ...flows.filter((flow) => mentions(flow.draft, kind, item.key)).map((flow) => t.flowNamed(flow.name)),
        ...segments.filter(({ filters }) => kind === 'tag' ? filters.tags?.includes(item.key) : filters.fields && Object.hasOwn(filters.fields, item.key)).map((segment) => t.segmentNamed(segment.name)),
      ]
      const text = [kind === 'tag' ? t.tagPeople(holders?.total ?? 0) : t.fieldPeople, used.length ? t.usedIn(used.join(', ')) : t.unused, t.cannotUndo].join(' ')
      if (await confirm({ title: kind === 'tag' ? t.deleteTag(item.name) : t.deleteField(item.name), text, action: common.delete, danger: true })) {
        await request('DELETE', `/${kind}s/${item.key}`)
        registry.reload()
        onChanged()
        toast(t.deleted)
      }
    } catch (reason) { toast(problem(reason), 'danger') }
    setBusy(null)
  }
  const tagForm = (
    <form className="registry__form" onSubmit={(event) => void saveTag(event)}>
      <Input autoFocus maxLength={120} aria-label={t.tagName} placeholder={t.tagName} value={name} aria-invalid={error ? true : undefined}
        onChange={(event) => { setName(event.target.value); setError(null) }}
        onKeyDown={(event) => { if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); setEditing(null) } }} />
      <Button type="submit" variant="primary" busy={busy === 'save'} disabled={!name.trim()}>{editing === '' ? common.create : common.save}</Button>
      <Button variant="ghost" onClick={() => setEditing(null)}>{common.cancel}</Button>
      {error && <p className="field__error" role="alert">{error}</p>}
    </form>
  )
  const items: (Tag | Field)[] = kind === 'tag' ? registry.tags : registry.fields
  return <>
    <Dialog open={open} onClose={onClose} title={t.manage}>
      <div><Segmented label={t.kind} value={kind} onChange={setKind} options={[{ value: 'tag', label: t.manageTags }, { value: 'field', label: t.manageFields }]} /></div>
      <p className="muted">{kind === 'tag' ? t.tagsHint : t.fieldsHint}</p>
      {!items.length && editing !== '' && <p className="faint">{kind === 'tag' ? t.noTags : t.noFields}</p>}
      <ul className="registry">
        {items.map((item) => (
          <li key={item.key}>
            {kind === 'tag' && editing === item.key ? tagForm : <>
              <span className="truncate">{item.name}</span>
              {'type' in item && <span className="faint registry__type">{t[item.type]}</span>}
              <IconButton size="s" icon={Pencil} label={kind === 'tag' ? t.rename : t.editField} onClick={() => { if ('type' in item) setFieldForm({ field: item }); else { setName(item.name); setError(null); setEditing(item.key) } }} />
              <IconButton size="s" icon={Trash2} label={common.delete} disabled={busy !== null} onClick={() => void remove(item)} />
            </>}
          </li>
        ))}
      </ul>
      {editing === '' ? tagForm : (
        <div><Button icon={Plus} onClick={() => { if (kind === 'field') setFieldForm({}); else { setName(''); setError(null); setEditing('') } }}>{kind === 'tag' ? t.newTag : t.newField}</Button></div>
      )}
    </Dialog>
    <FieldDialog open={fieldForm !== null} field={fieldForm?.field} registry={registry} onClose={() => setFieldForm(null)} />
  </>
}
