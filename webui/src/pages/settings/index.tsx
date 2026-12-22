import { useEffect, useState, type ReactNode } from 'react'
import { Moon, Sun } from 'lucide-react'
import pkg from '../../../package.json'
import { messages, plural, useCommon, useLang, useMessages } from '../../i18n'
import { useErrorText, useResource } from '../../lib/data'
import { href, useRoute } from '../../lib/router'
import { Badge, Button, Notice, PageHead, Segmented, Skeleton } from '../../ui'
import { hasKeptDraft, usePolling } from '../../ui/hooks'
import { ChatMenu } from './ChatMenu'
import { loadLink } from './connection'
import { Instagram, Outcome, Webhook } from './Instagram'
import { Keys } from './Keys'
import { DRAFT, loadProfile } from './profile'
import { SOURCE_URL } from './source'
import './settings.css'

const M = messages({
  en: {
    title: 'Settings', hint: 'The connection to Instagram, access to this panel and how it looks.',
    instagram: 'Instagram', instagramText: 'The account the bot answers for.', webhook: 'Address for events', webhookText: 'Instagram sends comments and messages to this address. You enter it once in the Meta app.',
    chat: 'Chat menu', chatText: 'Questions a person can tap before the first message, and a menu inside the chat.', chatOpen: 'Edit the chat menu', chatNone: 'There are no questions and no menu yet.',
    chatCount: (questions: number, items: number) => `${questions === 1 ? '1 question' : `${questions} questions`} before the first message and ${items === 1 ? '1 menu item' : `${items} menu items`}.`,
    chatBroken: 'Some of them do not work, because their flow is not running or was deleted.', chatFailed: 'Instagram has not accepted them', chatUnsaved: 'Unsaved changes',
    keys: 'Access keys', keysText: 'A key opens this panel and the API. Give every person and every program its own key, so you can close one without touching the others.',
    dry: 'Rehearsal mode', dryText: 'A way to try everything before real people see it.', dryOn: 'On, nothing is sent', dryOff: 'Off, messages are sent',
    dryHow: 'In this mode the bot receives comments and messages and goes through all steps, but only writes down what it would send. Nobody gets anything.',
    drySwitch: 'You switch it in the settings file on the server: set dry_run to true or false in account.toml and restart the bot. A panel key cannot change it, so nobody turns real sending on by accident.',
    sign: 'Mention of DM Trigger', signText: 'A small line that helps other people find this free program.', signOn: 'On', signOff: 'Off',
    signHow: 'The first message a person gets from a flow ends with the line “Answered by DM Trigger”. Each person sees it once.', signSwitch: 'You switch it in the settings file on the server: set signature to true or false in account.toml and restart the bot.',
    look: 'Appearance', lookText: 'Kept in this browser only.', language: 'Language', theme: 'Theme', dark: 'Dark', light: 'Light',
    about: 'About', aboutText: 'What this panel is built from.', version: 'Panel version', licence: 'Licence', licenceText: 'GNU AGPL-3.0. You may use, study and change this program. If you let others use your changed version over a network, offer them its source code.', source: 'Source code',
  },
  ru: {
    title: 'Настройки', hint: 'Подключение к Instagram, доступ к панели и её внешний вид.',
    instagram: 'Instagram', instagramText: 'Аккаунт, от имени которого отвечает бот.', webhook: 'Адрес для событий', webhookText: 'На этот адрес Instagram присылает комментарии и сообщения. Его один раз указывают в приложении Meta.',
    chat: 'Меню в чате', chatText: 'Вопросы, на которые человек может нажать до первого сообщения, и меню внутри чата.', chatOpen: 'Изменить меню в чате', chatNone: 'Пока нет ни вопросов, ни меню.',
    chatCount: (questions: number, items: number) => `До первого сообщения человек видит ${questions} ${plural(questions, 'вопрос', 'вопроса', 'вопросов')}, а в меню ${items} ${plural(items, 'пункт', 'пункта', 'пунктов')}.`,
    chatBroken: 'Часть из них не работает, потому что их сценарий не запущен или удалён.', chatFailed: 'Instagram их не принял', chatUnsaved: 'Есть несохранённые изменения',
    keys: 'Ключи доступа', keysText: 'Ключ открывает эту панель и API. Дайте каждому человеку и каждой программе свой ключ, тогда один можно закрыть, не трогая остальные.',
    dry: 'Режим репетиции', dryText: 'Можно всё проверить до того, как это увидят люди.', dryOn: 'Включён, ничего не отправляется', dryOff: 'Выключен, сообщения отправляются',
    dryHow: 'В этом режиме бот получает комментарии и сообщения и проходит все шаги, но только записывает, что он бы отправил. Людям ничего не приходит.',
    drySwitch: 'Режим переключают в файле настроек на сервере: поставьте dry_run = true или false в account.toml и перезапустите бота. Ключом от панели его не поменять, поэтому никто не включит настоящую отправку случайно.',
    sign: 'Упоминание DM Trigger', signText: 'Маленькая строчка, по которой другие люди находят эту бесплатную программу.', signOn: 'Включено', signOff: 'Выключено',
    signHow: 'Первое сообщение, которое человек получает из сценария, заканчивается строчкой «Отвечает DM Trigger». Каждый видит её один раз.', signSwitch: 'Упоминание переключают в файле настроек на сервере: поставьте signature = true или false в account.toml и перезапустите бота.',
    look: 'Внешний вид', lookText: 'Запоминается только в этом браузере.', language: 'Язык', theme: 'Тема', dark: 'Тёмная', light: 'Светлая',
    about: 'О программе', aboutText: 'Из чего сделана эта панель.', version: 'Версия панели', licence: 'Лицензия', licenceText: 'GNU AGPL-3.0. Программу можно использовать, изучать и менять. Если вы даёте другим пользоваться своей изменённой версией по сети, предложите им её исходный код.', source: 'Исходный код',
  },
})

