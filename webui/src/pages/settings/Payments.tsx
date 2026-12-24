/** Payments: products, the services that report them, and what people have paid. */
import { useEffect, useRef, useState } from 'react'
import { ChevronDown, Pencil, Plus, Trash2 } from 'lucide-react'
import { ApiError, call, request } from '../../client'
import { messages, plural, useCommon, useFormat, useLang, useMessages } from '../../i18n'
import { useErrorText, useResource } from '../../lib/data'
import { DigitalGoods, loadProducts, type Product, type ProviderId } from '../../lib/payments'
import { useRole } from '../../lib/role'
import { href, useRoute } from '../../lib/router'
import type { Tag } from '../../types'
import { Badge, Button, Dialog, Field, IconButton, Input, Notice, Select, Skeleton, useFeedback } from '../../ui'
import { CopyField } from '../../ui/CopyField'
import { usePolling } from '../../ui/hooks'
import { Combo } from '../flows/controls'
import { keyFrom } from '../flows/registry'
import { SOURCE_URL } from './source'
import '../flows/flows.css'
import './payments.css'

const M = messages({
  en: {
    products: 'Products', add: 'Add a product', edit: 'Edit the product', none: 'There are no products yet. Add one, and then you can choose it in a link button of a flow.',
    anyPrice: 'price is not checked', tagged: (tag: string) => `gives the tag “${tag}”`,
    title: 'Name', titleHint: 'Only you see it.', titleExample: 'Consultation', service: 'Payment service', other: 'Another service',
    link: 'Link to the payment page', stripeLink: 'Create a Payment Link in Stripe and paste it here.', prodamusLink: 'The full address of your Prodamus page with the product in it.', genericLink: 'The bot adds the order number to the end of this link.',
    badLink: 'The link must start with https://', tag: 'Tag after the payment', tagHint: 'A flow can start as soon as a person gets this tag.', chooseTag: 'Choose a tag or write a new one',
    price: 'Price', currency: 'Currency', priceHint: 'Only a product of Stripe can be saved without a price. The bot compares the price with every payment and asks you to look at a payment with another amount.', badPrice: 'Write a price like 1990 or 19.90.', badCurrency: 'Use three letters.',
    saved: 'The product is saved', removed: 'The product is deleted', remove: 'Delete', removeTitle: (name: string) => `Delete “${name}”?`,
    removeText: 'Flows that sell this product will stop at the message with its button. If somebody still pays through an old link, you will have to look at that payment yourself.',
    services: 'Payment services', servicesText: 'The bot learns about a payment when the service sends a notification to the address of the bot. Set up only the service that you use.',
    ready: 'The key is in place', noKey: 'Not set up', address: 'Address for notifications',
    noAddress: 'The bot does not know its own address yet. Add the line public_url with the public address of the bot to account.toml and restart the bot.',
    stripeHow: 'In Stripe, open Developers, then Webhooks, and add an endpoint with this address. Choose the events checkout.session.completed, checkout.session.async_payment_succeeded, charge.refunded and charge.dispute.created.',
    prodamusHow: 'In Prodamus, open the settings of your payment page and paste this address into the field for notifications.',
    genericHow: 'Your own script, n8n or Make can report payments here. The guide shows what to send and how to sign it.',
    keyMissing: (file: string) => `The bot does not have the key of this service, so it does not accept its notifications. Put the key into the file ${file} on the server, next to the other keys, and restart the bot.`,
    guide: 'Open the full guide', received: (ago: string) => `The last notification came ${ago}.`, never: 'No notification has come yet.',
    tested: (ago: string) => `A test payment came ${ago}. The connection works. The bot did not count this payment, because no real money was paid.`,
    refused: (ago: string) => `A notification with a wrong signature came ${ago}. If the service sent it, compare the key on the server with the key in the service.`,
    recent: 'Latest payments', noPayments: 'Nobody has paid yet. Payments will appear here.', paid: 'Paid', review: 'Needs a look', again: 'Paid once more', sorted: 'Sorted out', refunded: 'Refunded or disputed', sortOut: 'Mark as sorted out', sortText: 'When you are done, mark the payment as sorted out.',
    againText: 'Somebody has paid once more through a link that was already paid. The flow did not start again. If it was a mistake, give the money back in your payment service.',
    empty: 'There are no products yet.', payments: 'Payments', countPaid: (n: number) => `Paid: ${n}.`, countReview: (n: number) => `Need a look: ${n}.`, countAgain: (n: number) => `Paid once more through the same link: ${n}.`,
    reviewText: 'A payment needs a look when its amount or service is not the one of the product, or when the product, its tag or the contact was deleted. This payment did not give the tag. Find the payment in your payment service, and if it is right, add the tag to the person yourself.',
    number: (id: string) => `Payment number: ${id}`, gone: 'Deleted product', someone: 'Unknown person', more: 'Show all',
    waiting: (n: number) => n === 1 ? '1 link that was sent is not paid yet.' : `${n} links that were sent are not paid yet.`,
    unknown: (n: number) => `${n === 1 ? '1 payment' : `${n} payments`} came without an order number of the bot. This is normal when you also sell through this service in other places.`,
  },
  ru: {
    products: 'Товары', add: 'Добавить товар', edit: 'Изменить товар', none: 'Товаров пока нет. Добавьте товар, и его можно будет выбрать в кнопке со ссылкой в сценарии.',
    anyPrice: 'цена не проверяется', tagged: (tag: string) => `даёт тег «${tag}»`,
    title: 'Название', titleHint: 'Его видите только вы.', titleExample: 'Консультация', service: 'Сервис оплаты', other: 'Другой сервис',
    link: 'Ссылка на страницу оплаты', stripeLink: 'Создайте в Stripe ссылку Payment Link и вставьте её сюда.', prodamusLink: 'Полный адрес вашей страницы Prodamus вместе с товаром.', genericLink: 'Бот добавит в конец этой ссылки номер заказа.',
    badLink: 'Ссылка должна начинаться с https://', tag: 'Тег после оплаты', tagHint: 'Сценарий может начаться сразу, как только человек получит этот тег.', chooseTag: 'Выберите тег или напишите новый',
    price: 'Цена', currency: 'Валюта', priceHint: 'Без цены можно сохранить только товар Stripe. Бот сверит с ценой каждую оплату и попросит вас посмотреть ту, где сумма другая.', badPrice: 'Напишите цену, например 1990 или 19.90.', badCurrency: 'Нужны три буквы.',
    saved: 'Товар сохранён', removed: 'Товар удалён', remove: 'Удалить', removeTitle: (name: string) => `Удалить «${name}»?`,
    removeText: 'Сценарии, которые продают этот товар, остановятся на сообщении с его кнопкой. Если кто-то заплатит по старой ссылке, эту оплату вам придётся проверить самостоятельно.',
    services: 'Сервисы оплаты', servicesText: 'Бот узнаёт об оплате, когда сервис присылает уведомление на адрес бота. Настройте только тот сервис, которым пользуетесь.',
    ready: 'Ключ на месте', noKey: 'Не настроен', address: 'Адрес для уведомлений',
    noAddress: 'Бот пока не знает своего адреса. Добавьте в account.toml строку public_url с публичным адресом бота и перезапустите его.',
    stripeHow: 'Откройте в Stripe раздел Developers, затем Webhooks, и добавьте там этот адрес. Выберите события checkout.session.completed, checkout.session.async_payment_succeeded, charge.refunded и charge.dispute.created.',
    prodamusHow: 'Откройте в Prodamus настройки своей страницы оплаты и вставьте этот адрес в поле для уведомлений.',
    genericHow: 'Сюда могут сообщать об оплате ваш скрипт, n8n или Make. В инструкции написано, что отправлять и как это подписать.',
    keyMissing: (file: string) => `У бота нет ключа этого сервиса, поэтому он не принимает его уведомления. Положите ключ на сервер в файл ${file} рядом с остальными ключами и перезапустите бота.`,
    guide: 'Открыть подробную инструкцию', received: (ago: string) => `Последнее уведомление пришло ${ago}.`, never: 'Уведомлений пока не было.',
    tested: (ago: string) => `Тестовая оплата пришла ${ago}. Связь работает. Бот не засчитал эту оплату, потому что настоящих денег в ней не было.`,
    refused: (ago: string) => `Уведомление с неверной подписью пришло ${ago}. Если его отправил сервис, сравните ключ на сервере с ключом в самом сервисе.`,
    recent: 'Последние оплаты', noPayments: 'Пока никто не заплатил. Оплаты появятся здесь.', paid: 'Оплачено', review: 'Нужно проверить', again: 'Оплачено ещё раз', sorted: 'Разобрано', refunded: 'Возврат или спор', sortOut: 'Отметить как разобранную', sortText: 'Когда разберётесь, отметьте эту оплату как разобранную.',
    againText: 'Кто-то ещё раз заплатил по ссылке, которая уже была оплачена. Сценарий заново не запускался. Если это ошибка, верните деньги в своём сервисе оплаты.',
    empty: 'Товаров пока нет.', payments: 'Оплаты', countPaid: (n: number) => `Оплачено: ${n}.`, countReview: (n: number) => `Нужно проверить: ${n}.`, countAgain: (n: number) => `Оплачено ещё раз по той же ссылке: ${n}.`,
    reviewText: 'Оплату нужно проверить, если у неё другая сумма или другой сервис, чем у товара, или если вы удалили товар, его тег или контакт. За эту оплату человек не получил тег. Найдите оплату в своём сервисе, и если с ней всё в порядке, поставьте человеку тег вручную.',
    number: (id: string) => `Номер оплаты: ${id}`, gone: 'Удалённый товар', someone: 'Неизвестный человек', more: 'Показать все',
    waiting: (n: number) => `Ещё не ${plural(n, 'оплачена', 'оплачены', 'оплачено')} ${n} ${plural(n, 'отправленная ссылка', 'отправленные ссылки', 'отправленных ссылок')}.`,
    unknown: (n: number) => `${n} ${plural(n, 'оплата пришла', 'оплаты пришли', 'оплат пришло')} без номера заказа от бота. Так бывает, если вы продаёте через этот сервис и в других местах.`,
  },
})

