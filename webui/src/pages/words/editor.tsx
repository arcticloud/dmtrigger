/** The form of a code word. It always writes a draft; people get nothing new until somebody publishes it. */
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { ChevronRight, ClipboardList, Plus, Trash2 } from 'lucide-react'
import { ApiError, request } from '../../client'
import { messages, plural, useCommon, useMessages } from '../../i18n'
import { useErrorText, useResource } from '../../lib/data'
import { go, href } from '../../lib/router'
import type { ErrorDetail, Word, WordSpec } from '../../types'
import { Badge, Button, Dialog, Field, IconButton, Input, Notice, Textarea, useFeedback } from '../../ui'
import { dropKeptDraft, keepDraft, useKeptDraft, writerOf } from '../../ui/hooks'
import { Chips, withChips } from '../flows/controls'
import { afterSave, at, BUTTON_MAX, buttons, inForm, path, profileOf, setButton, setItem, splitPasted, strings, text, variantLimits } from './model'
import { BackLink, Bar, loadWord, M as PARTS, useDiscard, useFieldName, useIssueText, Waiting } from './parts'
import '../flows/flows.css'

const M = messages({
  en: {
    newTitle: (word: string) => `New word “${word}”`, title: (word: string) => `Edit “${word}”`,
    words: 'Words that start it', wordsLabel: 'Words and spellings', wordsHint: 'The first one is the main word. Press Enter after each. The wrong keyboard layout is added by itself.', wordsPlaceholder: 'guide',
    first: 'First message', firstHint: 'Each person gets one of 20 greetings, so that the messages do not look alike. Write {name} where the username should stand.',
    greetingButton: 'Button under the greeting', tooLong: (max: number) => `A button holds ${max} characters.`, count: (now: number, max: number) => `${now} of ${max}`,
    follow: 'If they do not follow you yet', followText: 'What they read', recheck: 'Button to check again',
    material: 'Material', materialText: 'Message with the material', buttonTitle: 'Button text', buttonUrl: 'Link', addButton: 'Add a button', removeButton: (n: number) => `Delete button ${n}`,
    replies: 'Replies under the comment', repliesHint: (word: string) => `10 to 15 different replies. Each one tells the person to write “${word}” in Direct, in case the message did not arrive.`,
    relaxedFirstHint: 'From 1 to 20 greetings. Each person gets one of them. Write {name} where the username should stand.',
    relaxedRepliesHint: 'Up to 15 different replies. You can leave none, and then nobody gets a reply under the comment.',
    noReplies: 'No replies yet', addReply: 'Add a reply',
    unknownProfile: 'This word names text rules that do not exist, so it cannot be published.', useStrict: 'Use the strict rules',
    add: 'Add one more', remove: (label: string) => `Delete: ${label}`, paste: 'Paste as a list', filled: (now: number, all: number) => `Filled ${now} of ${all}`,
    pasteTitle: 'Paste the whole list', pasteLabel: 'Texts', pasteHint: 'One text per line, or with an empty line between them. If a text has an empty line inside, put two empty lines between texts.',
    pasteFound: (n: number) => `Found ${n} ${n === 1 ? 'text' : 'texts'}. They replace what is in the fields now.`, pasteTooMany: (max: number) => `Only the first ${max} fit.`, pasteDo: 'Replace',
    advanced: 'Advanced', posts: 'Only under these posts', postsHint: 'Numbers of the posts, Enter after each. Leave empty and the word works under all your posts.', digits: 'A post number has digits only. Correct what is in this field or clear it.',
    fix: 'Please check:', save: 'Save draft', review: 'Review and publish', saved: 'The draft is saved',
    unsaved: 'Not saved yet', kept: 'Saved as a draft. People get it after you publish.', toFix: (n: number) => `Draft saved. To fix before publishing: ${n}`,
    start: 'Changes are saved as a draft. People get nothing new until you publish.',
    restored: 'These are your unsaved changes from last time.', drop: 'Drop them',
    conflict: 'Not saved: this word was changed somewhere else meanwhile.', stale: 'This word changed after you made these unsaved changes, so they cannot be saved over it.',
    load: 'Load the current version', loadTitle: 'Load the current version?', loadText: 'What you have typed and not saved will be lost. Copy what you need first.', loadDo: 'Load it',
    outdated: 'The published word changed after this draft was started, so the draft cannot be published. Discard it and start from the published word.',
  },
  ru: {
    newTitle: (word: string) => `Новое слово «${word}»`, title: (word: string) => `Изменить слово «${word}»`,
    words: 'Слова, которые его запускают', wordsLabel: 'Слова и написания', wordsHint: 'Первое слово главное. После каждого нажимайте Enter. Набранное не в той раскладке добавится само.', wordsPlaceholder: 'гайд',
    first: 'Первое сообщение', firstHint: 'Каждый получает одно из 20 приветствий, чтобы сообщения не были одинаковыми. Напишите {name} там, где должен стоять ник.',
    greetingButton: 'Кнопка под приветствием', tooLong: (max: number) => `На кнопке помещается ${max} знаков.`, count: (now: number, max: number) => `${now} из ${max}`,
    follow: 'Если человек на вас ещё не подписан', followText: 'Что он прочитает', recheck: 'Кнопка повторной проверки',
    material: 'Материал', materialText: 'Сообщение с материалом', buttonTitle: 'Надпись на кнопке', buttonUrl: 'Ссылка', addButton: 'Добавить кнопку', removeButton: (n: number) => `Удалить кнопку ${n}`,
    replies: 'Ответы под комментарием', repliesHint: (word: string) => `От 10 до 15 разных ответов. В каждом подскажите человеку, что можно написать «${word}» в директ, если сообщение не пришло.`,
    relaxedFirstHint: 'От 1 до 20 приветствий. Каждый человек получает одно из них. Напишите {name} там, где должен стоять ник.',
    relaxedRepliesHint: 'До 15 разных ответов. Можно не оставить ни одного, и тогда под комментарием ответа не будет.',
    noReplies: 'Ответов пока нет', addReply: 'Добавить ответ',
    unknownProfile: 'У этого слова указаны правила для текстов, которых не существует, поэтому опубликовать его нельзя.', useStrict: 'Использовать строгие правила',
    add: 'Добавить ещё', remove: (label: string) => `Удалить: ${label}`, paste: 'Вставить списком', filled: (now: number, all: number) => `Заполнено ${now} из ${all}`,
    pasteTitle: 'Вставьте весь список', pasteLabel: 'Тексты', pasteHint: 'По одному тексту на строке или через пустую строку. Если внутри самого текста есть пустая строка, разделяйте тексты двумя пустыми.',
    pasteFound: (n: number) => `${plural(n, 'Найден', 'Найдено', 'Найдено')} ${n} ${plural(n, 'текст', 'текста', 'текстов')}. Они заменят то, что сейчас в полях.`, pasteTooMany: (max: number) => `Поместятся только первые ${max}.`, pasteDo: 'Заменить',
    advanced: 'Дополнительно', posts: 'Только под этими постами', postsHint: 'Номера постов, после каждого нажимайте Enter. Если оставить пустым, слово работает под всеми вашими постами.', digits: 'Номер поста состоит только из цифр. Исправьте то, что стоит в поле, или сотрите.',
    fix: 'Проверьте:', save: 'Сохранить черновик', review: 'Проверить и опубликовать', saved: 'Черновик сохранён',
    unsaved: 'Ещё не сохранено', kept: 'Сохранено в черновике. Люди получат это после публикации.', toFix: (n: number) => `Черновик сохранён. Исправить до публикации: ${n}`,
    start: 'Изменения сохраняются в черновик. Для людей ничего не изменится, пока вы не опубликуете.',
    restored: 'Это ваши несохранённые изменения с прошлого раза.', drop: 'Убрать их',
    conflict: 'Не сохранено: пока вы писали, это слово изменили в другом месте.', stale: 'Это слово изменилось уже после ваших несохранённых правок, поэтому сохранить их поверх нельзя.',
    load: 'Загрузить текущий вариант', loadTitle: 'Загрузить текущий вариант?', loadText: 'То, что вы набрали и не сохранили, пропадёт. Сначала скопируйте то, что нужно.', loadDo: 'Загрузить',
    outdated: 'Опубликованное слово изменилось уже после того, как начали этот черновик, поэтому опубликовать его нельзя. Удалите черновик и начните с опубликованного слова.',
  },
})

