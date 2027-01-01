import { LogOut } from 'lucide-react'
import { messages, useMessages } from './i18n'
import { Button } from './ui'
import { Mark } from './ui/Mark'

const M = messages({
  en: { title: 'This key is for an AI agent', text: 'The panel is for people, so sign out and sign in with the key of a person.', signOut: 'Sign out' },
  ru: { title: 'Это ключ для ИИ-агента', text: 'Панелью пользуются люди, поэтому выйдите и войдите с ключом, который создан для человека.', signOut: 'Выйти' },
})

/** In place of the whole panel when the key is not a person's: an agent works through its own connection. */
export function AgentKey({ onSignOut }: { onSignOut: () => void }) {
  const t = useMessages(M)
  return (
    <div className="signin">
      <div className="signin__card">
        <Mark size={72} />
        <div><h1>{t.title}</h1><p className="muted" style={{ marginTop: 6 }}>{t.text}</p></div>
        <Button variant="primary" icon={LogOut} onClick={onSignOut}>{t.signOut}</Button>
      </div>
    </div>
  )
}
