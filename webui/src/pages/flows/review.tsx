/** What a person reads before publishing a draft. The button publishes exactly the revision that is shown. */
import { useEffect, useMemo, useReducer, useRef, type ReactNode } from 'react'
import { CircleAlert, ExternalLink, Info, TriangleAlert } from 'lucide-react'
import { ApiError, call, request } from '../../client'
import { messages, useCommon, useFormat, useLang, useMessages } from '../../i18n'
import { useErrorText, useResource } from '../../lib/data'
import { useRole } from '../../lib/role'
import type { ErrorDetail, Finding, Flow, FlowIssue, FlowReview, FlowSpec, Trigger, Version } from '../../types'
import { Badge, Button, Dialog, Notice, Skeleton, useFeedback } from '../../ui'
import { serverProblems, triggerProblem } from './checks'
import { useHeldEscape } from '../../ui/hooks'
import { useDescriber } from './describe'
import { useRegistry } from './registry'
import { R, reviewModel, type Card, type Part, type Row } from './reviewmodel'
import { linkButtons } from './spec'
import { M, type T } from './text'

export const W = messages({
  en: {
    waiting: 'Waiting for review', waitingFilter: 'Waiting for review', all: 'All', preparedBy: (name: string) => `Prepared by ${name}`, see: 'See changes',
    ribbon: (name: string) => `${name} prepared changes. Read them before publishing.`,
    moved: 'The draft was changed meanwhile, so nothing was published. It is loaded again now.',
    title: 'Review before publishing', failed: 'The changes did not load.', newFlow: 'New flow', isNew: 'It has never been published. Below is everything that will start working.',
    isStopped: 'The flow is stopped now. Below is everything that will start working.', isLive: (n: number) => `Version ${n} is live now. Below is everything that will change.`,
    lookOnly: 'This key can only look. Somebody who may change flows publishes them.',
    movedHere: 'Nothing was published: the draft was changed while you were reading it. This is the new version, read it again.',
    notPublished: 'Nothing was published, because the draft was changed while you were reading it.',
    unsettled: 'The flow kept changing while it was being loaded, so there is nothing to show yet.',
    same: 'The draft is the same as the published version.', layout: 'Only the places of the cards on the canvas changed. People get the same as before.',
    hidden: 'The draft differs from the published version in a part that your key does not show, for example in the data of a request.',
    unfinished: 'The flow is not finished, so it cannot be published yet. What is missing is listed at the bottom.', refused: 'The server did not publish the flow.',
    taken: (word: string, by: string) => `The word “${word}” is already answered by the code word ${by}. That code word will keep answering instead of this flow.`,
    short: 'In short', wordsAdded: 'New code words', wordsRemoved: 'Removed code words', linksAdded: 'New links', linksRemoved: 'Removed links', hosts: 'Data goes to',
    actions: 'What new steps do to people', nothingShort: 'No words or links are added or removed, and there are no new actions.',
    triggers: 'What starts the flow', steps: 'Steps', rest: 'Everything else', added: 'Added', removed: 'Removed', changed: 'Changed', was: 'Now', will: 'After publishing', nothing: 'nothing',
    findings: 'What the check found', clean: 'The check found nothing to fix.', checkFailed: 'The check did not run, so there are no hints here.',
    publish: 'Publish this version', editor: 'Open in the editor', realHost: (host: string) => `the real address is ${host}`,
  },
  ru: {
    waiting: 'Ждёт проверки', waitingFilter: 'Ждут проверки', all: 'Все', preparedBy: (name: string) => `Черновик от ${name}`, see: 'Посмотреть изменения',
    ribbon: (name: string) => `Изменения от ${name} ждут проверки. Посмотрите их перед публикацией.`,
    moved: 'Пока вы работали, черновик изменили, поэтому ничего не опубликовано. Сейчас загружена новая версия.',
    title: 'Проверка перед публикацией', failed: 'Не получилось загрузить изменения.', newFlow: 'Новый сценарий', isNew: 'Его ещё не публиковали. Ниже всё, что начнёт работать.',
    isStopped: 'Сейчас сценарий остановлен. Ниже всё, что начнёт работать.', isLive: (n: number) => `Сейчас работает версия ${n}. Ниже всё, что изменится.`,
    lookOnly: 'С этим ключом можно только смотреть. Публикует тот, кто может менять сценарии.',
    movedHere: 'Ничего не опубликовано, потому что пока вы читали, черновик изменили. Это уже новая версия, посмотрите её ещё раз.',
    notPublished: 'Ничего не опубликовано, потому что пока вы читали, черновик изменили.',
    unsettled: 'Пока изменения загружались, сценарий всё время менялся, поэтому показывать пока нечего.',
    same: 'Черновик не отличается от опубликованной версии.', layout: 'Изменилось только расположение карточек на схеме. Люди получат то же самое, что и раньше.',
    hidden: 'Черновик отличается от опубликованной версии в той части, которую ваш ключ не показывает, например в данных запроса.',
    unfinished: 'Сценарий ещё не доделан, поэтому опубликовать его пока нельзя. Чего не хватает, написано внизу.', refused: 'Сервер не стал публиковать сценарий.',
    taken: (word: string, by: string) => `На слово «${word}» уже отвечает кодовое слово ${by}. Оно и дальше будет отвечать вместо этого сценария.`,
    short: 'Коротко', wordsAdded: 'Новые кодовые слова', wordsRemoved: 'Убранные кодовые слова', linksAdded: 'Новые ссылки', linksRemoved: 'Убранные ссылки', hosts: 'Данные уходят на сайты',
    actions: 'Что новые шаги делают с людьми', nothingShort: 'Слова и ссылки не добавляются и не убираются, новых действий тоже нет.',
    triggers: 'Что запускает сценарий', steps: 'Шаги', rest: 'Остальное', added: 'Добавлено', removed: 'Убрано', changed: 'Изменено', was: 'Сейчас', will: 'После публикации', nothing: 'ничего',
    findings: 'Что нашла проверка', clean: 'Проверка не нашла, что поправить.', checkFailed: 'Проверить не получилось, поэтому подсказок здесь нет.',
    publish: 'Опубликовать эту версию', editor: 'Открыть в редакторе', realHost: (host: string) => `настоящий адрес: ${host}`,
  },
})

