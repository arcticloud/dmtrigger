import { useState, type ReactNode } from 'react'
import { BookOpen, Link2, RefreshCw, Trash2, Unplug } from 'lucide-react'
import { ApiError, request } from '../../client'
import { messages, plural, useFormat, useMessages } from '../../i18n'
import { COMMAND } from '../../lib/base'
import { useRole } from '../../lib/role'
import { Avatar, Badge, Button, Notice, useFeedback } from '../../ui'
import { CopyField } from '../../ui/CopyField'
import { useReason, useTroubles, type Link } from './connection'
import { SETUP_GUIDE_URL } from './source'

const M = messages({
  en: {
    connected: 'Connected', notConnected: 'Not connected', connect: 'Connect Instagram', again: 'Connect again', disconnect: 'Disconnect', renew: 'Renew access',
    unifiedText: 'Meta opens. You sign in with Instagram or Facebook, choose your account, allow the bot to read comments and send messages, and you come back here. You need a business or creator account.',
    connectText: 'Instagram opens, you confirm that the bot may read comments and send messages, and you come back here. You need a business or creator account.',
    access: (days: number): string => days === 0 ? 'Access ends today' : days === 1 ? 'Access is valid for 1 more day' : `Access is valid for ${days} more days`, renews: 'and renews by itself.', renewed: 'Access is renewed',
    notRenewed: 'Meta did not renew the access. If it does not work tomorrow either, connect the account again.',
    offTitle: 'Disconnect Instagram?', offText: 'The bot stops answering comments and messages at once. Your flows, contacts and conversations stay.', offDone: 'Instagram is disconnected',
    wipe: 'Disconnect and delete all data', wipeNow: 'Disconnect and delete', wipeTitle: 'Disconnect Instagram and delete all data?', wipeText: 'The bot stops at once. All contacts, conversations and statistics about people are deleted forever, and you cannot undo this. Your flows and settings stay.', wipeDone: 'Instagram is disconnected and the data is deleted',
    badLink: 'The server returned a wrong sign-in address, so the panel did not open it.',
    welcome: 'Instagram is connected', welcomeText: 'The bot now receives comments and messages. Publish a flow, and it starts to answer.', notDone: 'Instagram was not connected',
    foreignTitle: (name: string) => `The server still keeps the data of @${name}`, foreignText: 'You signed in to a different account, so nothing was changed. To go on with the previous account, sign in to it. To use the new one, erase the old data first, because people from two accounts must not mix.',
    erase: 'Erase and connect another account', eraseTitle: (name: string) => `Erase the data of @${name}?`, eraseText: 'Contacts, conversations and statistics are deleted forever as soon as you sign in to another account. Flows, sequences, tags and texts of broadcasts stay. If you sign in to the previous account, nothing is erased.',
    prepare: 'First the server needs your own Meta app. You create it once, and it is free. Run this command on the server and follow the guide. After that the button will work.',
    command: 'Command for the server', guide: 'Open the setup guide',
    byHand: 'Access for this account is kept on the server, not in the panel. The bot works with it as usual, you only change it there.', noAccess: 'Put a Facebook Login token on the server, and the account will appear here.',
    replace: 'How to replace the access', r1: 'Create a new access token for this account in your Meta app. It starts with EAA.', r2: 'Put it into the file access_token in the credentials folder. The file must hold only the token.',
    r3: 'Restart the bot.', check: 'This command checks the access and sends nothing:',
    remove: 'To disconnect the account, delete this file and restart the bot. To connect accounts with a button here, set login = "unified" and config_id in account.toml and follow the setup guide.',
    details: 'Technical details', accountId: 'Account id', permissions: 'Permissions',
    noUrl: 'The server does not know its public address yet. Write it into account.toml as public_url and restart the bot, then the address for Meta appears here.',
    address: 'Address for events', verify: 'Meta also asks for a verify token. It is on the server, in the file verify_token in the credentials folder.',
    last: 'Last event', never: 'Nothing has arrived yet', confirmed: 'Confirmed by Meta', works: 'Yes, events arrive', notConfirmed: 'Not yet', fields: 'Events Meta sends', fieldsUnknown: 'The server does not know which events are switched on for this account. The setup guide lists the ones the bot needs.',
    ownerOnly: 'Only the owner of this panel can connect the account. Ask them to open this page with their key.',
  },
  ru: {
    connected: 'Подключён', notConnected: 'Не подключён', connect: 'Подключить Instagram', again: 'Подключить заново', disconnect: 'Отключить', renew: 'Продлить доступ',
    unifiedText: 'Откроется страница Meta. Вы войдёте через Instagram или Facebook, выберете свой аккаунт, разрешите боту читать комментарии и отправлять сообщения и вернётесь сюда. Нужен аккаунт компании или автора.',
    connectText: 'Откроется Instagram, вы разрешите боту читать комментарии и отправлять сообщения и вернётесь сюда. Нужен аккаунт компании или автора.',
    access: (days: number) => days === 0 ? 'Доступ закончится сегодня' : `Доступ действует ещё ${days} ${plural(days, 'день', 'дня', 'дней')}`, renews: 'и продлевается сам.', renewed: 'Доступ продлён',
    notRenewed: 'Meta не продлила доступ. Если завтра тоже не получится, подключите аккаунт заново.',
    offTitle: 'Отключить Instagram?', offText: 'Бот сразу перестанет отвечать на комментарии и сообщения. Сценарии, контакты и диалоги останутся.', offDone: 'Instagram отключён',
    wipe: 'Отключить и удалить все данные', wipeNow: 'Отключить и удалить', wipeTitle: 'Отключить Instagram и удалить все данные?', wipeText: 'Бот сразу остановится. Все контакты, диалоги и статистика по людям удалятся навсегда, и вернуть их будет нельзя. Сценарии и настройки останутся.', wipeDone: 'Instagram отключён, данные удалены',
    badLink: 'Сервер вернул неправильный адрес для входа, поэтому панель его не открыла.',
    welcome: 'Instagram подключён', welcomeText: 'Теперь бот получает комментарии и сообщения. Опубликуйте сценарий, и он начнёт отвечать.', notDone: 'Instagram не подключился',
    foreignTitle: (name: string) => `На сервере остались данные @${name}`, foreignText: 'Вы вошли в другой аккаунт, поэтому ничего не изменилось. Если хотите продолжить с прежним аккаунтом, войдите в него. Если нужен новый, сначала сотрите старые данные, потому что людей из двух аккаунтов нельзя смешивать.',
    erase: 'Стереть и подключить другой аккаунт', eraseTitle: (name: string) => `Стереть данные @${name}?`, eraseText: 'Контакты, диалоги и статистика удалятся навсегда, как только вы войдёте в другой аккаунт. Сценарии, цепочки, теги и тексты рассылок останутся. Если вы войдёте в прежний аккаунт, ничего не сотрётся.',
    prepare: 'Сначала серверу нужно ваше собственное приложение Meta. Его создают один раз, и это бесплатно. Запустите на сервере эту команду и идите по инструкции. После этого кнопка заработает.',
    command: 'Команда для сервера', guide: 'Открыть инструкцию',
    byHand: 'Доступ этого аккаунта хранится на сервере, а не в панели. Бот работает с ним как обычно, просто менять его нужно там.', noAccess: 'Положите на сервер токен Facebook Login, и аккаунт появится здесь.',
    replace: 'Как заменить доступ', r1: 'Создайте в своём приложении Meta новый токен доступа для этого аккаунта. Он начинается с EAA.', r2: 'Положите его в файл access_token в папке credentials. В файле должен быть только сам токен.',
    r3: 'Перезапустите бота.', check: 'Эта команда проверяет доступ и ничего не отправляет:',
    remove: 'Чтобы отключить аккаунт, удалите этот файл и перезапустите бота. Чтобы подключать аккаунты кнопкой прямо здесь, поставьте login = "unified" и config_id в account.toml и пройдите инструкцию по настройке.',
    details: 'Технические подробности', accountId: 'Номер аккаунта', permissions: 'Разрешения',
    noUrl: 'Сервер пока не знает свой публичный адрес. Впишите его в account.toml как public_url и перезапустите бота, тогда здесь появится адрес для Meta.',
    address: 'Адрес для событий', verify: 'Ещё Meta попросит проверочный токен. Он лежит на сервере, в файле verify_token в папке credentials.',
    last: 'Последнее событие', never: 'Пока ничего не приходило', confirmed: 'Meta подтвердила адрес', works: 'Да, события приходят', notConfirmed: 'Ещё нет', fields: 'Какие события присылает Meta', fieldsUnknown: 'Сервер не знает, какие события включены для этого аккаунта. Список нужных есть в инструкции по настройке.',
    ownerOnly: 'Подключить аккаунт может только владелец панели. Попросите его открыть эту страницу со своим ключом.',
  },
})

