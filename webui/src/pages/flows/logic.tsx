/** Forms for the steps that choose the way or do something: condition, random split, pause, actions, jump. */
import { useState, type ReactNode } from 'react'
import { ArrowDown, ArrowUp, ChartNoAxesColumn, Plus, X } from 'lucide-react'
import { useMessages } from '../../i18n'
import { useChannel } from '../../lib/channel'
import { useResource } from '../../lib/data'
import { href } from '../../lib/router'
import type { FlowAction, Predicate, PredicateOp } from '../../types'
import { Button, Field, IconButton, Input, Notice, Segmented, Select, Switch, Textarea } from '../../ui'
import { goodUrl, LIMIT } from './checks'
import { Combo, Duration, FieldKind, NumberInput, Popup, RichText } from './controls'
import { actionIcon, KindIcon } from './kinds'
import { NoProducts, StepSelect, useVariables } from './message'
import { useCountsLinks, useRegistry } from './registry'
import type { FormProps } from './sheet'
import { loadHours } from '../settings/schedule'
import { asksBooking, BOOKING, isBooked, LINK, linkButtons, PAYMENT, percentages, serviceIn, rebalance, type Step, type StepOf } from './spec'
import { M } from './text'

type FieldType = 'text' | 'number' | 'bool' | 'date' | 'enum'
function useSet<K extends Step['type']>(form: FormProps, type: K) {
  return (change: (step: StepOf<K>) => StepOf<K>, key?: string) => form.set((current) => current.type === type ? change(current as StepOf<K>) as Step : current, key)
}
const at = <Item,>(list: Item[], index: number, item: Item) => list.map((old, i) => i === index ? item : old)

/* ---------- condition ---------- */

const START: Record<string, Predicate> = {
  'contact.tags': { field: 'contact.tags', op: 'contains', value: '' }, 'contact.is_follower': { field: 'contact.is_follower', op: 'is_true' }, 'contact.email': { field: 'contact.email', op: 'contains', value: '@' },
  'contact.optin': { field: 'contact.optin', op: 'eq', value: 'in' }, 'contact.first_name': { field: 'contact.first_name', op: 'eq', value: '' }, 'message.text': { field: 'message.text', op: 'contains', value: '' },
  'account.is_open': { field: 'account.is_open', op: 'is_true' },
}

export function ConditionForm(form: FormProps & { step: StepOf<'condition'> }) {
  const { step } = form
  const t = useMessages(M)
  const set = useSet(form, 'condition')
  return <>
    <p className="sheet__lead">{t.checks}</p>
    <div className="stack">{step.branches.map((branch, index) => (
      <section className="item" key={index}>
        {step.branches.length > 1 && <div className="item__title"><h3>{index + 1}</h3><IconButton label={t.removeCheck} icon={X} size="s" onClick={() => set((current) => ({ ...current, branches: current.branches.filter((_, i) => i !== index) }))} /></div>}
        <PredicateForm spec={form.spec} when={branch.when} onChange={(when, key) => set((current) => ({ ...current, branches: at(current.branches, index, { ...current.branches[index], when }) }), key && `${index}:${key}`)} />
        <StepSelect label={t.thenGo} form={form} value={branch.next} onChange={(target) => form.lead(`branch:${index}`, target)} />
      </section>))}</div>
    <Button size="s" icon={Plus} className="self-start" onClick={() => set((current) => ({ ...current, branches: [...current.branches, { when: START['contact.tags'], next: '' }] }))}>{t.addCheck}</Button>
    <StepSelect label={t.otherwise} form={form} value={step.else} onChange={(target) => form.lead('else', target)} />
    <p className="field__hint">{t.elseHint}</p>
  </>
}

function HoursNote() {
  const t = useMessages(M)
  const { data } = useResource('hours', loadHours)
  return data === null ? <Notice tone="warn" action={<a className="btn btn--secondary btn--s" href={href('settings', 'hours')}>{t.toHours}</a>}>{t.noHours}</Notice> : null
}

