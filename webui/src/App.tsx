import { lazy, Suspense, useCallback, useEffect, useState, type ComponentType, type FormEvent } from 'react'
import {
  ChartNoAxesColumn, Clock3, House, Languages, LogOut, Megaphone, MessagesSquare, Moon, Settings, Sun, Users, Workflow, type LucideIcon,
} from 'lucide-react'
import { call, getToken, setToken } from './client'
import { messages, useLang, useMessages } from './i18n'
import { useErrorText, useResource } from './lib/data'
import { useLive } from './lib/live'
import { href, useRoute } from './lib/router'
import { Button, Field, Input, Skeleton } from './ui'
import { Mark } from './ui/Mark'

const M = messages({
  en: {
    home: 'Home', flows: 'Flows', inbox: 'Inbox', contacts: 'Contacts', broadcasts: 'Broadcasts', sequences: 'Sequences',
    analytics: 'Analytics', settings: 'Settings', light: 'Light', dark: 'Dark', language: 'Русский', signOut: 'Sign out', nav: 'Sections',
    signInTitle: 'Sign in to your panel', signInText: 'Paste the access key that was printed when you created it.',
    key: 'Access key', signIn: 'Sign in', createKey: 'No key yet? Create one on the server:',
  },
  ru: {
    home: 'Главная', flows: 'Сценарии', inbox: 'Диалоги', contacts: 'Контакты', broadcasts: 'Рассылки', sequences: 'Цепочки',
    analytics: 'Аналитика', settings: 'Настройки', light: 'Светлая', dark: 'Тёмная', language: 'English', signOut: 'Выйти', nav: 'Разделы',
    signInTitle: 'Вход в панель', signInText: 'Вставьте ключ доступа, который сервер показал при создании.',
    key: 'Ключ доступа', signIn: 'Войти', createKey: 'Ещё нет ключа? Создайте его на сервере:',
  },
})

type PageId = 'home' | 'flows' | 'inbox' | 'contacts' | 'broadcasts' | 'sequences' | 'analytics' | 'settings'
const PAGES: Record<PageId, { icon: LucideIcon; view: ComponentType }> = {
  home: { icon: House, view: lazy(() => import('./pages/home')) },
  flows: { icon: Workflow, view: lazy(() => import('./pages/flows')) },
  inbox: { icon: MessagesSquare, view: lazy(() => import('./pages/inbox')) },
  contacts: { icon: Users, view: lazy(() => import('./pages/contacts')) },
  broadcasts: { icon: Megaphone, view: lazy(() => import('./pages/broadcasts')) },
  sequences: { icon: Clock3, view: lazy(() => import('./pages/sequences')) },
  analytics: { icon: ChartNoAxesColumn, view: lazy(() => import('./pages/analytics')) },
  settings: { icon: Settings, view: lazy(() => import('./pages/settings')) },
}

/** `dmtrigger demo` prints a link with the key in the fragment; take it and clean the address bar at once. */
function takeKeyFromLink(): void {
  const match = /^#token=([\w-]+)$/.exec(window.location.hash)
  if (!match) return
  setToken(match[1])
  window.history.replaceState(null, '', window.location.pathname + '#/')
}
takeKeyFromLink()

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
  const [signedIn, setSignedIn] = useState(() => getToken() !== null)
  const signOut = useCallback(() => { setToken(null); setSignedIn(false) }, [])
  useEffect(() => {
    window.addEventListener('dmtrigger:unauthorized', signOut)
    return () => window.removeEventListener('dmtrigger:unauthorized', signOut)
  }, [signOut])
  return signedIn ? <Shell theme={theme} onSignOut={signOut} /> : <SignIn onDone={() => setSignedIn(true)} />
}

function Shell({ theme, onSignOut }: { theme: ReturnType<typeof useTheme>; onSignOut: () => void }) {
  const t = useMessages(M)
  const { lang, setLang } = useLang()
  const { path } = useRoute()
  const active: PageId = path[0] && Object.hasOwn(PAGES, path[0]) ? path[0] as PageId : 'home'
  const waiting = useResource('waiting', (signal) =>
    call<unknown[]>('/inbox/threads', { query: { needs_reply: 'true', limit: 100 }, signal }))
  useLive(waiting.reload)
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
        <a className="rail__mark" href={href('home')} aria-label={t.home}><Mark size={30} /></a>
        {(['home', 'flows', 'inbox', 'contacts', 'broadcasts', 'sequences', 'analytics'] as const).map(item)}
        <div className="rail__space" />
        <button type="button" className="rail__item" onClick={() => setLang(lang === 'en' ? 'ru' : 'en')}><Languages size={19} strokeWidth={1.75} aria-hidden />{t.language}</button>
        <button type="button" className="rail__item" onClick={theme.toggle}>
          {theme.theme === 'dark' ? <Sun size={19} strokeWidth={1.75} aria-hidden /> : <Moon size={19} strokeWidth={1.75} aria-hidden />}{theme.theme === 'dark' ? t.light : t.dark}
        </button>
        {item('settings')}
        <button type="button" className="rail__item" onClick={onSignOut}><LogOut size={19} strokeWidth={1.75} aria-hidden />{t.signOut}</button>
      </nav>
      <main className="main">
        <Suspense fallback={<div className="page"><Skeleton height={34} width={240} /></div>}><View /></Suspense>
      </main>
    </div>
  )
}

function SignIn({ onDone }: { onDone: () => void }) {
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
        <Mark size={44} />
        <div><h1>{t.signInTitle}</h1><p className="muted" style={{ marginTop: 6 }}>{t.signInText}</p></div>
        <Field label={t.key} error={error}>
          {(props) => <Input {...props} type="password" autoComplete="current-password" autoFocus value={key} onChange={(event) => setKey(event.target.value)} />}
        </Field>
        <Button variant="primary" type="submit" busy={busy} disabled={!key.trim()}>{t.signIn}</Button>
        <p className="field__hint">{t.createKey}<br /><code style={{ fontFamily: 'var(--mono)', overflowWrap: 'anywhere' }}>dmtrigger --socket /run/dmtrigger/admin.sock token create me --scope admin</code></p>
      </form>
    </div>
  )
}
