/** A draft next to the published word, and the decision about it. What is on the screen is what gets published. */
import { useRef, useState, type ReactNode } from 'react'
import { MessageSquareQuote, Minus, Pencil, Plus } from 'lucide-react'
import { ApiError, request } from '../../client'
import { messages, useCommon, useMessages } from '../../i18n'
import { useErrorText } from '../../lib/data'
import { useRole } from '../../lib/role'
import { go, href } from '../../lib/router'
import type { ErrorDetail, Word, WordSpec } from '../../types'
import { Badge, Button, Empty, Notice, useFeedback } from '../../ui'
import { diffSpecs, linkChanges, path, type Change, type Chip, type Value } from './model'
import { BackLink, Bar, dropSent, loadWord, M as PARTS, Sample, useDiscard, useFieldName, useIssueText, useSwitchState, useWord, Waiting } from './parts'

const M = messages({
  en: {
    title: (word: string) => `Check the draft of “${word}”`, newTitle: (word: string) => `Check the new word “${word}”`,
    intro: 'Only what is different is shown. Nothing changes for people until you publish.', newIntro: 'This word is not published yet. Below is everything people will get.',
    readIntro: 'Only what is different is shown.', publish: 'Publish', published: 'Published. People get the new version now.',
    offIntro: 'Only what is different is shown. This word is switched off, so nobody receives anything until it is switched on.',
    publishedOff: 'The new version is saved. This word is switched off, so nobody receives it until it is switched on.',
    unsure: 'The answer did not arrive, so we do not know yet whether it was published.', checkAgain: 'Check again', notPublished: 'It was not published. You can try again.',
    moved: 'It changed while you were reading, so nothing was published. Here is how it looks now.',
    movedSince: 'The word has changed since then. Here is how it looks now, please read it again.',
    outdated: 'The published word changed after this draft was started, so the draft cannot be published. Discard it and start from the published word.',
    issues: 'This draft cannot be published yet:', blocked: 'Fix what is listed above to publish.', blockedOld: 'This draft is out of date.', ready: 'Read it through, then publish.',
    none: 'There is no draft to check', noneText: 'It may have been published or discarded already.', open: 'Open the word',
    links: 'Links', added: 'New link', removed: 'Removed link', sameLinks: 'The links stay the same.', noLinks: 'There are no links.',
    same: 'The draft does not differ from the published word.', now: 'Now', after: 'In the draft', absent: 'Nothing', strict: 'Strict anti-spam rules', relaxed: 'Relaxed rules',
    wordAdded: 'added', wordRemoved: 'removed', main: 'main',
  },
  ru: {
    title: (word: string) => `Проверьте черновик слова «${word}»`, newTitle: (word: string) => `Проверьте новое слово «${word}»`,
    intro: 'Показано только то, что отличается. Для людей ничего не изменится, пока вы не опубликуете.', newIntro: 'Это слово ещё не опубликовано. Ниже показано всё, что будут получать люди.',
    readIntro: 'Показано только то, что отличается.', publish: 'Опубликовать', published: 'Опубликовано. Люди уже получают новый вариант.',
    offIntro: 'Показано только то, что отличается. Это слово выключено, поэтому никто ничего не получит, пока его не включат.',
    publishedOff: 'Новый вариант сохранён. Слово выключено, поэтому никто не получит его, пока его не включат.',
    unsure: 'Ответ не пришёл, поэтому мы пока не знаем, опубликовано ли.', checkAgain: 'Проверить ещё раз', notPublished: 'Опубликовать не получилось. Можно попробовать ещё раз.',
    moved: 'Пока вы читали, слово изменилось, поэтому ничего не опубликовано. Вот как оно выглядит сейчас.',
    movedSince: 'С тех пор слово изменили. Вот как оно выглядит сейчас, проверьте его ещё раз.',
    outdated: 'Опубликованное слово изменилось уже после того, как начали этот черновик, поэтому опубликовать его нельзя. Удалите черновик и начните с опубликованного слова.',
    issues: 'Этот черновик пока нельзя опубликовать:', blocked: 'Чтобы опубликовать, исправьте то, что перечислено выше.', blockedOld: 'Этот черновик устарел.', ready: 'Прочитайте и опубликуйте.',
    none: 'Черновика для проверки нет', noneText: 'Возможно, его уже опубликовали или удалили.', open: 'Открыть слово',
    links: 'Ссылки', added: 'Новая ссылка', removed: 'Убранная ссылка', sameLinks: 'Ссылки остаются прежними.', noLinks: 'Ссылок нет.',
    same: 'Черновик не отличается от опубликованного слова.', now: 'Сейчас', after: 'В черновике', absent: 'Ничего', strict: 'Строгие правила против спама', relaxed: 'Мягкие правила',
    wordAdded: 'добавлено', wordRemoved: 'убрано', main: 'главное',
  },
})

