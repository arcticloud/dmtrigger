/** One outgoing message: the editor and the chat preview, shared by broadcasts and sequences. */
import { useRef, useState, type ReactNode } from 'react'
import { Link2, Plus, Trash2, UserRound } from 'lucide-react'
import { messages, useMessages } from '../i18n'
import type { Field as CustomField, OutboundText } from '../types'
import { Avatar, Button, Field, IconButton, Input, Menu, Textarea } from './index'
import './message.css'

export const MAX_BUTTONS = 3
const TITLE_MAX = 20
const TEXT_WITH_BUTTONS = 640
const TEXT_BYTES = 1000

const M = messages({
  en: {
    text: 'Message text', placeholder: 'Write as you would write to one person', buttonTitle: 'Button text', buttonUrl: 'Link',
    titlePlaceholder: 'Watch the lesson', addButton: 'Add a link button', removeButton: 'Remove this button',
    buttonsHint: 'Up to 3 buttons under the message. Each one opens a page.',
    needText: 'Write the message first.', tooLong: 'The text is too long for one Instagram message. Shorten it a little.',
    needTitle: 'Give the button a name.', longTitle: 'A button name fits 20 characters.', needUrl: 'Paste the link this button opens.',
    badUrl: 'This does not look like a link.', httpsOnly: 'Instagram opens only links that start with https://.',
    left: (n: number) => `About ${n} characters left`,
    insert: 'Add a personal detail', firstName: 'Name', username: 'Username', email: 'Email',
    filled: 'Each person sees their own details here. If something is not known about a person, that place stays empty.',
    badName: 'We do not know what to put in place of {{…}}. Choose a detail from the list or delete the brackets.',
    empty: 'Your message will appear here', untitled: 'Button', you: 'Your account',
  },
  ru: {
    text: 'Текст сообщения', placeholder: 'Напишите так, как написали бы одному человеку', buttonTitle: 'Текст на кнопке', buttonUrl: 'Ссылка',
    titlePlaceholder: 'Смотреть урок', addButton: 'Добавить кнопку со ссылкой', removeButton: 'Убрать эту кнопку',
    buttonsHint: 'Под сообщением помещается до трёх кнопок. Каждая открывает страницу.',
    needText: 'Сначала напишите сообщение.', tooLong: 'Текст не помещается в одно сообщение Instagram. Сократите его немного.',
    needTitle: 'Напишите, что будет на кнопке.', longTitle: 'На кнопке помещается 20 символов.', needUrl: 'Вставьте ссылку, которую откроет кнопка.',
    badUrl: 'Это не похоже на ссылку.', httpsOnly: 'Instagram открывает только ссылки, которые начинаются с https://.',
    left: (n: number) => `Осталось примерно ${n} символов`,
    insert: 'Вставить данные человека', firstName: 'Имя', username: 'Ник', email: 'Почта',
    filled: 'Каждый увидит здесь свои данные. Если о человеке чего-то не известно, на этом месте будет пусто.',
    badName: 'Непонятно, что подставить вместо {{…}}. Выберите данные из списка или удалите скобки.',
    empty: 'Здесь появится ваше сообщение', untitled: 'Кнопка', you: 'Ваш аккаунт',
  },
})

export interface LinkButton { title: string; url: string }
export interface MessageDraft { text: string; buttons: LinkButton[] }

export const emptyMessage = (): MessageDraft => ({ text: '', buttons: [] })
export const toDraft = (message: OutboundText): MessageDraft => ({ text: message.text, buttons: message.buttons ?? [] })
export const fromDraft = ({ text, buttons }: MessageDraft): OutboundText =>
  buttons.length ? { text, buttons: buttons.map(({ title, url }) => ({ title: title.trim(), url: url.trim() })) } : { text }

const VARIABLE = /\{\{\s*([^{}\s]+)\s*\}\}/g
/** The names a flow message knows that have a value outside a flow too. */
const KNOWN = /^(contact\.(username|first_name|email|ig_id|tags|optin)|field\.\w[\w-]{0,63}|now)$/
const DETAILS = [['contact.first_name', 'firstName'], ['contact.username', 'username'], ['contact.email', 'email']] as const
const variables = (text: string) => [...text.matchAll(VARIABLE)].map((match) => match[1])

