import { lazy, Suspense, useCallback, useEffect, useState, type ComponentType, type FormEvent } from 'react'
import { flushSync } from 'react-dom'
import {
  CalendarCheck, ChartNoAxesColumn, Clock3, House, Languages, LogOut, Megaphone, MessagesSquare, Moon, Settings, Sun, Users, Workflow, type LucideIcon,
} from 'lucide-react'
import { call, forgetPerson, getToken, setToken } from './client'
import { messages, useLang, useMessages } from './i18n'
import { arrives, closeSession, enterFromLink } from './lib/accounts'
import { COMMAND } from './lib/base'
import { ChannelProvider, useChannel } from './lib/channel'
import { useErrorText, useResource } from './lib/data'
import { useLive } from './lib/live'
import { RoleProvider } from './lib/role'
import { href, useRoute } from './lib/router'
import { Switcher } from './Switcher'
import { Button, Empty, Field, Input, Notice, Skeleton, useFeedback } from './ui'
import { Mark } from './ui/Mark'
import { useServices } from './pages/bookings/model'

const M = messages({
  en: {
    home: 'Home', flows: 'Flows', inbox: 'Inbox', contacts: 'Contacts', broadcasts: 'Broadcasts', sequences: 'Sequences',
    bookings: 'Bookings', analytics: 'Analytics', settings: 'Settings', light: 'Light', dark: 'Dark', language: 'Русский', signOut: 'Sign out', nav: 'Sections',
    noMailings: (title: string) => `${title} allows broadcasts and sequences only under a contract, so they are turned off here.`,
    noMailingsSite: 'A visitor who has left the site sees a new message only after coming back, so there are no broadcasts and sequences here. A flow can still write later: its message waits in the chat.',
    signInTitle: 'Sign in to your panel', signInText: 'Paste the access key that was printed when you created it.',
    key: 'Access key', signIn: 'Sign in', createKey: 'No key yet? Create one on the server:',
    refused: 'This account did not accept the sign-in from your other account. Go back and choose this account again, or sign in with a key of this account.',
    switchTitle: (account: string): string => account ? `Switch to account ${account}?` : 'Switch to another account?', switchYes: 'Switch', switchNo: 'Stay as I am',
    switchText: 'You are already signed in here with another key, and the link you opened would sign you in with a different one. If you did not choose this account yourself, stay as you are.',
  },
  ru: {
    home: 'Главная', flows: 'Сценарии', inbox: 'Диалоги', contacts: 'Контакты', broadcasts: 'Рассылки', sequences: 'Цепочки',
    bookings: 'Записи', analytics: 'Аналитика', settings: 'Настройки', light: 'Светлая', dark: 'Тёмная', language: 'English', signOut: 'Выйти', nav: 'Разделы',
    noMailings: (title: string) => `${title} разрешает рассылки и цепочки только по договору, поэтому здесь они выключены.`,
    noMailingsSite: 'Посетитель, который ушёл с сайта, увидит новое сообщение, только когда вернётся, поэтому рассылок и цепочек здесь нет. Сценарий всё равно может написать позже: его сообщение дождётся человека в чате.',
    signInTitle: 'Вход в панель', signInText: 'Вставьте ключ доступа, который сервер показал при создании.',
    key: 'Ключ доступа', signIn: 'Войти', createKey: 'Ещё нет ключа? Создайте его на сервере:',
    refused: 'Этот аккаунт не принял вход из другого вашего аккаунта. Вернитесь назад и выберите его ещё раз или войдите с ключом от этого аккаунта.',
    switchTitle: (account: string): string => account ? `Перейти в аккаунт ${account}?` : 'Перейти в другой аккаунт?', switchYes: 'Перейти', switchNo: 'Остаться',
    switchText: 'Вы уже вошли сюда с другим ключом, а эта ссылка заменит его на новый. Если вы не выбирали этот аккаунт сами, оставайтесь в текущем входе.',
  },
})

type PageId = 'home' | 'flows' | 'inbox' | 'contacts' | 'broadcasts' | 'sequences' | 'bookings' | 'analytics' | 'settings'
const PAGES: Record<PageId, { icon: LucideIcon; view: ComponentType }> = {
  home: { icon: House, view: lazy(() => import('./pages/home')) },
  flows: { icon: Workflow, view: lazy(() => import('./pages/flows')) },
  inbox: { icon: MessagesSquare, view: lazy(() => import('./pages/inbox')) },
  contacts: { icon: Users, view: lazy(() => import('./pages/contacts')) },
  broadcasts: { icon: Megaphone, view: lazy(() => import('./pages/broadcasts')) },
  sequences: { icon: Clock3, view: lazy(() => import('./pages/sequences')) },
  bookings: { icon: CalendarCheck, view: lazy(() => import('./pages/bookings')) },
  analytics: { icon: ChartNoAxesColumn, view: lazy(() => import('./pages/analytics')) },
  settings: { icon: Settings, view: lazy(() => import('./pages/settings')) },
}

function useTheme() {
  const [theme, setTheme] = useState<'dark' | 'light'>(() => localStorage.getItem('theme') === 'light' ? 'light' : 'dark')
  useEffect(() => {
    document.documentElement.dataset.theme = theme
    localStorage.setItem('theme', theme)
  }, [theme])
  return { theme, toggle: () => setTheme(theme === 'dark' ? 'light' : 'dark') }
}