export function Review({ id }: { id: string }) {
  const item = useWord(id)
  const t = useMessages(M)
  const parts = useMessages(PARTS)
  const common = useCommon()
  const errorText = useErrorText()
  const issueText = useIssueText()
  const fieldName = useFieldName()
  const discard = useDiscard()
  const { toast } = useFeedback()
  const { canEdit } = useRole()
  const stateOf = useSwitchState()
  // 'movedSince': changed after an attempt with no answer, so nobody can say that nothing was published.
  const [moved, setMoved] = useState<'moved' | 'movedSince' | null>(null)
  const [busy, setBusy] = useState(false)
  // Set by a refusal until a reload succeeds: nothing is published from a screen that may be old.
  const [behind, setBehind] = useState<{ status: number; details: ErrorDetail[]; error?: unknown } | null>(null)
  // What was sent when no answer came back, and whether the server has not yet shown what became of it.
  const attempt = useRef<{ revision: string; spec: WordSpec } | null>(null)
  const [unsure, setUnsure] = useState(false)
  const word = item.data
  if (behind?.error instanceof ApiError && behind.error.status === 404) return <Waiting error={behind.error} reload={item.reload} />
  if (!word) return <Waiting error={item.error} reload={item.reload} />
  const { draft, spec: live } = word
  const back = word.live ? <BackLink to={href('words', id)} label={t.open} /> : <BackLink />
  if (!draft) {
    return (
      <div className="page words">
        {back}
        {moved && <div className="words-alert"><Notice tone="warn">{t[moved]}</Notice></div>}
        <Empty icon={MessageSquareQuote} title={t.none} text={t.noneText}>{word.live && <a className="btn btn--secondary" href={href('words', id)}>{t.open}</a>}</Empty>
      </div>
    )
  }
  const name = (Array.isArray(draft.spec.aliases) && String(draft.spec.aliases[0] ?? '')) || word.words[0] || id
  const changes = diffSpecs(live, draft.spec)
  const { added, removed } = linkChanges(live, draft.spec)
  const issues = draft.issues.length ? draft.issues : behind?.details ?? []
  const blocked = draft.outdated || issues.length > 0 || !!behind || unsure
  const done = ({ active }: Word, spec: WordSpec) => {
    dropSent(id, spec)
    // A replaced word stays switched off: then the new version reaches nobody yet.
    toast(active ? t.published : t.publishedOff)
    go('words', id)
  }
  /** Reads the word to learn what became of the attempt. Publishing removes the draft, so an untouched one was not published. */
  const reconcile = async (sent: { revision: string; spec: WordSpec }) => {
    setBusy(true)
    setUnsure(true)
    let fresh: Word
    try { fresh = await loadWord(id) } catch (error) {
      // A new word whose draft was thrown away is gone, and no later check would bring it back.
      if (error instanceof ApiError && error.status === 404) {
        attempt.current = null
        setUnsure(false)
        setBehind({ status: 404, details: [], error })
      }
      return setBusy(false)
    }
    if (fresh.draft?.revision === sent.revision) {
      // The attempt is kept: the request may still arrive, and then a later conflict is its echo.
      item.setData(fresh)
      setUnsure(false)
      toast(t.notPublished, 'danger')
    } else if (fresh.spec && diffSpecs(fresh.spec, sent.spec).length === 0) {
      // Compared as the review does: the server stores the text in its own form.
      return done(fresh, sent.spec)
    } else {
      // The draft that was sent is gone, so the attempt can no longer tell anything: what is here now is to be read.
      attempt.current = null
      setUnsure(false)
      setBehind(null)
      item.setData(fresh)
      setMoved('movedSince')
      window.document.querySelector('.main')?.scrollTo({ top: 0, behavior: 'smooth' })
    }
    setBusy(false)
  }
  const refresh = async (status: number, details: ErrorDetail[] = []) => {
    // After an attempt that got no answer, a conflict may be the echo of that very publication.
    if (status === 409 && attempt.current) return reconcile(attempt.current)
    setUnsure(false)
    setBusy(true)
    setBehind((was) => ({ status, details, error: was?.error }))
    window.document.querySelector('.main')?.scrollTo({ top: 0, behavior: 'smooth' })
    try {
      item.setData(await loadWord(id))
      setBehind(null)
      setMoved(status === 422 ? null : 'moved')
    } catch (error) { setBehind({ status, details, error }) }
    setBusy(false)
  }
  const publish = async () => {
    setBusy(true)
    setMoved(null)
    try {
      return done(await request<Word>('POST', `${path(id)}/publish`, { body: { revision: draft.revision } }), draft.spec)
    } catch (error) {
      // Whatever refused, the screen must show what the server holds now before anybody presses again.
      if (error instanceof ApiError && [404, 409, 422].includes(error.status)) {
        return refresh(error.status, error.status === 422 ? error.details : [])
      }
      // No answer, or one that does not say what happened: the server may have published it all the same.
      if (!(error instanceof ApiError) || error.status === 0 || error.status >= 500) {
        attempt.current = draft
        return reconcile(draft)
      }
      toast(errorText(error), 'danger')
    }
    setBusy(false)
  }
  return (
    <div className="page words words--bar">
      {back}
      <header className="words-title">
        <h1>{word.live ? t.title(name) : t.newTitle(name)}</h1>
        {draft.agent && <Badge tone="warn">{parts.preparedBy(draft.agent.name)}</Badge>}
      </header>
      <p className="words-intro">{!word.live ? t.newIntro : !word.active && !stateOf(word).unknown ? t.offIntro : canEdit ? t.intro : t.readIntro}</p>
      {moved && <div className="words-alert"><Notice tone="warn">{t[moved]}</Notice></div>}
      {behind?.error !== undefined && <div className="words-alert"><Notice tone="danger"
        action={<Button size="s" busy={busy} onClick={() => void refresh(behind.status, behind.details)}>{common.retry}</Button>}>
        {errorText(behind.error)}</Notice></div>}
      {unsure && <div className="words-alert"><Notice tone="warn"
        action={<Button size="s" busy={busy} onClick={() => void reconcile(attempt.current!)}>{t.checkAgain}</Button>}>{t.unsure}</Notice></div>}
      {draft.outdated && <div className="words-alert"><Notice tone="danger">{t.outdated}</Notice></div>}
      {issues.length > 0 && <div className="words-alert"><Notice tone="warn"><strong>{t.issues}</strong>
        <ul className="words-issues">{issues.map((issue, index) => <li key={index}>{fieldName(issue.path)}. {issueText(issue)}</li>)}</ul></Notice></div>}

      <section className="change">
        <h2>{t.links}</h2>
        {added.length + removed.length === 0 ? <p className="muted">{word.links.length ? t.sameLinks : t.noLinks}</p> : (
          <ul className="change__links">
            {added.map((url) => <li key={url} data-added><Plus size={15} aria-hidden /><span>{t.added}</span><a href={url} target="_blank" rel="noreferrer noopener">{url}</a></li>)}
            {removed.map((url) => <li key={url}><Minus size={15} aria-hidden /><span>{t.removed}</span><a href={url} target="_blank" rel="noreferrer noopener">{url}</a></li>)}
          </ul>)}
      </section>
      {changes.length === 0 ? <p className="muted change">{t.same}</p> : changes.map((change) => <Field key={change.field} change={change} fresh={!word.live} />)}

      {canEdit && <Bar note={draft.outdated ? t.blockedOld : issues.length ? t.blocked : behind || unsure ? null : t.ready}>
        <Button variant="ghost" onClick={() => void discard(word, () => void refresh(409))}>{parts.discard}</Button>
        <a className="btn btn--secondary" href={href('words', id, 'edit')}><Pencil size={16} aria-hidden />{common.edit}</a>
        <Button variant="primary" busy={busy} disabled={blocked} onClick={() => void publish()}>{t.publish}</Button>
      </Bar>}
    </div>
  )
}

