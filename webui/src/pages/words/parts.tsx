/** Pieces the four views of a code word share. */
import { Fragment, useSyncExternalStore, type ReactNode } from 'react'
import { ArrowLeft, Link2, MessageSquareQuote } from 'lucide-react'
import { ApiError, call, getToken, request } from '../../client'
import { messages, plural, useCommon, useMessages } from '../../i18n'
import { BASE } from '../../lib/base'
import { useErrorText, useResource } from '../../lib/data'
import { go, href } from '../../lib/router'
import type { ErrorDetail, Word, WordSpec, WordSummary } from '../../types'
import { Avatar, Button, Empty, Notice, Skeleton, useFeedback } from '../../ui'
import { dropKeptDraftIf, useAccountName } from '../../ui/hooks'
import { parseIssue, path, sameSpec, type IssueKind } from './model'

export const M = messages({
  en: {
    all: 'All code words', on: 'On', off: 'Off', switchLabel: (word: string) => `Code word “${word}”`,
    offTitle: (word: string) => `Switch off “${word}”?`,
    offText: 'This code word stops answering. If a flow has the same word, the flow answers. You can switch it on again at any time.',
    offAction: 'Switch off', turnedOn: 'The code word is on', turnedOff: 'The code word is off',
    unknownState: 'We do not know whether it is on', checkAgain: 'Check again',
    preparedBy: (name: string) => `Prepared by ${name}`, unpublished: 'Unpublished draft', username: 'username',
    missing: 'This code word does not exist', missingText: 'The link may be wrong, or the word belongs to another account.',
    discard: 'Discard draft', discardTitle: 'Discard this draft?', discardText: 'Everything changed in the draft will be lost. The published word stays as it is.',
    discardNewText: 'This word was never published, so it will disappear from the list together with the draft.', discarded: 'The draft is gone',
  },
  ru: {
    all: 'Все кодовые слова', on: 'Включено', off: 'Выключено', switchLabel: (word: string) => `Кодовое слово «${word}»`,
    offTitle: (word: string) => `Выключить слово «${word}»?`,
    offText: 'Это кодовое слово перестанет отвечать. Если то же слово есть в сценарии, ответит сценарий. Слово можно включить снова в любой момент.',
    offAction: 'Выключить', turnedOn: 'Кодовое слово включено', turnedOff: 'Кодовое слово выключено',
    unknownState: 'Мы не знаем, включено ли это слово', checkAgain: 'Проверить ещё раз',
    preparedBy: (name: string) => `Черновик от ${name}`, unpublished: 'Есть черновик', username: 'ник',
    missing: 'Такого кодового слова нет', missingText: 'Возможно, в ссылке ошибка или это слово из другого аккаунта.',
    discard: 'Удалить черновик', discardTitle: 'Удалить этот черновик?', discardText: 'Всё, что изменено в черновике, пропадёт. Опубликованное слово останется как есть.',
    discardNewText: 'Это слово ещё ни разу не публиковали, поэтому вместе с черновиком оно исчезнет из списка.', discarded: 'Черновик удалён',
  },
})

const FIELDS = messages({
  en: {
    aliases: 'Words', greetings: 'Greetings', greeting: (n: number) => `Greeting ${n}`, greeting_button: 'Button of the first message',
    not_subscribed: 'Message for those who do not follow', recheck_button: 'Button to check again', material: 'Material message',
    material_buttons: 'Buttons under the material', button: (n: number) => `Button ${n}`, buttonTitle: (n: number) => `Button ${n}, text`,
    buttonUrl: (n: number) => `Button ${n}, address`, comment_replies: 'Replies under the comment', reply: (n: number) => `Reply ${n}`,
    media_ids: 'Posts', profile: 'Text rules', texts: 'Texts', key: 'Name in the address',
  },
  ru: {
    aliases: 'Слова', greetings: 'Приветствия', greeting: (n: number) => `Приветствие ${n}`, greeting_button: 'Кнопка первого сообщения',
    not_subscribed: 'Сообщение тем, кто не подписан', recheck_button: 'Кнопка повторной проверки', material: 'Сообщение с материалом',
    material_buttons: 'Кнопки под материалом', button: (n: number) => `Кнопка ${n}`, buttonTitle: (n: number) => `Кнопка ${n}, надпись`,
    buttonUrl: (n: number) => `Кнопка ${n}, адрес`, comment_replies: 'Ответы под комментарием', reply: (n: number) => `Ответ ${n}`,
    media_ids: 'Посты', profile: 'Правила для текстов', texts: 'Тексты', key: 'Имя в адресе',
  },
})