/** The flow changed during every try, so there is nothing of one piece to show. */
export class Unsettled extends Error {}

/** Publishing and stopping leave the revision of the draft as it was, so what is live and who waits are compared too. */
const sameAsReviewed = (review: FlowReview, flow: Flow) => flow.revision === review.revision
  && (flow.active_version ?? null) === (review.live_version ?? null)
  && flow.agent?.name === review.agent?.name && flow.agent?.at === review.agent?.at

export interface Asks { review: () => Promise<FlowReview>; flow: () => Promise<Flow>; check: (revision: string) => Promise<Finding[]> }

/** The review, the flow (its unchanged steps name where lines lead) and the findings, all of one draft. The check is asked
 *  about the revision of the review and the flow is read before and after it. What does not match is read again and never
 *  shown mixed. */
export async function loadReview(ask: Asks) {
  for (let turn = 0; turn < 3; turn++) {
    const [review, before] = await Promise.all([ask.review(), ask.flow()])
    if (before.revision !== review.revision) continue
    let findings: Finding[] | null = null
    try { findings = await ask.check(review.revision) } catch (error) { if (error instanceof ApiError && error.status === 409) continue }
    const flow = await ask.flow()
    if (sameAsReviewed(review, flow)) return { review, flow, findings }
  }
  throw new Unsettled()
}