function LinkCheck({ spec, when, onChange }: { spec: FormProps['spec']; when: Predicate; onChange: (next: Predicate) => void }) {
  const t = useMessages(M)
  const { describe } = useRegistry()
  const counted = useCountsLinks()
  const key = when.field.slice(LINK.length)
  const options = linkButtons(spec).map((button) => ({ value: button.key, label: button.title || '…', hint: describe.plain(button.from) }))
  const chosen = options.find((option) => option.value === key)
  return <>
    {options.length > 0 ? <div className="link-choice"><Combo label={t.whichLink} value={chosen ? key : ''} options={options} onChange={(value) => onChange({ ...when, field: LINK + value })} />
      {chosen?.hint && <p className="field__hint truncate" title={chosen.hint}>{t.inMessage(chosen.hint)}</p>}</div>
      : <p className="field__hint">{t.noLinkButtons}</p>}
    <Segmented label={t.cOpened} value={when.op === 'is_false' ? 'no' : 'yes'} options={[{ value: 'yes', label: t.linkYes }, { value: 'no', label: t.linkNo }]} onChange={(next) => onChange({ field: when.field, op: next === 'yes' ? 'is_true' : 'is_false' })} />
    <p className="field__hint">{t.linkPause}</p>
    {counted === false && <Notice tone="warn">{t.linksNotCounted}</Notice>}
  </>
}

function PaidCheck({ when, onChange }: { when: Predicate; onChange: (next: Predicate) => void }) {
  const t = useMessages(M)
  const { products } = useRegistry().names
  return <>
    {products.length > 0 ? <Combo label={t.product} value={when.field.slice(PAYMENT.length)} options={products.map(({ key, name }) => ({ value: key, label: name }))} placeholder={t.chooseProduct} onChange={(value) => onChange({ ...when, field: PAYMENT + value })} /> : <NoProducts />}
    <Segmented label={t.cPaid} value={when.op === 'is_false' ? 'no' : 'yes'} options={[{ value: 'yes', label: t.paidYes }, { value: 'no', label: t.paidNo }]} onChange={(next) => onChange({ field: when.field, op: next === 'yes' ? 'is_true' : 'is_false' })} />
    <p className="field__hint">{t.paidPause}</p>
  </>
}