const ISSUES = messages<Record<IssueKind, (a: string, b: string) => string>>({
  en: {
    empty: () => 'Fill this in.', long: (now, max) => `Too long: ${now} characters, and ${max} fit.`,
    braces: () => 'Only {name} may stand in curly brackets.', noLinks: () => 'A link cannot be here. Links go into the material.',
    emoji: () => 'Leave one emoji at most.', period: () => 'A button does not end with a period.', buttonEmoji: () => 'A button cannot have emoji.',
    https: () => 'The address has to start with https:// and have no spaces.', twice: (value) => `The same text twice: “${value}”.`,
    fallback: (word) => `Tell the person here to write “${word}” in Direct, in case the message did not arrive.`,
    aliasCount: () => 'Give from 1 to 50 words.', aliasEmpty: () => 'A word needs at least two letters or digits.',
    greetingCount: () => 'Exactly 20 different greetings are needed, so that Instagram does not take them for spam.',
    greetingRange: () => 'Give from 1 to 20 greetings.',
    replyCount: () => 'From 10 to 15 different replies are needed, so that Instagram does not take them for spam.',
    replyRange: () => 'Give up to 15 replies.', buttonCount: () => 'Under the material there are from one to three buttons.',
    digits: () => 'A post number has digits only.', samePost: () => 'The same post is listed twice.',
    taken: (word, key) => `“${word}” already belongs to the code word “${key}”.`,
    repeats: (key, value) => `The code word “${key}” already sends this text: “${value}”. Every code word needs its own texts.`,
    other: (message) => message,
  },
  ru: {
    empty: () => 'Заполните это поле.', long: (now, max) => `Слишком длинно: ${now} ${plural(+now, 'знак', 'знака', 'знаков')}, а помещается ${max}.`,
    braces: () => 'В фигурных скобках может стоять только {name}.', noLinks: () => 'Здесь не может быть ссылки. Ссылки указывают в материале.',
    emoji: () => 'Оставьте не больше одного эмодзи.', period: () => 'На кнопке в конце не ставят точку.', buttonEmoji: () => 'На кнопке не может быть эмодзи.',
    https: () => 'Адрес должен начинаться с https:// и быть без пробелов.', twice: (value) => `Один и тот же текст встречается дважды: «${value}».`,
    fallback: (word) => `Подскажите здесь человеку, что можно написать «${word}» в директ, если сообщение не пришло.`,
    aliasCount: () => 'Укажите от 1 до 50 слов.', aliasEmpty: () => 'В слове должно быть хотя бы две буквы или цифры.',
    greetingCount: () => 'Нужно ровно 20 разных приветствий, чтобы Instagram не принял их за спам.',
    greetingRange: () => 'Напишите от 1 до 20 приветствий.',
    replyCount: () => 'Нужно от 10 до 15 разных ответов, чтобы Instagram не принял их за спам.',
    replyRange: () => 'Напишите не больше 15 ответов.', buttonCount: () => 'Под материалом бывает от одной до трёх кнопок.',
    digits: () => 'Номер поста состоит только из цифр.', samePost: () => 'Один и тот же пост указан дважды.',
    taken: (word, key) => `Слово «${word}» уже занято кодовым словом «${key}».`,
    repeats: (key, value) => `Кодовое слово «${key}» уже отправляет такой текст: «${value}». У каждого слова тексты должны быть свои.`,
    other: (message) => message,
  },
})

/** What the server found, in the language of the person. */
export function useIssueText(): (issue: ErrorDetail) => string {
  const t = useMessages(ISSUES)
  return (issue) => { const { kind, a, b } = parseIssue(issue); return t[kind](a, b) }
}

/** A text of a message, with the place of the username shown as a word chip. */
export function Sample({ children }: { children: string }) {
  const t = useMessages(M)
  return <>{children.split('{name}').map((part, index) => <Fragment key={index}>{index > 0 && <span className="variable">{t.username}</span>}{part}</Fragment>)}</>
}