export function load(id: string, lang: string, signal: AbortSignal) {
  const path = `/flows/${encodeURIComponent(id)}`
  return loadReview({
    review: () => call<FlowReview>(`${path}/review`, { signal }),
    flow: () => call<Flow>(path, { signal }),
    check: (revision) => call<Finding[]>(`${path}/check`, { query: { lang }, headers: { 'If-Match': revision }, signal }),
  })
}

/** A finding of the panel itself names its trigger, so that it can be told in words. */
type Listed = Finding & { trigger?: Trigger }

/** What the editor would not publish in the triggers of this draft. The server accepts an empty list of words or of posts,
 *  and it then means everybody. What the server names itself is not said twice. */
function triggerFindings(triggers: unknown, issues: FlowIssue[], t: T): Listed[] {
  if (!Array.isArray(triggers)) return []
  return triggers.flatMap((trigger: Trigger, at): Listed[] => {
    let problem: ReturnType<typeof triggerProblem> = null
    try { problem = triggerProblem(trigger, t) } catch { /* a broken trigger of an older release, which the server names */ }
    if (!problem || (problem.level === 'run' && issues.some(({ path }) => `${path}/`.startsWith(`/triggers/${at}/`)))) return []
    return [{ level: 'error', rule: 'trigger', text: problem.text, trigger }]
  })
}

/** Whether publishing is off and what is listed about the draft. The flow names its blocking issues itself, so they are
 *  known also when the check does not answer. */
export function readiness(flow: Pick<Flow, 'issues'> & { draft?: FlowSpec }, findings: Finding[] | null, t: T) {
  const missing = flow.issues?.filter((issue) => issue.blocking) ?? []
  const errors = !!findings?.some((finding) => finding.level === 'error')
  const listed: Listed[] = findings?.filter((finding) => finding.rule !== 'taken_word') ?? []
  if (!errors) listed.unshift(...missing.map(({ path, message }): Finding => ({ level: 'error', rule: 'unfinished', text: `${path}: ${message}` })))
  const open = triggerFindings(flow.draft?.triggers, missing, t)
  listed.unshift(...open)
  return { unfinished: errors || missing.length > 0 || open.length > 0, listed }
}

/** What became of pressing "Publish". `round` numbers the loads: a new one starts with nothing of the old on the screen. */
export interface Sending { round: number; busy: boolean; moved: boolean; refused: ErrorDetail[] | null; failure: unknown }
export const IDLE: Sending = { round: 0, busy: false, moved: false, refused: null, failure: undefined }

export function sending(state: Sending, step: 'send' | 'sent' | 'again' | { error: unknown }): Sending {
  if (step === 'send') return { ...IDLE, round: state.round, busy: true }
  if (step === 'sent') return { ...state, busy: false }
  if (step === 'again') return { ...state, round: state.round + 1, failure: undefined }
  const { error } = step
  if (error instanceof ApiError && error.status === 409) return { ...state, busy: false, moved: true, round: state.round + 1 }
  if (error instanceof ApiError && error.status === 422) return { ...state, busy: false, refused: error.details }
  return { ...state, busy: false, failure: error }
}

/** The window around the comparison. While publishing runs it cannot be closed or left, because the late answer would
 *  act on whatever is open by then. A failure is told inside: a toast lies under a modal window. No hooks here. */
export function Frame({ labels, busy, ready, canEdit, failure, onClose, onEdit, onPublish, children }: {
  labels: { title: string; close: string; editor: string; publish: string }; busy: boolean; ready: boolean; canEdit: boolean
  failure: string | null; onClose: () => void; onEdit: () => void; onPublish: () => void; children: ReactNode
}) {
  const leave = (go: () => void) => () => { if (!busy) go() }
  return (
    <Dialog open wide onClose={leave(onClose)} title={labels.title} footer={<>
      <Button variant="ghost" disabled={busy} onClick={leave(onClose)}>{labels.close}</Button>
      <Button disabled={busy} onClick={leave(onEdit)}>{labels.editor}</Button>
      {canEdit && <Button variant="primary" busy={busy} disabled={!ready} onClick={onPublish}>{labels.publish}</Button>}
    </>}>
      {children}
      {failure !== null && <Notice tone="danger">{failure}</Notice>}
    </Dialog>
  )
}

