import { useEffect, useRef, useState, type ReactNode } from 'react'
import {
  ArrowLeft, CalendarCheck, ChevronRight, Clock3, CreditCard, FlaskConical, History, Info, AtSign, KeyRound, Menu as MenuIcon, MessageCircle, Moon, Palette, ShieldAlert, Sparkles, Sun, Webhook as WebhookIcon, type LucideIcon,
} from 'lucide-react'
import pkg from '../../../package.json'
import { messages, useCommon, useLang, useMessages } from '../../i18n'
import { useChannel } from '../../lib/channel'
import { useErrorText, useResource } from '../../lib/data'
import { useRole } from '../../lib/role'
import { href, useRoute } from '../../lib/router'
import { Badge, Button, Notice, PageHead, Segmented, Skeleton } from '../../ui'
import { hasKeptDraft, useNarrow, usePolling } from '../../ui/hooks'
import { AIAnswers } from './AI'
import { ChatMenu } from './ChatMenu'
import { Hours } from './Hours'
import { loadLink } from './connection'
import { EventHooks } from './EventHooks'
import { Instagram, Outcome, Webhook } from './Instagram'
import { ServerAccount, ServerAddress } from './Server'
import { Journal } from './Journal'
import { Keys, MyAccess } from './Keys'
import { Payments } from './Payments'
import { SiteChat } from './SiteChat'
import { DRAFT } from './profile'
import { ServicePage, Services } from './Services'
import { SOURCE_URL } from './source'
import { Spam } from './Spam'
import './settings.css'