/** One message of the account, as the person sees it in Direct. */
/** `links` is for buttons that open an address; the others only answer the bot and carry no icon. */
export function Bubble({ text, buttons = [], links }: { text: string; buttons?: string[]; links?: boolean }) {
  const account = useAccountName()
  return (
    <div className="chat__row">
      <Avatar name={account || 'Instagram'} size={24} face={account ? 'own' : undefined} />
      <div className="chat__bubble">
        <p><Sample>{text || '…'}</Sample></p>
        {buttons.length > 0 && <div className="chat__buttons">{buttons.map((title, index) => <span key={index}>{links && <Link2 size={14} aria-hidden />}{title || '…'}</span>)}</div>}
      </div>
    </div>
  )
}

export const BackLink = ({ to, label }: { to?: string; label?: string }) => {
  const t = useMessages(M)
  return <a className="back" href={to ?? href('words')}><ArrowLeft size={16} aria-hidden />{label ?? t.all}</a>
}

/** Puts the requests in order: what was asked for after a switch ended knows its result, what was asked for before may not. */
let clock = 0
type Asked<T> = T & { asked?: number }

export async function loadWord(key: string, signal?: AbortSignal): Promise<Asked<Word>> {
  const asked = ++clock
  return { ...await call<Word>(path(key), { signal }), asked }
}

export async function loadWords(signal?: AbortSignal): Promise<Asked<WordSummary>[]> {
  const asked = ++clock
  return (await call<WordSummary[]>(path(), { signal })).map((word) => ({ ...word, asked }))
}

export const useWord = (key: string) => useResource(`word:${key}`, (signal) => loadWord(key, signal))

/** What stands on a page of one word until the word is here. */
export function Waiting({ error, reload }: { error: unknown; reload: () => void }) {
  const t = useMessages(M)
  const common = useCommon()
  const errorText = useErrorText()
  const lost = error instanceof ApiError && error.status === 404
  return (
    <div className="page words">
      <BackLink />
      {lost ? <Empty icon={MessageSquareQuote} title={t.missing} text={t.missingText} />
        : error !== undefined ? <Notice tone="danger" action={<Button size="s" onClick={reload}>{common.retry}</Button>}>{errorText(error)}</Notice>
          : <div className="words-waiting" aria-busy><Skeleton height={34} width={240} /><Skeleton height={130} /><Skeleton height={170} /><Skeleton height={130} /></div>}
    </div>
  )
}

/** What a switch asks for and what the last one found, by word. Kept outside the pages, so that every switch of a word
 *  reads the same and coming back does not free it. 'unknown': the server answered neither the switch nor the check. */
type State = boolean | 'unknown'
const sending = new Map<string, State>()
const found = new Map<string, { state: State; at: number }>()
/** A word of one account, as one key sees it, is not the word of that name elsewhere. */
const place = (key: string) => `${BASE}\n${getToken()}\n${key}`
let version = 0
const watching = new Set<() => void>()
const watch = (changed: () => void) => { watching.add(changed); return () => { watching.delete(changed) } }
const changed = () => { version += 1; watching.forEach((tell) => tell()) }

/** What a switch of this word shows now. */
export function switchState(word: { key: string; active: boolean | null; asked?: number }): { active: boolean; unknown: boolean; busy: boolean } {
  const id = place(word.key)
  const going = sending.get(id)
  const last = found.get(id)
  const state = going ?? (last && last.at > (word.asked ?? 0) ? last.state : !!word.active)
  return { active: state === true, unknown: state === 'unknown', busy: going !== undefined }
}

export function useSwitchState() {
  useSyncExternalStore(watch, () => version, () => version)
  return switchState
}

/** Sends a switch. `state` is what the server has now; a refusal leaves it out, because nothing has changed. */
export async function sendSwitch(key: string, active: boolean): Promise<{ state?: State; error?: unknown }> {
  const id = place(key)
  sending.set(id, active)
  changed()
  let state: State | undefined, failure: unknown
  try {
    state = !!(await request<WordSummary>('POST', `${path(key)}/active`, { body: { active } })).active
    found.set(id, { state, at: ++clock })
  } catch (error) {
    failure = error
    if (!(error instanceof ApiError && error.status < 500)) {
      // No answer of the server: it may have switched the word or not, so it is asked.
      const at = ++clock
      state = await loadWord(key).then((word) => !!word.active, () => 'unknown' as const)
      found.set(id, { state, at })
    }
  }
  sending.delete(id)
  changed()
  return { state, error: failure }
}