function PredicateForm({ spec, when, onChange }: { spec: FormProps['spec']; when: Predicate; onChange: (next: Predicate, key?: string) => void }) {
  const t = useMessages(M)
  const { names, createTag, createField, describe } = useRegistry()
  const [kind, setKind] = useState<FieldType>('text')
  const { knows_followers } = useChannel()
  const field = when.field.startsWith('field.') ? names.fields.find((item) => item.key === when.field.slice(6)) : undefined
  const fieldType: FieldType = field?.type ?? (typeof when.value === 'number' ? 'number' : 'text')
  const links = linkButtons(spec)
  /** The part of the path that comes before the button, the product or the service. */
  const group = asksBooking(when.field) ? BOOKING : [LINK, PAYMENT].find((prefix) => when.field.startsWith(prefix))
  const fresh = (path: string, type?: FieldType): Predicate => path === BOOKING ? { field: isBooked(names.services.length === 1 ? names.services[0].key : ''), op: 'is_true' } : path === LINK ? { field: LINK + (links.length === 1 ? links[0].key : ''), op: 'is_true' } : path === PAYMENT ? { field: PAYMENT + (names.products.length === 1 ? names.products[0].key : ''), op: 'is_true' } : START[path] ?? (type === 'bool' ? { field: path, op: 'is_true' } : type === 'number' ? { field: path, op: 'gte', value: 0 } : { field: path, op: 'eq', value: '' })
  const options = [
    { value: 'contact.tags', label: t.cTag }, ...(knows_followers || when.field === 'contact.is_follower' ? [{ value: 'contact.is_follower', label: t.cFollower }] : []), { value: 'contact.email', label: t.cEmail }, { value: 'message.text', label: t.cText }, { value: 'contact.first_name', label: t.cName }, { value: 'contact.optin', label: t.cOptin }, { value: 'account.is_open', label: t.cOpen }, { value: LINK, label: t.cOpened }, { value: PAYMENT, label: t.cPaid }, ...(names.services.length || asksBooking(when.field) ? [{ value: BOOKING, label: t.cBooked }] : []),
    ...names.fields.map((item) => ({ value: `field.${item.key}`, label: t.cField(item.name) }))]
  const ops: [PredicateOp, string][] = when.field.startsWith('field.') && fieldType === 'number' ? [['eq', t.opEq], ['neq', t.opNeq], ['gt', t.opGt], ['gte', t.opGte], ['lt', t.opLt], ['lte', t.opLte], ['exists', t.opExists]]
    : fieldType === 'date' ? [['eq', t.opEq], ['gt', t.opGt], ['lt', t.opLt], ['exists', t.opExists]] : fieldType === 'enum' ? [['eq', t.opEq], ['neq', t.opNeq], ['exists', t.opExists]]
      : [['eq', t.opEq], ['neq', t.opNeq], ['contains', t.opHas], ...(when.field.startsWith('field.') ? [['exists', t.opExists] as [PredicateOp, string]] : [])]
  const yesNo = (value: boolean, change: (next: boolean) => Predicate) =>
    <Segmented label={t.value} value={value ? 'yes' : 'no'} options={[{ value: 'yes', label: t.yes }, { value: 'no', label: t.no }]} onChange={(next) => onChange(change(next === 'yes'))} />
  const known = ops.some(([op]) => op === when.op)

  let rest: ReactNode
  if (when.field === 'contact.tags') rest = <Combo label={t.cHasTag} value={typeof when.value === 'string' ? when.value : ''} options={names.tags.map(({ key, name }) => ({ value: key, label: name }))} onChange={(value) => onChange({ field: when.field, op: 'contains', value })} onCreate={createTag} placeholder={t.pTag} />
  else if (when.field === 'contact.is_follower') rest = yesNo(when.op !== 'is_false', (yes) => ({ field: when.field, op: yes ? 'is_true' : 'is_false' }))
  else if (when.field === 'account.is_open') rest = <>{yesNo(when.op !== 'is_false', (yes) => ({ field: when.field, op: yes ? 'is_true' : 'is_false' }))}<HoursNote /></>
  else if (when.field.startsWith(LINK)) rest = <LinkCheck spec={spec} when={when} onChange={onChange} />
  else if (when.field.startsWith(PAYMENT)) rest = <PaidCheck when={when} onChange={onChange} />
  else if (asksBooking(when.field)) rest = <>
    <Combo label={t.bService} value={serviceIn(when.field)} options={names.services.map(({ key, name }) => ({ value: key, label: name }))} onChange={(key) => onChange({ ...when, field: isBooked(key) })} placeholder={t.pService} />
    {yesNo(when.op !== 'is_false', (yes) => ({ field: when.field, op: yes ? 'is_true' : 'is_false' }))}
    <p className="field__hint">{t.bookedHint}</p></>
  else if (when.field === 'contact.optin') rest = yesNo(when.value === 'in', (yes) => ({ field: when.field, op: 'eq', value: yes ? 'in' : 'out' }))
  else if (when.field === 'contact.email' && when.op === 'contains' && when.value === '@') rest = <p className="field__hint">{t.cEmail} {t.known}</p>
  else if (when.op === 'is_true' || when.op === 'is_false' || fieldType === 'bool') rest = yesNo(when.op !== 'is_false', (yes) => ({ field: when.field, op: yes ? 'is_true' : 'is_false' }))
  else if (when.field) rest = <div className="pair">
    <Select aria-label={t.matchAs} value={when.op} onChange={(event) => { const op = event.target.value as PredicateOp; onChange(op === 'exists' ? { field: when.field, op } : { field: when.field, op, value: when.value ?? (fieldType === 'number' ? 0 : '') }) }}>
      {ops.map(([op, label]) => <option key={op} value={op}>{label}</option>)}{!known && <option value={when.op}>{describe.predicate(when)[1]}</option>}</Select>
    {when.op !== 'exists' && (Array.isArray(when.value) ? <Input value={when.value.join(', ')} readOnly aria-label={t.value} />
      : fieldType === 'number' ? <NumberInput aria-label={t.value} value={Number(when.value) || 0} onChange={(value) => onChange({ ...when, value }, 'value')} />
        : fieldType === 'enum' && field?.options?.length ? <Select aria-label={t.value} value={String(when.value ?? '')} onChange={(event) => onChange({ ...when, value: event.target.value })}><option value="">{t.choose}</option>{field.options.map((item) => <option key={item}>{item}</option>)}</Select>
          : <Input aria-label={t.value} type={fieldType === 'date' ? 'date' : 'text'} value={String(when.value ?? '')} placeholder={t.value} onChange={(event) => onChange({ ...when, value: event.target.value }, 'value')} />)}
  </div>
  return <>
    <Combo label={t.check} value={when.field === 'field.' ? '' : group ?? when.field} options={options} onChange={(path) => path !== (group ?? when.field) && onChange(fresh(path, names.fields.find((item) => `field.${item.key}` === path)?.type))}
      onCreate={async (name) => { const key = await createField(name, kind); return `field.${key}` }} createExtra={<FieldKind value={kind} onChange={setKind} />} />
    {rest}
  </>
}

