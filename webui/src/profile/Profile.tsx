/** One person, one e-mail, several accounts: the page in front of the panels (docs/profile.md). */
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { Clock3, Languages, Moon, MoreHorizontal, Plus, Sun, Trash2, Users, X } from 'lucide-react'
import { clearWork } from '../client'
import { messages, useCommon, useLang, useMessages } from '../i18n'
import { useTheme } from '../lib/theme'
import { accountLabels } from '../lib/names'
import { Avatar, Button, Empty, IconButton, Menu, Notice, Skeleton, useFeedback } from '../ui'
import { Mark } from '../ui/Mark'
import { arrive, ask, keyForm, openAddress, type Account, type Intent, type Me } from './api'
import { AddAccount, breakable, People } from './dialogs'
import { SignIn } from './SignIn'
import { ROLE_TEXT, roleOf, signedOut, useProblem } from './texts'

const M = messages({
  en: {
    title: 'Your accounts', signOut: 'Sign out', open: 'Open', add: 'Add an account', actions: (name: string) => `Actions for ${name}`,
    people: 'Who has access', remove: 'Remove from profile', removeTitle: (name: string) => `Remove ${name} from your profile?`,
    removeText: 'The bot goes on answering. The account only leaves this list, and you can add it again with its access key.',
    removed: (name: string) => `${name} is removed from your profile`,
    empty: 'No accounts yet', emptyText: 'Add an account with its access key or ask its owner to give you access.',
    missed: 'The account you wanted to open is not in this list. Add it with its access key or ask its owner to give you access.',
    waits: 'Waiting to be connected', cancel: (name: string) => `Cancel the request for @${name}`, cancelled: (name: string) => `The request for @${name} is cancelled`,
    leaveTitle: 'Sign out?', leaveText: 'To sign in again, you will need a new code from a letter.', stay: 'Stay',
    light: 'Light theme', dark: 'Dark theme', language: 'Русский',
  },
  ru: {
    title: 'Ваши аккаунты', signOut: 'Выйти', open: 'Открыть', add: 'Добавить аккаунт', actions: (name: string) => `Действия с аккаунтом ${name}`,
    people: 'Кому открыт доступ', remove: 'Убрать из профиля', removeTitle: (name: string) => `Убрать ${name} из профиля?`,
    removeText: 'Бот продолжит отвечать. Аккаунт только исчезнет из этого списка, и его можно добавить снова по ключу доступа.',
    removed: (name: string) => `Аккаунт ${name} убран из профиля`,
    empty: 'Пока нет ни одного аккаунта', emptyText: 'Добавьте аккаунт по ключу доступа или попросите владельца открыть вам доступ.',
    missed: 'Аккаунта, который вы хотели открыть, нет в этом списке. Добавьте его по ключу доступа или попросите владельца открыть вам доступ.',
    waits: 'Ждёт подключения', cancel: (name: string) => `Отменить заявку на @${name}`, cancelled: (name: string) => `Заявка на @${name} отменена`,
    leaveTitle: 'Выйти?', leaveText: 'Чтобы войти снова, понадобится новый код из письма.', stay: 'Остаться',
    light: 'Светлая тема', dark: 'Тёмная тема', language: 'English',
  },
})

type View = { at: 'loading' } | { at: 'failed'; error: unknown } | { at: 'email' } | { at: 'accounts'; me: Me; missed?: boolean }

export function Profile({ intent }: { intent: Intent }) {
  const t = useMessages(M)
  const common = useCommon()
  const { lang, setLang } = useLang()
  const theme = useTheme()
  const { toast, confirm } = useFeedback()
  const problem = useProblem()
  const [view, setView] = useState<View>({ at: 'loading' })
  /** What the address asked for, until somebody is signed in to do it. */
  const asked = useRef(intent)

  const leave = useCallback(async () => {
    try { await ask('/leave', { body: {} }) } catch (error) {
      if (!signedOut(error)) { toast(problem(error), 'danger'); return }
    }
    // The tab may still hold keys and drafts of panels: nothing of them is left for the next person.
    clearWork()
    window.location.reload()
  }, [toast, problem])

  const load = useCallback(async () => {
    setView({ at: 'loading' })
    let me: Me
    try { me = await ask<Me>('/me') } catch (error) {
      if (!signedOut(error)) { setView({ at: 'failed', error }); return }
      // Nobody is signed in, so there is nothing to sign out of.
      if (asked.current && 'leave' in asked.current) asked.current = null
      setView({ at: 'email' })
      return
    }
    const wanted = asked.current
    asked.current = null
    try {
      const then = await arrive(me, wanted)
      if (then.go) { window.location.replace(then.go); return }
      setView({ at: 'accounts', me, missed: then.missed })
      if (then.leave && await confirm({ title: t.leaveTitle, text: t.leaveText, action: t.signOut, keep: t.stay })) await leave()
    } catch (error) {
      setView({ at: 'accounts', me })
      toast(problem(error), 'danger')
    }
  }, [confirm, leave, problem, toast, t])

  const started = useRef(false)
  useEffect(() => {
    if (started.current) return
    started.current = true
    void load()
  }, [load])
  useEffect(() => { document.title = 'DM Trigger' }, [])

  /** The list as the server answers after a change. */
  const setMe = useCallback((me: Me) => setView({ at: 'accounts', me }), [])
  const ended = useCallback(() => setView({ at: 'email' }), [])

  return (
    <div className="profile">
      {view.at === 'accounts' ? <Accounts me={view.me} missed={view.missed} onMe={setMe} onEnded={ended} onReload={() => void load()} onLeave={() => void leave()} />
        : view.at === 'email' ? <SignIn keyForm={keyForm(intent)} onSignedIn={() => void load()} />
        : <Card>
          <Mark size={72} />
          {view.at === 'failed' ? <><Notice tone="danger">{problem(view.error)}</Notice><Button variant="primary" onClick={() => void load()}>{common.retry}</Button></>
            : <Skeleton height={34} />}
        </Card>}
      <footer className="profile__foot">
        <Button variant="ghost" size="s" icon={Languages} onClick={() => setLang(lang === 'en' ? 'ru' : 'en')}>{t.language}</Button>
        <Button variant="ghost" size="s" icon={theme.theme === 'dark' ? Sun : Moon} onClick={theme.toggle}>{theme.theme === 'dark' ? t.light : t.dark}</Button>
      </footer>
    </div>
  )
}

