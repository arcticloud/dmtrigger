import { lazy, Suspense, useCallback, useEffect, useState, type ComponentType, type FormEvent } from 'react'
import { flushSync } from 'react-dom'
import {
  ArrowLeft, CalendarCheck, ChartNoAxesColumn, Clock3, Ellipsis, House, Languages, LogOut, Mail, Megaphone, MessageSquareQuote, MessagesSquare, Moon, Settings, Sun, Users, Workflow, type LucideIcon,
} from 'lucide-react'
import { AgentKey } from './AgentKey'
import { ApiError, call, forgetPerson, getToken, setToken } from './client'
import { messages, useCommon, useLang, useMessages } from './i18n'
import { afterSilence, arrives, closeSession, enterFromLink, enterWithKeyOfAnother, keepsKeyForm } from './lib/accounts'
import { COMMAND } from './lib/base'
import { ChannelProvider, useChannel } from './lib/channel'
import { useErrorText, useResource } from './lib/data'
import { askDoor, doorTo, useDoor } from './lib/door'
import { useLive } from './lib/live'
import { checkKey, RoleProvider } from './lib/role'
import { href, useRoute } from './lib/router'
import { useTheme } from './lib/theme'
import { Switcher } from './Switcher'
import { Button, Empty, Field, Input, Notice, Popover, Skeleton, useFeedback } from './ui'
import { Mark } from './ui/Mark'
import { useServices } from './pages/bookings/model'

const M = messages({
  en: {
    home: 'Home', flows: 'Flows', words: 'Words', inbox: 'Inbox', contacts: 'Contacts', broadcasts: 'Broadcasts', sequences: 'Sequences',
    bookings: 'Bookings', analytics: 'Analytics', settings: 'Settings', light: 'Light', dark: 'Dark', language: 'Русский', signOut: 'Sign out', nav: 'Sections', more: 'More',
    noMailings: (title: string) => `${title} allows broadcasts and sequences only under a contract, so they are turned off here.`,
    noMailingsSite: 'A visitor who has left the site sees a new message only after coming back, so there are no broadcasts and sequences here. A flow can still write later: its message waits in the chat.',
    signInTitle: 'Sign in to your panel', signInText: 'Paste the access key that was printed when you created it.',
    key: 'Access key', signIn: 'Sign in', createKey: 'No key yet? Create one on the server:',
    refused: 'This sign-in took too long and is not valid any more. Try again or paste your key.',
    byEmail: 'Sign in with your e-mail',
    unanswered: 'This account did not answer in time. Try again or paste your key.',
    wrongKey: 'This key does not open this account. Check that you have copied all of it.',
    back: 'Go back',
    switchTitle: (account: string): string => account ? `Switch to account ${account}?` : 'Switch to another account?', switchYes: 'Switch', switchNo: 'Stay as I am',
    switchText: 'You are already signed in here with another key, and the link you opened would sign you in with a different one. If you did not choose this account yourself, stay as you are.',
  },
  ru: {
    home: 'Главная', flows: 'Сценарии', words: 'Слова', inbox: 'Диалоги', contacts: 'Контакты', broadcasts: 'Рассылки', sequences: 'Цепочки',
    bookings: 'Записи', analytics: 'Аналитика', settings: 'Настройки', light: 'Светлая', dark: 'Тёмная', language: 'English', signOut: 'Выйти', nav: 'Разделы', more: 'Ещё',
    noMailings: (title: string) => `${title} разрешает рассылки и цепочки только по договору, поэтому здесь они выключены.`,
    noMailingsSite: 'Посетитель, который ушёл с сайта, увидит новое сообщение, только когда вернётся, поэтому рассылок и цепочек здесь нет. Сценарий всё равно может написать позже: его сообщение дождётся человека в чате.',
    signInTitle: 'Вход в панель', signInText: 'Вставьте ключ доступа, который сервер показал при создании.',
    key: 'Ключ доступа', signIn: 'Войти', createKey: 'Ещё нет ключа? Создайте его на сервере:',
    refused: 'Этот вход занял слишком много времени и больше не действует. Повторите его или вставьте свой ключ.',
    byEmail: 'Войти по почте',
    unanswered: 'Этот аккаунт не успел ответить. Повторите вход или вставьте свой ключ.',
    wrongKey: 'Этот ключ не открывает этот аккаунт. Проверьте, что вы скопировали его целиком.',
    back: 'Вернуться назад',
    switchTitle: (account: string): string => account ? `Перейти в аккаунт ${account}?` : 'Перейти в другой аккаунт?', switchYes: 'Перейти', switchNo: 'Остаться',
    switchText: 'Вы уже вошли сюда с другим ключом, а эта ссылка заменит его на новый. Если вы не выбирали этот аккаунт сами, оставайтесь в текущем входе.',
  },
})

