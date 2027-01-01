/** The connection of a messenger that has no sign-in button: its token lies on the server. */
import { BookOpen } from 'lucide-react'
import { messages, useFormat, useMessages } from '../../i18n'
import { COMMAND } from '../../lib/base'
import { useChannel } from '../../lib/channel'
import { Avatar, Badge, Notice } from '../../ui'
import { CopyField } from '../../ui/CopyField'
import { useTroubles, type Link } from './connection'
import { SOURCE_URL } from './source'

const M = messages({
  en: {
    connected: 'Connected', notConnected: 'Not connected', byHand: 'The access key of the bot is kept on the server, not in this panel.',
    replace: 'How to connect or replace the access', r1: 'Get the access token as the guide shows.', r2: 'Put it into the file access_token in the credentials folder. The file must hold only the token.',
    r3: 'Restart the bot.', check: 'This command checks the access and sends nothing:', guide: 'Open the guide',
    noUrl: 'The server does not know its public address yet. Write it into account.toml as public_url and restart the bot.',
    address: 'Address for events', self: (name: string) => `The bot tells ${name} this address by itself every time it starts.`,
    enter: (name: string) => `Enter this address once in the settings of your ${name} app. The guide shows the place.`,
    last: 'Last event', never: 'Nothing has arrived yet',
  },
  ru: {
    connected: 'Подключён', notConnected: 'Не подключён', byHand: 'Ключ доступа бота хранится на сервере, а не в этой панели.',
    replace: 'Как подключить бота или заменить доступ', r1: 'Получите токен доступа, как показано в инструкции.', r2: 'Положите его в файл access_token в папке credentials. В файле должен быть только сам токен.',
    r3: 'Перезапустите бота.', check: 'Эта команда проверяет доступ и ничего не отправляет:', guide: 'Открыть инструкцию',
    noUrl: 'Сервер пока не знает свой публичный адрес. Впишите его в account.toml как public_url и перезапустите бота.',
    address: 'Адрес для событий', self: (name: string) => `Бот сам сообщает этот адрес в ${name} при каждом запуске.`,
    enter: (name: string) => `Один раз укажите этот адрес в настройках своего приложения ${name}. Где именно, показано в инструкции.`,
    last: 'Последнее событие', never: 'Пока ничего не приходило',
  },
})

export const Guide = () => {
  const { channel } = useChannel()
  return <a className="btn btn--secondary" href={`${SOURCE_URL}/blob/main/docs/channels/${channel}.md`} target="_blank" rel="noreferrer"><BookOpen size={16} aria-hidden />{useMessages(M).guide}</a>
}

export function ServerAccount({ link }: { link: Link }) {
  const t = useMessages(M)
  const { connection } = link
  const troubles = useTroubles()(link)
  const name = connection.username ? `@${connection.username}` : connection.ig_user_id ?? ''
  return <>
    <div className="account">
      <Avatar name={name.replace('@', '')} size={44} face="own" />
      <div className="account__name"><strong>{name}</strong></div>
      <Badge tone={connection.connected ? 'ok' : 'danger'}>{connection.connected ? t.connected : t.notConnected}</Badge>
    </div>
    {troubles.map(({ code, tone, title, text }) => <Notice key={code} tone={tone}><strong>{title}</strong><p className="muted">{text}</p></Notice>)}
    <p>{t.byHand}</p>
    <details className="more-info" open={!connection.connected}><summary>{t.replace}</summary>
      <ol className="manual">{[t.r1, t.r2, t.r3].map((step) => <li key={step}>{step}</li>)}</ol>
      <CopyField label={t.check} value={`${COMMAND} check-meta --account account.toml --secrets credentials`} />
      <Guide />
    </details>
  </>
}

/** Telegram, TikTok, VK and MAX take the address from the bot; for Meta's products a person enters it. */
const TOLD_BY_BOT = ['telegram', 'tiktok', 'vk', 'max']

export function ServerAddress({ link: { connection: { webhook } } }: { link: Link }) {
  const t = useMessages(M)
  const format = useFormat()
  const { channel, title } = useChannel()
  const last = webhook.last_event_at
  return <>
    {webhook.callback_url
      ? <><CopyField label={t.address} value={webhook.callback_url} /><p className="muted">{TOLD_BY_BOT.includes(channel) ? t.self(title) : t.enter('Meta')}</p></>
      : <p className="muted">{t.noUrl}</p>}
    <dl className="facts"><dt>{t.last}</dt><dd>{last ? <>{format.ago(last)} <span className="faint">({format.dateTime(last)})</span></> : t.never}</dd></dl>
  </>
}