const Card = ({ children }: { children: ReactNode }) => <main className="profile__main">{children}</main>

function Accounts({ me, missed, onMe, onEnded, onReload, onLeave }: {
  me: Me; missed?: boolean; onMe: (me: Me) => void; onEnded: () => void; onReload: () => void; onLeave: () => void
}) {
  const t = useMessages(M)
  const roles = useMessages(ROLE_TEXT)
  const { toast, confirm } = useFeedback()
  const problem = useProblem()
  const [opening, setOpening] = useState<string | null>(null)
  const [adding, setAdding] = useState(false)
  /** One change at a time: the answers hold the whole list, and an older one must not come last. */
  const [changing, setChanging] = useState(false)
  const [sharing, setSharing] = useState<Account | null>(null)
  const labels = me.accounts.length ? accountLabels({ current: me.accounts[0], accounts: me.accounts.slice(1) }) : new Map<string | null, string>()
  const nothing = !me.accounts.length && !me.wanted.length

  const failed = (error: unknown) => {
    if (signedOut(error)) onEnded()
    else toast(problem(error), 'danger')
  }
  const open = async (url: string) => {
    setOpening(url)
    try { window.location.assign(await openAddress(url)) } catch (error) {
      setOpening(null)
      failed(error)
      // The access may have been taken away since the list came.
      if (!signedOut(error)) onReload()
    }
  }
  const change = async (path: string, how: Parameters<typeof ask>[1], done: string) => {
    setChanging(true)
    try {
      onMe(await ask<Me>(path, how))
      toast(done)
    } catch (error) { failed(error) }
    setChanging(false)
  }
  const remove = async ({ url }: Account) => {
    const name = labels.get(url)!
    if (!await confirm({ title: t.removeTitle(name), text: t.removeText, action: t.remove, danger: true })) return
    await change('/accounts', { method: 'DELETE', body: { url } }, t.removed(name))
  }
  const cancel = (username: string) => change('/wanted/cancel', { body: { username } }, t.cancelled(username))

  return (
    <main className="profile__main" data-wide>
      <Mark size={56} />
      <div>
        <h1>{t.title}</h1>
        <p className="profile__who"><span>{me.email}</span><Button variant="ghost" size="s" onClick={onLeave}>{t.signOut}</Button></p>
      </div>
      {missed && <Notice tone="warn">{t.missed}</Notice>}
      {nothing ? <Empty icon={Users} title={t.empty} text={t.emptyText}><Button variant="primary" icon={Plus} onClick={() => setAdding(true)}>{t.add}</Button></Empty> : <>
        <ul className="profile__list">
          {me.accounts.map((account) => {
            const name = labels.get(account.url)!
            return (
              <li key={account.url}>
                <Avatar name={account.name} size={40} face={{ at: `/profile/photo?url=${encodeURIComponent(account.url)}`,
                  ask: () => ask(`/photo?url=${encodeURIComponent(account.url)}`) }} />
                <div className="profile__name"><strong>{breakable(name)}</strong><span>{roles[roleOf(account.role)]}</span></div>
                <Button busy={opening === account.url} disabled={opening !== null} onClick={() => void open(account.url)}>{t.open}</Button>
                <Menu items={[
                  ...(account.role === 'owner' ? [{ label: t.people, icon: Users, onSelect: () => setSharing(account) }] : []),
                  { label: t.remove, icon: Trash2, danger: true, onSelect: () => void remove(account) },
                ]} trigger={(props) => <IconButton {...props} disabled={changing} label={t.actions(name)} icon={MoreHorizontal} />} />
              </li>
            )
          })}
          {me.wanted.map(({ username }) => (
            <li key={`@${username}`}>
              <span className="profile__ghost" aria-hidden><Clock3 size={18} /></span>
              <div className="profile__name"><strong>{breakable(`@${username}`)}</strong><span>{t.waits}</span></div>
              <IconButton label={t.cancel(username)} icon={X} disabled={changing} onClick={() => void cancel(username)} />
            </li>
          ))}
        </ul>
        <Button icon={Plus} disabled={changing} onClick={() => setAdding(true)}>{t.add}</Button>
      </>}
      <AddAccount open={adding} me={me} onClose={() => setAdding(false)} onMe={onMe} onEnded={onEnded} />
      <People account={sharing} name={sharing ? labels.get(sharing.url) ?? sharing.name : ''} onClose={() => setSharing(null)}
        onEnded={onEnded} onSelf={() => { setSharing(null); onReload() }} />
    </main>
  )
}