export default function App() {
  const theme = useTheme()
  const t = useMessages(M)
  const { toast, confirm } = useFeedback()
  const [signedIn, setSignedIn] = useState(() => getToken() !== null)
  const [arriving, setArriving] = useState<'waiting' | 'refused' | null>(arrives ? 'waiting' : null)
  // A key that has run out keeps the drafts for the same person; the button leaves nothing behind.
  const signOut = useCallback(() => { setToken(null); setSignedIn(false) }, [])
  const leave = useCallback(() => {
    const closing = closeSession()
    flushSync(() => { signOut(); setArriving('waiting') })
    forgetPerson(closing)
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
      setArriving(entered === 'refused' ? 'refused' : null)
      if (entered === 'refused' && inside) toast(t.refused, 'danger')
    })
    // The answer comes once.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])
  if (arriving === 'waiting') return WAITING
  if (!signedIn) return <SignIn refused={arriving === 'refused'} onDone={() => { setArriving(null); setSignedIn(true) }} />
  return <ChannelProvider waiting={<div className="shell"><nav className="rail" /><main className="main">{WAITING}</main></div>}><Shell theme={theme} onSignOut={leave} /></ChannelProvider>
}

const WAITING = <div className="page"><Skeleton height={34} width={240} /></div>
const MAILINGS: PageId[] = ['broadcasts', 'sequences']

function Shell({ theme, onSignOut }: { theme: ReturnType<typeof useTheme>; onSignOut: () => void }) {
  const t = useMessages(M)
  const { lang, setLang } = useLang()
  const { path } = useRoute()
  const { channel, title, allows_mailings } = useChannel()
  const active: PageId = path[0] && Object.hasOwn(PAGES, path[0]) ? path[0] as PageId : 'home'
  const waiting = useResource('waiting', (signal) =>
    call<unknown[]>('/inbox/threads', { query: { needs_reply: 'true', limit: 100 }, signal }))
  useLive(waiting.reload)
  const services = useServices()
  useEffect(() => { document.title = t[active] }, [t, active])
  const View = PAGES[active].view
  const item = (id: PageId) => {
    const Icon = PAGES[id].icon
    return (
      <a key={id} className="rail__item" href={href(id)} aria-current={active === id ? 'page' : undefined}>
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
        {(['home', 'flows', 'inbox', 'contacts', 'broadcasts', 'sequences', 'bookings', 'analytics'] as const)
          .filter((id) => (allows_mailings || !MAILINGS.includes(id)) && (id !== 'bookings' || active === id || !!services.data?.length || services.history)).map(item)}
        <div className="rail__space" />
        <button type="button" className="rail__item" onClick={() => setLang(lang === 'en' ? 'ru' : 'en')}><Languages size={19} strokeWidth={1.75} aria-hidden />{t.language}</button>
        <button type="button" className="rail__item" onClick={theme.toggle}>
          {theme.theme === 'dark' ? <Sun size={19} strokeWidth={1.75} aria-hidden /> : <Moon size={19} strokeWidth={1.75} aria-hidden />}{theme.theme === 'dark' ? t.light : t.dark}
        </button>
        {item('settings')}
        <button type="button" className="rail__item" onClick={onSignOut}><LogOut size={19} strokeWidth={1.75} aria-hidden />{t.signOut}</button>
      </nav>
      <main className="main">
        <RoleProvider waiting={WAITING}>{allows_mailings || !MAILINGS.includes(active) ? <Suspense fallback={WAITING}><View /></Suspense>
          : <div className="page"><Empty icon={PAGES[active].icon} title={t[active]} text={channel === 'web' ? t.noMailingsSite : t.noMailings(title)} /></div>}</RoleProvider>
      </main>
    </div>
  )
}

function SignIn({ refused, onDone }: { refused: boolean; onDone: () => void }) {
  const t = useMessages(M)
  const errorText = useErrorText()
  const [key, setKey] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const submit = (event: FormEvent) => {
    event.preventDefault()
    setBusy(true)
    setError(null)
    setToken(key.trim())
    call('/health').then(onDone, (reason: unknown) => { setToken(null); setError(errorText(reason)); setBusy(false) })
  }
  return (
    <div className="signin">
      <form className="signin__card" onSubmit={submit}>
        <Mark size={72} />
        <div><h1>{t.signInTitle}</h1><p className="muted" style={{ marginTop: 6 }}>{t.signInText}</p></div>
        {refused && <Notice tone="warn">{t.refused}</Notice>}
        <Field label={t.key} error={error}>
          {(props) => <Input {...props} type="password" autoComplete="current-password" autoFocus value={key} onChange={(event) => setKey(event.target.value)} />}
        </Field>
        <Button variant="primary" type="submit" busy={busy} disabled={!key.trim()}>{t.signIn}</Button>
        <p className="field__hint">{t.createKey}<br /><code style={{ fontFamily: 'var(--mono)', overflowWrap: 'anywhere' }}>{`${COMMAND} --socket /run/${COMMAND}/admin.sock token create me --scope admin`}</code></p>
      </form>
    </div>
  )
}