export function ReviewDialog({ id, onClose, onPublished, onEdit }: {
  id: string; onClose: () => void; onPublished: (version: Version) => void; onEdit: () => void
}) {
  const t = useMessages(W)
  const flows = useMessages(M)
  const common = useCommon()
  const format = useFormat()
  const { lang } = useLang()
  const { canEdit } = useRole()
  const { toast } = useFeedback()
  const errorText = useErrorText()
  const [sent, send] = useReducer(sending, IDLE)
  const { busy, moved, refused, failure } = sent
  const data = useResource(`review:${id}:${lang}:${sent.round}`, (signal) => load(id, lang, signal))
  const top = useRef<HTMLDivElement>(null)
  const state = data.data && readiness(data.data.flow, data.data.findings, flows)
  useHeldEscape(busy)

  const publish = async () => {
    if (!data.data) return
    send('send')
    try {
      const version = await request<Version>('POST', `/flows/${encodeURIComponent(id)}/publish`, { headers: { 'If-Match': data.data.review.revision } })
      send('sent')
      toast(flows.isLive)
      onPublished(version)
    } catch (error) { send({ error }) }
  }

  // After the render, from the very top: scrolled any further, the browser keeps the old lines in place and hides the notice.
  useEffect(() => { if (moved || refused) top.current?.parentElement?.scrollTo(0, 0) }, [moved, refused, data.data])
  // A failure stands at the very end, right above the buttons.
  useEffect(() => { if (failure !== undefined) top.current?.parentElement?.scrollTo(0, top.current.parentElement.scrollHeight) }, [failure])

  return (
    <Frame labels={{ title: t.title, close: common.close, editor: t.editor, publish: t.publish }} busy={busy} canEdit={canEdit}
      ready={!!state && !state.unfinished} failure={failure === undefined ? null : errorText(failure)}
      onClose={onClose} onEdit={onEdit} onPublish={() => void publish()}>
      <div className="review" ref={top} aria-busy={data.loading}>
        {moved && <Notice tone="warn">{data.data ? t.movedHere : t.notPublished}</Notice>}
        {refused && <Notice tone="danger">{t.refused}{data.data && refused.map((issue) => <p key={issue.path + issue.message}><Issue draft={data.data!.flow.draft} {...issue} /></p>)}</Notice>}
        {data.error !== undefined && <Notice tone="danger" action={<Button size="s" onClick={() => send('again')}>{common.retry}</Button>}>
          {data.error instanceof Unsettled ? t.unsettled : <>{t.failed} {errorText(data.error)}</>}</Notice>}
        {data.data && state ? <Changes {...data.data} {...state} when={format.dateTime} />
          : data.error === undefined && <><Skeleton height={22} width="60%" /><Skeleton height={90} /><Skeleton height={140} /></>}
        {!canEdit && <p className="faint">{t.lookOnly}</p>}
      </div>
    </Frame>
  )
}

