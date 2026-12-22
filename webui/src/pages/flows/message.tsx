/** Forms for the steps that talk: message, public reply, question. */
import { useEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from 'react'
import { ArrowDown, ArrowUp, ChevronDown, ExternalLink, ImagePlus, MessageSquareReply, Plus, Reply as ReplyIcon, Shuffle, X } from 'lucide-react'
import { useMessages } from '../../i18n'
import type { Button as FlowButton, Card, QuickReply } from '../../types'
import { Button, Field, IconButton, Input, Notice, Segmented, Select, Switch } from '../../ui'
import { goodUrl, letters, LIMIT, room } from './checks'
import { Combo, Duration, FieldKind, NumberInput, RichText, type Option } from './controls'
import { iconOf, KindIcon, colorOf } from './kinds'
import { useRegistry } from './registry'
import { DigitalGoods } from '../../lib/payments'
import { href } from '../../lib/router'
import { bookedAt, freshId, isPublicReply, partsOf, setPresses, waitsForPress, withParts, type MessageParts, type MessageStep, type StepOf } from './spec'
import { M } from './text'
import type { FormProps } from './sheet'

export function useVariables() {
  const t = useMessages(M)
  const { names } = useRegistry()
  return useMemo(() => [
    { path: 'contact.username', label: t.vUsername }, { path: 'contact.first_name', label: t.vName }, { path: 'contact.email', label: t.vEmail }, { path: 'message.text', label: t.vMessage },
    ...names.fields.map((field) => ({ path: `field.${field.key}`, label: field.name })),
    ...names.services.map(({ key, name }) => ({ path: bookedAt(key), label: names.services.length > 1 ? `${t.vBooking} (${name})` : t.vBooking }))], [t, names.fields, names.services])
}

export function Counter({ left, hint }: { left: number; hint?: string }) {
  const t = useMessages(M)
  return <p className="counter num" data-over={left < 0 || undefined} data-near={left >= 0 && left < 60 || undefined}><span>{left < 0 ? t.over(-left) : t.left(left)}</span>{hint && left < 200 && <span className="faint">{hint}</span>}</p>
}

/** Where a button leads: an existing step, a new message or nowhere yet. */
export function StepSelect({ label, value, form, onChange, allowNew = true, except, hideLabel }: { label: string; hideLabel?: boolean; value: string; form: FormProps; onChange: (target: string) => void; allowNew?: boolean; except?: (id: string) => boolean }) {
  const t = useMessages(M)
  const { describe } = useRegistry()
  const options: Option[] = Object.entries(form.spec.nodes).filter(([id, step]) => step.type !== 'start' && step.type !== 'end' && id !== form.id && !except?.(id))
    .map(([id, step]) => ({ value: id, label: describe.step(step), icon: <KindIcon icon={iconOf(step)} color={colorOf(step.type)} size={24} /> }))
  if (allowNew) options.push({ value: '+', label: t.newStepHere, icon: <span className="kind kind--new"><Plus size={14} aria-hidden /></span> })
  return <Combo label={label} hideLabel={hideLabel} value={value} options={options} onChange={onChange} placeholder={t.notConnected} />
}

export function MessageForm(props: FormProps & { step: MessageStep }) {
  return isPublicReply(props.step) ? <PublicForm {...props} step={props.step} /> : <DirectForm {...props} />
}

function TextField({ step, onText, focus, label, placeholder }: { step: MessageStep; onText: (text: string) => void; focus: RefObject<HTMLDivElement | null>; label: string; placeholder: string }) {
  const t = useMessages(M)
  const { describe } = useRegistry()
  const variables = useVariables()
  const { left, bytes } = room(step)
  return <RichText label={label} value={partsOf(step).text} onChange={onText} variables={variables} name={describe.variable} placeholder={placeholder} focusRef={focus} invalid={left < 0} note={<Counter left={left} hint={bytes ? t.bytesHint : undefined} />} />
}

export function useFocusOnNew(fresh: boolean, box: RefObject<HTMLDivElement | null>) {
  useEffect(() => {
    if (!fresh) return
    // After the sheet has slid in; a jump during the animation would scroll it.
    const timer = window.setTimeout(() => { const node = box.current; if (!node) return; node.focus({ preventScroll: true }); getSelection()?.selectAllChildren(node); getSelection()?.collapseToStart() }, 60)
    return () => window.clearTimeout(timer)
  }, [fresh, box])
}

const MAX_VARIANTS = 40
/** Other wordings of the same message. The bot sends a random one, so a thousand answers do not look copied. */
function Variants({ step, onChange }: { step: MessageStep; onChange: (variants: string[], key?: string) => void }) {
  const t = useMessages(M)
  const { describe } = useRegistry()
  const variables = useVariables()
  const { text, variants } = partsOf(step)
  const put = (index: number, value: string) => onChange(variants.map((item, at) => at === index ? value : item), `variant${index}`)
  if (!variants.length) return <Button variant="ghost" size="s" icon={Shuffle} className="self-start" onClick={() => onChange([text])}>{t.addVariants}</Button>
  return (
    <details className="extras variants" open={variants.length < 4 || undefined}>
      <summary><Shuffle size={15} aria-hidden />{t.variants(variants.length)}<ChevronDown size={15} aria-hidden /></summary>
      <p className="field__hint">{t.variantsHint}</p>
      {variants.map((variant, index) => (
        <div key={index} className="variants__row">
          <RichText compact label={t.variant(index + 2)} value={variant} onChange={(value) => put(index, value)} variables={variables} name={describe.variable} placeholder={t.emptyText2} invalid={!variant.trim()} />
          <IconButton label={`${t.remove}: ${t.variant(index + 2)}`} icon={X} size="s" onClick={() => onChange(variants.filter((_, at) => at !== index))} />
        </div>))}
      {variants.length < MAX_VARIANTS && <Button size="s" icon={Plus} className="self-start" onClick={() => onChange([...variants, text])}>{t.addVariant}</Button>}
    </details>
  )
}

function PublicForm({ step, set, fresh }: FormProps & { step: MessageStep }) {
  const t = useMessages(M)
  const box = useRef<HTMLDivElement>(null)
  useFocusOnNew(fresh, box)
  return <>
    <p className="sheet__lead">{t.publicNote}</p>
    <TextField step={step} label={t.text} placeholder={t.emptyReply} focus={box} onText={(text) => set((current) => current.type === 'message' ? withParts(current, { text }) : current, 'text')} />
    <Variants step={step} onChange={(variants, key) => set((current) => current.type === 'message' ? withParts(current, { variants }) : current, key)} />
  </>
}

function DirectForm(form: FormProps & { step: MessageStep }) {
  const { step, set, spec, fresh, first, edit, id } = form
  const t = useMessages(M)
  const box = useRef<HTMLDivElement>(null)
  useFocusOnNew(fresh, box)
  const parts = partsOf(step)
  const change = (next: Partial<MessageParts>, key?: string) => set((current) => current.type === 'message' ? setPresses(current, next, spec.nodes) : current, key)
  const tapTitle = parts.buttons.length ? '' : t.getIt
  const addButton = () => change({ buttons: [...parts.buttons, { id: freshId('b'), type: 'postback', title: first ? tapTitle : '', next: '' }], replies: [] })
  const addReply = () => change({ replies: [...parts.replies, { id: freshId('r'), title: '', next: '' }], buttons: [] })
  const plainNext = !waitsForPress(step)
  return <>
    {first && <Notice>{t.firstNote}</Notice>}
    {!first && <Segmented label={t.messageKind} value={parts.cards.length ? 'cards' : 'text'} options={[{ value: 'text', label: t.plainKind }, { value: 'cards', label: t.cardsKind }]}
      onChange={(kind) => change(kind === 'cards' ? { cards: parts.cards.length ? parts.cards : [{ title: parts.text.slice(0, LIMIT.card), ...(parts.image ? { image_url: parts.image } : {}), ...(parts.buttons.length ? { buttons: parts.buttons } : {}) }] }
        : { cards: [], text: parts.cards[0]?.title ?? '', image: parts.cards[0]?.image_url, buttons: parts.cards[0]?.buttons ?? [] })} />}
    {parts.cards.length ? <CardsEditor form={form} cards={parts.cards} onChange={(cards, key) => change({ cards }, key)} /> : <>
      <TextField step={step} label={t.text} placeholder={t.emptyText2} focus={box} onText={(text) => change({ text }, 'text')} />
      <Variants step={step} onChange={(variants, key) => change({ variants }, key)} />
      {!first && (parts.image === undefined
        ? <Button variant="ghost" size="s" icon={ImagePlus} className="self-start" onClick={() => change({ image: '' })}>{t.addPicture}</Button>
        : <PictureField value={parts.image} onChange={(image) => change({ image }, 'image')} onRemove={() => change({ image: undefined })} />)}
      {parts.replies.length ? (
        <section className="stack stack--tight"><h3>{t.replies}</h3><p className="field__hint">{t.repliesHint}</p>
          {parts.replies.map((reply, index) => <ReplyEditor key={reply.id} form={form} reply={reply} index={index} count={parts.replies.length}
            onChange={(next, key) => change({ replies: parts.replies.map((item) => item.id === reply.id ? next : item) }, key)} onMove={(by) => change({ replies: moved(parts.replies, index, by) })} onRemove={() => change({ replies: parts.replies.filter((item) => item.id !== reply.id) })} />)}
          {parts.replies.length < LIMIT.replyCount && <Button size="s" icon={Plus} onClick={addReply}>{t.addReply}</Button>}
        </section>
      ) : (
        <section className="stack stack--tight"><h3>{t.buttons}</h3>
          {!parts.buttons.length && <p className="field__hint">{t.buttonsHint}</p>}
          <ButtonsEditor form={form} buttons={parts.buttons} onChange={(buttons, key) => change({ buttons }, key)} />
          <div className="row">
            {parts.buttons.length < (first ? 1 : LIMIT.buttonCount) && <Button size="s" icon={Plus} onClick={addButton}>{t.addButton}</Button>}
            {!first && !parts.buttons.length && <Button size="s" variant="ghost" icon={ReplyIcon} onClick={addReply}>{t.orReplies}</Button>}
          </div>
        </section>
      )}
    </>}
    {first && !plainNext && <section className="extra">
      <Switch checked={isPublicReply(spec.nodes[step.next ?? ''])} label={<span className="switch-text"><b>{t.alsoReply}</b><small>{t.alsoReplyHint}</small></span>}
        onChange={(on) => on ? form.grow('next', 'public') : edit((current) => { const now = current.nodes[id]; if (now?.type !== 'message' || !now.next) return current; const { [now.next]: _, ...nodes } = current.nodes; return { ...current, nodes: { ...nodes, [id]: { ...now, next: '' } } } })} />
      <MessageSquareReply size={18} aria-hidden />
    </section>}
    {plainNext && <StepSelect label={t.afterwards} form={form} value={step.next ?? ''} onChange={(target) => form.lead('next', target)} />}
    {!first && <details className="extras"><summary>{t.more}<ChevronDown size={15} aria-hidden /></summary>
      <Field label={t.who}>{(props) => (
        <Select {...props} value={step.when?.source ?? ''} onChange={(event) => { const source = event.target.value as '' | 'comment' | 'dm'; set((current) => { if (current.type !== 'message') return current; const { when: _, ...rest } = current; return source ? { ...rest, when: { source } } : rest }) }}>
          <option value="">{t.whoAll}</option><option value="comment">{t.whoComment}</option><option value="dm">{t.whoDm}</option>
        </Select>)}</Field></details>}
  </>
}

function moved<Item>(list: Item[], index: number, by: number): Item[] {
  const next = [...list]
  const [item] = next.splice(index, 1)
  next.splice(index + by, 0, item)
  return next
}

function PictureField({ value, onChange, onRemove }: { value: string; onChange: (next: string) => void; onRemove: () => void }) {
  const t = useMessages(M)
  return <div className="picture"><Field label={t.pictureUrl} hint={t.linkHint} error={value && !goodUrl(value) ? t.pImage : null}>{(props) => <Input {...props} value={value} placeholder="https://" inputMode="url" onChange={(event) => onChange(event.target.value.trim())} />}</Field>
    <IconButton label={t.removePicture} icon={X} size="s" onClick={onRemove} /></div>
}

function Order({ index, count, onMove, onRemove }: { index: number; count: number; onMove: (by: number) => void; onRemove: () => void }) {
  const t = useMessages(M)
  return <span className="order">
    {count > 1 && <><IconButton label={t.up} icon={ArrowUp} size="s" disabled={index === 0} onClick={() => onMove(-1)} /><IconButton label={t.down} icon={ArrowDown} size="s" disabled={index === count - 1} onClick={() => onMove(1)} /></>}
    <IconButton label={t.removeButton} icon={X} size="s" onClick={onRemove} />
  </span>
}
const over = (title: string) => letters(title.trim()) > LIMIT.title

export function NoProducts() {
  const t = useMessages(M)
  return <Notice action={<a className="btn btn--secondary btn--s" href={href('settings', 'payments')}>{t.toProducts}</a>}>{t.noProducts}</Notice>
}

function LinkTarget({ button, set }: { button: Extract<FlowButton, { type: 'url' }>; set: (next: FlowButton, key?: string) => void }) {
  const t = useMessages(M)
  const { products } = useRegistry().names
  const { id, type, title } = button
  return <>
    <Segmented label={t.linkTo} value={button.product === undefined ? 'url' : 'product'} options={[{ value: 'url', label: t.toAddress }, { value: 'product', label: t.toPayment }]}
      onChange={(next) => next === 'url' ? button.product !== undefined && set({ id, type, title, url: '' }) : button.product === undefined && set({ id, type, title, product: products.length === 1 ? products[0].key : '' })} />
    {button.product === undefined
      ? <Field label={t.link} hint={button.url ? undefined : t.linkHint} error={button.url && !goodUrl(button.url) ? t.pButtonUrl : null}>{(props) => <Input {...props} icon={ExternalLink} value={button.url} placeholder="https://" inputMode="url" onChange={(event) => set({ ...button, url: event.target.value.trim() }, 'url')} />}</Field>
      : products.length > 0 ? <div className="link-choice"><Combo label={t.product} value={button.product} options={products.map(({ key, name }) => ({ value: key, label: name }))} placeholder={t.chooseProduct} onChange={(product) => set({ id, type, title, product })} />
        <p className="field__hint">{t.productHint}</p><DigitalGoods /></div> : <NoProducts />}
  </>
}

function ButtonsEditor({ form, buttons, onChange }: { form: FormProps; buttons: FlowButton[]; onChange: (next: FlowButton[], key?: string) => void }) {
  const t = useMessages(M)
  const set = (next: FlowButton, key?: string) => onChange(buttons.map((item) => item.id === next.id ? next : item), key && `${next.id}:${key}`)
  return <>{buttons.map((button, index) => (
    <div className="item" key={button.id}>
      <div className="item__head">
        <Field label={t.title} error={over(button.title) ? t.pButtonLong : null}>{(props) => <Input {...props} value={button.title} autoFocus={!button.title} onChange={(event) => set({ ...button, title: event.target.value }, 'title')} />}</Field>
        <Order index={index} count={buttons.length} onMove={(by) => onChange(moved(buttons, index, by))} onRemove={() => onChange(buttons.filter((item) => item.id !== button.id))} />
      </div>
      {!(form.first && button.type === 'postback') && <Segmented label={t.leads} value={button.type} options={[{ value: 'postback', label: t.toStep }, { value: 'url', label: t.toLink }]}
        onChange={(type) => type !== button.type && set(type === 'url' ? { id: button.id, type, title: button.title, url: '' } : { id: button.id, type, title: button.title, next: '' })} />}
      {button.type === 'url'
        ? <LinkTarget button={button} set={set} />
        : <StepSelect label={t.toStep} hideLabel={!form.first} form={form} value={button.next} onChange={(target) => form.lead(`press:${button.id}`, target)} />}
    </div>))}</>
}

function ReplyEditor({ form, reply, index, count, onChange, onMove, onRemove }: { form: FormProps; reply: QuickReply; index: number; count: number; onChange: (next: QuickReply, key?: string) => void; onMove: (by: number) => void; onRemove: () => void }) {
  const t = useMessages(M)
  return <div className="item">
    <div className="item__head"><Field label={t.title} error={over(reply.title) ? t.pButtonLong : null}>{(props) => <Input {...props} value={reply.title} autoFocus={!reply.title} onChange={(event) => onChange({ ...reply, title: event.target.value }, `${reply.id}:title`)} />}</Field>
      <Order index={index} count={count} onMove={onMove} onRemove={onRemove} /></div>
    <StepSelect label={t.toStep} form={form} value={reply.next} onChange={(target) => form.lead(`press:${reply.id}`, target)} />
  </div>
}

function CardsEditor({ form, cards, onChange }: { form: FormProps; cards: Card[]; onChange: (next: Card[], key?: string) => void }) {
  const t = useMessages(M)
  const set = (index: number, change: Partial<Card>, key?: string) => onChange(cards.map((card, at) => {
    if (at !== index) return card
    const next = { ...card, ...change }
    if (!next.subtitle) delete next.subtitle
    if (next.image_url === undefined) delete next.image_url
    if (!next.buttons?.length) delete next.buttons
    return next
  }), key && `card${index}:${key}`)
  return <div className="stack">
    {cards.map((card, index) => (
      <section className="item" key={index}>
        <div className="item__title"><h3>{t.card(index + 1)}</h3>{cards.length > 1 && <Order index={index} count={cards.length} onMove={(by) => onChange(moved(cards, index, by))} onRemove={() => onChange(cards.filter((_, at) => at !== index))} />}</div>
        <Field label={t.cardTitle}>{(props) => <Input {...props} value={card.title} maxLength={LIMIT.card} onChange={(event) => set(index, { title: event.target.value }, 'title')} />}</Field>
        <Field label={t.cardSubtitle}>{(props) => <Input {...props} value={card.subtitle ?? ''} maxLength={LIMIT.card} onChange={(event) => set(index, { subtitle: event.target.value }, 'subtitle')} />}</Field>
        {card.image_url === undefined ? <Button variant="ghost" size="s" icon={ImagePlus} className="self-start" onClick={() => set(index, { image_url: '' })}>{t.addPicture}</Button>
          : <PictureField value={card.image_url} onChange={(image_url) => set(index, { image_url }, 'image')} onRemove={() => set(index, { image_url: undefined })} />}
        <ButtonsEditor form={form} buttons={card.buttons ?? []} onChange={(buttons, key) => set(index, { buttons }, key)} />
        {(card.buttons?.length ?? 0) < LIMIT.buttonCount && <Button size="s" icon={Plus} onClick={() => set(index, { buttons: [...card.buttons ?? [], { id: freshId('b'), type: 'postback', title: '', next: '' }] })}>{t.addButton}</Button>}
      </section>))}
    {cards.length < LIMIT.cardCount && <Button icon={Plus} onClick={() => onChange([...cards, { title: '' }])}>{t.addCard}</Button>}
  </div>
}

export function QuestionForm(form: FormProps & { step: StepOf<'question'> }) {
  const { step, fresh } = form
  const set = (change: Partial<StepOf<'question'>>, key?: string) => form.set((current) => {
    if (current.type !== 'question') return current
    const next = { ...current, ...change }
    if (!next.retry_text) delete next.retry_text
    return next
  }, key)
  const t = useMessages(M)
  const { names, describe, createField } = useRegistry()
  const variables = useVariables()
  const box = useRef<HTMLDivElement>(null)
  const [kind, setKind] = useState<'text' | 'number' | 'bool' | 'date' | 'enum'>('text')
  useFocusOnNew(fresh, box)
  const places: Option[] = [{ value: 'contact.email', label: t.toEmail }, { value: 'contact.first_name', label: t.toName }, ...names.fields.map((field) => ({ value: `field.${field.key}`, label: field.name }))]
  const more = (children: ReactNode) => <details className="extras"><summary>{t.more}<ChevronDown size={15} aria-hidden /></summary><div className="form">{children}</div></details>
  return <>
    <RichText label={t.question} value={step.text} onChange={(text) => set({ text }, 'text')} variables={variables} name={describe.variable} placeholder={t.emptyQuestion} focusRef={box} note={<Counter left={LIMIT.bytes - new TextEncoder().encode(step.text).length} hint={t.bytesHint} />} />
    <Field label={t.answerKind}>{(props) => (
      <Select {...props} value={step.format} onChange={(event) => set({ format: event.target.value as typeof step.format })}><option value="text">{t.fText}</option><option value="email">{t.fEmail}</option><option value="phone">{t.fPhone}</option><option value="number">{t.fNumber}</option></Select>)}</Field>
    <Combo label={t.saveTo} value={step.save_to} options={places} onChange={(save_to) => set({ save_to })} onCreate={async (name) => `field.${await createField(name, kind)}`} createExtra={<FieldKind value={kind} onChange={setKind} />} />
    <StepSelect label={t.afterwards} form={form} value={step.next} onChange={(target) => form.lead('next', target)} />
    <p className="field__hint">{t.noAnswerHint}</p>
    {more(<>
      <RichText label={t.retry} value={step.retry_text ?? ''} onChange={(retry_text) => set({ retry_text }, 'retry')} variables={variables} name={describe.variable} placeholder={t.retryPlaceholder} compact />
      <Field label={t.tries}>{({ id }) => <NumberInput id={id} min={0} max={5} value={step.max_retries ?? 2} onChange={(max_retries) => set({ max_retries }, 'tries')} />}</Field>
      <Duration label={t.waitFor} min={60} max={86400} value={step.timeout_s ?? 82800} onChange={(timeout_s) => set({ timeout_s }, 'timeout')} />
    </>)}
  </>
}
