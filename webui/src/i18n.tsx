/**
 * Two languages without a library. Each page keeps its own dictionary next to the code:
 *
 *   const M = messages({ en: { title: 'Contacts' }, ru: { title: 'Контакты' } })
 *   const t = useMessages(M)          // t.title
 *
 * `ru` must have exactly the keys of `en`; TypeScript checks it. Values may be functions for plurals and names.
 */
import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'
import { adaptText, useChannel, type Channel } from './lib/channel'

export type Lang = 'en' | 'ru'
type Entry = string | ((...args: never[]) => string)
type Widen<T> = { [K in keyof T]: T[K] extends string ? string : T[K] }

export function messages<T extends Record<string, Entry>>(dictionary: { en: T; ru: Widen<NoInfer<T>> }): Record<Lang, Widen<T>> {
  return dictionary as Record<Lang, Widen<T>>
}

const LangContext = createContext<{ lang: Lang; setLang: (lang: Lang) => void }>({ lang: 'en', setLang: () => {} })
export const useLang = () => useContext(LangContext)
export function useMessages<T>(dictionary: Record<Lang, T>): T {
  const channel = useChannel()
  return adapted(dictionary[useLang().lang], channel)
}

/** One copy per dictionary, so that `t` stays the same object between renders. */
const COPIES = new WeakMap<object, unknown>()
function adapted<T>(entries: T, channel: Channel): T {
  if (channel.channel === 'instagram') return entries
  const known = COPIES.get(entries as object)
  if (known) return known as T
  const copy = Object.fromEntries(Object.entries(entries as Record<string, Entry>).map(([key, entry]) => [key,
    typeof entry === 'string' ? adaptText(entry, channel) : (...args: never[]) => adaptText(entry(...args), channel)])) as T
  COPIES.set(entries as object, copy)
  return copy
}

const isLang = (value: string | null): value is Lang => value === 'en' || value === 'ru'

/** A link can choose the language: `?lang=en`. It is kept like a choice in the menu and leaves the address bar. */
function takeLangFromLink(): void {
  const url = new URL(window.location.href)
  const asked = url.searchParams.get('lang')
  if (asked === null) return
  if (isLang(asked)) localStorage.setItem('lang', asked)
  url.searchParams.delete('lang')
  window.history.replaceState(null, '', url.pathname + url.search + url.hash)
}

function initialLang(): Lang {
  takeLangFromLink()
  const saved = localStorage.getItem('lang')
  if (isLang(saved)) return saved
  return navigator.language.toLowerCase().startsWith('ru') ? 'ru' : 'en'
}

export function LangProvider({ children }: { children: ReactNode }) {
  const [lang, setLang] = useState<Lang>(initialLang)
  useEffect(() => {
    localStorage.setItem('lang', lang)
    document.documentElement.lang = lang
  }, [lang])
  const value = useMemo(() => ({ lang, setLang }), [lang])
  return <LangContext.Provider value={value}>{children}</LangContext.Provider>
}

const COMMON = messages({
  en: {
    close: 'Close', cancel: 'Cancel', save: 'Save', saved: 'Saved', delete: 'Delete', edit: 'Edit', create: 'Create',
    retry: 'Try again', loading: 'Loading', search: 'Search', back: 'Back', more: 'More', add: 'Add', all: 'All',
    offline: 'The server does not answer. Check that it is running and try again.',
    broken: 'The server sent an answer this panel does not understand. Update both to the same version.',
    unknown: 'Something went wrong. Try again.', unauthorized: 'This key no longer works. Sign in again.',
    forbidden: 'This key does not allow that. Sign in with another key.',
  },
  ru: {
    close: 'Закрыть', cancel: 'Отмена', save: 'Сохранить', saved: 'Сохранено', delete: 'Удалить', edit: 'Изменить', create: 'Создать',
    retry: 'Попробовать ещё раз', loading: 'Загрузка', search: 'Поиск', back: 'Назад', more: 'Ещё', add: 'Добавить', all: 'Все',
    offline: 'Сервер не отвечает. Проверьте, что он запущен, и попробуйте ещё раз.',
    broken: 'Панель не поняла ответ сервера. Обновите панель и сервер до одной версии.',
    unknown: 'Что-то пошло не так. Попробуйте ещё раз.', unauthorized: 'Этот ключ больше не работает. Войдите заново.',
    forbidden: 'Этот ключ такого не разрешает. Войдите с другим ключом.',
  },
})
export const useCommon = () => useMessages(COMMON)

/** Russian plural: plural(5, 'день', 'дня', 'дней'). */
export function plural(n: number, one: string, few: string, many: string): string {
  const tail = Math.abs(n) % 100
  if (tail > 10 && tail < 20) return many
  const last = tail % 10
  return last === 1 ? one : last > 1 && last < 5 ? few : many
}

/** Locale-aware formatting bound to the current language. Timestamps are Unix seconds. */
export function useFormat() {
  const { lang } = useLang()
  return useMemo(() => {
    const relative = new Intl.RelativeTimeFormat(lang, { numeric: 'auto', style: 'short' })
    const number = new Intl.NumberFormat(lang)
    const percent = new Intl.NumberFormat(lang, { style: 'percent', maximumFractionDigits: 0 })
    return {
      number: (value: number) => number.format(value),
      percent: (value: number) => percent.format(value),
      date: (at: number) => new Date(at * 1000).toLocaleDateString(lang, { day: 'numeric', month: 'short' }),
      time: (at: number) => new Date(at * 1000).toLocaleTimeString(lang, { hour: '2-digit', minute: '2-digit' }),
      dateTime: (at: number) => new Date(at * 1000).toLocaleString(lang, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }),
      /** Without the year, for a row of days next to each other. */
      day: (at: number) => new Date(at * 1000).toLocaleDateString(lang, { day: 'numeric', month: 'short' }),
      ago: (at: number) => {
        const seconds = at - Date.now() / 1000
        const size = Math.abs(seconds)
        if (size < 3600) return relative.format(Math.round(seconds / 60), 'minute')
        if (size < 86400) return relative.format(Math.round(seconds / 3600), 'hour')
        return relative.format(Math.round(seconds / 86400), 'day')
      },
    }
  }, [lang])
}
