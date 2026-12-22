/** The chat on the owner's site: the line to paste, the sites it may stand on and a page to try it. */
import { ExternalLink } from 'lucide-react'
import { messages, useFormat, useLang, useMessages } from '../../i18n'
import type { SiteChat as Chat } from '../../lib/channel'
import { Notice } from '../../ui'
import { CopyField } from '../../ui/CopyField'
import type { Link } from './connection'
import { Guide } from './Server'

const M = messages({
  en: {
    noUrl: 'The server does not know its public address yet, so there is nothing to paste. Write the address into account.toml as public_url and restart the bot.',
    line: 'The line for your site', paste: 'Paste this line into every page where you want the chat, right before </body>. A round button appears in the lower right corner.',
    sites: 'Where the chat works', none: 'No site is allowed yet, so the chat answers only on the preview page. Add the address of your site as shown below.',
    change: 'The sites, the title, the greeting and the colour are kept in account.toml on the server, in the section [web]. Restart the bot after a change.',
    preview: 'Try the chat', last: 'Last message', never: 'Nobody has written yet',
  },
  ru: {
    noUrl: 'Сервер пока не знает свой публичный адрес, поэтому вставлять на сайт ещё нечего. Впишите адрес в account.toml как public_url и перезапустите бота.',
    line: 'Строка для сайта', paste: 'Вставьте эту строку на каждую страницу, где нужен чат, прямо перед </body>. В правом нижнем углу появится круглая кнопка.',
    sites: 'Где работает чат', none: 'Пока не разрешён ни один сайт, поэтому чат отвечает только на странице предпросмотра. Добавьте адрес своего сайта, как написано ниже.',
    change: 'Сайты, название, приветствие и цвет хранятся на сервере в файле account.toml, в разделе [web]. После изменений перезапустите бота.',
    preview: 'Попробовать чат', last: 'Последнее сообщение', never: 'Пока никто не писал',
  },
})

export function SiteChat({ chat, link }: { chat: Chat; link: Link }) {
  const t = useMessages(M)
  const { lang } = useLang()
  const format = useFormat()
  const last = link.connection.webhook.last_event_at
  return <>
    {chat.script_url
      ? <><CopyField label={t.line} value={`<script async src="${chat.script_url}"></script>`} /><p>{t.paste}</p></>
      : <Notice tone="warn">{t.noUrl}</Notice>}
    {!chat.allowed_origins.length && <Notice tone="warn">{t.none}</Notice>}
    <dl className="facts">
      {chat.allowed_origins.length > 0 && <><dt>{t.sites}</dt><dd>{chat.allowed_origins.map((site) => <div key={site}>{site}</div>)}</dd></>}
      <dt>{t.last}</dt><dd>{last ? <>{format.ago(last)} <span className="faint">({format.dateTime(last)})</span></> : t.never}</dd>
    </dl>
    <p className="muted">{t.change}</p>
    <div className="settings__actions">
      {chat.preview_url && <a className="btn btn--primary" href={`${chat.preview_url}?lang=${lang}`} target="_blank" rel="noreferrer"><ExternalLink size={16} aria-hidden />{t.preview}</a>}
      <Guide />
    </div>
  </>
}
