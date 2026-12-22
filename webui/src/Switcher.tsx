import { useEffect, useState } from 'react'
import { Check, ChevronsUpDown } from 'lucide-react'
import { messages, useMessages } from './i18n'
import { homeOf, openAccount, takeNext, useAccounts, type Accounts } from './lib/accounts'
import { useErrorText } from './lib/data'
import { Avatar, Popover, useFeedback } from './ui'

const M = messages({
  en: {
    title: 'Accounts', now: (name: string, messenger: string) => `Account ${name}, ${messenger}. Choose another account`,
    asks: 'Each account will ask for its own key. A key that works in all accounts opens them at once.',
  },
  ru: {
    title: 'Аккаунты', now: (name: string, messenger: string) => `Аккаунт ${name}, ${messenger}. Выбрать другой аккаунт`,
    asks: 'Каждый аккаунт спросит свой ключ. Если войти с ключом, который работает во всех аккаунтах, они откроются сразу.',
  },
})

/** The first thing in the menu: which account this is, and the way to the others. Nothing when there is only one. */
export function Switcher() {
  const here = useAccounts()
  return here?.accounts.length ? <Choice here={here} /> : null
}

function Choice({ here }: { here: Accounts }) {
  const t = useMessages(M)
  const errorText = useErrorText()
  const { toast } = useFeedback()
  const [going, setGoing] = useState<string | null>(null)
  const go = (url: string, replace = false) => {
    setGoing(url)
    openAccount(here, url, replace).catch((error: unknown) => toast(errorText(error), 'danger')).finally(() => setGoing(null))
  }
  useEffect(() => {
    const next = takeNext()
    if (next) go(next, true)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])
  const { current } = here
  return (
    <Popover label={t.title} width={280} trigger={(props) => (
      <button {...props} type="button" className="rail__item switcher" aria-label={t.now(current.name, current.title)} title={current.name}>
        <Avatar name={current.name} size={26} />
        <span className="switcher__name">{current.name}</span>
        <span className="switcher__kind">{current.title}<ChevronsUpDown size={11} aria-hidden /></span>
      </button>
    )}>
      {(close) => <>
        <div className="menu__item switcher__row" aria-current="true"><Avatar name={current.name} size={28} /><span><strong className="truncate">{current.name}</strong><small>{current.title}</small></span><Check size={16} aria-hidden /></div>
        {here.accounts.map(({ name, url }) => (
          <button key={url} type="button" className="menu__item switcher__row" disabled={going !== null} onClick={() => { close(); go(url) }}>
            <Avatar name={name} size={28} /><span><strong className="truncate">{name}</strong></span>
          </button>
        ))}
        {!here.shared && !homeOf(here) && <p className="switcher__note">{t.asks}</p>}
      </>}
    </Popover>
  )
}
