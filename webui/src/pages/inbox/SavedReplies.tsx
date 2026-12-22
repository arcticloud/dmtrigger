/** Saved replies in the composer: "/" or the button opens the list, picking fills the field and sends nothing. */
import { useEffect, useId, useRef, useState, type KeyboardEvent, type RefObject } from 'react'
import { createPortal } from 'react-dom'
import { BookmarkPlus, MessageSquareText, Pencil, Plus, Search, Trash2 } from 'lucide-react'
import { ApiError, call, request } from '../../client'
import { messages, useCommon, useMessages } from '../../i18n'
import { useErrorText, useResource, type Resource } from '../../lib/data'
import { Button, Dialog, Field, IconButton, Input, Notice, Skeleton, Textarea, useFeedback } from '../../ui'
import './saved.css'

const T = messages({
  en: {
    title: 'Saved replies', search: 'Search by name or text', add: 'New saved reply', keep: 'Save the current text',
    edit: (name: string) => `Edit “${name}”`, editTitle: 'Saved reply', empty: 'There are no saved replies yet.',
    nothing: 'Nothing found.', name: 'Name', nameHint: 'Only your team sees the name.', text: 'Text',
    textHint: 'Write {{first_name}} where the name of the person should be.',
    bytes: (used: number, limit: number) => `${used} of ${limit} bytes used. A Latin letter takes one byte, many others take two or more.`,
    tooLong: (used: number, limit: number) => `The text is too long: ${used} of ${limit} bytes. Please shorten it.`,
    taken: 'You already have a saved reply with this name.', full: 'You have 200 saved replies. Delete one to add another.',
    saved: 'The reply is saved', deleted: 'The reply is deleted', deleteTitle: 'Delete this saved reply?',
    deleteText: (name: string) => `“${name}” will disappear for everyone who works with this inbox.`,
    gone: 'This saved reply was already deleted.',
  },
  ru: {
    title: 'Готовые ответы', search: 'Поиск по названию и тексту', add: 'Новый готовый ответ', keep: 'Сохранить набранный текст',
    edit: (name: string) => `Изменить «${name}»`, editTitle: 'Готовый ответ', empty: 'Готовых ответов пока нет.',
    nothing: 'Ничего не нашлось.', name: 'Название', nameHint: 'Название видит только ваша команда.', text: 'Текст',
    textHint: 'Напишите {{first_name}} там, где должно стоять имя человека.',
    bytes: (used: number, limit: number) => `Занято ${used} из ${limit} байт. Русская буква занимает два байта, латинская один.`,
    tooLong: (used: number, limit: number) => `Текст слишком длинный: ${used} из ${limit} байт. Сократите его.`,
    taken: 'Ответ с таким названием у вас уже есть.', full: 'У вас уже 200 готовых ответов. Удалите один, чтобы добавить новый.',
    saved: 'Ответ сохранён', deleted: 'Ответ удалён', deleteTitle: 'Удалить этот готовый ответ?',
    deleteText: (name: string) => `Ответ «${name}» пропадёт у всех, кто работает с этими диалогами.`,
    gone: 'Этот ответ уже удалили.',
  },
})

interface SavedReply { id: number; title: string; body: string; updated_at: number }
interface Editing { id?: number; title: string; body: string }

const TITLE_CHARS = 60
const BODY_BYTES = 1000
const MOST = 200
const SLASH = /^\/(\S*)$/
const fold = (text: string) => text.toLocaleLowerCase().replace(/ё/g, 'е')

/** Puts the first name in; without one the text is closed up around the gap. */
export function fillName(body: string, firstName: string | null | undefined): string {
  const name = firstName?.trim()
  if (name) return body.replace(/\{\{first_name\}\}/g, () => name)
  return body
    .replace(/^\{\{first_name\}\}[,!]?[ \t]*(\p{L})?/gmu, (_, letter: string | undefined) => letter?.toLocaleUpperCase() ?? '')
    .replace(/(?:,[ \t]*|[ \t]+)?\{\{first_name\}\}/g, '')
}