const M = messages({
  en: {
    title: 'Settings', hint: 'The connection to Instagram, access to this panel and how it looks.', back: 'Settings',
    account: 'Account', answers: 'Answers and sales', access: 'Access', panel: 'This panel', on: 'On', off: 'Off',
    instagram: 'Instagram', instagramText: 'The account the bot answers for.', webhook: 'Address for events', webhookText: 'Instagram sends comments and messages to this address. You enter it once in the Meta app.',
    site: 'Chat on your site', siteText: 'Visitors write in it, and the bot answers.', siteHint: 'The chat on your site, access to this panel and how it looks.',
    addressText: 'Instagram sends messages to this address.',
    chat: 'Chat menu',
    chatUnsaved: 'Unsaved changes',
    hours: 'Working hours', hoursText: 'A flow can answer differently while you are open and after you close.',
    bookings: 'Bookings', bookingsText: 'People choose a free time in the conversation, and the bot keeps your schedule.',
    spam: 'Spam under posts', spamText: 'The bot can hide comments with words that you choose.',
    payments: 'Payments', paymentsText: 'A flow can send people to your payment page and go on after they have paid.',
    ai: 'AI answers', aiText: 'The bot can answer questions from texts that you write. When they do not hold the answer, the conversation waits for you.',
    keys: 'Access keys', keysText: 'A key opens this panel and the API. Give every person and every program its own key, so you can close one without touching the others.',
    mine: 'Your access', mineText: 'What the key you signed in with allows.',
    journal: 'Who changed what', journalText: 'Changes made in this panel, through the API and on the server, with the key that made them. Answers to people are not listed.',
    hooks: 'Events for other services', hooksText: 'New contacts, answers and finished flows can go straight to n8n, Make, a spreadsheet or your own server.',
    dry: 'Rehearsal mode', dryText: 'A way to try everything before real people see it.', dryOn: 'On, nothing is sent', dryOff: 'Off, messages are sent',
    dryHow: 'In this mode the bot receives comments and messages and goes through all steps, but only writes down what it would send. Nobody gets anything.',
    dryDm: 'In this mode the bot receives messages and goes through all steps, but only writes down what it would send. Nobody gets anything.',
    drySwitch: 'You switch it in the settings file on the server: set dry_run to true or false in account.toml and restart the bot. A panel key cannot change it, so nobody turns real sending on by accident.',
    sign: 'Mention of DM Trigger', signText: 'A small line that helps other people find this free program.', signOn: 'On', signOff: 'Off',
    signHow: 'The first message a person gets from a flow ends with the line “Answered by DM Trigger”. Each person sees it once.', signSwitch: 'You switch it in the settings file on the server: set signature to true or false in account.toml and restart the bot.',
    look: 'Appearance', lookText: 'Kept in this browser only.', language: 'Language', theme: 'Theme', dark: 'Dark', light: 'Light',
    about: 'About', aboutText: 'What this panel is built from.', version: 'Panel version', licence: 'Licence', licenceText: 'GNU AGPL-3.0. You may use, study and change this program. If you let others use your changed version over a network, offer them its source code.', source: 'Source code',
  },
  ru: {
    title: 'Настройки', hint: 'Подключение к Instagram, доступ к панели и её внешний вид.', back: 'Настройки',
    account: 'Аккаунт', answers: 'Ответы и продажи', access: 'Доступ', panel: 'Панель', on: 'Включён', off: 'Выключен',
    instagram: 'Instagram', instagramText: 'Аккаунт, от имени которого отвечает бот.', webhook: 'Адрес для событий', webhookText: 'На этот адрес Instagram присылает комментарии и сообщения. Его один раз указывают в приложении Meta.',
    site: 'Чат на сайте', siteText: 'В нём пишут посетители, а бот им отвечает.', siteHint: 'Чат на вашем сайте, доступ к панели и её внешний вид.',
    addressText: 'На этот адрес Instagram присылает сообщения.',
    chat: 'Меню в чате',
    chatUnsaved: 'Есть несохранённые изменения',
    hours: 'Рабочие часы', hoursText: 'Сценарий может отвечать по-разному, пока вы открыты и когда уже закрылись.',
    bookings: 'Записи', bookingsText: 'Люди выбирают свободное время в переписке, а бот ведёт ваше расписание.',
    spam: 'Спам под постами', spamText: 'Бот может скрывать комментарии со словами, которые вы выберете.',
    payments: 'Оплата', paymentsText: 'Сценарий может отправить человека на вашу страницу оплаты и продолжить, когда он заплатит.',
    ai: 'Ответы ИИ', aiText: 'Бот может отвечать на вопросы по текстам, которые вы напишете. Если ответа в них нет, диалог ждёт вас.',
    keys: 'Ключи доступа', keysText: 'Ключ открывает эту панель и API. Дайте каждому человеку и каждой программе свой ключ, тогда один можно закрыть, не трогая остальные.',
    mine: 'Ваш доступ', mineText: 'Что разрешает ключ, с которым вы вошли.',
    journal: 'Кто что менял', journalText: 'Здесь видно, что меняли в панели, через API и на сервере, и с каким ключом. Ответы людям сюда не попадают.',
    hooks: 'События для других сервисов', hooksText: 'Новые контакты, ответы и пройденные сценарии можно сразу отправлять в n8n, Make, таблицу или на свой сервер.',
    dry: 'Режим репетиции', dryText: 'Можно всё проверить до того, как это увидят люди.', dryOn: 'Включён, ничего не отправляется', dryOff: 'Выключен, сообщения отправляются',
    dryHow: 'В этом режиме бот получает комментарии и сообщения и проходит все шаги, но только записывает, что он бы отправил. Людям ничего не приходит.',
    dryDm: 'В этом режиме бот получает сообщения и проходит все шаги, но только записывает, что он бы отправил. Людям ничего не приходит.',
    drySwitch: 'Режим переключают в файле настроек на сервере: поставьте dry_run = true или false в account.toml и перезапустите бота. Ключом от панели его не поменять, поэтому никто не включит настоящую отправку случайно.',
    sign: 'Упоминание DM Trigger', signText: 'Маленькая строчка, по которой другие люди находят эту бесплатную программу.', signOn: 'Включено', signOff: 'Выключено',
    signHow: 'Первое сообщение, которое человек получает из сценария, заканчивается строчкой «Отвечает DM Trigger». Каждый видит её один раз.', signSwitch: 'Упоминание переключают в файле настроек на сервере: поставьте signature = true или false в account.toml и перезапустите бота.',
    look: 'Внешний вид', lookText: 'Запоминается только в этом браузере.', language: 'Язык', theme: 'Тема', dark: 'Тёмная', light: 'Светлая',
    about: 'О программе', aboutText: 'Из чего сделана эта панель.', version: 'Версия панели', licence: 'Лицензия', licenceText: 'GNU AGPL-3.0. Программу можно использовать, изучать и менять. Если вы даёте другим пользоваться своей изменённой версией по сети, предложите им её исходный код.', source: 'Исходный код',
  },
})

