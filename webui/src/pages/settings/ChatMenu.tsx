/** Questions a person can tap before the first message, and the menu inside the chat. */
import { useEffect, useRef, useState } from 'react'
import { ArrowDown, ArrowLeft, ArrowUp, Link2, Menu as MenuIcon, Plus, Trash2 } from 'lucide-react'
import { messages, useCommon, useMessages } from '../../i18n'
import { useErrorText, useResource } from '../../lib/data'
import { useRole } from '../../lib/role'
import { href } from '../../lib/router'
import type { MessagingProfile, ProfileFlowStatus } from '../../types'
import { Avatar, Button, Field, IconButton, Input, Notice, Segmented, Select, Skeleton, useFeedback } from '../../ui'
import { useAccountName, useKeptDraft, usePolling } from '../../ui/hooks'
import { withHttps } from '../../ui/Message'
import { loadLink } from './connection'
import { ProfileSync } from './ProfileSync'
import { DRAFT, LIMITS, loadFlows, loadProfile, newLine, problemIn, refusals, saveProfile, size, toForm, type Draft, type Line, type LineField, type Part, type Problem } from './profile'
import './chatmenu.css'

const M = messages({
  en: {
    back: 'Settings', title: 'Chat menu', hint: 'Give people something to tap, so they do not have to think what to write.', unsaved: 'Not saved yet',
    restored: 'These are your unsaved changes from last time.', drop: 'Drop them', fix: 'Some fields still need your attention. They are marked below.',
    moved: 'Some lines were deleted in another window. Save once more, and they come back as new ones.', flowsFailed: 'The list of flows did not load, so you cannot choose one now.',
    starters: 'Questions before the first message', startersHint: 'A person who opens the chat with you for the first time sees them and can tap one instead of typing. Instagram does not show these questions on a computer.',
    menu: 'Menu in the chat', menuHint: 'It is always at hand while a person talks to you. Chats that are already open get a changed menu with a delay.',
    count: (n: number, max: number) => `${n} of ${max}`, noStarters: 'There are no questions yet. Add what people ask you most often.', noMenu: 'There is no menu yet. Add what people come back for, for example your prices or your website.',
    addStarter: 'Add a question', addMenu: 'Add a menu item', fullStarters: 'Instagram shows no more than 4 questions.', fullMenu: 'Five items are enough for a menu, and Meta advises against more.',
    starter: (n: number) => `Question ${n}`, item: (n: number) => `Menu item ${n}`, starterExample: 'How do I get the free guide?', itemExample: 'Prices', up: 'Move up', down: 'Move down', remove: 'Delete',
    tap: 'What a tap does', startsFlow: 'Starts a flow', opensLink: 'Opens a link', flow: 'Flow that starts', url: 'Link', choose: 'Choose a flow', deleted: 'Deleted flow', off: (name: string) => `${name} (not running)`,
    stopped: 'This flow is not running, so a tap does not start it. The bot treats the tap as an ordinary message with this text.', openFlow: 'Open the flow',
    missing: 'The flow behind this line was deleted, so the bot treats a tap as an ordinary message with this text. Choose another flow or delete the line, otherwise nothing here can be saved.', openFlows: 'Open flows',
    needText: 'Write what people will see here.', longText: (max: number) => `This does not fit. Shorten it to ${max} characters.`, oddText: 'There is a character here that cannot be used, for example an emoji made of several parts. Delete it and save again.',
    template: 'Names and other personal details cannot stand here, because everyone sees the same text.', needFlow: 'Choose the flow that starts.', goneFlow: 'This flow was deleted. Choose another one.',
    needUrl: 'Paste the link that opens.', badUrl: 'This does not look like a link.', httpsOnly: 'Instagram opens only links that start with https://.', refused: 'The server did not accept this. Change it and save again.',
    preview: 'What a person sees', newChat: 'New chat', openMenu: 'Open menu', you: 'Your account', blankStarter: 'Your question', blankItem: 'Menu item', message: 'Message…',
    previewNoStarters: 'Without questions a new chat starts empty.', previewNoMenu: 'Without items there is no menu button in the chat.',
  },
  ru: {
    back: 'Настройки', title: 'Меню в чате', hint: 'Дайте людям готовые кнопки, чтобы им не пришлось придумывать, что написать.', unsaved: 'Ещё не сохранено',
    restored: 'Это ваши несохранённые изменения с прошлого раза.', drop: 'Убрать их', fix: 'Нужно поправить несколько полей, они отмечены ниже.',
    moved: 'Часть строк удалили в другом окне. Сохраните ещё раз, и они вернутся как новые.', flowsFailed: 'Список сценариев не загрузился, поэтому выбрать сценарий сейчас нельзя.',
    starters: 'Вопросы до первого сообщения', startersHint: 'Их видит человек, который впервые открыл чат с вами. Он может нажать на вопрос, и печатать ничего не нужно. На компьютере Instagram эти вопросы не показывает.',
    menu: 'Меню внутри чата', menuHint: 'Оно всегда под рукой, пока человек с вами переписывается. В уже открытых чатах изменённое меню появляется с задержкой.',
    count: (n: number, max: number) => `${n} из ${max}`, noStarters: 'Вопросов пока нет. Добавьте то, о чём вас чаще всего спрашивают.', noMenu: 'Меню пока нет. Добавьте то, за чем люди возвращаются, например цены или ваш сайт.',
    addStarter: 'Добавить вопрос', addMenu: 'Добавить пункт меню', fullStarters: 'Instagram показывает не больше четырёх вопросов.', fullMenu: 'Для меню хватит пяти пунктов, больше Meta не советует.',
    starter: (n: number) => `Вопрос ${n}`, item: (n: number) => `Пункт меню ${n}`, starterExample: 'Как получить бесплатный гайд?', itemExample: 'Цены', up: 'Поднять выше', down: 'Опустить ниже', remove: 'Удалить',
    tap: 'Что будет после нажатия', startsFlow: 'Запустится сценарий', opensLink: 'Откроется ссылка', flow: 'Какой сценарий запустится', url: 'Ссылка', choose: 'Выберите сценарий', deleted: 'Удалённый сценарий', off: (name: string) => `${name} (не запущен)`,
    stopped: 'Этот сценарий не запущен, поэтому после нажатия он не начнётся. Для бота такое нажатие будет обычным сообщением с этим текстом.', openFlow: 'Открыть сценарий',
    missing: 'Сценарий для этой строки удалён, поэтому для бота нажатие будет обычным сообщением с этим текстом. Выберите другой сценарий или удалите строку, иначе сохранить изменения не получится.', openFlows: 'Открыть сценарии',
    needText: 'Напишите, что увидят люди.', longText: (max: number) => `Столько текста не поместится. Сократите его до ${max} символов.`, oddText: 'Здесь есть символ, который нельзя использовать, например составной смайлик. Удалите его и сохраните ещё раз.',
    template: 'Имя и другие данные человека сюда не подставить, потому что все видят один и тот же текст.', needFlow: 'Выберите сценарий, который запустится.', goneFlow: 'Этот сценарий удалён. Выберите другой.',
    needUrl: 'Вставьте ссылку, которая откроется.', badUrl: 'Это не похоже на ссылку.', httpsOnly: 'Instagram открывает только ссылки, которые начинаются с https://.', refused: 'Сервер это не принял. Измените поле и сохраните ещё раз.',
    preview: 'Что видит человек', newChat: 'Новый чат', openMenu: 'Открытое меню', you: 'Ваш аккаунт', blankStarter: 'Ваш вопрос', blankItem: 'Пункт меню', message: 'Сообщение…',
    previewNoStarters: 'Без вопросов новый чат открывается пустым.', previewNoMenu: 'Пока пунктов нет, кнопки меню в чате тоже нет.',
  },
})