/** Asks again about a word whose state nobody knows. Without an answer it stays unknown. */
export async function checkSwitch(key: string): Promise<void> {
  const id = place(key)
  sending.set(id, 'unknown')
  changed()
  try {
    const word = await loadWord(key)
    found.set(id, { state: !!word.active, at: word.asked! })
  } finally {
    sending.delete(id)
    changed()
  }
}

/** Switching off is asked about, because people lose the answer. What is shown in the end is what the server has. */
export function useSwitch() {
  const t = useMessages(M)
  const errorText = useErrorText()
  const { toast, confirm } = useFeedback()
  const stateOf = useSwitchState()
  const toggle = async (key: string, word: string, active: boolean) => {
    if (!active && !await confirm({ title: t.offTitle(word), text: t.offText, action: t.offAction, danger: true })) return
    const { state, error } = await sendSwitch(key, active)
    if (error === undefined || state === active) toast(state ? t.turnedOn : t.turnedOff)
    else if (state !== 'unknown') toast(errorText(error), 'danger')
  }
  const check = (key: string) => checkSwitch(key).catch((error: unknown) => toast(errorText(error), 'danger'))
  return Object.assign(toggle, { stateOf, check })
}

/** Stands in the place of a switch while nobody knows its state. */
export function SwitchUnknown({ busy, onCheck }: { busy: boolean; onCheck: () => void }) {
  const t = useMessages(M)
  return <span className="words-unknown" role="status"><span>{t.unknownState}</span><Button size="s" busy={busy} onClick={onCheck}>{t.checkAgain}</Button></span>
}

/** A bar that stays at the bottom of the page: what the state is, and the buttons that change it. */
export function Bar({ note, children }: { note?: ReactNode; children: ReactNode }) {
  return <div className="words-bar"><div className="words-bar__inner"><div className="words-bar__note" role="status">{note}</div><div className="words-bar__actions">{children}</div></div></div>
}

/** The copy kept in this tab goes with the draft that was published or discarded, unless it holds something else. */
export const dropSent = (key: string, spec: WordSpec) =>
  dropKeptDraftIf<{ spec: WordSpec }>(`word:${key}`, (kept) => sameSpec(kept.spec, spec))

/** Drops the draft that is on the screen. 'moved': the server holds another one by now, and it stays. */
export async function deleteDraft(key: string, draft: { revision: string; spec: WordSpec }): Promise<'gone' | 'moved'> {
  try {
    await request('DELETE', `${path(key)}/draft`, { headers: { 'If-Match': draft.revision } })
  } catch (error) {
    if (error instanceof ApiError && error.status === 409) return 'moved'
    if (!(error instanceof ApiError && error.status === 404)) throw error
  }
  dropSent(key, draft.spec)
  return 'gone'
}

/** Throwing a draft away is asked about. A word that was never published goes with it. */
export function useDiscard() {
  const t = useMessages(M)
  const errorText = useErrorText()
  const { toast, confirm } = useFeedback()
  return async (word: Word, moved: () => void) => {
    if (!word.draft || !await confirm({ title: t.discardTitle, text: word.live ? t.discardText : t.discardNewText, action: t.discard, danger: true })) return
    try {
      if (await deleteDraft(word.key, word.draft) === 'moved') return moved()
      toast(t.discarded)
      go(...(word.live ? ['words', word.key] : ['words']) as [string])
    } catch (error) { toast(errorText(error), 'danger') }
  }
}

/** The name of a field, or of one item of it, by the pointer the server uses. */
export function useFieldName(): (pointer: string) => string {
  const t = useMessages(FIELDS)
  return (pointer) => {
    const [, field = '', index, part] = pointer.split('/')
    const n = Number(index) + 1
    if (field === 'greetings' && index) return t.greeting(n)
    if (field === 'comment_replies' && index) return t.reply(n)
    if (field === 'material_buttons' && index) return part === 'url' ? t.buttonUrl(n) : part === 'title' ? t.buttonTitle(n) : t.button(n)
    return (t as unknown as Record<string, string>)[field] ?? field
  }
}