export function useSavedReplies({ text, setText, enabled, box, firstName, touch }: {
  text: string; setText: (next: string) => void; enabled: boolean
  box: RefObject<HTMLTextAreaElement | null>; firstName: string | null | undefined; touch: boolean
}) {
  const t = useMessages(T)
  const listId = useId()
  const [byButton, setByButton] = useState(false)
  // The "/" text whose list was closed; a kept draft must not open the list by itself.
  const [dismissed, setDismissed] = useState<string | null>(text)
  const [find, setFind] = useState('')
  const [at, setAt] = useState(0)
  const [editing, setEditing] = useState<Editing | null>(null)
  const [wanted, setWanted] = useState(false)

  const slash = SLASH.exec(text)
  const open = enabled && (byButton || (!!slash && dismissed !== text))
  const query = byButton ? find : slash?.[1] ?? ''
  const replies = useResource(wanted ? 'saved-replies' : null, (signal) => call<SavedReply[]>('/saved-replies', { signal }))
  const needle = fold(query.trim())
  const shown = (replies.data ?? []).filter((reply) => fold(reply.title).includes(needle) || fold(reply.body).includes(needle))
  const active = shown[Math.min(at, shown.length - 1)]
  const optionId = (reply: SavedReply) => `${listId}-${reply.id}`
  const activeId = open && active ? optionId(active) : undefined

  const { reload } = replies
  useEffect(() => {
    if (!open) return
    if (wanted) reload()
    else setWanted(true)
    // Only opening loads: `wanted` changes within the same opening.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, reload])
  useEffect(() => setAt(0), [query, open])
  useEffect(() => { if (activeId) document.getElementById(activeId)?.scrollIntoView({ block: 'nearest' }) }, [activeId])
  useEffect(() => { if (dismissed !== null && dismissed !== text) setDismissed(null) }, [text, dismissed])
  useEffect(() => { if (!enabled) setByButton(false) }, [enabled])

  const close = () => { setByButton(false); setDismissed(text) }
  const closeRef = useRef(close)
  closeRef.current = close
  useEffect(() => {
    if (!open) return
    const outside = (event: Event) => {
      const around = box.current?.closest('.composer__box')
      if (around && !around.contains(event.target as Node)) closeRef.current()
    }
    document.addEventListener('pointerdown', outside)
    document.addEventListener('focusin', outside)
    return () => { document.removeEventListener('pointerdown', outside); document.removeEventListener('focusin', outside) }
  }, [open, box])

  const toEnd = () => window.setTimeout(() => {
    const node = box.current
    node?.focus()
    node?.setSelectionRange(node.value.length, node.value.length)
  })
  const pick = (reply: SavedReply) => {
    const body = fillName(reply.body, firstName)
    // Opened by the button over an unfinished answer: keep what was written.
    const next = slash || !text ? body : `${text}${/\s$/.test(text) ? '' : '\n'}${body}`
    setByButton(false)
    setDismissed(next)
    setText(next)
    toEnd()
  }
  const onKeyDown = (event: KeyboardEvent): boolean => {
    if (!open || event.nativeEvent.isComposing) return false
    if (event.key === 'Escape') { close(); toEnd() }
    else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      if (shown.length) setAt((Math.min(at, shown.length - 1) + (event.key === 'ArrowDown' ? 1 : -1) + shown.length) % shown.length)
    } else if (event.key === 'Enter' && !event.shiftKey) {
      if (active) pick(active)
    } else return false
    event.preventDefault()
    return true
  }
  const edit = (next: Editing) => { close(); setEditing(next) }

  const combobox = {
    role: 'combobox', 'aria-expanded': true, 'aria-controls': listId, 'aria-autocomplete': 'list' as const,
    'aria-activedescendant': activeId,
  }
  const list = open && (
    <div className="saved" onKeyDown={(event) => { if (event.key === 'Escape') onKeyDown(event) }}
      // The cursor stays where the person types; the search field still takes its own press.
      onMouseDown={(event) => { if (!(event.target instanceof HTMLInputElement)) event.preventDefault() }}>
      {byButton && (
        <Input {...combobox} icon={Search} value={find} placeholder={t.search} aria-label={t.search} autoFocus={!touch}
          onChange={(event) => setFind(event.target.value)} onKeyDown={(event) => { if (onKeyDown(event)) event.stopPropagation() }} />
      )}
      {/* The options are owned by id, so that the edit buttons beside them stay outside the listbox. */}
      <div id={listId} role="listbox" aria-label={t.title} aria-owns={shown.map(optionId).join(' ') || undefined} />
      <div className="saved__list">
        {shown.map((reply, index) => (
          <div key={reply.id} className="saved__row" data-active={reply === active || undefined} onMouseMove={() => setAt(index)}>
            <div id={optionId(reply)} role="option" aria-selected={reply === active} className="saved__option" onClick={() => pick(reply)}>
              <b className="truncate">{reply.title}</b><span className="truncate">{reply.body}</span>
            </div>
            <IconButton label={t.edit(reply.title)} icon={Pencil} size="s" onClick={() => edit(reply)} />
          </div>
        ))}
        <ListState replies={replies} none={!shown.length} />
      </div>
      <div className="saved__foot">
        <Button variant="ghost" size="s" icon={Plus} onClick={() => edit({ title: '', body: '' })}>{t.add}</Button>
        {!slash && !!text.trim() && <Button variant="ghost" size="s" icon={BookmarkPlus} onClick={() => edit({ title: '', body: text.trim() })}>{t.keep}</Button>}
      </div>
    </div>
  )

  return {
    onKeyDown,
    /** Spread on the reply field. */
    field: open && !byButton ? combobox : {},
    list,
    button: enabled && (
      <IconButton label={t.title} icon={MessageSquareText} size="s" aria-expanded={open}
        onClick={() => { if (open) { close(); toEnd() } else { setFind(''); setByButton(true) } }} />
    ),
    dialog: (
      <Editor editing={editing} full={(replies.data?.length ?? 0) >= MOST} onClose={() => { setEditing(null); toEnd() }}
        onChanged={replies.reload} />
    ),
  }
}

function ListState({ replies, none }: { replies: Resource<SavedReply[]>; none: boolean }) {
  const t = useMessages(T)
  const common = useCommon()
  const problem = useErrorText()
  if (replies.error) return <Notice tone="danger" action={<Button size="s" onClick={replies.reload}>{common.retry}</Button>}>{problem(replies.error)}</Notice>
  if (!replies.data) return <div className="saved__wait" role="status" aria-label={common.loading}><Skeleton height={34} /><Skeleton height={34} /></div>
  return none ? <p className="saved__none" role="status">{replies.data.length ? t.nothing : t.empty}</p> : null
}

function Editor({ editing, full, onClose, onChanged }: {
  editing: Editing | null; full: boolean; onClose: () => void; onChanged: () => void
}) {
  const t = useMessages(T)
  const common = useCommon()
  const problem = useErrorText()
  const { toast, confirm } = useFeedback()
  const formId = useId()
  const [title, setTitle] = useState('')
  const [body, setBody] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  useEffect(() => {
    setTitle(editing?.title ?? '')
    setBody(editing?.body ?? '')
    setError(null)
    setBusy(false)
  }, [editing])

  const id = editing?.id
  const size = new TextEncoder().encode(body).length
  const over = size > BODY_BYTES
  const noRoom = full && id === undefined
  const ready = !!title.trim() && !!body.trim() && !over && !noRoom && !busy
  const taken = error instanceof ApiError && error.status === 409
  const said = error instanceof ApiError && error.status === 404 ? t.gone : error ? problem(error) : null

  const run = async (work: () => Promise<unknown>, done: string) => {
    setBusy(true)
    setError(null)
    try {
      await work()
      onChanged()
      onClose()
      toast(done)
    } catch (failure) {
      setError(failure)
      if (failure instanceof ApiError && failure.status === 404) onChanged()
      setBusy(false)
    }
  }
  const save = () => {
    if (!ready) return
    const values = { title: title.trim(), body }
    void run(() => id === undefined ? request('POST', '/saved-replies', { body: values })
      : request('PATCH', `/saved-replies/${id}`, { body: values }), t.saved)
  }
  const remove = async () => {
    if (!await confirm({ title: t.deleteTitle, text: t.deleteText(editing?.title ?? ''), action: common.delete, danger: true })) return
    await run(() => request('DELETE', `/saved-replies/${id}`), t.deleted)
  }

  // Outside the composer in the page too: its styles for the reply field must not reach the fields of the form.
  return createPortal(
    <Dialog open={editing !== null} onClose={onClose} title={id === undefined ? t.add : t.editTitle}
      footer={<>
        {id !== undefined && <Button variant="ghost" icon={Trash2} className="saved__delete" disabled={busy} onClick={() => void remove()}>{common.delete}</Button>}
        <Button variant="ghost" onClick={onClose}>{common.cancel}</Button>
        <Button variant="primary" type="submit" form={formId} disabled={!ready} busy={busy}>{common.save}</Button>
      </>}>
      <form id={formId} className="saved__form" onSubmit={(event) => { event.preventDefault(); save() }}>
        {noRoom && <Notice tone="warn">{t.full}</Notice>}
        {said && !taken && <Notice tone="danger">{said}</Notice>}
        <Field label={t.name} hint={t.nameHint} error={taken ? t.taken : null}>
          {(props) => <Input {...props} value={title} maxLength={TITLE_CHARS} autoComplete="off"
            onChange={(event) => { setTitle(event.target.value); setError(null) }} />}
        </Field>
        <Field label={t.text} hint={<>{t.textHint}{size > BODY_BYTES * .8 && <><br />{t.bytes(size, BODY_BYTES)}</>}</>}
          error={over ? t.tooLong(size, BODY_BYTES) : null}>
          {(props) => <Textarea {...props} rows={6} value={body} onChange={(event) => setBody(event.target.value)} />}
        </Field>
      </form>
    </Dialog>,
    document.body,
  )
}