interface Overview {
  providers: { id: ProviderId; address: string | null; has_secret: boolean; secret_file: string; received_at: number | null; refused_at: number | null; tested_at: number | null }[]
  unknown_orders: number; counts: { waiting: number; paid: number; review: number; again: number }
}
/** GET /payments/recent, for keys that may answer people */
interface Payment {
  id: string; product_id: string; title: string | null; provider: ProviderId; status: 'paid' | 'review' | 'again' | 'sorted' | 'refunded'; amount: string | null; currency: string | null
  payment_id: string | null; contact_id: string | null; username: string | null; first_name: string | null; created_at: number; paid_at: number
}
type T = typeof M.en
const NAMES = { stripe: 'Stripe', prodamus: 'Prodamus' }
const nameOf = (id: ProviderId, t: T) => id === 'generic' ? t.other : NAMES[id]
const GUIDE = `${SOURCE_URL}/blob/main/docs/payments.md`
const FEW = 5

function useMoney() {
  const { lang } = useLang()
  return (amount: string, currency: string | null) => {
    try { if (currency) return new Intl.NumberFormat(lang, { style: 'currency', currency, trailingZeroDisplay: 'stripIfInteger' } as Intl.NumberFormatOptions).format(Number(amount)) } catch { /* a code the browser does not know */ }
    return [amount, currency].filter(Boolean).join(' ')
  }
}