const PARTS = ['starters', 'menu'] as const
const FIELDS = ['text', 'flow', 'url'] as const

const Back = () => <a className="back" href={href('settings')}><ArrowLeft size={16} aria-hidden />{useMessages(M).back}</a>

export function ChatMenu() {
  const common = useCommon()
  const errorText = useErrorText()
  const t = useMessages(M)
  const { canEdit } = useRole()
  const profile = useResource('messaging-profile', loadProfile)
  if (profile.data) return canEdit ? <Editor profile={profile.data} onChange={profile.setData} /> : <Reader profile={profile.data} reload={profile.reload} />
  return (
    <div className="page">
      <Back />
      <header className="compose-head"><h1 className="compose-head__title">{t.title}</h1></header>
      {profile.error !== undefined ? <Notice tone="danger" action={<Button size="s" onClick={profile.reload}>{common.retry}</Button>}>{errorText(profile.error)}</Notice>
        : <div className="compose"><div className="chat-lines"><Skeleton height={64} /><Skeleton height={300} /><Skeleton height={300} /></div><Skeleton height={460} /></div>}
    </div>
  )
}

function Editor({ profile, onChange }: { profile: MessagingProfile; onChange: (next: MessagingProfile | ((now?: MessagingProfile) => MessagingProfile | undefined)) => void }) {
  const t = useMessages(M)
  const common = useCommon()
  const errorText = useErrorText()
  const { toast } = useFeedback()
  const saved = toForm(profile)
  const { draft, setDraft, dirty, restored, reset } = useKeptDraft<Draft>(DRAFT, saved, true)
  const flows = useResource('all-flows', loadFlows)
  const link = useResource('link', loadLink)
  const account = useAccountName()
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState<'fix' | 'moved' | null>(null)
  const [visited, setVisited] = useState<ReadonlySet<string>>(new Set())
  const [refused, setRefused] = useState<Record<string, Problem>>({})
  const [added, setAdded] = useState<string | null>(null)
  const [shown, setShown] = useState<Part>('starters')
  const problems = notice === 'fix'
  // An effect, because the fields are disabled until a refused save has been drawn.
  const [missed, setMissed] = useState(0)
  useEffect(() => { if (missed) document.querySelector<HTMLElement>('.chat-lines [aria-invalid="true"]')?.focus() }, [missed])

  // An answer that was asked for before a save would bring the old state back.
  const saves = useRef(0)
  usePolling(() => {
    const turn = saves.current
    loadProfile().then(({ sync }) => { if (turn === saves.current) onChange((now) => now && { ...now, sync }) }, () => {})
  }, 4000, profile.sync.status === 'pending' && !busy)

  const statusOf = (line: Line): ProfileFlowStatus | null => {
    if (line.type !== 'flow' || !line.flow) return null
    if (flows.data) { const flow = flows.data.find(({ id }) => id === line.flow); return !flow ? 'missing' : flow.active_version === null ? 'stopped' : 'active' }
    const known = [...profile.starters, ...profile.menu].find((item) => 'flow_id' in item && item.flow_id === line.flow)
    return known && 'flow_status' in known ? known.flow_status : null
  }
  const problemOf = (part: Part, line: Line, field: LineField) => refused[`${line.key}.${field}`] ?? problemIn(line, field, LIMITS[part].text, statusOf(line) === 'missing')

  const setLines = (part: Part, lines: Line[]) => setDraft((now) => ({ ...now, [part]: lines }))
  const patch = (part: Part, key: string, change: Partial<Line>) => {
    setLines(part, draft[part].map((line) => line.key === key ? { ...line, ...change } : line))
    setRefused((all) => Object.fromEntries(Object.entries(all).filter(([name]) => !name.startsWith(`${key}.`))))
  }
  const move = (part: Part, from: number, to: number) => { const lines = [...draft[part]]; lines.splice(to, 0, ...lines.splice(from, 1)); setLines(part, lines) }
  const add = (part: Part) => { const line = newLine(); setAdded(line.key); setShown(part); setLines(part, [...draft[part], line]) }

  const showProblems = () => { setNotice('fix'); setMissed((n) => n + 1) }
  const store = async () => {
    if (PARTS.some((part) => draft[part].some((line) => FIELDS.some((field) => problemOf(part, line, field))))) return showProblems()
    setBusy(true)
    saves.current++
    try {
      const next = await saveProfile(draft)
      onChange(next)
      reset(toForm(next))
      setNotice(null)
      setVisited(new Set())
      toast(common.saved)
    } catch (error) {
      const found = refusals(error)
      const stale = new Set(found.filter(({ field }) => field === 'id').map(({ part, index }) => draft[part][index]?.key))
      const renew = (lines: Line[]) => lines.map(({ id, ...line }) => stale.has(line.key) || !id ? line : { ...line, id })
      if (stale.size) setDraft({ starters: renew(draft.starters), menu: renew(draft.menu) })
      const fields = found.filter(({ field }) => field !== 'id')
      setRefused(Object.fromEntries(fields.map(({ part, index, field, problem }) => [`${draft[part][index]?.key}.${field}`, problem])))
      if (fields.length) showProblems()
      else if (stale.size) setNotice('moved')
      else toast(errorText(error), 'danger')
    }
    setBusy(false)
  }

  const lines = (part: Part) => {
    const starters = part === 'starters'
    const list = draft[part]
    const { items, text: limit } = LIMITS[part]
    return (
      <section className="lines" onFocus={() => setShown(part)}>
        <header className="lines__head"><h2>{starters ? t.starters : t.menu}</h2><span className="num">{t.count(list.length, items)}</span></header>
        <p className="lines__hint">{starters ? t.startersHint : t.menuHint}</p>
        {list.length === 0 && <p className="lines__empty">{starters ? t.noStarters : t.noMenu}</p>}
        <div className="lines__list">
          {list.map((line, index) => {
            const say = (field: LineField) => {
              const problem = problemOf(part, line, field)
              if (!problem || !(problems || refused[`${line.key}.${field}`] || problem === 'longText' || visited.has(`${line.key}.${field}`))) return null
              return problem === 'longText' ? t.longText(limit) : t[problem]
            }
            const leave = (field: LineField) => setVisited((all) => new Set(all).add(`${line.key}.${field}`))
            const status = statusOf(line)
            const name = starters ? t.starter(index + 1) : t.item(index + 1)
            const length = size(line.text)
            return (
              <div className="line" key={line.key} role="group" aria-label={name}>
                <Field label={name} error={say('text')}>
                  {(props) => <span className="line__text"><Input {...props} autoFocus={line.key === added} value={line.text} placeholder={starters ? t.starterExample : t.itemExample} onBlur={() => leave('text')}
                    onChange={(event) => patch(part, line.key, { text: event.target.value })} /><span className="num" data-over={length > limit || undefined} aria-hidden>{length}/{limit}</span></span>}
                </Field>
                <div className="line__tools">
                  <IconButton size="s" label={t.up} icon={ArrowUp} disabled={index === 0} onClick={() => move(part, index, index - 1)} />
                  <IconButton size="s" label={t.down} icon={ArrowDown} disabled={index === list.length - 1} onClick={() => move(part, index, index + 1)} />
                  <IconButton size="s" label={t.remove} icon={Trash2} onClick={() => setLines(part, list.filter(({ key }) => key !== line.key))} />
                </div>
                {!starters && <Segmented label={t.tap} value={line.type} onChange={(type) => patch(part, line.key, { type })} options={[{ value: 'flow', label: t.startsFlow }, { value: 'url', label: t.opensLink }]} />}
                {line.type === 'url' ? (
                  <Field label={t.url} error={say('url')}>
                    {(props) => <Input {...props} type="url" inputMode="url" placeholder="https://" value={line.url} onChange={(event) => patch(part, line.key, { url: event.target.value })}
                      onBlur={() => { if (withHttps(line.url) !== line.url) patch(part, line.key, { url: withHttps(line.url) }); leave('url') }} />}
                  </Field>
                ) : (
                  <Field label={t.flow} error={say('flow')}>
                    {(props) => <Select {...props} value={line.flow} disabled={!flows.data} onChange={(event) => patch(part, line.key, { flow: event.target.value })}>
                      {(!line.flow || !flows.data) && <option value={line.flow} disabled>{line.flow ? common.loading : t.choose}</option>}
                      {status === 'missing' && flows.data && <option value={line.flow} disabled>{t.deleted}</option>}
                      {flows.data?.map((flow) => <option key={flow.id} value={flow.id}>{flow.active_version === null ? t.off(flow.name) : flow.name}</option>)}
                    </Select>}
                  </Field>
                )}
                {(status === 'stopped' || status === 'missing') && <Notice tone="warn">{status === 'stopped' ? t.stopped : t.missing}{' '}
                  <a href={status === 'stopped' ? href('flows', line.flow) : href('flows')}>{status === 'stopped' ? t.openFlow : t.openFlows}</a></Notice>}
              </div>
            )
          })}
        </div>
        {list.length < items ? <Button icon={Plus} onClick={() => add(part)}>{starters ? t.addStarter : t.addMenu}</Button> : <p className="lines__full">{starters ? t.fullStarters : t.fullMenu}</p>}
      </section>
    )
  }

  return (
    <div className="page">
      <Back />
      <header className="compose-head">
        <div className="chat-title"><h1 className="compose-head__title">{t.title}</h1><p>{t.hint}</p></div>
        {dirty && <span className="compose-head__state">{t.unsaved}</span>}
        <Button variant="primary" busy={busy} disabled={!dirty} onClick={() => void store()}>{common.save}</Button>
      </header>
      <div className="chat-notices" aria-live="polite">
        {link.data || link.error !== undefined || profile.sync.status === 'applied'
          ? <ProfileSync sync={profile.sync} dry={link.data?.connection.dry_run ?? false} empty={!profile.starters.length && !profile.menu.length} busy={busy} onAgain={dirty ? undefined : () => void store()} />
          : <Skeleton height={64} />}
        {restored && <Notice action={<Button size="s" variant="ghost" onClick={() => { reset(saved); setNotice(null); setRefused({}) }}>{t.drop}</Button>}>{t.restored}</Notice>}
        {notice && dirty && <Notice tone="warn">{t[notice]}</Notice>}
        {flows.error !== undefined && !flows.data && <Notice tone="danger" action={<Button size="s" onClick={flows.reload}>{common.retry}</Button>}>{t.flowsFailed}</Notice>}
      </div>
      <div className="compose">
        <fieldset className="chat-lines" disabled={busy}>{PARTS.map((part) => <div key={part}>{lines(part)}</div>)}</fieldset>
        <aside className="compose__side">
          <h2>{t.preview}</h2>
          <Segmented label={t.preview} value={shown} onChange={setShown} options={[{ value: 'starters', label: t.newChat }, { value: 'menu', label: t.openMenu }]} />
          <Phone draft={draft} shown={shown} account={account} />
        </aside>
      </div>
    </div>
  )
}