/* ---------- random split ---------- */

export function RandomForm(form: FormProps & { step: StepOf<'randomizer'> }) {
  const { step } = form
  const t = useMessages(M)
  const set = useSet(form, 'randomizer')
  const shares = percentages(step.variants.map((variant) => variant.weight))
  const even = (variants: typeof step.variants) => { const next = percentages(variants.map(() => 1)); return variants.map((variant, index) => ({ ...variant, weight: Math.max(1, next[index]) })) }
  return <>
    <p className="sheet__lead">{t.splitHint}</p>
    <div className="split-bar" aria-hidden>{shares.map((share, index) => <span key={index} style={{ flexGrow: share }} />)}</div>
    <div className="stack">{step.variants.map((variant, index) => (
      <section className="item" key={index}>
        <div className="share">
          <label className="field__label" htmlFor={`share-${index}`}>{t.way(index + 1)}</label>
          <input id={`share-${index}`} type="range" min={1} max={Math.max(1, 101 - step.variants.length)} value={shares[index]} disabled={step.variants.length < 2}
            onChange={(event) => { const value = Number(event.target.value); set((current) => { const next = rebalance(current.variants.map((item) => item.weight), index, value); return { ...current, variants: current.variants.map((item, i) => ({ ...item, weight: next[i] })) } }, `share${index}`) }} />
          <b className="num">{shares[index]} %</b>
          {step.variants.length > 1 && <IconButton label={t.removeWay} icon={X} size="s" onClick={() => set((current) => { const rest = current.variants.filter((_, i) => i !== index); const next = percentages(rest.map((item) => item.weight)); return { ...current, variants: rest.map((item, i) => ({ ...item, weight: Math.max(1, next[i]) })) } })} />}
        </div>
        <StepSelect label={t.toStep} form={form} value={variant.next} onChange={(target) => form.lead(`variant:${index}`, target)} />
      </section>))}</div>
    <div className="row"><Button size="s" icon={Plus} disabled={step.variants.length >= 50} onClick={() => set((current) => ({ ...current, variants: even([...current.variants, { weight: 1, next: '' }]) }))}>{t.addWay}</Button>
      <Button size="s" variant="ghost" onClick={() => set((current) => ({ ...current, variants: even(current.variants) }))}>{t.evenly}</Button></div>
    {form.live && step.variants.length > 1 && <div className="row"><a className="btn btn--ghost btn--s" href={`${href('analytics')}?${new URLSearchParams({ flow: form.spec.id, split: form.id })}`}><ChartNoAxesColumn size={15} aria-hidden />{t.compareWays}</a></div>}
  </>
}

/* ---------- pause ---------- */

const localTime = (iso: string) => { const date = new Date(iso); if (Number.isNaN(date.getTime())) return ''; return new Date(date.getTime() - date.getTimezoneOffset() * 60_000).toISOString().slice(0, 16) }

export function DelayForm(form: FormProps & { step: StepOf<'delay'> }) {
  const { step } = form
  const t = useMessages(M)
  const put = (time: { seconds: number; seconds_max?: number } | { until: string }, key?: string) => form.set((current) => current.type === 'delay' ? { type: 'delay', ...(current.ui ? { ui: current.ui } : {}), next: current.next, ...time } as Step : current, key)
  const { window_hours } = useChannel()
  const fixed = step.seconds !== undefined
  const top = step.seconds_max
  return <>
    <Segmented label={t.kDelay} value={fixed ? 'for' : 'until'} options={[{ value: 'for', label: t.waitFixed }, { value: 'until', label: t.waitUntil }]}
      onChange={(next) => next === 'for' ? !fixed && put({ seconds: 5 }) : fixed && put({ until: `${new Date(Date.now() + 86_400_000).toISOString().slice(0, 13)}:00:00Z` })} />
    {fixed ? <Duration label={t.howLong} value={step.seconds!} max={604_800} hint={t.delayMax} onChange={(seconds) => put({ seconds, ...(top !== undefined ? { seconds_max: Math.max(top, seconds) } : {}) }, 'seconds')} />
      : <Field label={t.date}>{(props) => <Input {...props} type="datetime-local" value={localTime(step.until ?? '')} onChange={(event) => { const date = new Date(event.target.value); put({ until: Number.isNaN(date.getTime()) ? '' : `${date.toISOString().slice(0, 19)}Z` }) }} />}</Field>}
    {fixed && <Switch checked={top !== undefined} label={<span className="switch-text"><b>{t.randomWait}</b><small>{t.randomWaitHint}</small></span>} onChange={(on) => put({ seconds: step.seconds!, ...(on ? { seconds_max: Math.min(604_800, Math.max(step.seconds! * 3, step.seconds! + 5)) } : {}) })} />}
    {fixed && top !== undefined && <Duration label={t.waitAtMost} value={top} min={step.seconds} max={604_800} onChange={(seconds_max) => put({ seconds: step.seconds!, seconds_max: Math.max(seconds_max, step.seconds!) }, 'seconds_max')} />}
    {window_hours && (!fixed || (top ?? step.seconds!) >= window_hours * 3600) && <Notice tone="warn">{t.delayWindow}</Notice>}
    <StepSelect label={t.afterwards} form={form} value={step.next} onChange={(target) => form.lead('next', target)} />
  </>
}