type Problem = 'needText' | 'badName' | 'tooLong' | 'needTitle' | 'longTitle' | 'needUrl' | 'badUrl' | 'httpsOnly'
const length = (value: string) => [...value].length
const bytes = (value: string) => new TextEncoder().encode(value).length

export function textProblem({ text, buttons }: MessageDraft): Problem | null {
  if (!text.trim()) return 'needText'
  if (buttons.length ? length(text) > TEXT_WITH_BUTTONS : bytes(text) > TEXT_BYTES) return 'tooLong'
  return variables(text).every((name) => KNOWN.test(name)) && !/\{\{|\}\}/.test(text.replace(VARIABLE, '')) ? null : 'badName'
}
function titleProblem({ title }: LinkButton): Problem | null {
  return !title.trim() ? 'needTitle' : length(title.trim()) > TITLE_MAX ? 'longTitle' : null
}
/** Why Instagram would not open this address. */
export function linkProblem(address: string): 'needUrl' | 'badUrl' | 'httpsOnly' | null {
  const value = address.trim()
  if (!value) return 'needUrl'
  if (/\s/.test(value) || !URL.canParse(value)) return 'badUrl'
  const parsed = new URL(value)
  if (parsed.protocol !== 'https:') return 'httpsOnly'
  return parsed.username || parsed.password || value.includes('{{') ? 'badUrl' : null
}
/** People type "example.com" and mean "https://example.com". */
export const withHttps = (address: string) => /^[\w-]+(\.[\w-]+)+([/?#:]|$)/.test(address.trim()) ? `https://${address.trim()}` : address
export const buttonReady = (button: LinkButton) => !titleProblem(button) && !linkProblem(button.url)
export const messageReady = (draft: MessageDraft) => !textProblem(draft) && draft.buttons.every(buttonReady)

/** Characters left, shown only when the end is near: Instagram counts bytes, so Cyrillic fits half as much. */
function roomLeft({ text, buttons }: MessageDraft): number | null {
  if (buttons.length) return length(text) > TEXT_WITH_BUTTONS * .7 ? TEXT_WITH_BUTTONS - length(text) : null
  const used = bytes(text)
  return used > TEXT_BYTES * .7 ? Math.floor((TEXT_BYTES - used) / (used / length(text))) : null
}

export function MessageEditor({ value, onChange, fields = [], showProblems = false, rows = 4 }: {
  value: MessageDraft; onChange: (next: MessageDraft) => void; fields?: CustomField[]; showProblems?: boolean; rows?: number
}) {
  const t = useMessages(M)
  const [left, setLeft] = useState<ReadonlySet<string>>(new Set())
  const leave = (field: string) => setLeft((all) => new Set(all).add(field))
  const say = (field: string, problem: Problem | null) => problem && (showProblems || left.has(field)) ? t[problem] : null
  const setButton = (index: number, patch: Partial<LinkButton>) =>
    onChange({ ...value, buttons: value.buttons.map((button, at) => at === index ? { ...button, ...patch } : button) })
  const finishUrl = (index: number) => {
    const { url } = value.buttons[index]
    if (withHttps(url) !== url) setButton(index, { url: withHttps(url) })
    leave(`url${index}`)
  }
  // The detail goes where the person was typing, or to the end when they have not typed yet.
  const area = useRef<HTMLTextAreaElement | null>(null)
  const insert = (name: string) => {
    const { current } = area
    const [from, to] = current ? [current.selectionStart, current.selectionEnd] : [value.text.length, value.text.length]
    const piece = `{{${name}}}`
    onChange({ ...value, text: value.text.slice(0, from) + piece + value.text.slice(to) })
    requestAnimationFrame(() => { current?.focus(); current?.setSelectionRange(from + piece.length, from + piece.length) })
  }
  const problem = textProblem(value)
  const room = roomLeft(value)
  return (
    <div className="message-editor">
      <Field label={t.text} error={problem === 'tooLong' ? t.tooLong : say('text', problem)}
        hint={problem !== 'badName' && variables(value.text).length > 0 ? t.filled : room !== null ? t.left(room) : undefined}>
        {(props) => <Textarea {...props} rows={rows} value={value.text} placeholder={t.placeholder} onFocus={(event) => { area.current = event.currentTarget }} onBlur={() => leave('text')}
          onChange={(event) => onChange({ ...value, text: event.target.value })} />}
      </Field>
      {value.buttons.map((button, index) => (
        <div className="message-editor__button" key={index}>
          <Field label={t.buttonTitle} error={say(`title${index}`, titleProblem(button))}>
            {(props) => <Input {...props} value={button.title} maxLength={40} placeholder={t.titlePlaceholder} onBlur={() => leave(`title${index}`)}
              onChange={(event) => setButton(index, { title: event.target.value })} />}
          </Field>
          <Field label={t.buttonUrl} error={say(`url${index}`, linkProblem(button.url))}>
            {(props) => <Input {...props} type="url" inputMode="url" value={button.url} placeholder="https://" onBlur={() => finishUrl(index)}
              onChange={(event) => setButton(index, { url: event.target.value })} />}
          </Field>
          <IconButton label={t.removeButton} icon={Trash2} onClick={() => {
            setLeft(new Set([...left].filter((field) => field === 'text')))
            onChange({ ...value, buttons: value.buttons.filter((_, at) => at !== index) })
          }} />
        </div>
      ))}
      <div className="message-editor__add">
        <Menu trigger={(props) => <Button {...props} size="s" variant="ghost" icon={UserRound}>{t.insert}</Button>} items={[
          ...DETAILS.map(([name, label]) => ({ label: t[label], onSelect: () => insert(name) })),
          ...fields.map((field) => ({ label: field.name, onSelect: () => insert(`field.${field.key}`) })),
        ]} />
        {value.buttons.length < MAX_BUTTONS && <Button size="s" variant="ghost" icon={Plus} onClick={() => onChange({ ...value, buttons: [...value.buttons, { title: '', url: '' }] })}>{t.addButton}</Button>}
        {!value.buttons.length && <span className="field__hint">{t.buttonsHint}</span>}
      </div>
    </div>
  )
}

/** The text with every variable shown as the name of the detail that will stand there. */
export function MessageText({ text, fields = [] }: { text: string; fields?: CustomField[] }) {
  const t = useMessages(M)
  const label = (name: string) => {
    const detail = DETAILS.find(([known]) => known === name)
    return detail ? t[detail[1]] : fields.find((field) => name === `field.${field.key}`)?.name ?? name.replace(/^\w+\./, '')
  }
  // split() with one group in the pattern puts the names at the odd places.
  return text.split(VARIABLE).map((part, index) => index % 2 ? <span className="variable" key={index}>{label(part)}</span> : part)
}

/** The conversation as the person sees it: the account writes from the left. `before` is a divider above the bubble. */
export function ChatPreview({ account, items, label, fields }: {
  account?: string | null; items: { id: string | number; message: MessageDraft; before?: ReactNode }[]; label: string; fields?: CustomField[]
}) {
  const t = useMessages(M)
  const name = account || t.you
  return (
    <figure className="chat" aria-label={label}>
      <figcaption className="chat__head"><Avatar name={name} size={30} face={account ? 'own' : undefined} /><span className="truncate">{name}</span></figcaption>
      <div className="chat__body">
        {items.map(({ id, message, before }) => (
          <div className="chat__item" key={id}>
            {before && <p className="chat__time">{before}</p>}
            <div className="chat__row">
              <Avatar name={name} size={24} face={account ? 'own' : undefined} />
              <div className="chat__bubble" data-empty={!message.text.trim() || undefined}>
                <p>{message.text.trim() ? <MessageText text={message.text} fields={fields} /> : t.empty}</p>
                {message.buttons.length > 0 && (
                  <div className="chat__buttons">
                    {message.buttons.map((button, index) => <span key={index}><Link2 size={14} aria-hidden />{button.title.trim() || t.untitled}</span>)}
                  </div>
                )}
              </div>
            </div>
          </div>
        ))}
      </div>
    </figure>
  )
}