export function Payments() {
  const common = useCommon()
  const errorText = useErrorText()
  const { path } = useRoute()
  const top = useRef<HTMLDivElement>(null)
  const products = useResource('payment-products', loadProducts)
  const tags = useResource('tags', (signal) => call<Tag[]>('/tags', { query: { limit: 200 }, signal }))
  const overview = useResource('payments', (signal) => call<Overview>('/payments', { signal }))
  const { canAnswer } = useRole()
  const recent = useResource(canAnswer ? 'payments-recent' : null, (signal) => call<Payment[]>('/payments/recent', { signal }))
  usePolling(() => { overview.reload(); recent.reload() }, 30_000)
  const ready = !!products.data && !!tags.data && !!overview.data && (!canAnswer || !!recent.data)
  // The flow editor sends people straight to this section.
  useEffect(() => { if (ready && path[1] === 'payments') top.current?.closest('section')?.scrollIntoView({ block: 'start' }) }, [ready, path])
  const all = [products, tags, overview, recent]
  if (!products.data || !tags.data || !overview.data || (canAnswer && !recent.data)) {
    const failed = all.find((item) => item.error !== undefined)
    return failed ? <Notice tone="danger" action={<Button size="s" onClick={() => all.forEach((item) => item.reload())}>{common.retry}</Button>}>{errorText(failed.error)}</Notice> : <Skeleton height={320} />
  }
  return <>
    <div ref={top} className="pay"><Products products={products.data} reload={products.reload} tags={tags.data} onTag={(tag) => tags.setData((now) => [...now ?? [], tag])} /></div>
    <Services overview={overview.data} />
    {recent.data ? <Recent recent={recent.data} overview={overview.data} reload={() => { recent.reload(); overview.reload() }} /> : <Counts overview={overview.data} />}
  </>
}