/** What is being typed, and what it was started from: the server refuses a save when either has moved. */
interface Base { spec: WordSpec; revision: string | null; live: string | null }
const baseOf = (word: Word | null, key: string, newWord?: string): Base => ({
  spec: word?.draft?.spec ?? word?.spec ?? { key, aliases: newWord ? [newWord] : [] },
  revision: word?.draft?.revision ?? null, live: word?.revision ?? null,
})
/** A post number, and what may stand between two of them when a list is typed or pasted. */
const POST = /^\d+$/, BETWEEN_POSTS = /[\s,;]+/

const replace = (...to: [string, ...string[]]) => window.location.replace(href(...to))

export function Editor({ id, newWord }: { id: string; newWord?: string }) {
  const item = useResource(`word:${id}`, (signal) => loadWord(id, signal).catch((error: unknown) => {
    if (newWord !== undefined && error instanceof ApiError && error.status === 404) return null
    throw error
  }))
  // The name was taken meanwhile, or the address of a new word was opened again: that word is edited instead.
  const taken = newWord !== undefined && !!item.data
  useEffect(() => { if (taken) replace('words', id, 'edit') }, [taken, id])
  if (item.data === undefined || taken) return <Waiting error={item.error} reload={item.reload} />
  return <Form id={id} word={item.data} newWord={newWord} onWord={item.setData} />
}

