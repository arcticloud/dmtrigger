/** The state of the Instagram connection in words. Home shows it only when something is wrong. */
import { useCallback } from 'react'
import { ApiError, call } from '../../client'
import { messages, useFormat, useMessages } from '../../i18n'
import { useErrorText } from '../../lib/data'
import type { Connection, Health } from '../../types'

export interface Link { health: Health; connection: Connection }

export async function loadLink(signal: AbortSignal): Promise<Link> {
  const [health, connection] = await Promise.all([call<Health>('/health', { signal }), call<Connection>('/connection', { signal })])
  return { health, connection }
}

const M = messages({
  en: {
    refusedTitle: 'Instagram does not accept the access any more', refusedText: 'Nothing is being sent. Connect the account again, and people get their answers.',
    endedTitle: 'Access to Instagram has ended', endedText: 'Nothing is being sent. Connect the account again, and people get their answers.',
    ownText: 'Nothing is being sent. Put a new token on the server and restart the bot, and people get their answers.',
    offTitle: 'Instagram is not connected', offText: 'Comments and messages do not reach the bot until you connect the account.',
    damagedTitle: 'The saved access to Instagram cannot be read', damagedText: 'The file on the server is damaged, so the bot is standing still. Connect the account again to replace it.',
    pausedTitle: (at: string) => `Sending is paused until ${at}`, pausedText: 'Instagram asked to slow down. Messages wait in the queue and go out by themselves after that.',
    privateTitle: (at: string) => `Replies to comments are paused until ${at}`, privateText: 'Instagram limits how many people you can message after a comment. Direct messages still work.',
    expiresTitle: (at: string) => `Access to Instagram ends on ${at}`, expiresText: 'Usually it renews by itself. If this message stays here tomorrow, connect the account again.',
    renewTitle: 'Access to Instagram was not renewed', renewText: 'The bot still works and tries again every six hours. If this message stays, connect the account again.',
    unknownTitle: 'The panel does not know when access to Instagram ends', unknownText: 'This access was put on the server by hand. Press “Renew access” once, and from then on it renews by itself.',
    silentTitle: 'Instagram does not send events for this account yet', silentText: 'The account is connected, but Meta has not confirmed the subscription to its comments and messages. The bot asks again every hour. If this stays, connect the account again and leave all permissions on.',
    addressTitle: 'Meta does not know the address for events yet', addressText: 'Copy the address in Settings and enter it in your Meta app. Until then comments and messages do not reach the bot.',
    secretTitle: 'Events arrive with a wrong signature', secretText: 'The bot ignores them, because the app secret on the server does not match. A Meta app has two secrets. The setup guide explains how to add the second one.',
    appTitle: 'The server does not know your Meta app yet', appText: 'The app number, its secret or the public address of the server is missing. The setup guide shows where to put them.',
    otherTitle: 'The Instagram connection needs your attention', otherText: 'The server reported a problem that this version of the panel does not know. Update the panel to see what it is.',

    uncheckedTitle: 'The messenger has not confirmed yet whose key this is', uncheckedText: 'The bot asks about it once a minute. Until there is an answer, messages wait in the queue and are not lost. If this lasts longer than an hour, check the key and the account number on the server.',
    foreignTitle: 'The token on the server belongs to another account', foreignText: 'The bot stands still, because contacts of the previous account are still stored and people from two accounts must not mix. Put back the token of the previous account or connect the account with the button in Settings.',

    cancelled: 'You closed the Instagram window without confirming. Press the button again when you are ready.',
    permissions: 'One of the permissions was switched off. The bot needs all three: to see the account, to read comments and to write messages. Connect again and leave them on.',
    otherAccount: 'You signed in to a different Instagram account than the one this server expects. Sign out of Instagram in this browser and connect again. To move to another account, disconnect the current one first.',
    refusedByMeta: 'Meta refused the request. Most often the Instagram app secret on the server is wrong. The server log has the exact error number.',
    noMeta: 'The server could not reach Meta. Check its internet connection and try again in a few minutes.',
    crashed: 'Something broke on the server while it was connecting the account. Try again. If it happens again, look at the server log.',
    tooNew: 'Instagram renews access only when it is at least 24 hours old. Try again tomorrow.',
    byHand: 'Access for this account is kept on the server, so it cannot be changed from the panel.',
    noAccount: 'You did not choose an Instagram account. Connect again and tick the account the bot should answer for. It has to be a business or creator account.',
    severalAccounts: 'You chose several Instagram accounts, and this panel works with one. Connect again and leave only the account the bot should answer for.',
    noRenewal: 'This access does not have to be renewed.',
    failed: 'The account could not be connected. Try again.',
  },
  ru: {
    refusedTitle: 'Instagram больше не принимает доступ', refusedText: 'Сообщения сейчас не отправляются. Подключите аккаунт заново, и люди снова будут получать ответы.',
    endedTitle: 'Доступ к Instagram закончился', endedText: 'Сообщения сейчас не отправляются. Подключите аккаунт заново, и люди снова будут получать ответы.',
    ownText: 'Сообщения сейчас не отправляются. Положите на сервер новый токен и перезапустите бота, и люди снова будут получать ответы.',
    offTitle: 'Instagram не подключён', offText: 'Пока вы не подключите аккаунт, комментарии и сообщения не дойдут до бота.',
    damagedTitle: 'Не получается прочитать сохранённый доступ к Instagram', damagedText: 'Файл на сервере повреждён, поэтому бот сейчас стоит. Подключите аккаунт заново, и файл заменится.',
    pausedTitle: (at: string) => `Отправка на паузе до ${at}`, pausedText: 'Instagram попросил отправлять реже. Сообщения ждут в очереди и потом уйдут сами.',
    privateTitle: (at: string) => `Ответы на комментарии на паузе до ${at}`, privateText: 'Instagram ограничивает, скольким людям можно написать после комментария. Обычные сообщения в директ работают.',
    expiresTitle: (at: string) => `Доступ к Instagram закончится ${at}`, expiresText: 'Обычно он продлевается сам. Если завтра это сообщение останется, подключите аккаунт заново.',
    renewTitle: 'Не получилось продлить доступ к Instagram', renewText: 'Бот пока работает и пробует снова каждые шесть часов. Если сообщение не исчезнет, подключите аккаунт заново.',
    unknownTitle: 'Панель не знает, когда закончится доступ к Instagram', unknownText: 'Этот доступ положили на сервер вручную. Нажмите один раз «Продлить доступ», и дальше он будет продлеваться сам.',
    silentTitle: 'Instagram пока не присылает события этого аккаунта', silentText: 'Аккаунт подключён, но Meta не подтвердила подписку на его комментарии и сообщения. Бот просит её снова каждый час. Если ничего не изменится, подключите аккаунт заново и оставьте все разрешения включёнными.',
    addressTitle: 'Meta ещё не знает адрес для событий', addressText: 'Скопируйте адрес в настройках и укажите его в своём приложении Meta. До этого комментарии и сообщения не дойдут до бота.',
    secretTitle: 'События приходят с неправильной подписью', secretText: 'Бот их пропускает, потому что секрет приложения на сервере не подходит. У приложения Meta два секрета. Как добавить второй, написано в инструкции по настройке.',
    appTitle: 'Сервер ещё не знает ваше приложение Meta', appText: 'Не хватает номера приложения, его секрета или публичного адреса сервера. Куда их вписать, показано в инструкции по настройке.',
    otherTitle: 'С подключением Instagram нужно разобраться', otherText: 'Сервер сообщил о проблеме, которой эта версия панели не знает. Обновите панель, чтобы увидеть, в чём дело.',

    uncheckedTitle: 'Мессенджер ещё не подтвердил, чей это ключ', uncheckedText: 'Бот спрашивает об этом раз в минуту. Пока ответа нет, сообщения ждут в очереди и никуда не пропадут. Если это длится дольше часа, проверьте ключ и номер аккаунта на сервере.',
    foreignTitle: 'Токен на сервере от другого аккаунта', foreignText: 'Бот стоит, потому что на сервере остались контакты прежнего аккаунта, а людей из двух аккаунтов нельзя смешивать. Верните токен прежнего аккаунта или подключите аккаунт кнопкой в настройках.',

    cancelled: 'Вы закрыли окно Instagram и не подтвердили вход. Нажмите на кнопку ещё раз, когда будете готовы.',
    permissions: 'Одно из разрешений было выключено. Боту нужны все три: видеть аккаунт, читать комментарии и писать сообщения. Подключите аккаунт ещё раз и оставьте их включёнными.',
    otherAccount: 'Вы вошли не в тот аккаунт Instagram, который ждёт этот сервер. Выйдите из Instagram в этом браузере и подключите аккаунт ещё раз. Если хотите перейти на другой аккаунт, сначала отключите текущий.',
    refusedByMeta: 'Meta отклонила запрос. Чаще всего на сервере записан неправильный секрет приложения Instagram. Точный номер ошибки есть в журнале сервера.',
    noMeta: 'Сервер не смог связаться с Meta. Проверьте, есть ли у него интернет, и попробуйте снова через несколько минут.',
    crashed: 'Пока сервер подключал аккаунт, на нём что-то сломалось. Попробуйте ещё раз. Если ошибка повторится, загляните в журнал сервера.',
    tooNew: 'Instagram продлевает доступ, только когда ему исполнится хотя бы 24 часа. Попробуйте завтра.',
    byHand: 'Доступ этого аккаунта хранится на сервере, поэтому из панели его не поменять.',
    noAccount: 'Вы не выбрали аккаунт Instagram. Подключите ещё раз и отметьте аккаунт, за который должен отвечать бот. Нужен аккаунт компании или автора.',
    severalAccounts: 'Вы выбрали несколько аккаунтов Instagram, а эта панель работает с одним. Подключите ещё раз и оставьте только тот аккаунт, за который должен отвечать бот.',
    noRenewal: 'Этот доступ продлевать не нужно.',
    failed: 'Не получилось подключить аккаунт. Попробуйте ещё раз.',
  },
})