/** The same lines as text, for a key that may not change them. */
function Reader({ profile, reload }: { profile: MessagingProfile; reload: () => void }) {
  const t = useMessages(M)
  const common = useCommon()
  const flows = useResource('all-flows', loadFlows)
  const link = useResource('link', loadLink)
  const account = useAccountName()
  const [shown, setShown] = useState<Part>('starters')
  usePolling(reload, 4000, profile.sync.status === 'pending')
  const draft = toForm(profile)
  const { sync } = profile
  // What the other states say is advice for whoever saves this page.
  const told = sync.status === 'applied' ? !sync.dry_run : sync.status !== 'not_set' && link.data?.connection.dry_run === false
  const flowOf = (id: string) => {
    if (!flows.data) return flows.error === undefined ? common.loading : id
    const flow = flows.data.find((item) => item.id === id)
    return flow ? <a href={href('flows', id)}>{flow.active_version === null ? t.off(flow.name) : flow.name}</a> : t.deleted
  }
  return (
    <div className="page">
      <Back />
      <header className="compose-head"><h1 className="compose-head__title">{t.title}</h1></header>
      {told && <div className="chat-notices">
        <ProfileSync sync={sync} dry={false} empty={!profile.starters.length && !profile.menu.length} busy={false} /></div>}
      <div className="compose">
        <div className="chat-lines">{PARTS.map((part) => (
          <section key={part} className="lines">
            <header className="lines__head"><h2>{part === 'starters' ? t.starters : t.menu}</h2></header>
            {!draft[part].length && <p className="lines__empty">{part === 'starters' ? t.previewNoStarters : t.previewNoMenu}</p>}
            <ul className="lines__list">{draft[part].map((line) => (
              <li key={line.key} className="line line--text"><strong>{line.text}</strong>
                <span>{line.type === 'url' ? t.opensLink : t.startsFlow}: {line.type === 'url' ? <a href={line.url} target="_blank" rel="noreferrer">{line.url}</a> : flowOf(line.flow)}</span></li>
            ))}</ul>
          </section>
        ))}</div>
        <aside className="compose__side">
          <h2>{t.preview}</h2>
          <Segmented label={t.preview} value={shown} onChange={setShown} options={[{ value: 'starters', label: t.newChat }, { value: 'menu', label: t.openMenu }]} />
          <Phone draft={draft} shown={shown} account={account} />
        </aside>
      </div>
    </div>
  )
}