function Form({ id, word, newWord, onWord }: { id: string; word: Word | null; newWord?: string; onWord: (next: Word) => void }) {
  const t = useMessages(M)
  const parts = useMessages(PARTS)
  const errorText = useErrorText()
  const issueText = useIssueText()
  const fieldName = useFieldName()
  const discard = useDiscard()
  const { toast, confirm } = useFeedback()
  const saved = baseOf(word, id, newWord)
  const key = `word:${id}`
  // Signs the kept copy: a save answered after this form is gone must not take the work of a later one.
  const writer = useRef({ id: Math.random().toString(36).slice(2), edit: 0 })
  const mounted = useRef(true)
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
  const { draft, setDraft, dirty, restored, reset } = useKeptDraft<Base>(key, saved, true, writer)
  const [busy, setBusy] = useState(false)
  const [conflict, setConflict] = useState(false)
  // The current version is on its way and will replace the form, so nothing may be typed meanwhile.
  const [loading, setLoading] = useState(false)
  // What stands in the field of post numbers and is not a chip yet: it must not get lost on the way to the server.
  const [posts, setPosts] = useState('')
  const [refused, setRefused] = useState(false)
  const advanced = useRef<HTMLDetailsElement>(null)
  const latest = useRef(draft)
  latest.current = draft
  const { spec } = draft
  const set = (next: WordSpec) => {
    writer.current = { ...writer.current, edit: writer.current.edit + 1 }
    setDraft({ ...draft, spec: next })
  }
  const change = (name: string, value: unknown) => set({ ...spec, [name]: value })
  const stale = dirty && (draft.revision !== saved.revision || (saved.revision === null && draft.live !== saved.live))

  // What the server said about the saved draft stays until that very value is changed.
  const issues = (word?.draft?.issues ?? []).filter((issue) => JSON.stringify(at(spec, issue.path)) === JSON.stringify(at(saved.spec, issue.path)))
  const said = (pointer: string) => issues.filter((issue) => issue.path === pointer).map(issueText).join(' ') || null
  const profile = profileOf(spec)
  const limits = variantLimits(profile)
  // The notice about an unknown profile says it better than the server does.
  const elsewhere = issues.filter((issue) => !inForm(issue.path) && (profile || issue.path !== '/profile'))

  const postsWrong = !withChips([], posts, POST, BETWEEN_POSTS)
  /** The spec with the post numbers still in their field taken in; null, and the field is shown, when they are not numbers. */
  const settle = (): WordSpec | null => {
    const had = strings(spec.media_ids)
    const all = withChips(had, posts, POST, BETWEEN_POSTS)
    if (!all) {
      setRefused(true)
      if (advanced.current) advanced.current.open = true
      advanced.current?.querySelector('input')?.focus()
      return null
    }
    setPosts('')
    if (all === had) return spec
    const next = { ...spec, media_ids: all }
    set(next)
    latest.current = { ...draft, spec: next }
    return next
  }

  const save = async () => {
    const sent = settle()
    if (!sent) return
    setBusy(true)
    try {
      const next = await request<Word>('PUT', `${path(id)}/draft`, { body: { spec: sent, revision: draft.revision, live: draft.live } })
      toast(t.saved)
      const by = writerOf(key)
      if (!mounted.current && !(by?.id === writer.current.id && by.edit === writer.current.edit)) return
      const written = baseOf(next, id)
      const form = afterSave(sent, latest.current.spec, written)
      // Kept at once: a new word moves on to another page, which restores this, and this form may be gone already.
      if (form === written) dropKeptDraft(key)
      else keepDraft(key, form, writer.current)
      if (newWord !== undefined) {
        reset(form === written ? saved : form)
        // Whoever has gone to another page meanwhile stays there.
        if (mounted.current) replace('words', id, 'edit')
        return
      }
      onWord(next)
      reset(form)
      setConflict(false)
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) setConflict(true)
      else toast(errorText(error), 'danger')
    }
    setBusy(false)
  }

  const load = async () => {
    if (!await confirm({ title: t.loadTitle, text: t.loadText, action: t.loadDo, danger: true })) return
    setLoading(true)
    try {
      const fresh = await loadWord(id)
      // The person has left: by now the kept copy and the tab may belong to a later visit of this word.
      if (!mounted.current) return
      if (newWord !== undefined) { reset(saved); dropKeptDraft(key); replace('words', id, 'edit'); return }
      onWord(fresh)
      reset(baseOf(fresh, id))
      setPosts('')
      setConflict(false)
    } catch (error) {
      if (!mounted.current) return
      // Neither published nor a draft any more: nothing is left to load.
      if (error instanceof ApiError && error.status === 404) { reset(saved); dropKeptDraft(key); go('words') } else toast(errorText(error), 'danger')
    }
    setLoading(false)
  }

  const aliases = strings(spec.aliases)
  const name = aliases[0] || newWord || id
  const material = buttons(spec)
  const rows = material.length ? material : [{ title: '', url: '' }]
  const toFix = word?.draft?.issues.length ?? 0
  const lost = conflict || stale
  // The first save of a new word leaves this page, and what is typed meanwhile in the state of a field would be lost.
  const locked = loading || (busy && newWord !== undefined)
  const title = (value: string, pointer: string) => [...value.trim()].length > BUTTON_MAX ? t.tooLong(BUTTON_MAX) : said(pointer)
  const buttonField = (field: 'greeting_button' | 'recheck_button', label: string) => (
    <div className="words-short">
      <Field label={label} hint={t.count([...text(spec[field]).trim()].length, BUTTON_MAX)} error={title(text(spec[field]), `/${field}`)}>
        {(props) => <Input {...props} value={text(spec[field])} onChange={(event) => change(field, event.target.value)} />}
      </Field>
    </div>
  )
  const textField = (field: 'not_subscribed' | 'material', label: string) => (
    <Field label={label} error={said(`/${field}`)}>
      {(props) => <Textarea {...props} className="words-area" rows={3} value={text(spec[field])} onChange={(event) => change(field, event.target.value)} />}
    </Field>
  )
  return (
    <div className="page words words--bar">
      {word?.live ? <BackLink to={href('words', id)} label={name} /> : <BackLink />}
      <header className="words-title">
        <h1>{word?.live ? t.title(name) : t.newTitle(name)}</h1>
        {word?.draft?.agent && <Badge tone="warn">{parts.preparedBy(word.draft.agent.name)}</Badge>}
      </header>
      {word?.draft?.outdated && <div className="words-alert"><Notice tone="danger" action={<Button size="s" onClick={() => void discard(word, () => setConflict(true))}>{parts.discard}</Button>}>{t.outdated}</Notice></div>}
      {stale ? <div className="words-alert"><Notice tone="warn" action={<Button size="s" busy={loading} onClick={() => void load()}>{t.load}</Button>}>{t.stale}</Notice></div>
        : restored && <div className="words-alert"><Notice action={<Button size="s" variant="ghost" disabled={locked} onClick={() => { reset(saved); setPosts('') }}>{t.drop}</Button>}>{t.restored}</Notice></div>}
      {!profile && <div className="words-alert"><Notice tone="warn" action={<Button size="s" disabled={locked} onClick={() => change('profile', 'strict')}>{t.useStrict}</Button>}>{t.unknownProfile}</Notice></div>}
      {elsewhere.length > 0 && <div className="words-alert"><Notice tone="warn"><strong>{t.fix}</strong>
        <ul className="words-issues">{elsewhere.map((issue: ErrorDetail, index) => <li key={index}>{fieldName(issue.path)}. {issueText(issue)}</li>)}</ul></Notice></div>}

      <form className="words-form" onSubmit={(event) => event.preventDefault()}>
        <fieldset className="words-fields" disabled={locked}>
          <Part title={t.words}>
            <Chips label={t.wordsLabel} value={aliases} hint={t.wordsHint} placeholder={t.wordsPlaceholder} error={said('/aliases')} onChange={(next) => change('aliases', next)} />
          </Part>
          <Part title={t.first} hint={profile === 'relaxed' ? t.relaxedFirstHint : t.firstHint} error={said('/texts')}>
            <Variants field="greetings" spec={spec} set={set} said={said} {...limits.greetings} />
            {buttonField('greeting_button', t.greetingButton)}
          </Part>
          <Part title={t.follow}>
            {textField('not_subscribed', t.followText)}
            {buttonField('recheck_button', t.recheck)}
          </Part>
          <Part title={t.material} error={said('/material_buttons')}>
            {textField('material', t.materialText)}
            {rows.map((button, index) => (
              <div className="words-link" key={index}>
                <Field label={t.buttonTitle} hint={t.count([...button.title.trim()].length, BUTTON_MAX)} error={title(button.title, `/material_buttons/${index}/title`)}>
                  {(props) => <Input {...props} value={button.title} onChange={(event) => set(setButton(spec, index, { title: event.target.value }))} />}
                </Field>
                <Field label={t.buttonUrl} error={said(`/material_buttons/${index}/url`) ?? said(`/material_buttons/${index}`)}>
                  {(props) => <Input {...props} type="url" inputMode="url" placeholder="https://" value={button.url} onChange={(event) => set(setButton(spec, index, { url: event.target.value }))} />}
                </Field>
                {rows.length > 1 && <IconButton label={t.removeButton(index + 1)} icon={Trash2} onClick={() => change('material_buttons', (spec.material_buttons as unknown[]).filter((_, at) => at !== index))} />}
              </div>
            ))}
            {rows.length < 3 && <Button className="words-add" variant="ghost" size="s" icon={Plus} onClick={() => set(setButton(spec, rows.length, {}))}>{t.addButton}</Button>}
          </Part>
          <Part title={t.replies} hint={profile === 'relaxed' ? t.relaxedRepliesHint : t.repliesHint(name)}>
            <Variants field="comment_replies" spec={spec} set={set} said={said} {...limits.comment_replies} />
          </Part>
          <details ref={advanced} className="words-advanced" open={!!said('/media_ids') || undefined}>
            <summary><ChevronRight size={16} aria-hidden />{t.advanced}</summary>
            <Chips label={t.posts} value={strings(spec.media_ids)} hint={t.postsHint} accept={POST} split={BETWEEN_POSTS} wrong={t.digits}
              pending={posts} onPending={setPosts} error={refused && postsWrong ? t.digits : said('/media_ids')} onChange={(next) => change('media_ids', next)} />
          </details>
        </fieldset>
      </form>

      <Bar note={conflict ? <span className="words-bad">{t.conflict}</span> : dirty ? t.unsaved : !word?.draft ? t.start : toFix ? t.toFix(toFix) : t.kept}>
        {lost && <Button busy={loading} onClick={() => void load()}>{t.load}</Button>}
        {word?.draft && !dirty && !lost
          // The review shows the saved draft: a number that was still in the field has to be saved first.
          ? <a className="btn btn--primary" href={href('words', id, 'review')} onClick={(event) => { if (posts.trim() && settle() !== spec) event.preventDefault() }}>{t.review}</a>
          : !lost && <Button variant="primary" busy={busy} disabled={!dirty && !posts.trim() && newWord === undefined} onClick={() => void save()}>{t.save}</Button>}
      </Bar>
    </div>
  )
}