/* ---------- actions ---------- */

const BLANK: Record<FlowAction['type'], FlowAction> = {
  add_tag: { type: 'add_tag', tag: '' }, remove_tag: { type: 'remove_tag', tag: '' }, set_field: { type: 'set_field', field: '', value: '' }, unset_field: { type: 'unset_field', field: '' }, notify_admin: { type: 'notify_admin', text: '' },
  subscribe_sequence: { type: 'subscribe_sequence', sequence: '' }, unsubscribe_sequence: { type: 'unsubscribe_sequence', sequence: '' }, start_flow: { type: 'start_flow', flow_id: '' }, http_request: { type: 'http_request', url: '', method: 'POST', body: { username: '{{contact.username}}' } },
  pause_automation: { type: 'pause_automation' }, resume_automation: { type: 'resume_automation' }, set_optin: { type: 'set_optin' }, set_optout: { type: 'set_optout' }, assign_thread: { type: 'assign_thread', assignee: '' }, set_thread_status: { type: 'set_thread_status', status: 'open' },
}
function useActionNames(): Record<FlowAction['type'], string> {
  const t = useMessages(M)
  return { add_tag: t.aAddTag, remove_tag: t.aRemoveTag, set_field: t.aSetField, unset_field: t.aUnsetField, notify_admin: t.aNotify, subscribe_sequence: t.aSubscribe, unsubscribe_sequence: t.aUnsubscribe, start_flow: t.aStartFlow, http_request: t.aHttp, pause_automation: t.aPause, resume_automation: t.aResume, set_optin: t.aOptin, set_optout: t.aOptout, assign_thread: t.aAssign, set_thread_status: t.aStatus }
}
const ALL_ACTIONS = Object.keys(BLANK) as FlowAction['type'][]

export function ActionsForm(form: FormProps & { step: StepOf<'action'> }) {
  const { step } = form
  const t = useMessages(M)
  const label = useActionNames()
  const { allows_mailings } = useChannel()
  const set = useSet(form, 'action')
  const add = (type: FlowAction['type']) => set((current) => ({ ...current, actions: [...current.actions, BLANK[type]] }))
  const list = (pick: (type: FlowAction['type']) => void) => ALL_ACTIONS.filter((type) => allows_mailings || type !== 'subscribe_sequence').map((type) => <button key={type} type="button" role="option" aria-selected={false} data-action={type} className="menu__item" onClick={() => pick(type)}><KindIcon icon={actionIcon(type)} color="--action" />{label[type]}</button>)
  return <>
    <div className="stack">{step.actions.map((action, index) => (
      <section className="item" key={index}>
        <div className="item__title"><KindIcon icon={actionIcon(action.type)} color="--action" /><h3>{label[action.type] ?? t.unknownAction}</h3>
          <span className="order">
            {step.actions.length > 1 && <><IconButton label={t.up} icon={ArrowUp} size="s" disabled={!index} onClick={() => set((current) => { const next = [...current.actions]; [next[index - 1], next[index]] = [next[index], next[index - 1]]; return { ...current, actions: next } })} />
              <IconButton label={t.down} icon={ArrowDown} size="s" disabled={index === step.actions.length - 1} onClick={() => set((current) => { const next = [...current.actions]; [next[index + 1], next[index]] = [next[index], next[index + 1]]; return { ...current, actions: next } })} /></>}
            <IconButton label={t.removeAction} icon={X} size="s" onClick={() => set((current) => ({ ...current, actions: current.actions.filter((_, i) => i !== index) }))} />
          </span></div>
        <ActionForm action={action} flowId={form.spec.id} onChange={(next, key) => set((current) => ({ ...current, actions: at(current.actions, index, next) }), key && `${index}:${key}`)} />
      </section>))}</div>
    {!step.actions.length ? <div className="choices choices--plain">{list(add)}</div>
      : step.actions.length < LIMIT.actions && <Popup label={t.addAction} className="btn btn--secondary btn--s self-start" button={<><Plus size={15} aria-hidden />{t.addAction}</>}>{(close) => list((type) => { close(); add(type) })}</Popup>}
    <StepSelect label={t.afterwards} form={form} value={step.next} onChange={(target) => form.lead('next', target)} />
  </>
}