/** Codes of `ConnectError` in src/dmtrigger/connection.py: from the address after a login and from the answers to the buttons. */
const REASONS = {
  access_denied: 'cancelled', missing_permissions: 'permissions', account_mismatch: 'otherAccount', previous_account_data: 'foreignText', meta_error: 'refusedByMeta', meta_unavailable: 'noMeta',
  internal_error: 'crashed', app_not_configured: 'appText', not_connected: 'offText', token_expired: 'endedText', token_too_new: 'tooNew', login_not_supported: 'byHand',
  no_account: 'noAccount', several_accounts: 'severalAccounts', refresh_not_needed: 'noRenewal',
} as const
const isReason = (code: string): code is keyof typeof REASONS => Object.hasOwn(REASONS, code)

export function useReason(): { ofCode: (code: string) => string; ofError: (error: unknown) => string } {
  const t = useMessages(M)
  const errorText = useErrorText()
  return {
    ofCode: (code) => isReason(code) ? t[REASONS[code]] : t.failed,
    ofError: (error) => error instanceof ApiError && isReason(error.code) ? t[REASONS[error.code]] : errorText(error),
  }
}

export interface Trouble { code: string; tone: 'danger' | 'warn'; title: string; text: string }

export function useTroubles(): (link: Link) => Trouble[] {
  const t = useMessages(M)
  const format = useFormat()
  return useCallback(({ health, connection }: Link) => {
    const now = Date.now() / 1000
    const codes = new Set(connection.problems.map(({ code }) => code))
    const byHand = connection.login !== 'instagram' && connection.login !== 'unified'
    const stop = (code: string, title: string, text: string): Trouble[] => [{ code, tone: 'danger', title, text: byHand ? t.ownText : text }]
    // While nothing can work at all, one message is enough.
    if (codes.has('token_file_invalid')) return stop('token_file_invalid', t.damagedTitle, t.damagedText)
    if (codes.has('token_expired')) return stop('token_expired', t.endedTitle, t.endedText)
    if (codes.has('token_rejected') || health.token_blocked) return stop('token_rejected', t.refusedTitle, t.refusedText)
    if (codes.has('previous_account_data')) return [{ code: 'previous_account_data', tone: 'danger', title: t.foreignTitle, text: t.foreignText }]
    if (codes.has('not_checked')) return [{ code: 'not_checked', tone: 'warn', title: t.uncheckedTitle, text: t.uncheckedText }]
    if (!connection.connected) return stop('not_connected', t.offTitle, t.offText)

    const found: Trouble[] = []
    const warn = (code: string, title: string, text: string) => found.push({ code, tone: 'warn', title, text })
    if (health.pause_all_until > now) warn('paused', t.pausedTitle(format.dateTime(health.pause_all_until)), t.pausedText)
    else if (health.pause_private_until > now) warn('paused', t.privateTitle(format.dateTime(health.pause_private_until)), t.privateText)
    const expires = connection.token_expires_at
    if (codes.has('token_expiring') && expires) warn('token_expiring', t.expiresTitle(format.date(expires)), t.expiresText)
    else if (codes.has('token_refresh_failed')) warn('token_refresh_failed', t.renewTitle, t.renewText)
    if (codes.has('app_not_configured')) warn('app_not_configured', t.appTitle, t.appText)
    if (codes.has('token_expiry_unknown')) warn('token_expiry_unknown', t.unknownTitle, t.unknownText)
    if (codes.has('webhook_bad_signature')) warn('webhook_bad_signature', t.secretTitle, t.secretText)
    else if (codes.has('webhook_not_verified')) warn('webhook_not_verified', t.addressTitle, t.addressText)
    else if (codes.has('webhook_not_subscribed')) warn('webhook_not_subscribed', t.silentTitle, t.silentText)
    if (!found.length && codes.size) warn('other', t.otherTitle, t.otherText)
    return found
  }, [t, format])
}