export function Changes({ review, flow, findings, listed, unfinished, when }: Awaited<ReturnType<typeof load>> & ReturnType<typeof readiness> & { when: (at: number) => string }) {
  const t = useMessages(W)
  const stopped = flow.status === 'stopped'
  const words = useMessages(R)
  const { names } = useRegistry()
  const known = useMemo(() => {
    let links: { key: string; name: string }[] = []
    try { links = linkButtons(flow.draft).map(({ key, title }) => ({ key, name: title || '…' })) } catch { /* a broken draft names no buttons */ }
    return { ...names, links }
  }, [names, flow])
  const describe = useDescriber(known)
  const model = useMemo(() => reviewModel(review, flow.draft, describe, words, known.products), [review, flow, describe, words, known])
  const fresh = review.live_version === null
  const quiet = !model.triggers.length && !model.steps.length && !model.settings.length
  const { summary } = review
  const chips = (items: string[]) => <div className="review__chips">{items.map((word) => <span key={word} className="chip">{word}</span>)}</div>
  const addresses = (items: string[]) => <ul>{items.map((url) => <li key={url}><Address url={url} /></li>)}</ul>
  const plain = (items: string[]) => <ul>{items.map((item) => <li key={item}>{item}</li>)}</ul>
  const short = ([
    [t.wordsAdded, summary.words_added, chips], [t.wordsRemoved, summary.words_removed, chips], [t.linksAdded, summary.links_added, addresses],
    [t.linksRemoved, summary.links_removed, addresses], [t.hosts, summary.request_hosts, plain], [t.actions, model.actions, plain]] as const).filter(([, items]) => items.length)
  return <>
    <header className="review__head">
      <h3>{flow.name.trim() || '…'}{fresh && !stopped && <Badge tone="info">{t.newFlow}</Badge>}</h3>
      {review.agent && <p className="muted">{t.preparedBy(review.agent.name)}, {when(review.agent.at)}</p>}
      <p className="muted">{!fresh ? t.isLive(review.live_version!) : stopped ? t.isStopped : t.isNew}</p>
    </header>
    {unfinished && <Notice tone="danger">{t.unfinished}</Notice>}
    {review.taken_words.map(({ word, by }) => <Notice key={word} tone="warn">{t.taken(word, by)}</Notice>)}
    {review.hidden_changes && <Notice tone="warn">{t.hidden}</Notice>}
    {review.same ? <Notice>{t.same}</Notice> : quiet && !review.hidden_changes && <Notice>{t.layout}</Notice>}
    <section className="review__short">
      <h4>{t.short}</h4>
      {short.length ? <dl>{short.map(([label, items, show]) => <div key={label}><dt>{label}</dt><dd>{show(items)}</dd></div>)}</dl> : <p className="muted">{t.nothingShort}</p>}
    </section>
    <Cards title={t.triggers} cards={model.triggers} />
    <Cards title={t.steps} cards={model.steps} />
    {model.settings.length > 0 && <section><h4>{t.rest}</h4><div className="review__card"><Rows rows={model.settings} both={!fresh} /></div></section>}
    <section>
      <h4>{t.findings}</h4>
      {listed.length > 0 && <ul className="review__findings">{listed.map((finding, at) => {
        const Icon = finding.level === 'error' ? CircleAlert : finding.level === 'warn' ? TriangleAlert : Info
        return <li key={at} data-level={finding.level}><Icon size={16} aria-hidden /><span>{finding.trigger ? <><b>{describe.trigger(finding.trigger).name}</b><br />{finding.text}</>
          : finding.rule !== 'unfinished' ? finding.text : <Issue draft={flow.draft} path={finding.text.slice(0, finding.text.indexOf(': '))}
            message={finding.text.slice(finding.text.indexOf(': ') + 2)} />}</span></li>
      })}</ul>}
      {!findings ? <p className="muted">{t.checkFailed}</p> : !listed.length && <p className="muted">{t.clean}</p>}
    </section>
  </>
}

/** What the editor's table has no sentence for. In the editor its own checks of the screen speak first there. */
const I = messages({
  en: {
    noLine: 'A line from this step does not lead anywhere yet. Connect it to a step.',
    tooLong: 'The text of this step is too long.',
    short: (most: string) => `The text on a button or a card has to have from 1 to ${most} characters.`,
    unseen: 'The flow is not finished in a part that your key does not show.',
  },
  ru: {
    noLine: 'Линия от этого шага пока никуда не ведёт. Соедините её с шагом.', tooLong: 'Текст этого шага слишком длинный.',
    short: (most: string) => `Текст на кнопке или карточке должен быть длиной от 1 до ${most} знаков.`,
    unseen: 'Сценарий не доделан в той части, которую ваш ключ не показывает.',
  },
})