function ActionForm({ action, onChange, flowId }: { action: FlowAction; onChange: (next: FlowAction, key?: string) => void; flowId: string }) {
  const t = useMessages(M)
  const { names, createTag, createField, describe } = useRegistry()
  const variables = useVariables()
  const [kind, setKind] = useState<FieldType>('text')
  const fieldCombo = (value: string, change: (key: string) => void) => <Combo label={t.field} value={value} options={names.fields.map(({ key, name }) => ({ value: key, label: name }))} onChange={change} onCreate={(name) => createField(name, kind)} createExtra={<FieldKind value={kind} onChange={setKind} />} placeholder={t.pField} />
  switch (action.type) {
    case 'add_tag': case 'remove_tag': return <Combo label={t.tag} hideLabel value={action.tag} options={names.tags.map(({ key, name }) => ({ value: key, label: name }))} onChange={(tag) => onChange({ ...action, tag })} onCreate={createTag} placeholder={t.pTag} />
    case 'unset_field': return fieldCombo(action.field, (field) => onChange({ ...action, field }))
    case 'set_field': {
      const field = names.fields.find((item) => item.key === action.field)
      const type = field?.type ?? (typeof action.value === 'number' ? 'number' : typeof action.value === 'boolean' ? 'bool' : 'text')
      return <>{fieldCombo(action.field, (key) => { const next = names.fields.find((item) => item.key === key)?.type ?? kind; onChange({ ...action, field: key, value: next === 'bool' ? true : next === 'number' ? 0 : '' }) })}
        {action.field && (type === 'bool' ? <Segmented label={t.value} value={action.value === true ? 'yes' : 'no'} options={[{ value: 'yes', label: t.yes }, { value: 'no', label: t.no }]} onChange={(next) => onChange({ ...action, value: next === 'yes' })} />
          : <Field label={t.value}>{(props) => type === 'number' ? <NumberInput id={props.id} value={Number(action.value) || 0} onChange={(value) => onChange({ ...action, value }, 'value')} />
            : type === 'enum' ? <Select {...props} value={String(action.value ?? '')} onChange={(event) => onChange({ ...action, value: event.target.value })}><option value="">{t.choose}</option>{field?.options?.map((item) => <option key={item}>{item}</option>)}</Select>
              : <Input {...props} type={type === 'date' ? 'date' : 'text'} value={String(action.value ?? '')} onChange={(event) => onChange({ ...action, value: event.target.value }, 'value')} />}</Field>)}</>
    }
    case 'start_flow': return <Combo label={t.flow} hideLabel value={action.flow_id} options={names.flows.filter((flow) => flow.key !== flowId).map(({ key, name }) => ({ value: key, label: name }))} empty={t.noFlows} placeholder={t.pFlow} onChange={(flow_id) => onChange({ ...action, flow_id })} />
    case 'subscribe_sequence': case 'unsubscribe_sequence': return <Combo label={t.sequence} hideLabel value={action.sequence} options={names.sequences.map(({ key, name }) => ({ value: key, label: name }))} empty={t.noSequences} placeholder={t.pSequence} onChange={(sequence) => onChange({ ...action, sequence })} />
    case 'notify_admin': return <RichText label={t.noteText} value={action.text} onChange={(text) => onChange({ ...action, text }, 'text')} variables={variables} name={describe.variable} compact note={<p className="field__hint">{t.noteHint}</p>} />
    case 'pause_automation': return <>
      <Segmented label={t.pauseMode} value={action.seconds ? 'time' : 'forever'} options={[{ value: 'forever', label: t.forever }, { value: 'time', label: t.forTime }]} onChange={(next) => onChange(next === 'time' ? { type: action.type, seconds: 3600 } : { type: action.type })} />
      {!!action.seconds && <Duration label={t.pauseMode} hideLabel min={1} max={2_592_000} value={action.seconds} onChange={(seconds) => onChange({ ...action, seconds }, 'seconds')} />}</>
    case 'assign_thread': return <Field label={t.assignee} hint={t.assigneeHint}>{(props) => <Input {...props} value={action.assignee ?? ''} onChange={(event) => onChange({ ...action, assignee: event.target.value || null }, 'assignee')} />}</Field>
    case 'set_thread_status': return <Segmented label={t.status} value={action.status} options={[{ value: 'open', label: t.stOpen }, { value: 'closed', label: t.stClosed }, { value: 'snoozed', label: t.stSnoozed }]} onChange={(status) => onChange({ ...action, status })} />
    case 'http_request': return <HttpForm action={action} onChange={onChange} fieldCombo={fieldCombo} />
    default: return Object.hasOwn(BLANK, action.type) ? null : <p className="field__hint">{t.unknownHint}</p>
  }
}