type PageId = 'home' | 'flows' | 'words' | 'inbox' | 'contacts' | 'broadcasts' | 'sequences' | 'bookings' | 'analytics' | 'settings'
const PAGES: Record<PageId, { icon: LucideIcon; view: ComponentType }> = {
  home: { icon: House, view: lazy(() => import('./pages/home')) },
  flows: { icon: Workflow, view: lazy(() => import('./pages/flows')) },
  words: { icon: MessageSquareQuote, view: lazy(() => import('./pages/words')) },
  inbox: { icon: MessagesSquare, view: lazy(() => import('./pages/inbox')) },
  contacts: { icon: Users, view: lazy(() => import('./pages/contacts')) },
  broadcasts: { icon: Megaphone, view: lazy(() => import('./pages/broadcasts')) },
  sequences: { icon: Clock3, view: lazy(() => import('./pages/sequences')) },
  bookings: { icon: CalendarCheck, view: lazy(() => import('./pages/bookings')) },
  analytics: { icon: ChartNoAxesColumn, view: lazy(() => import('./pages/analytics')) },
  settings: { icon: Settings, view: lazy(() => import('./pages/settings')) },
}

export default function App() {
  const theme = useTheme()
  const t = useMessages(M)
  const { toast, confirm } = useFeedback()
  const [signedIn, setSignedIn] = useState(() => getToken() !== null)
  const [arriving, setArriving] = useState<'waiting' | 'refused' | 'unanswered' | null>(arrives ? 'waiting' : null)
  // A key that has run out keeps the drafts for the same person; the button leaves nothing behind.
  const signOut = useCallback(() => { setToken(null); setSignedIn(false) }, [])
  const leave = useCallback(() => {
    const closing = closeSession()
    flushSync(() => { signOut(); setArriving('waiting') })
    forgetPerson(closing, askDoor().then((profile) => profile && `${profile}/#leave`))
  }, [signOut])
  useEffect(() => {
    window.addEventListener('panel:unauthorized', signOut)
    return () => window.removeEventListener('panel:unauthorized', signOut)
  }, [signOut])
  useEffect(() => {
    if (!arrives) return
    void enterFromLink((account) => confirm({ title: t.switchTitle(account), text: t.switchText, action: t.switchYes, keep: t.switchNo })).then((entered) => {
      const inside = getToken() !== null
      setSignedIn(inside)
      const failed = entered === 'refused' || entered === 'unanswered' ? entered : null
      setArriving(inside ? null : failed)
      if (failed && inside) toast(t[failed], 'danger')
    })
    // The answer comes once.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])
  if (arriving === 'waiting') return WAITING
  if (!signedIn) return <SignIn failed={arriving} onDone={() => {
    // `#key` only asked for this form.
    if (window.location.hash === '#key') window.history.replaceState(null, '', `${window.location.pathname}${window.location.search}#/`)
    setArriving(null); setSignedIn(true)
  }} />
  return <RoleProvider waiting={LOADING} outsider={<AgentKey onSignOut={leave} />} onSignOut={leave}><ChannelProvider waiting={LOADING}><Shell theme={theme} onSignOut={leave} /></ChannelProvider></RoleProvider>
}

const WAITING = <div className="page"><Skeleton height={34} width={240} /></div>
const LOADING = <div className="shell"><nav className="rail" /><main className="main">{WAITING}</main></div>
const MAILINGS: PageId[] = ['broadcasts', 'sequences']
/** So many sections stand in the bar of a phone, the others are under "More". */
const IN_BAR = 4

function Shell({ theme, onSignOut }: { theme: ReturnType<typeof useTheme>; onSignOut: () => void }) {
  const t = useMessages(M)
  const { lang, setLang } = useLang()
  const { path } = useRoute()
  const { channel, title, allows_mailings } = useChannel()
  // Code words are of Instagram alone: other accounts have no such routes.
  const active: PageId = path[0] && Object.hasOwn(PAGES, path[0]) && (path[0] !== 'words' || channel === 'instagram') ? path[0] as PageId : 'home'
  const waiting = useResource('waiting', (signal) =>
    call<unknown[]>('/inbox/threads', { query: { needs_reply: 'true', limit: 100 }, signal }))
  useLive(waiting.reload)
  const services = useServices()
  useEffect(() => { document.title = t[active] }, [t, active])
  const View = PAGES[active].view
  const sections = (['home', 'flows', 'words', 'inbox', 'contacts', 'broadcasts', 'sequences', 'bookings', 'analytics'] as const)
    .filter((id) => (id !== 'words' || channel === 'instagram') && (allows_mailings || !MAILINGS.includes(id)) && (id !== 'bookings' || active === id || !!services.data?.length || services.history))
  const tucked: PageId[] = [...sections.slice(IN_BAR), 'settings']
  const switchLang = () => setLang(lang === 'en' ? 'ru' : 'en')
  const ThemeIcon = theme.theme === 'dark' ? Sun : Moon, themeName = theme.theme === 'dark' ? t.light : t.dark
  const item = (id: PageId) => {
    const Icon = PAGES[id].icon
    return (
      <a key={id} className={`rail__item${tucked.includes(id) ? ' rail__item--wide' : ''}`} href={href(id)} aria-current={active === id ? 'page' : undefined}>
        <Icon size={20} strokeWidth={1.75} aria-hidden />{t[id]}
        {id === 'inbox' && !!waiting.data?.length && <span className="rail__dot">{waiting.data.length > 99 ? '99+' : waiting.data.length}</span>}
      </a>
    )
  }
  return (
    <div className="shell">
      <nav className="rail" aria-label={t.nav}>
        <a className="rail__mark" href={href('home')} aria-label={t.home}><Mark size={42} /></a>
        <Switcher />
        {sections.map(item)}
        <Popover label={t.more} width={232} trigger={(props) => (
          <button type="button" className="rail__item rail__more" {...props} aria-current={tucked.includes(active) ? 'page' : undefined}><Ellipsis size={20} strokeWidth={1.75} aria-hidden />{t.more}</button>
        )}>
          {(close) => <>
            {tucked.map((id) => { const Icon = PAGES[id].icon; return <a key={id} className="menu__item" href={href(id)} aria-current={active === id ? 'page' : undefined} onClick={close}><Icon size={18} strokeWidth={1.75} aria-hidden />{t[id]}</a> })}
            <button type="button" className="menu__item" onClick={() => { close(); switchLang() }}><Languages size={18} strokeWidth={1.75} aria-hidden />{t.language}</button>
            <button type="button" className="menu__item" onClick={() => { close(); theme.toggle() }}><ThemeIcon size={18} strokeWidth={1.75} aria-hidden />{themeName}</button>
            <button type="button" className="menu__item" onClick={onSignOut}><LogOut size={18} strokeWidth={1.75} aria-hidden />{t.signOut}</button>
          </>}
        </Popover>
        <div className="rail__space" />
        <button type="button" className="rail__item rail__item--wide" onClick={switchLang}><Languages size={19} strokeWidth={1.75} aria-hidden />{t.language}</button>
        <button type="button" className="rail__item rail__item--wide" onClick={theme.toggle}>
          <ThemeIcon size={19} strokeWidth={1.75} aria-hidden />{themeName}
        </button>
        {item('settings')}
        <button type="button" className="rail__item rail__item--wide" onClick={onSignOut}><LogOut size={19} strokeWidth={1.75} aria-hidden />{t.signOut}</button>
      </nav>
      <main className="main">
        {allows_mailings || !MAILINGS.includes(active) ? <Suspense fallback={WAITING}><View /></Suspense>
          : <div className="page"><Empty icon={PAGES[active].icon} title={t[active]} text={channel === 'web' ? t.noMailingsSite : t.noMailings(title)} /></div>}
      </main>
    </div>
  )
}

function SignIn({ failed, onDone }: { failed: 'refused' | 'unanswered' | null; onDone: () => void }) {
  const t = useMessages(M)
  const common = useCommon()
  const ways = failed ? afterSilence() : undefined
  const errorText = useErrorText()
  const [key, setKey] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [stay] = useState(() => failed !== null || keepsKeyForm())
  const door = useDoor(stay)
  const submit = (event: FormEvent) => {
    event.preventDefault()
    setBusy(true)
    setError(null)
    const pasted = key.trim()
    const wrong = (reason: unknown) => reason instanceof ApiError && reason.status === 401
    setToken(pasted)
    checkKey().catch(async (reason: unknown) => {
      setToken(null)
      if (!wrong(reason) || !await enterWithKeyOfAnother(pasted)) throw reason
    }).then(onDone, (reason: unknown) => { setToken(null); setError(wrong(reason) ? t.wrongKey : errorText(reason)); setBusy(false) })
  }
  if (door.asking) return WAITING
  return (
    <div className="signin">
      <form className="signin__card" onSubmit={submit}>
        <Mark size={72} />
        <div><h1>{t.signInTitle}</h1><p className="muted" style={{ marginTop: 6 }}>{t.signInText}</p></div>
        {failed && <Notice tone="warn">{t[failed]}</Notice>}
        {ways && <>
          <Button onClick={() => window.location.assign(ways.again)}>{common.retry}</Button>
          <Button variant="ghost" icon={ArrowLeft} onClick={() => window.location.assign(ways.back)}>{t.back}</Button>
        </>}
        <Field label={t.key} error={error}>
          {(props) => <Input {...props} type="password" autoComplete="current-password" autoFocus value={key} onChange={(event) => setKey(event.target.value)} />}
        </Field>
        <Button variant="primary" type="submit" busy={busy} disabled={!key.trim()}>{t.signIn}</Button>
        {door.profile && <a className="btn btn--secondary" href={doorTo(door.profile)}><Mail size={17} aria-hidden />{t.byEmail}</a>}
        <p className="field__hint">{t.createKey}<br /><code style={{ fontFamily: 'var(--mono)', overflowWrap: 'anywhere' }}>{`${COMMAND} --socket /run/${COMMAND}/admin.sock token create me --scope admin`}</code></p>
      </form>
    </div>
  )
}