/** One thing the server finds wrong: the step or trigger in words, then the sentence the editor would say. A message
 *  the panel does not know is shown as it is, after the path when the place has no words. */
export function Issue({ draft, path, message }: ErrorDetail & { draft: FlowSpec }) {
  const t = useMessages(I)
  const editor = useMessages(M)
  const { describe } = useRegistry()
  const nodes = draft.nodes ?? {}
  const triggers = Array.isArray(draft.triggers) ? draft.triggers : []
  const [, part, key = ''] = path.split('/')
  let place = ''
  try {
    if (part === 'nodes' && Object.hasOwn(nodes, key)) place = describe.step(nodes[key])
    if (part === 'triggers' && triggers[Number(key)]) place = describe.trigger(triggers[Number(key)]).name
  } catch { /* a broken step or trigger has no words, so the path stands for it */ }
  const short = /^(?:button title|card (?:title|subtitle)): 1-(\d+) /.exec(message)
  let text = /^required reference|^missing field '(next|else|target|booked)'|^else must be/.test(message) ? t.noLine
    : /^text is (over )?\d+/.test(message) ? t.tooLong : short ? t.short(short[1])
      : message.startsWith('the flow is not finished in a part') ? t.unseen
        : serverProblems([{ path, message }], { ...draft, nodes, triggers }, [], editor)[0].text
  if (text === editor.pOther || text === editor.pOtherFlow) {
    text = message
    place ||= path
  }
  return <>{place && <><b>{place}</b><br /></>}{text}</>
}

function Cards({ title, cards }: { title: string; cards: Card[] }) {
  const t = useMessages(W)
  if (!cards.length) return null
  return (
    <section>
      <h4>{title}</h4>
      {cards.map((card) => (
        <article key={card.id} className="review__card" data-change={card.change}>
          <header><Badge tone={card.change === 'added' ? 'ok' : card.change === 'removed' ? 'danger' : 'info'}>{t[card.change]}</Badge><b>{card.title}</b></header>
          <Rows rows={card.rows} both={card.change === 'changed'} />
        </article>))}
    </section>
  )
}

function Rows({ rows, both }: { rows: Row[]; both: boolean }) {
  const t = useMessages(W)
  const value = (parts: Part[] | undefined) => parts ? <Parts parts={parts} /> : <span className="faint">{t.nothing}</span>
  return rows.map((row, at) => (
    <div key={at} className="review__row" data-raw={row.raw || undefined}>
      <p className="review__label">{row.label}</p>
      {both ? <div className="review__sides">
        <div data-side="was"><small>{t.was}</small><div className="review__value">{value(row.before)}</div></div>
        <div data-side="will"><small>{t.will}</small><div className="review__value">{value(row.after)}</div></div>
      </div> : <div className="review__value">{value(row.after ?? row.before)}</div>}
    </div>
  ))
}

const Parts = ({ parts }: { parts: Part[] }) => parts.map((part, at) => typeof part === 'string' ? <span key={at}>{part}</span>
  : 'url' in part ? <Address key={at} url={part.url} /> : 'chip' in part ? <span key={at} className="chip">{part.chip}</span> : <span key={at} className="var">{part.name}</span>)

/** The full address. Only a web address can be opened, and one with letters that imitate others shows what it really is. */
function Address({ url }: { url: string }) {
  const t = useMessages(W)
  if (!/^https?:\/\//i.test(url)) return <span>{url}</span>
  let host = ''
  try { host = new URL(url).hostname } catch { /* shown as it is written */ }
  return <>
    <a className="review__link" href={url} target="_blank" rel="noreferrer noopener">{url}<ExternalLink size={13} aria-hidden /></a>
    {host.includes('xn--') && !url.includes(host) && <span className="faint"> ({t.realHost(host)})</span>}
  </>
}