function Phone({ draft, shown, account }: { draft: Draft; shown: Part; account?: string | null }) {
  const t = useMessages(M)
  const name = account || t.you
  const starters = shown === 'starters'
  const list = draft[shown]
  return (
    <figure className="chat chat-phone" aria-label={starters ? t.newChat : t.openMenu}>
      <figcaption className="chat__head"><Avatar name={name} size={30} face={account ? 'own' : undefined} /><span className="truncate">{name}</span></figcaption>
      <div className="chat-phone__screen">
        <div className="chat-phone__who"><Avatar name={name} size={64} face={account ? 'own' : undefined} /><strong className="truncate">{name}</strong></div>
        {list.length === 0 ? <p className="chat-phone__none">{starters ? t.previewNoStarters : t.previewNoMenu}</p>
          : <ul className={starters ? 'chat-phone__questions' : 'chat-phone__menu'}>
            {list.map((line) => <li key={line.key} data-blank={!line.text.trim() || undefined}><span>{line.text.trim() || (starters ? t.blankStarter : t.blankItem)}</span>{line.type === 'url' && <Link2 size={15} aria-hidden />}</li>)}
          </ul>}
      </div>
      <div className="chat-phone__bar" aria-hidden>{draft.menu.length > 0 && <MenuIcon size={19} data-open={!starters || undefined} />}<span>{t.message}</span></div>
    </figure>
  )
}