/** Pages of their own stand under a section; everything else is one section beside the list. */
export default function SettingsPage() {
  const { path } = useRoute()
  return path[1] === 'chat-menu' ? <ChatMenu /> : path[1] === 'bookings' && path[2] ? <ServicePage key={path[2]} id={path[2]} /> : <Overview />
}

interface Section { id: string; icon: LucideIcon; title: string; text?: string; value?: string; warn?: boolean; body?: ReactNode }

function Overview() {
  const t = useMessages(M)
  const common = useCommon()
  const errorText = useErrorText()
  const { path, query } = useRoute()
  const { channel, has_menu, has_comments, can_hide_comments, site_chat } = useChannel()
  const { owner, canEdit } = useRole()
  const narrow = useNarrow(860)
  const instagram = channel === 'instagram'
  const link = useResource('link', loadLink)
  usePolling(link.reload, 30_000)
  // The server sends the browser back from Instagram with the result in the address. A reload must not repeat it.
  const result = query.get('connected') === '1' ? { code: null } : query.has('connect_error') ? { code: query.get('connect_error') ?? '' } : undefined
  const [outcome, setOutcome] = useState(result)
  useEffect(() => {
    if (!result) return
    setOutcome(result)
    window.history.replaceState(null, '', href('settings', 'account'))
  }, [query])
  const waiting = link.error !== undefined && !link.data
    ? <Notice tone="danger" action={<Button size="s" onClick={link.reload}>{common.retry}</Button>}>{errorText(link.error)}</Notice> : <Skeleton height={96} />
  const connection = link.data?.connection
  const foreign = outcome?.code === 'previous_account_data'
  const state = (on: boolean) => on ? t.on : t.off

  const groups: { title: string; sections: (Section | false)[] }[] = [
    { title: t.account, sections: [
      site_chat ? { id: 'account', icon: MessageCircle, title: t.site, text: t.siteText, body: link.data ? <SiteChat chat={site_chat} link={link.data} /> : waiting }
        : { id: 'account', icon: instagram ? AtSign : MessageCircle, title: t.instagram, text: t.instagramText, body: <>
          {outcome && !(foreign && connection?.previous_username) && <Outcome code={outcome.code} />}
          {!link.data ? waiting : instagram ? <Instagram link={link.data} reload={link.reload} foreign={foreign} /> : <ServerAccount link={link.data} />}
          <Part title={t.webhook} text={instagram ? t.webhookText : t.addressText}>{!link.data ? waiting : instagram ? <Webhook link={link.data} /> : <ServerAddress link={link.data} />}</Part>
        </> },
      has_menu && { id: 'chat-menu', icon: MenuIcon, title: t.chat, ...(canEdit && hasKeptDraft(DRAFT) ? { value: t.chatUnsaved, warn: true } : {}) },
      { id: 'rehearsal', icon: FlaskConical, title: t.dry, text: t.dryText, value: connection && state(connection.dry_run), warn: connection?.dry_run, body: <>
        {connection && <div><Badge tone={connection.dry_run ? 'warn' : 'ok'}>{connection.dry_run ? t.dryOn : t.dryOff}</Badge></div>}
        <p>{has_comments ? t.dryHow : t.dryDm}</p><p className="muted">{t.drySwitch}</p>
      </> },
    ] },
    { title: t.answers, sections: [
      { id: 'hours', icon: Clock3, title: t.hours, text: t.hoursText, body: <Hours /> },
      { id: 'bookings', icon: CalendarCheck, title: t.bookings, text: t.bookingsText, body: <Services /> },
      can_hide_comments && { id: 'spam', icon: ShieldAlert, title: t.spam, text: t.spamText, body: <Spam /> },
      { id: 'payments', icon: CreditCard, title: t.payments, text: t.paymentsText, body: <Payments /> },
      { id: 'ai', icon: Sparkles, title: t.ai, text: t.aiText, body: <AIAnswers /> },
    ] },
    { title: t.access, sections: [
      owner ? { id: 'keys', icon: KeyRound, title: t.keys, text: t.keysText, body: <Keys /> } : { id: 'keys', icon: KeyRound, title: t.mine, text: t.mineText, body: <MyAccess /> },
      owner && { id: 'journal', icon: History, title: t.journal, text: t.journalText, body: <Journal /> },
      { id: 'hooks', icon: WebhookIcon, title: t.hooks, text: t.hooksText, body: <EventHooks /> },
    ] },
    { title: t.panel, sections: [
      { id: 'look', icon: Palette, title: t.look, text: t.lookText, body: <Look /> },
      { id: 'about', icon: Info, title: t.about, text: t.aboutText, body: <>
        <dl className="facts">
          <dt>{t.version}</dt><dd>{pkg.version}</dd>
          <dt>{t.licence}</dt><dd>{t.licenceText}</dd>
          <dt>{t.source}</dt><dd><a href={SOURCE_URL} target="_blank" rel="noreferrer">{SOURCE_URL.replace('https://', '')}</a></dd>
        </dl>
        <Part title={t.sign} text={t.signText}>
          {connection && <div><Badge tone={connection.signature ? 'ok' : undefined}>{connection.signature ? t.signOn : t.signOff}</Badge></div>}
          <p>{t.signHow}</p><p className="muted">{t.signSwitch}</p>
        </Part>
      </> },
    ] },
  ]
  const sections = groups.flatMap((group) => group.sections).filter((item) => !!item)
  const asked = sections.find((item) => item.id === (result ? 'account' : path[1]))
  const open = asked ?? (narrow ? undefined : sections[0])

  // Another section starts from its heading, for the eyes and for a screen reader.
  const heading = useRef<HTMLHeadingElement>(null)
  const shown = useRef(open?.id)
  useEffect(() => {
    if (shown.current === open?.id) return
    shown.current = open?.id
    heading.current?.closest('.main')?.scrollTo(0, 0)
    heading.current?.focus({ preventScroll: true })
  }, [open?.id])

  const list = (
    <nav className="settings__nav" aria-label={t.title}>
      {groups.map((group) => (
        <div key={group.title}><h2>{group.title}</h2><ul>{group.sections.map((item) => item && (
          <li key={item.id}><a href={href('settings', item.id)} aria-current={open?.id === item.id ? 'page' : undefined}>
            <item.icon size={18} strokeWidth={1.75} aria-hidden /><span className="settings__name">{item.title}</span>
            {item.value && <span className="settings__value" data-warn={item.warn || undefined}>{item.value}</span>}
            <ChevronRight className="settings__go" size={17} aria-hidden /></a></li>
        ))}</ul></div>
      ))}
    </nav>
  )
  const section = open && <section className="settings__body" aria-labelledby="settings-section">
    <header>{narrow ? <h1 id="settings-section" ref={heading} tabIndex={-1}>{open.title}</h1> : <h2 id="settings-section" ref={heading} tabIndex={-1}>{open.title}</h2>}<p>{open.text}</p></header>
    {open.body}
  </section>
  if (narrow) return <div className="page settings">{section
    ? <><a className="back" href={href('settings')}><ArrowLeft size={16} aria-hidden />{t.back}</a>{section}</>
    : <><header className="page-head"><div><h1 ref={heading} tabIndex={-1}>{t.title}</h1></div></header>{list}</>}</div>
  return <div className="page settings"><PageHead title={t.title} hint={site_chat ? t.siteHint : t.hint} /><div className="settings__cols">{list}{section}</div></div>
}

const Part = ({ title, text, children }: { title: string; text: string; children: ReactNode }) => (
  <section className="settings__part"><div><h3>{title}</h3><p>{text}</p></div>{children}</section>
)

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