function Products({ products, reload, tags, onTag }: { products: Product[]; reload: () => void; tags: Tag[]; onTag: (tag: Tag) => void }) {
  const t = useMessages(M)
  const money = useMoney()
  const errorText = useErrorText()
  const { toast, confirm } = useFeedback()
  const { canEdit } = useRole()
  const [editing, setEditing] = useState<Product | 'new' | null>(null)
  const remove = async (product: Product) => {
    if (!await confirm({ title: t.removeTitle(product.title), text: t.removeText, action: t.remove, danger: true })) return
    try { await request('DELETE', `/payment-products/${encodeURIComponent(product.id)}`); toast(t.removed) } catch (error) { toast(errorText(error), 'danger') }
    reload()
  }
  return <>
    <h3>{t.products}</h3>
    {products.length === 0 ? <p className="muted">{canEdit ? t.none : t.empty}</p> : <ul className="pay__list">{products.map((product) => (
      <li key={product.id}>
        <div className="pay__about"><strong>{product.title}</strong><span>{nameOf(product.provider, t)}, {product.amount === null ? t.anyPrice : money(product.amount, product.currency)}, {t.tagged(tags.find((tag) => tag.key === product.tag)?.name ?? product.tag)}</span></div>
        {canEdit && <div className="pay__buttons"><IconButton size="s" icon={Pencil} label={`${t.edit}: ${product.title}`} onClick={() => setEditing(product)} /><IconButton size="s" icon={Trash2} label={`${t.remove}: ${product.title}`} onClick={() => void remove(product)} /></div>}
      </li>))}</ul>}
    {canEdit && <div><Button icon={Plus} onClick={() => setEditing('new')}>{t.add}</Button></div>}
    {canEdit && editing && <ProductDialog saved={editing === 'new' ? null : editing} taken={products.map(({ id }) => id)} tags={tags} onTag={onTag} onClose={() => setEditing(null)} onSaved={reload} />}
  </>
}

const CURRENCIES = ['RUB', 'USD', 'EUR', 'GBP', 'KZT', 'BYN', 'UAH', 'TRY', 'AED']

