/** The messenger behind this server. Pages ask here what it can do; texts that name Instagram adapt by themselves. */
import { createContext, useContext, type ReactNode } from 'react'
import { ApiError, call } from '../client'
import type { TriggerType } from '../types'
import { useResource } from './data'
import { within } from './deadline'

/** The chat on the owner's own site: what to paste there and where it may stand. */
export interface SiteChat {
  /** null until the server knows its public address. */
  script_url: string | null
  preview_url: string | null
  allowed_origins: string[]
}

/** GET /channel */
export interface Channel {
  channel: 'instagram' | 'telegram' | 'messenger' | 'whatsapp' | 'tiktok' | 'vk' | 'max' | 'web'
  title: string
  /** How long a person may be answered after their last action; null when there is no limit. */
  window_hours: number | null
  has_comments: boolean
  has_menu: boolean
  can_hide_comments: boolean
  knows_followers: boolean
  /** False where broadcasts and sequences need a contract or cannot reach anybody. */
  allows_mailings: boolean
  missing_triggers: TriggerType[]
  chat_link: string | null
  /** The longest label a link to the chat may carry. */
  link_label_max: number
  profile_link: string | null
  /** What the rules of the messenger say about selling digital goods; an older server does not tell. */
  digital_goods?: 'allowed' | 'stars_only' | 'forbidden'
  /** The address of an own post without its number, when posts are chosen by a pasted link. */
  post_link: string | null
  /** Only for the chat on a site. */
  site_chat?: SiteChat | null
  /** What this account sends after the button of the first message of a code word; an older server does not tell. */
  delivery?: { follow: 'gate' | 'soft_ask' | 'none'; buttons: string[] }
}

const INSTAGRAM: Channel = {
  channel: 'instagram', title: 'Instagram', window_hours: 24, has_comments: true, has_menu: true, knows_followers: true,
  can_hide_comments: false, allows_mailings: true, missing_triggers: [], chat_link: null, link_label_max: 2083, profile_link: 'https://www.instagram.com/', post_link: null,
}

const ChannelContext = createContext<Channel>(INSTAGRAM)
export const useChannel = () => useContext(ChannelContext)

/** `children` wait for the answer, so that nobody sees the words of another messenger. An older server
 *  has no such route or leaves out the newer fields: what it does not say is as in Instagram. */
export function ChannelProvider({ waiting, children }: { waiting: ReactNode; children: ReactNode }) {
  const { data, error } = useResource('channel', (signal) => within((own) => call<Partial<Channel>>('/channel', { signal: own }), signal).then((known): Channel => ({ ...INSTAGRAM, ...known }), (reason: unknown) => {
    if (reason instanceof ApiError && reason.status === 404) return INSTAGRAM
    throw reason
  }))
  // Without an answer the pages show their own error and offer to try again.
  if (!data && error === undefined) return waiting
  return <ChannelContext.Provider value={data ?? INSTAGRAM}>{children}</ChannelContext.Provider>
}

const HOURS = /24( hours?| \u0447\u0430\u0441(?:\u0430|\u043e\u0432)?)(?![\u0430-\u044f])/g
const DIRECT = /\u0434\u0438\u0440\u0435\u043a\u0442(?=\u0435?(?![\u0430-\u044f]))/g

/** The texts are written for Instagram; the rest of the messengers differ in the name and in the hours. */
export function adaptText(text: string, channel: Channel): string {
  if (channel.channel === 'instagram') return text
  if (channel.channel === 'web') return onSite(text)
  const named = text.replaceAll('Instagram', channel.title).replace(DIRECT, '\u0447\u0430\u0442')
  return channel.window_hours && channel.window_hours !== 24 ? named.replace(HOURS, (_, unit: string) => hours(channel.window_hours!, unit)) : named
}
/** The chat on a site is no name, so the word changes with its place in the sentence. */
const SITE: [RegExp, string][] = [
  [/Instagram user/g, 'Site visitor'], [/^Instagram number/, 'Visitor number'], [/Instagram number/g, 'visitor number'],
  [/chat in Instagram/g, 'chat on the site'], [/\b(the|your|one) Instagram/gi, '$1 chat'], [/different Instagram/g, 'different'],
  [/Пользователь Instagram/g, 'Посетитель сайта'], [/Номер (человека )?в Instagram/g, 'Номер посетителя'], [/номер из Instagram/g, 'номер посетителя'],
  [/чат в Instagram/g, 'чат на сайте'], [/(?<![а-я])к( вашему)? Instagram/g, 'к$1 чату'], [/(?<![а-я])из Instagram/g, 'из чата'], [/(?<![а-я])в( самом)? Instagram/g, 'в$1 чате'],
  [/(Для|подключением|приложени[ия]|версии|окно|аккаунт|сообщени[ея]) Instagram/g, '$1 чата'], [DIRECT, 'чат'],
]
const onSite = (text: string) => {
  const name = /[а-я]/i.test(text) ? 'чат' : 'the chat'
  return SITE.reduce((all, [from, to]) => all.replace(from, to), text)
    .replace(/^Instagram|([.!?] )?Instagram/g, (_, end: string | undefined, at: number) => end || !at ? (end ?? '') + name[0].toUpperCase() + name.slice(1) : name)
}
const hours = (n: number, unit: string) => {
  if (unit.startsWith(' h')) return `${n} hours`
  const last = n % 10, teen = n % 100 > 10 && n % 100 < 20
  return `${n} ${!teen && last === 1 ? '\u0447\u0430\u0441' : !teen && last > 1 && last < 5 ? '\u0447\u0430\u0441\u0430' : '\u0447\u0430\u0441\u043e\u0432'}`
}