export default function SettingsPage() {
  const { path } = useRoute()
  return path[1] === 'chat-menu' ? <ChatMenu /> : <Overview />
}

function Overview() {
  const t = useMessages(M)
  const common = useCommon()
  const errorText = useErrorText()
  const { query } = useRoute()
  const link = useResource('link', loadLink)
  usePolling(link.reload, 30_000)
  // The server sends the browser back from Instagram with the result in the address. A reload must not repeat it.
  const result = query.get('connected') === '1' ? { code: null } : query.has('connect_error') ? { code: query.get('connect_error') ?? '' } : undefined
  const [outcome, setOutcome] = useState(result)
  useEffect(() => {
    if (!result) return
    setOutcome(result)
    window.history.replaceState(null, '', '#/settings')
  }, [query])
  const waiting = link.error !== undefined && !link.data
    ? <Notice tone="danger" action={<Button size="s" onClick={link.reload}>{common.retry}</Button>}>{errorText(link.error)}</Notice> : <Skeleton height={96} />
  const dry = link.data?.connection.dry_run
  const foreign = outcome?.code === 'previous_account_data'
  return (
    <div className="page settings">
      <PageHead title={t.title} hint={t.hint} />
      <Group title={t.instagram} text={t.instagramText}>{outcome && !(foreign && link.data?.connection.previous_username) && <Outcome code={outcome.code} />}{link.data ? <Instagram link={link.data} reload={link.reload} foreign={foreign} /> : waiting}</Group>
      <Group title={t.webhook} text={t.webhookText}>{link.data ? <Webhook link={link.data} /> : waiting}</Group>
      <Group title={t.chat} text={t.chatText}><Chat /></Group>
      <Group title={t.keys} text={t.keysText}><Keys /></Group>
      <Group title={t.dry} text={t.dryText}>
        {link.data && <div><Badge tone={dry ? 'warn' : 'ok'}>{dry ? t.dryOn : t.dryOff}</Badge></div>}
        <p>{t.dryHow}</p><p className="muted">{t.drySwitch}</p>
      </Group>
      <Group title={t.sign} text={t.signText}>
        {link.data && <div><Badge tone={link.data.connection.signature ? 'ok' : undefined}>{link.data.connection.signature ? t.signOn : t.signOff}</Badge></div>}
        <p>{t.signHow}</p><p className="muted">{t.signSwitch}</p>
      </Group>
      <Group title={t.look} text={t.lookText}><Look /></Group>
      <Group title={t.about} text={t.aboutText}>
        <dl className="facts">
          <dt>{t.version}</dt><dd>{pkg.version}</dd>
          <dt>{t.licence}</dt><dd>{t.licenceText}</dd>
          <dt>{t.source}</dt><dd><a href={SOURCE_URL} target="_blank" rel="noreferrer">{SOURCE_URL.replace('https://', '')}</a></dd>
        </dl>
      </Group>
    </div>
  )
}

const Group = ({ title, text, children }: { title: string; text: string; children: ReactNode }) => (
  <section className="group"><div className="group__about"><h2>{title}</h2><p>{text}</p></div><div className="group__body">{children}</div></section>
)

function Chat() {
  const t = useMessages(M)
  const common = useCommon()
  const errorText = useErrorText()
  const { data, error, reload } = useResource('messaging-profile', loadProfile)
  if (!data) return error === undefined ? <Skeleton height={64} /> : <Notice tone="danger" action={<Button size="s" onClick={reload}>{common.retry}</Button>}>{errorText(error)}</Notice>
  const { starters, menu, sync } = data
  const broken = [...starters, ...menu].some((item) => 'flow_status' in item && item.flow_status !== 'active')
  return <>
    <p>{starters.length || menu.length ? t.chatCount(starters.length, menu.length) : t.chatNone}</p>
    {broken && <Notice tone="warn">{t.chatBroken}</Notice>}
    <div className="settings__actions chat-link">
      <a className="btn btn--secondary" href={href('settings', 'chat-menu')}>{t.chatOpen}</a>
      {sync.status === 'failed' && <Badge tone="danger">{t.chatFailed}</Badge>}
      {hasKeptDraft(DRAFT) && <Badge tone="warn">{t.chatUnsaved}</Badge>}
    </div>
  </>
}

function Look() {
  const t = useMessages(M)
  const { lang, setLang } = useLang()
  const theme = document.documentElement.dataset.theme === 'light' ? 'light' : 'dark'
  // The shell reads the theme once at start, so a reload keeps its own switch in step with this one.
  const setTheme = (next: 'dark' | 'light') => { if (next !== theme) { localStorage.setItem('theme', next); window.location.reload() } }
  const icon = (Icon: typeof Sun, label: string) => <span className="look__option"><Icon size={15} aria-hidden />{label}</span>
  return (
    <div className="look">
      <span>{t.language}</span><Segmented label={t.language} value={lang} onChange={setLang} options={[{ value: 'en', label: 'English' }, { value: 'ru', label: 'Русский' }]} />
      <span>{t.theme}</span><Segmented label={t.theme} value={theme} onChange={setTheme} options={[{ value: 'dark', label: icon(Moon, t.dark) }, { value: 'light', label: icon(Sun, t.light) }]} />
    </div>
  )
}
