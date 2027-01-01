/** The words that several parts of the profile page share. */
import { useCallback } from 'react'
import { ApiError, MalformedResponseError, NetworkError } from '../client'
import { messages, useCommon, useMessages } from '../i18n'
import { ROLES, type Role } from './api'

export const ROLE_TEXT = messages({
  en: {
    owner: 'Owner', ownerText: 'Can do everything, including giving access to other people.',
    editor: 'Can change flows', editorText: 'Answers people, creates flows and broadcasts and changes settings.',
    operator: 'Can answer people', operatorText: 'Sees everything and answers in conversations.',
    viewer: 'Can only look', viewerText: 'Sees everything, but changes nothing and writes to nobody.',
  },
  ru: {
    owner: 'Владелец', ownerText: 'Может всё, в том числе давать доступ другим людям.',
    editor: 'Может менять сценарии', editorText: 'Отвечает людям, создаёт сценарии и рассылки и меняет настройки.',
    operator: 'Может отвечать людям', operatorText: 'Всё видит и отвечает в диалогах.',
    viewer: 'Может только смотреть', viewerText: 'Всё видит, но ничего не меняет и никому не пишет.',
  },
})

/** A role that this page does not know gets the words of the smallest one. */
export const roleOf = (role: string): Role => (ROLES as readonly string[]).includes(role) ? role as Role : 'viewer'

const ERRORS = messages({
  en: {
    wrong_code: 'This code does not fit. Check the digits or ask for a new code.',
    unknown_key: 'No account knows this key. Check that you have copied all of it.',
    agent_key: 'This key is for an AI agent. Paste a key that was created for a person.',
    silent: 'One of the accounts did not answer, so the key could not be checked. Try again in a minute.',
    unknown_account: 'This account is no longer open to your e-mail.',
    last_owner: 'This is the only owner of the account. First make one more person an owner.',
    already_here: 'This account is already connected. Add it with its access key.',
    too_many: 'Too many requests are waiting already. Cancel one of them first.',
    forbidden: 'Only an owner of this account can do that.',
  },
  ru: {
    wrong_code: 'Код не подошёл. Проверьте цифры или попросите новый код.',
    unknown_key: 'Ни один аккаунт не знает этот ключ. Проверьте, что вы скопировали его целиком.',
    agent_key: 'Это ключ для ИИ-агента. Вставьте ключ, который создан для человека.',
    silent: 'Один из аккаунтов не ответил, поэтому ключ проверить не удалось. Попробуйте ещё раз через минуту.',
    unknown_account: 'Этот аккаунт больше не открыт для вашей почты.',
    last_owner: 'Это единственный владелец аккаунта. Сначала сделайте владельцем ещё одного человека.',
    already_here: 'Этот аккаунт уже подключён. Добавьте его по ключу доступа.',
    too_many: 'Слишком много заявок уже ждут подключения. Сначала отмените одну из них.',
    forbidden: 'Это может сделать только владелец аккаунта.',
  },
})

/** Turns any thrown value into a sentence for the person. */
export function useProblem(): (error: unknown) => string {
  const t = useMessages(ERRORS)
  const common = useCommon()
  return useCallback((error: unknown) => {
    if (error instanceof ApiError) {
      if (error.code === 'service_unavailable' || error.status === 503) return t.silent
      if (Object.hasOwn(t, error.code)) return t[error.code as keyof typeof t]
      return error.status === 403 ? t.forbidden : common.unknown
    }
    if (error instanceof NetworkError) return common.offline
    if (error instanceof MalformedResponseError) return common.broken
    return common.unknown
  }, [t, common])
}

/** The session has ended: the page goes back to the e-mail. */
export const signedOut = (error: unknown): boolean => error instanceof ApiError && error.status === 401