function ProductDialog({ saved, taken, tags, onTag, onClose, onSaved }: { saved: Product | null; taken: string[]; tags: Tag[]; onTag: (tag: Tag) => void; onClose: () => void; onSaved: () => void }) {
  const t = useMessages(M)
  const { lang } = useLang()
  const common = useCommon()
  const errorText = useErrorText()
  const { toast } = useFeedback()
  const [draft, setDraft] = useState(() => ({
    title: saved?.title ?? '', provider: saved?.provider ?? (lang === 'ru' ? 'prodamus' : 'stripe') as ProviderId, link: saved?.link ?? '', tag: saved?.tag ?? '',
    amount: saved?.amount ?? '', currency: saved?.currency ?? (lang === 'ru' ? 'RUB' : 'USD'),
  }))
  const [busy, setBusy] = useState(false)
  const [refused, setRefused] = useState<{ path: string; text: string } | null>(null)
  const set = (change: Partial<typeof draft>) => { setRefused(null); setDraft((now) => ({ ...now, ...change })) }
  const amount = draft.amount.replace(/\s/g, '').replace(',', '.')
  const badLink = !!draft.link && !/^https:\/\/[^\s/@]+\.[^\s@]+$/i.test(draft.link)
  const badPrice = !!amount && (!/^\d{1,9}(\.\d{1,3})?$/.test(amount) || !Number(amount))
  const badCurrency = !!amount && !/^[A-Z]{3}$/.test(draft.currency)
  const ready = draft.title.trim() && draft.link && draft.tag && !badLink && !badPrice && !badCurrency
  const save = async () => {
    setBusy(true)
    const id = saved?.id ?? keyFrom(draft.title, taken)
    const body = { id, title: draft.title.trim(), provider: draft.provider, link: draft.link, tag: draft.tag, amount: amount || null, currency: amount ? draft.currency : null }
    try {
      await (saved ? request('PUT', `/payment-products/${encodeURIComponent(id)}`, { body }) : request('POST', '/payment-products', { body }))
      toast(t.saved)
      onSaved()
      onClose()
    } catch (error) {
      setRefused({ path: error instanceof ApiError ? (error.details[0]?.path ?? '').replace(/^\//, '') : '', text: errorText(error) })
      setBusy(false)
    }
  }
  const createTag = async (name: string) => {
    const tag = await request<Tag>('POST', '/tags', { body: { key: keyFrom(name, tags.map(({ key }) => key)), name } })
    onTag(tag)
    return tag.key
  }
  const said = (path: string) => refused?.path === path
  return (
    <Dialog open onClose={onClose} title={saved ? t.edit : t.add}
      footer={<><Button variant="ghost" onClick={onClose}>{common.cancel}</Button><Button variant="primary" type="submit" form="product" busy={busy} disabled={!ready}>{common.save}</Button></>}>
      <form id="product" className="pay-form" onSubmit={(event) => { event.preventDefault(); if (ready && !busy) void save() }}>
        <DigitalGoods />
        <Field label={t.title} hint={t.titleHint}>{(props) => <Input {...props} maxLength={80} value={draft.title} placeholder={t.titleExample} onChange={(event) => set({ title: event.target.value })} />}</Field>
        <Field label={t.service}>{(props) => <Select {...props} value={draft.provider} onChange={(event) => set({ provider: event.target.value as ProviderId })}>
          {(['stripe', 'prodamus', 'generic'] as const).map((id) => <option key={id} value={id}>{nameOf(id, t)}</option>)}</Select>}</Field>
        <Field label={t.link} hint={t[`${draft.provider}Link`]} error={badLink || said('link') ? t.badLink : null}>{(props) => <Input {...props} inputMode="url" maxLength={1000} placeholder="https://" value={draft.link} onChange={(event) => set({ link: event.target.value.trim() })} />}</Field>
        <div className="field"><Combo label={t.tag} value={draft.tag} options={tags.map(({ key, name }) => ({ value: key, label: name }))} placeholder={t.chooseTag} onChange={(tag) => set({ tag })} onCreate={createTag} /><p className="field__hint">{t.tagHint}</p></div>
        <div className="pay-form__price">
          <Field label={t.price} error={badPrice || said('amount') ? t.badPrice : null}>{(props) => <Input {...props} inputMode="decimal" value={draft.amount} onChange={(event) => set({ amount: event.target.value })} />}</Field>
          <Field label={t.currency} error={badCurrency || said('currency') ? t.badCurrency : null}>{(props) => <Input {...props} list="currencies" maxLength={3} autoCapitalize="characters" value={draft.currency} onChange={(event) => set({ currency: event.target.value.toUpperCase() })} />}</Field>
          <datalist id="currencies">{CURRENCIES.map((code) => <option key={code} value={code} />)}</datalist>
          <p className="field__hint">{t.priceHint}</p>
        </div>
        {refused && !['link', 'amount', 'currency'].includes(refused.path) && <Notice tone="danger">{refused.text}</Notice>}
      </form>
    </Dialog>
  )
}

function Services({ overview: { providers } }: { overview: Overview }) {
  const t = useMessages(M)
  const format = useFormat()
  return (
    <div className="pay">
      <h3>{t.services}</h3>
      <p className="muted">{t.servicesText}</p>
      <div>{providers.map((service) => (
        <details key={service.id} className="pay__service">
          <summary><strong>{nameOf(service.id, t)}</strong><Badge tone={service.has_secret ? 'ok' : undefined}>{service.has_secret ? t.ready : t.noKey}</Badge><ChevronDown size={16} aria-hidden /></summary>
          <div className="pay__steps">
            <p>{t[`${service.id}How`]}</p>
            {service.address ? <CopyField label={`${t.address}: ${nameOf(service.id, t)}`} value={service.address} /> : <Notice tone="warn">{t.noAddress}</Notice>}
            {!service.has_secret && <Notice tone="warn">{t.keyMissing(service.secret_file)}</Notice>}
            {service.has_secret && <p className="muted">{service.received_at ? t.received(format.ago(service.received_at)) : t.never}</p>}
            {service.tested_at !== null && <Notice>{t.tested(format.ago(service.tested_at))}</Notice>}
            {service.refused_at !== null && service.refused_at > (service.received_at ?? 0) && <Notice tone="warn">{t.refused(format.ago(service.refused_at))}</Notice>}
            <p><a href={GUIDE} target="_blank" rel="noreferrer">{t.guide}</a></p>
          </div>
        </details>))}</div>
    </div>
  )
}

function Waiting({ overview: { counts: { waiting }, unknown_orders } }: { overview: Overview }) {
  const t = useMessages(M)
  return <>
    {waiting > 0 && <p className="muted">{t.waiting(waiting)}</p>}
    {unknown_orders > 0 && <p className="muted">{t.unknown(unknown_orders)}</p>}
  </>
}

/** For a key that only looks: how many, without names and sums. */
function Counts({ overview }: { overview: Overview }) {
  const t = useMessages(M)
  const { paid, review, again } = overview.counts
  return (
    <div className="pay">
      <h3>{t.payments}</h3>
      <p>{[t.countPaid(paid), review > 0 && t.countReview(review), again > 0 && t.countAgain(again)].filter(Boolean).join(' ')}</p>
      <Waiting overview={overview} />
    </div>
  )
}

const BADGES = { paid: 'ok', review: 'warn', again: 'info', sorted: undefined, refunded: 'warn' } as const

function Recent({ recent, overview, reload }: { recent: Payment[]; overview: Overview; reload: () => void }) {
  const t = useMessages(M)
  const money = useMoney()
  const format = useFormat()
  const errorText = useErrorText()
  const { toast } = useFeedback()
  const { canEdit } = useRole()
  const [all, setAll] = useState(false)
  const [busy, setBusy] = useState<string | null>(null)
  const open = recent.filter(({ status }) => status === 'review').length
  const sortOut = async (id: string) => {
    setBusy(id)
    try { await request('POST', `/payments/${id}/sorted`, { body: {} }) } catch (error) { toast(errorText(error), 'danger') }
    setBusy(null)
    reload()
  }
  return (
    <div className="pay">
      <h3>{t.recent}</h3>
      {recent.length === 0 ? <p className="muted">{t.noPayments}</p> : <ul className="pay__list">{(all ? recent : recent.slice(0, open + FEW)).map((payment) => (
        <li key={payment.id}>
          <div className="pay__about">
            {payment.contact_id === null ? <strong>{t.someone}</strong>
              : <a href={href('contacts', payment.contact_id)}><strong>{payment.first_name || (payment.username ? `@${payment.username}` : t.someone)}</strong></a>}
            <span>{payment.title ?? t.gone}, <time dateTime={new Date(payment.paid_at * 1000).toISOString()}>{format.dateTime(payment.paid_at)}</time></span>
            {payment.status !== 'paid' && payment.payment_id !== null && <span>{t.number(payment.payment_id)}</span>}
          </div>
          {payment.amount !== null && <span className="pay__sum num">{money(payment.amount, payment.currency)}</span>}
          <Badge tone={BADGES[payment.status]}>{t[payment.status]}</Badge>
          {canEdit && payment.status === 'review' && <div className="pay__sort"><Button size="s" busy={busy === payment.id} onClick={() => void sortOut(payment.id)}>{t.sortOut}</Button></div>}
        </li>))}</ul>}
      {!all && recent.length > open + FEW && <div><Button size="s" onClick={() => setAll(true)}>{t.more}</Button></div>}
      {open > 0 && <Notice tone="warn">{t.reviewText}{canEdit && ` ${t.sortText}`}</Notice>}
      {recent.some(({ status }) => status === 'again') && <Notice>{t.againText}</Notice>}
      <Waiting overview={overview} />
    </div>
  )
}