function Part({ title, hint, error, children }: { title: string; hint?: string; error?: string | null; children: ReactNode }) {
  return (
    <section className="words-part">
      <h2>{title}</h2>
      {hint && <p className="muted">{hint}</p>}
      {error && <p className="field__error" role="alert">{error}</p>}
      {children}
    </section>
  )
}

/** Many versions of one text: a box for each, or the whole list pasted at once. */
function Variants({ field, spec, set, said, shown, max }: {
  field: 'greetings' | 'comment_replies'; spec: WordSpec; set: (next: WordSpec) => void; said: (pointer: string) => string | null; shown: number; max: number
}) {
  const t = useMessages(M)
  const common = useCommon()
  const fieldName = useFieldName()
  const [pasted, setPasted] = useState<string | null>(null)
  const values = strings(spec[field])
  const boxes = Array.from({ length: Math.max(shown, values.length) }, (_, index) => values[index] ?? '')
  const filled = boxes.filter((value) => value.trim()).length
  const found = splitPasted(pasted ?? '')
  // A list of a fixed length has a box per text; the others may be taken from and added to.
  const free = shown < max
  const error = said(`/${field}`)
  return (
    <div className="variants-list">
      <div className="variants-list__head">
        <span className="muted">{boxes.length ? t.filled(filled, boxes.length) : t.noReplies}</span>
        <Button size="s" variant="ghost" icon={ClipboardList} onClick={() => setPasted('')}>{t.paste}</Button>
      </div>
      {error && <p className="field__error" role="alert">{error}</p>}
      <ol>
        {boxes.map((value, index) => {
          const label = fieldName(`/${field}/${index}`)
          const wrong = said(`/${field}/${index}`)
          return (
            <li key={index} data-free={free || undefined}>
              <span className="variants-list__n" aria-hidden>{index + 1}</span>
              <div>
                <Textarea className="words-area" rows={1} aria-label={label} aria-invalid={wrong ? true : undefined} value={value} onChange={(event) => set(setItem(spec, field, index, event.target.value))} />
                {wrong && <p className="field__error" role="alert">{wrong}</p>}
              </div>
              {free && <IconButton label={t.remove(label)} icon={Trash2} disabled={index >= values.length} onClick={() => set({ ...spec, [field]: values.filter((_, at) => at !== index) })} />}
            </li>
          )
        })}
      </ol>
      {free && boxes.length < max && <Button className="words-add" size="s" variant="ghost" icon={Plus}
        onClick={() => set({ ...spec, [field]: [...boxes, ''] })}>{boxes.length ? t.add : t.addReply}</Button>}
      <Dialog open={pasted !== null} onClose={() => setPasted(null)} title={t.pasteTitle} wide
        footer={<><Button variant="ghost" onClick={() => setPasted(null)}>{common.cancel}</Button>
          <Button variant="primary" disabled={!found.length} onClick={() => { set({ ...spec, [field]: found.slice(0, max) }); setPasted(null) }}>{t.pasteDo}</Button></>}>
        <Field label={t.pasteLabel} hint={t.pasteHint}>
          {(props) => <Textarea {...props} rows={12} value={pasted ?? ''} onChange={(event) => setPasted(event.target.value)} />}
        </Field>
        {found.length > 0 && <p role="status">{t.pasteFound(found.length)} {found.length > max && t.pasteTooMany(max)}</p>}
      </Dialog>
    </div>
  )
}