/** What a new login repairs; the other troubles need the server or only time. */
const LOGIN_HELPS = ['token_rejected', 'token_expired', 'token_expiring', 'token_refresh_failed', 'webhook_not_subscribed']

/** The panel leaves only for Meta, whatever the server answers. */
function isMeta(address: string): boolean {
  if (!URL.canParse(address)) return false
  const { protocol, hostname } = new URL(address)
  return protocol === 'https:' && /(^|\.)(instagram|facebook)\.com$/.test(hostname)
}

const Guide = () => <a className="btn btn--secondary" href={SETUP_GUIDE_URL} target="_blank" rel="noreferrer"><BookOpen size={16} aria-hidden />{useMessages(M).guide}</a>

/** How the login that just ended went: `null` is a success, a string is the code of the reason. */
export function Outcome({ code }: { code: string | null }) {
  const t = useMessages(M)
  const reason = useReason()
  return code === null
    ? <Notice tone="ok"><strong>{t.welcome}</strong><p className="muted">{t.welcomeText}</p></Notice>
    : <Notice tone={code === 'access_denied' ? 'warn' : 'danger'}><strong>{t.notDone}</strong><p className="muted">{reason.ofCode(code)}</p></Notice>
}

/** `foreign`: the login that just ended was stopped, because the server keeps the data of another account. */
export function Instagram({ link, reload, foreign = false }: { link: Link; reload: () => void; foreign?: boolean }) {
  const t = useMessages(M)
  const reason = useReason()
  const { toast, confirm } = useFeedback()
  const { owner } = useRole()
  const troubles = useTroubles()(link)
  const [busy, setBusy] = useState<string | null>(null)
  const { connection } = link
  const name = connection.username ?? connection.ig_user_id

  const run = async (action: string, work: () => Promise<void>) => {
    setBusy(action)
    try { await work() } catch (error) {
      toast(action === 'renew' && error instanceof ApiError && error.code === 'meta_error' ? t.notRenewed : reason.ofError(error), 'danger')
    } finally { setBusy(null) }
  }
  const start = (erase = false) => run('start', async () => {
    const { authorize_url: address } = await request<{ authorize_url: string }>('POST', '/connection/start', erase ? { body: { erase_previous: true } } : {})
    if (isMeta(address)) window.location.assign(address)
    else toast(t.badLink, 'danger')
  })
  const former = connection.previous_username
  const switchAccount = async () => {
    if (former && await confirm({ title: t.eraseTitle(former), text: t.eraseText, action: t.erase, danger: true })) await start(true)
  }
  const renew = () => run('renew', async () => { await request('POST', '/connection/refresh'); toast(t.renewed); reload() })
  const stop = async () => {
    if (!await confirm({ title: t.offTitle, text: t.offText, action: t.disconnect, danger: true })) return
    await run('stop', async () => { await request('DELETE', '/connection'); toast(t.offDone); reload() })
  }
  const wipe = async () => {
    if (!await confirm({ title: t.wipeTitle, text: t.wipeText, action: t.wipeNow, danger: true })) return
    await run('wipe', async () => { await request('DELETE', '/connection', { query: { erase: 'true' } }); toast(t.wipeDone); reload() })
  }

  const byHand = connection.login === 'facebook'
  const renews = connection.login === 'instagram'
  const warnings = troubles.filter(({ code }) => code !== 'not_connected')
    .map(({ code, tone, title, text }) => <Notice key={code} tone={tone}><strong>{title}</strong><p className="muted">{text}</p></Notice>)
  if (former && !byHand && connection.app_configured && (foreign || connection.problems.some(({ code }) => code === 'previous_account_data')))
    warnings.unshift(<Notice key="foreign" tone="warn"><strong>{t.foreignTitle(former)}</strong><p className="muted">{t.foreignText}</p>
      {owner && <div className="notice__more"><Button size="s" variant="danger" busy={busy === 'start'} onClick={() => void switchAccount()}>{t.erase}</Button></div>}</Notice>)
  const days = connection.token_expires_at ? Math.max(0, Math.floor((connection.token_expires_at - Date.now() / 1000) / 86400)) : null
  const account = name && <div className="account">
    <Avatar name={name} size={44} face="own" />
    <div className="account__name"><strong>@{name}</strong>{days !== null && connection.connected && <span>{t.access(days)}{renews && !troubles.length && ` ${t.renews}`}</span>}</div>
    <Badge tone={connection.connected ? 'ok' : 'danger'}>{connection.connected ? t.connected : t.notConnected}</Badge>
  </div>

  if (byHand) return <>
    {account}{warnings}
    {(connection.connected || !name) && <p>{name ? t.byHand : t.noAccess}</p>}
    <details className="more-info" open={!connection.connected}><summary>{t.replace}</summary>
      <ol className="manual">{[t.r1, t.r2, t.r3].map((step) => <li key={step}>{step}</li>)}</ol>
      <p className="muted">{t.check}</p>
      <CopyField label={t.check} value={`${COMMAND} check-meta --account account.toml --secrets credentials`} />
      <p className="muted manual__more">{t.remove}</p>
      <Guide />
    </details>
  </>

  if (!connection.app_configured && !connection.connected) return <>
    {account}{warnings}
    <p>{t.prepare}</p>
    <CopyField label={t.command} value={`${COMMAND} init`} />
    <div><Guide /></div>
  </>

  if (!name) return !owner ? <>{warnings}<p>{t.ownerOnly}</p></> : <>
    {warnings}
    <p>{renews ? t.connectText : t.unifiedText}</p>
    <div><Button variant="primary" icon={Link2} busy={busy === 'start'} onClick={() => void start()}>{t.connect}</Button></div>
  </>

  const needsLogin = connection.app_configured && troubles.some(({ code }) => LOGIN_HELPS.includes(code))
  const needsRenewal = !needsLogin && troubles.some(({ code }) => code === 'token_expiry_unknown')
  return <>
    {account}{warnings}
    {!owner && needsLogin && <p>{t.ownerOnly}</p>}
    {owner && <div className="settings__actions">
      {needsLogin && <Button variant="primary" icon={Link2} busy={busy === 'start'} onClick={() => void start()}>{t.again}</Button>}
      {renews && connection.connected && <Button variant={needsRenewal ? 'primary' : undefined} icon={RefreshCw} busy={busy === 'renew'} onClick={() => void renew()}>{t.renew}</Button>}
      <Button variant="ghost" icon={Unplug} busy={busy === 'stop'} onClick={() => void stop()}>{t.disconnect}</Button>
      <Button variant="ghost" icon={Trash2} busy={busy === 'wipe'} onClick={() => void wipe()}>{t.wipe}</Button>
      {!connection.app_configured && <Guide />}
    </div>}
    <details className="more-info"><summary>{t.details}</summary>
      <dl className="facts"><dt>{t.accountId}</dt><dd className="num">{connection.ig_user_id}</dd>
        {connection.scopes.length > 0 && <><dt>{t.permissions}</dt><dd>{connection.scopes.join(', ')}</dd></>}</dl></details>
  </>
}

export function Webhook({ link: { connection: { webhook } } }: { link: Link }) {
  const t = useMessages(M)
  const format = useFormat()
  const last = webhook.last_event_at
  const row = (title: string, value: ReactNode) => <><dt>{title}</dt><dd>{value}</dd></>
  return <>
    {webhook.callback_url ? <><CopyField label={t.address} value={webhook.callback_url} /><p className="muted">{t.verify}</p></> : <p className="muted">{t.noUrl}</p>}
    <dl className="facts">
      {row(t.last, last ? <>{format.ago(last)} <span className="faint">({format.dateTime(last)})</span></> : t.never)}
      {row(t.confirmed, webhook.verified_at ? format.dateTime(webhook.verified_at) : last ? t.works : t.notConfirmed)}
      {row(t.fields, webhook.fields?.length ? <code>{webhook.fields.join(', ')}</code> : <>{t.fieldsUnknown} <a href={SETUP_GUIDE_URL} target="_blank" rel="noreferrer">{t.guide}</a></>)}
    </dl>
  </>
}