/** One changed field: what people get now beside what they would get. */
function Field({ change: { field, list, rows, chips }, fresh }: { change: Change; fresh: boolean }) {
  const t = useMessages(M)
  const fieldName = useFieldName()
  const value = (item: Value | null) => {
    if (item === null || item === '') return <p className="faint">{t.absent}</p>
    if (typeof item !== 'string') return <p><b>{item.title || '…'}</b><br /><a href={item.url} target="_blank" rel="noreferrer noopener">{item.url}</a></p>
    // A name the server does not know is shown as it is written.
    if (field === 'profile') return <p>{item === 'strict' ? t.strict : item === 'relaxed' ? t.relaxed : item}</p>
    return <p><Sample>{item}</Sample></p>
  }
  const words = (items: Chip[]) => items.length === 0 ? <p className="faint">{t.absent}</p> : (
    <ul className="words-chips">
      {items.map((chip) => {
        // A new word has nothing to compare with, so nothing is marked there.
        const mark = fresh ? undefined : chip.mark
        const [Tag, Icon] = mark === 'added' ? ['ins', Plus] as const : mark === 'removed' ? ['del', Minus] as const : ['span', null] as const
        return (
          <li key={chip.value} className="words-chip" data-mark={mark}>
            {Icon && <Icon size={13} aria-hidden />}
            {mark && <span className="sr-only">{mark === 'added' ? t.wordAdded : t.wordRemoved}: </span>}
            <Tag>{chip.value}</Tag>
            {chip.main && <small>{t.main}</small>}
          </li>
        )
      })}
    </ul>)
  const sides = (before: ReactNode, after: ReactNode) => (
    <div className="change__sides" data-one={fresh || undefined}>
      {!fresh && <div className="change__side"><span>{t.now}</span>{before}</div>}
      <div className="change__side change__side--after">{!fresh && <span>{t.after}</span>}{after}</div>
    </div>
  )
  return (
    <section className="change">
      <h2>{fieldName(`/${field}`)}</h2>
      {chips && sides(words(chips.before), words(chips.after))}
      {rows.map((row, index) => (
        <div key={index} className="change__row">
          {list && <h3>{fieldName(`/${field}/${row.number - 1}`)}</h3>}
          {sides(value(row.before), value(row.after))}
        </div>
      ))}
    </section>
  )
}