type Http = Extract<FlowAction, { type: 'http_request' }>
function HttpForm({ action, onChange, fieldCombo }: { action: Http; onChange: (next: FlowAction, key?: string) => void; fieldCombo: (value: string, change: (key: string) => void) => ReactNode }) {
  const t = useMessages(M)
  const [draft, setDraft] = useState<string | null>(null)
  const body = draft ?? (action.body === undefined ? '' : JSON.stringify(action.body, null, 2))
  const map = Object.entries(action.response_map ?? {})
  const setMap = (next: [string, string[]][], key?: string) => { const { response_map: _, ...rest } = action; onChange(next.length ? { ...rest, response_map: Object.fromEntries(next) } : rest, key) }
  return <>
    <Field label={t.url} error={action.url && !goodUrl(action.url) ? t.pUrl : null}>{(props) => <Input {...props} value={action.url} placeholder="https://" onChange={(event) => onChange({ ...action, url: event.target.value.trim() }, 'url')} />}</Field>
    <Segmented label={t.method} value={action.method} options={[{ value: 'POST', label: 'POST' }, { value: 'GET', label: 'GET' }]} onChange={(method) => { const { body: _, ...rest } = action; onChange(method === 'GET' ? { ...rest, method } : { ...rest, method, body: {} }) }} />
    {action.method === 'POST' && <Field label={t.body} error={draft !== null ? t.badJson : null}>{(props) => <Textarea {...props} className="mono" spellCheck={false} rows={5} value={body}
      onChange={(event) => { const text = event.target.value; if (!text.trim()) { const { body: _, ...rest } = action; setDraft(null); onChange(rest, 'body'); return } try { onChange({ ...action, body: JSON.parse(text) as unknown }, 'body'); setDraft(null) } catch { setDraft(text) } }} />}</Field>}
    <div className="stack stack--tight"><span className="field__label">{t.answerMap}</span>
      {map.map(([field, path], index) => <div className="item__head" key={index}><div className="stack stack--tight" style={{ flex: 1 }}>{fieldCombo(field, (key) => setMap(at(map, index, [key, path])))}
        <Input aria-label={t.answerMap} value={path.join('.')} placeholder="order.id" onChange={(event) => setMap(at(map, index, [field, event.target.value.split('.')]), `map${index}`)} /></div><IconButton label={t.removeAction} icon={X} size="s" onClick={() => setMap(map.filter((_, i) => i !== index))} /></div>)}
      {map.length > 0 && <p className="field__hint">{t.answerMapHint}</p>}
      <Button size="s" variant="ghost" icon={Plus} className="self-start" disabled={map.some(([field]) => !field)} onClick={() => setMap([...map, ['', ['id']]])}>{t.addAnswer}</Button></div>
  </>
}

/* ---------- jump ---------- */

export function GotoForm(form: FormProps & { step: StepOf<'goto'> }) {
  const t = useMessages(M)
  return <><StepSelect label={t.target} form={form} value={form.step.target} allowNew={false} onChange={(target) => form.lead('target', target)} /><p className="field__hint">{t.gotoHint}</p></>
}
