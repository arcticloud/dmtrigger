/** Products of the payment services, and what the messenger allows to sell. */
import { call } from '../client'
import { messages, useMessages } from '../i18n'
import { Notice } from '../ui'
import { useChannel } from './channel'

export type ProviderId = 'stripe' | 'prodamus' | 'generic'
/** GET /payment-products */
export interface Product {
  id: string; title: string; provider: ProviderId; link: string; tag: string
  /** A price like "19.90" and its currency, or neither. */
  amount: string | null; currency: string | null
}
export const loadProducts = (signal: AbortSignal) => call<Product[]>('/payment-products', { signal })

const M = messages({
  en: {
    stars_only: (title: string) => `${title} allows bots to sell digital goods such as courses and files only for Telegram Stars, so sell only things and real-world services here.`,
    forbidden: (title: string) => `The rules of ${title} forbid selling files to download, digital subscriptions and accounts, so sell only other goods and services here.`,
  },
  ru: {
    stars_only: (title: string) => `${title} разрешает ботам продавать цифровые товары, например курсы и файлы, только за Telegram Stars, поэтому продавайте здесь только вещи и обычные услуги.`,
    forbidden: (title: string) => `Правила ${title} запрещают продавать файлы для скачивания, цифровые подписки и аккаунты, поэтому продавайте здесь только другие товары и услуги.`,
  },
})

/** Goes next to every choice of a product. */
export function DigitalGoods() {
  const t = useMessages(M)
  const { title, digital_goods: rule = 'allowed' } = useChannel()
  return rule === 'allowed' ? null : <Notice tone="warn">{t[rule](title)}</Notice>
}
