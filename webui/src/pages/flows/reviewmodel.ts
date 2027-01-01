/**
 * What the review of a draft shows: the difference to the live version, as sentences.
 *
 * Nothing that differs may be left out, and no describer has to promise that. Each changed value is put back alone and
 * the sentences are made again: when they stay the same, the difference cannot be seen in them, and it is listed with
 * its JSON path and value. That covers fields of a newer server, rounded durations and two steps with the same name.
 */
import { messages } from '../../i18n'
import type { FlowNodeSpec, FlowReview, FlowSpec, Predicate, Trigger } from '../../types'
import { WORD_GROUPS, type Describe } from './describe'
import { asksBooking, LINK, linkButtons, linksOf, PAYMENT, percentages, pieces, serviceIn } from './spec'

export const R = messages({
  en: {
    startsWhen: 'Starts when', whole_word: 'Words', equals: 'The whole text is', starts_with: 'The text starts with', contains: 'The text contains',
    exclude: 'Not when these words are there', not_contains: 'Not when the text contains', anyText: 'any text', none: 'none', posts: 'Only under these posts', anyPost: 'any post',
    nextPost: 'Only under the next post', once: 'Answers a person once per post', again: 'The same person again', everyTime: 'every time', after: (time: string) => `after ${time}`,
    ref: 'Labels of the link', adIds: 'Numbers of the ads', payload: 'Code of the menu button', eventName: 'Event', tag: 'Tag', field: 'Field', yes: 'yes', no: 'no',
    step: 'Kind of step', text: 'Text', wording: (n: number) => `Text, wording ${n}`, image: 'Picture', button: (n: number) => `Button ${n}`, reply: (n: number) => `Quick reply ${n}`,
    card: (n: number) => `Card ${n}`, cardText: (n: number) => `Card ${n}, second line`, cardImage: (n: number) => `Card ${n}, picture`, cardButton: (n: number, b: number) => `Card ${n}, button ${b}`,
    payment: (name: string) => `payment for ${name}`, next: 'Then', stops: 'the conversation stops here', noStep: (id: string) => `a step that does not exist (${id})`,
    delivery: 'Sent', auto: 'as usual', channel: 'Messenger', onlyFrom: 'Only for those who came from', comment: 'a comment', dm: 'a direct message',
    question: 'Question', saveTo: 'Keeps the answer in', format: 'Expected answer', retry: 'Asks again with', retries: 'Asks again, times', timeout: 'Waits for an answer',
    noAnswer: 'Without an answer', if_: (n: number) => `Condition ${n}`, otherwise: 'Otherwise', way: (n: number) => `Way ${n}`, pause: 'Pause', does: (n: number) => `Action ${n}`,
    address: 'Sends data to', data: 'Data that is sent', saves: 'Keeps from the answer', goto: 'Goes to', ai: 'How the AI answers', question_from: 'The AI answers', lastMessage: 'the last message of the person',
    answered: 'When the AI has answered', unsure: 'When the AI is not sure', failed: 'When the AI cannot answer', manage: 'Shows the bookings of the person', service: 'Service',
    day_text: 'Text with the days', time_text: 'Text with the times', confirmed_text: 'Text after booking', pending_text: 'Text while you have not confirmed', manage_text: 'Text with the bookings',
    cancelled_text: 'Text after cancelling', none_text: 'Text when there is nothing', booked: 'After booking', noTimes: 'When there is nothing', silent: 'When the person is silent',
    text_: 'any text', email: 'email', phone: 'phone number', number: 'number', date: (at: number) => new Date(at).toLocaleString('en', { dateStyle: 'long', timeStyle: 'short' }),
    beginning: 'Beginning of the flow', name: 'Name of the flow', entry: 'Begins with', variable: (name: string) => `Variable ${name}`, triggerOrder: 'Order of the triggers',
    under1: 'under 1%', over99: 'over 99%', weight: (mine: number, all: number) => `weight ${mine} of ${all}`, quoted: (value: string) => `“${value}”`,
    refused: 'Refused to get messages', askTags: 'Tags', askOptin: 'Consent to messages', askFollower: 'Follows you', askOpen: 'Open now',
    askLink: 'Opened the link', askPaid: 'Paid', askBooked: 'Has a booking',
  },
  ru: {
    startsWhen: 'Начинается, когда', whole_word: 'Слова', equals: 'Текст целиком равен', starts_with: 'Текст начинается с', contains: 'Текст содержит',
    exclude: 'Не срабатывает на слова', not_contains: 'Не срабатывает, если в тексте есть', anyText: 'любой текст', none: 'нет', posts: 'Только под этими постами', anyPost: 'любой пост',
    nextPost: 'Только под следующим постом', once: 'Отвечает человеку один раз под постом', again: 'Тот же человек снова', everyTime: 'каждый раз', after: (time: string) => `через ${time}`,
    ref: 'Метки ссылки', adIds: 'Номера объявлений', payload: 'Код кнопки меню', eventName: 'Событие', tag: 'Тег', field: 'Поле', yes: 'да', no: 'нет',
    step: 'Вид шага', text: 'Текст', wording: (n: number) => `Текст, вариант ${n}`, image: 'Картинка', button: (n: number) => `Кнопка ${n}`, reply: (n: number) => `Быстрый ответ ${n}`,
    card: (n: number) => `Карточка ${n}`, cardText: (n: number) => `Карточка ${n}, вторая строка`, cardImage: (n: number) => `Карточка ${n}, картинка`, cardButton: (n: number, b: number) => `Карточка ${n}, кнопка ${b}`,
    payment: (name: string) => `оплата: ${name}`, next: 'Дальше', stops: 'разговор здесь заканчивается', noStep: (id: string) => `шаг, которого нет (${id})`,
    delivery: 'Отправка', auto: 'обычная', channel: 'Мессенджер', onlyFrom: 'Только тем, кто пришёл из', comment: 'комментария', dm: 'директа',
    question: 'Вопрос', saveTo: 'Сохраняет ответ в поле', format: 'Какой ответ ждёт', retry: 'Переспрашивает так', retries: 'Сколько раз переспрашивает', timeout: 'Ждёт ответа',
    noAnswer: 'Если ответа нет', if_: (n: number) => `Условие ${n}`, otherwise: 'Иначе', way: (n: number) => `Вариант ${n}`, pause: 'Пауза', does: (n: number) => `Действие ${n}`,
    address: 'Отправляет данные на адрес', data: 'Какие данные отправляет', saves: 'Что берёт из ответа', goto: 'Переходит к шагу', ai: 'Как отвечает ИИ', question_from: 'ИИ отвечает на', lastMessage: 'последнее сообщение человека',
    answered: 'Когда ИИ ответил', unsure: 'Когда ИИ не уверен', failed: 'Когда ИИ не смог ответить', manage: 'Показывает человеку его записи', service: 'Услуга',
    day_text: 'Текст с днями', time_text: 'Текст со временем', confirmed_text: 'Текст после записи', pending_text: 'Текст, пока вы не подтвердили', manage_text: 'Текст с записями',
    cancelled_text: 'Текст после отмены', none_text: 'Текст, когда ничего нет', booked: 'После записи', noTimes: 'Когда ничего нет', silent: 'Если человек молчит',
    text_: 'любой текст', email: 'почту', phone: 'телефон', number: 'число', date: (at: number) => new Date(at).toLocaleString('ru', { dateStyle: 'long', timeStyle: 'short' }),
    beginning: 'Начало сценария', name: 'Название сценария', entry: 'Начинается с шага', variable: (name: string) => `Переменная ${name}`, triggerOrder: 'Порядок запусков',
    under1: 'меньше 1%', over99: 'больше 99%', weight: (mine: number, all: number) => `вес ${mine} из ${all}`, quoted: (value: string) => `«${value}»`,
    refused: 'Отказ от сообщений', askTags: 'Теги', askOptin: 'Согласие на сообщения', askFollower: 'Подписка на вас', askOpen: 'Рабочее время',
    askLink: 'Открытие ссылки', askPaid: 'Оплата', askBooked: 'Запись',
  },
})
export type ReviewWords = typeof R.en

/** What is read on the screen: plain text, a link, a code word or a detail about the person. */
export type Part = string | { url: string } | { chip: string } | { name: string }
export interface Line { key: string; label: string; parts: Part[]; /** Already said by the title of a new card. */ quiet?: boolean }
export interface Row { label: string; before?: Part[]; after?: Part[]; raw?: boolean }
export interface Card { id: string; change: 'added' | 'removed' | 'changed'; title: string; rows: Row[] }
export interface ReviewModel { triggers: Card[]; steps: Card[]; settings: Row[]; actions: string[] }

type Obj = Record<string, unknown>
type Path = string[]
/** A draft may be unfinished, so nothing in it has to be what its type says. */
const list = <T = unknown>(value: unknown): T[] => Array.isArray(value) ? value as T[] : []
const object = (value: unknown): value is Obj => !!value && typeof value === 'object' && !Array.isArray(value)
const canon = (value: unknown): string => Array.isArray(value) ? `[${value.map(canon).join()}]`
  : object(value) ? `{${Object.keys(value).sort().map((key) => `${JSON.stringify(key)}:${canon(value[key])}`).join()}}` : JSON.stringify(value) ?? ''
const pointer = (path: Path) => `/${path.map((part) => part.replaceAll('~', '~0').replaceAll('/', '~1')).join('/')}`

const plain = (value: unknown) => Array.isArray(value) && value.every((item) => typeof item === 'string' || typeof item === 'number')

/**
 * The single values that differ. A list or an object that only one side has is opened up too. A list of plain values stays
 * whole: putting back one of 4,000 words at a time takes seconds.
 */
function leaves(before: unknown, after: unknown, path: Path = []): { path: Path; before: unknown; after: unknown }[] {
  if (canon(before) === canon(after)) return []
  const [a, b] = [before ?? (Array.isArray(after) ? [] : object(after) ? {} : before), after ?? (Array.isArray(before) ? [] : object(before) ? {} : after)]
  if (plain(a) && plain(b) && ((a as unknown[]).length || (b as unknown[]).length)) return [{ path, before, after }]
  if ((Array.isArray(a) && Array.isArray(b)) || (object(a) && object(b))) {
    const inner = [...new Set([...Object.keys(a), ...Object.keys(b)])].flatMap((key) => leaves((a as Obj)[key], (b as Obj)[key], [...path, key]))
    if (inner.length) return inner
  }
  return [{ path, before, after }]
}

/** A copy with the value at `path` replaced, or taken out when `value` is undefined. */
function put(target: unknown, [key, ...rest]: Path, value: unknown): unknown {
  if (key === undefined) return value
  const copy = (Array.isArray(target) ? [...target] : { ...(object(target) ? target : {}) }) as Obj
  const next = rest.length ? put(copy[key], rest, value) : value
  if (next !== undefined) copy[key] = next
  else if (Array.isArray(copy)) copy.splice(Number(key), 1)
  else delete copy[key]
  return copy
}

/** What the eye tells apart: spaces at the edges are not seen. */
const seen = (line: Line | undefined) => line ? JSON.stringify([line.label, line.parts.map((part, at) => typeof part !== 'string' ? part
  : at === 0 ? part.trimStart() : at === line.parts.length - 1 ? part.trimEnd() : part)]) : ''
type View = (value: unknown) => Line[]
/** Null when the value is too broken to be described: then nothing of it is on the screen. */
const said = (view: View, value: unknown): string | null => {
  try { return view(value).map(seen).join('\n') } catch { return null }
}
const lines = (view: View, value: unknown): Line[] => {
  try { return value === undefined ? [] : view(value) } catch { return [] }
}
const rawPart = (value: unknown): Part[] | undefined => value === undefined ? undefined : [JSON.stringify(value)]

/** A value taken out and another put in that read the same: the two lists show this swap as nothing. */
function alike(before: unknown[], after: unknown[], read: (item: unknown) => string): boolean {
  const left = new Map<unknown, number>()
  for (const item of before) left.set(item, (left.get(item) ?? 0) + 1)
  const added = after.filter((item) => { const n = left.get(item) ?? 0; left.set(item, n - 1); return n <= 0 })
  const gone = new Set([...left].filter(([, n]) => n > 0).map(([item]) => read(item)))
  return added.some((item) => gone.has(read(item)))
}

/** Above this many changed values of one card they are not tried one by one, and whole parts are listed. */
const TRIED = 200

/**
 * The rows of one trigger, step or settings, each side read by its own view. `before` or `after` is undefined for what is
 * added or removed.
 */
function compare([old, view]: [View, View], before: unknown, after: unknown, at: Path, read: (item: unknown) => string): Row[] {
  const both = before !== undefined && after !== undefined
  const [a, b] = [lines(old, before), lines(view, after)]
  const keys = [...new Set([...b, ...a].map((line) => line.key))]
  const rows = keys.flatMap<Row>((key) => {
    const [was, now] = [a.find((line) => line.key === key), b.find((line) => line.key === key)]
    if (both ? seen(was) === seen(now) : (now ?? was)!.quiet) return []
    return [{ label: (now ?? was)!.label, ...(was && { before: was.parts }), ...(now && { after: now.parts }) }]
  })
  // A value that is there on one side has to show on that side.
  const sides = [[old, before], [view, after]].map(([how, doc]) => ({ how: how as View, doc, text: doc === undefined ? null : said(how as View, doc) }))
  const hidden = ({ how, doc, text }: typeof sides[number], path: Path, mine: unknown, other: unknown) =>
    doc !== undefined && mine !== undefined && (text === null || said(how, put(doc, path, other)) === text)
  // Without a second side there is nothing to compare: the ids are inner names and the version of the format is one.
  const all = leaves(both ? before : before ?? {}, both ? after : after ?? {}).filter((leaf) => both || !['id', 'schema'].includes(leaf.path[leaf.path.length - 1]))
    .filter((leaf) => both || !(typeof (leaf.after ?? leaf.before) === 'object' && canon(leaf.after ?? leaf.before).length === 2))
  const swapped = (leaf: typeof all[number]) => both && plain(leaf.before) && plain(leaf.after) && alike(leaf.before as unknown[], leaf.after as unknown[], read)
  const part = (side: unknown, key: string) => object(side) ? side[key] : side
  let unseen = all.length > TRIED
    ? [...new Set(all.map((leaf) => leaf.path[0]))].map((key) => ({ path: [key], before: part(before, key), after: part(after, key) }))
    : all.filter((leaf) => hidden(sides[0], leaf.path, leaf.before, leaf.after) || hidden(sides[1], leaf.path, leaf.after, leaf.before) || swapped(leaf))
  // Rows that differ only by the names of other steps say nothing about what changed here.
  if (both && !unseen.length && (!rows.length || said(view, before) === said(view, after))) unseen = all
  return [...rows, ...unseen.map((leaf) => ({ label: pointer([...at, ...leaf.path]), before: rawPart(leaf.before), after: rawPart(leaf.after), raw: true }))]
}

/** A weight that changed under an unchanged percentage has to be said by itself. */
function reweighed(before: unknown, after: unknown): boolean {
  const [a, b] = [before, after].map((node) => list<Obj | null>((node as Obj | undefined)?.variants).map((item) => Number(item?.weight)))
  if (!a.length || !b.length) return false
  const [p, q] = [percentages(a), percentages(b)]
  return a.some((weight, at) => at < b.length && weight !== b[at] && p[at] === q[at])
}

/** A name that more than one id goes by gets the id beside it. */
function shared(named: [id: string, name: string][]): Set<string> {
  const first = new Map<string, string>()
  return new Set(named.filter(([id, name]) => first.has(name) ? first.get(name) !== id : (first.set(name, id), false)).map(([, name]) => name))
}

/** `draft` is the flow as stored: the steps that did not change are only there, and lines lead to them. */
export function reviewModel(review: FlowReview, draft: FlowSpec, d: Describe, t: ReviewWords, products: { key: string; name: string }[] = []): ReviewModel {
  // Each side has its own steps, so that a line of the live version never reads with a text of the draft.
  const nodesOf = (side: 'before' | 'after') => {
    const nodes: Record<string, unknown> = { ...draft.nodes }
    for (const step of review.steps) if (step[side]) nodes[step.id] = step[side]; else delete nodes[step.id]
    return nodes
  }
  const [live, next] = [nodesOf('before'), nodesOf('after')]
  const nodes: Record<string, unknown> = { ...live, ...next }
  const linkNames = (side: Record<string, unknown>) => {
    try { return new Map(linkButtons({ nodes: side } as unknown as FlowSpec).map(({ key, title }) => [LINK + key, title || '\u2026'])) } catch { return new Map<string, string>() }
  }
  const operand = (value: unknown): string => Array.isArray(value) ? value.map(operand).join(', ')
    : typeof value === 'string' ? t.quoted(value) : value === true ? t.yes : value === false ? t.no : JSON.stringify(value)
  /** The short sentence only where the runtime (render.py) reads the question that way, else field, operator and operand. */
  const question = (when: Predicate, links: Map<string, string>): string => {
    const { field, op, value } = when
    const yesNo = op === 'is_true' || op === 'is_false'
    const link = field.startsWith(LINK) ? links.get(field) ?? '\u2026' : undefined
    const special = field === 'contact.tags' ? t.askTags : field === 'contact.optin' ? t.askOptin : field === 'contact.is_follower' ? t.askFollower
      : field === 'account.is_open' ? t.askOpen : link !== undefined ? t.askLink : field.startsWith(PAYMENT) ? t.askPaid : asksBooking(field) ? t.askBooked : null
    if (field === 'contact.optin' && op === 'eq' && value === 'out') return t.refused
    const short = field === 'contact.tags' ? op === 'contains' && (value === undefined || typeof value === 'string')
      : field === 'contact.optin' ? op === 'eq' && value === 'in' : yesNo
    if (special === null || short) {
      const [what, how, which] = d.predicate(when)
      return [what, how, link ?? which].filter(Boolean).join(' ')
    }
    const name = link ?? (field.startsWith(PAYMENT) ? products.find((one) => PAYMENT + one.key === field)?.name ?? field.slice(PAYMENT.length)
      : asksBooking(field) ? d.service(serviceIn(field)) : undefined)
    const [, how, word] = d.predicate({ field: 'field.', op, value: 'x' })
    const exists = op === 'exists'
    return `${special}${name ? ` (${name})` : ''}: ${how || word}${yesNo || exists ? '' : ` ${value === undefined ? '\u2026' : operand(value)}`}`
  }
  /** As `d.step` names it, but a condition asks in the words of its rows. */
  const titleOf = (id: string, node: unknown, links: Map<string, string>): string => {
    try {
      const step = node as FlowNodeSpec
      if (step.type !== 'condition') return d.step(step)
      const line = d.plain(step.branches.map((branch) => question(branch.when, links)).join(', '))
      return line ? `${d.kind(step)}: ${line.length > 44 ? `${line.slice(0, 43).trimEnd()}\u2026` : line}` : d.kind(step)
    } catch { return id }
  }
  const titled = [live, next].map((side) => {
    const links = linkNames(side)
    return { side, links, titles: Object.entries(side).map(([id, node]) => [id, titleOf(id, node, links)] as [string, string]) }
  })
  const twins = shared(titled.flatMap((one) => one.titles))
  const text = (value: unknown): Part[] => pieces(String(value)).map((piece) => 'text' in piece ? piece.text : { name: d.variable(piece.path) })
  const flag = (value: unknown) => value === true ? t.yes : value === false ? t.no : JSON.stringify(value)
  const chips = (value: unknown, empty: string): Part[] => list(value).length ? list(value).map((item) => ({ chip: String(item) })) : [empty]

  /** Collects lines; a field that is not there gives none. */
  const sheet = () => {
    const out: Line[] = []
    const add = (key: string, label: string, parts: Part[] | string, quiet?: boolean) => { out.push({ key, label, parts: typeof parts === 'string' ? [parts] : parts, ...(quiet && { quiet }) }) }
    const has = (key: string, label: string, value: unknown, show: (value: never) => Part[] | string) => { if (value !== undefined && value !== null) add(key, label, show(value as never)) }
    return { out, add, has }
  }

  const trigger: View = (value) => {
    const item = value as Trigger
    const match = (item.match ?? {}) as Obj
    const { out, add, has } = sheet()
    add('type', t.startsWhen, d.trigger(item).name, true)
    for (const group of [...WORD_GROUPS, 'exclude', 'not_contains'] as const) has(group, t[group], match[group], (words) => chips(words, t.none))
    if (['comment_keyword', 'live_comment', 'dm_keyword'].includes(item.type) && WORD_GROUPS.every((group) => !list(match[group]).length)) add('any', t.whole_word, t.anyText)
    has('media', t.posts, match.media_ids, (ids) => chips(ids, t.anyPost))
    has('next', t.nextPost, match.next_media, flag)
    has('once', t.once, match.first_comment_per_user_per_post, flag)
    has('again', t.again, match.cooldown_s, (seconds) => seconds === 0 ? t.everyTime : t.after(d.duration(seconds)))
    has('ref', t.ref, match.ref, (labels) => chips(labels, t.none))
    has('ads', t.adIds, match.ad_ids, (ids) => chips(ids, t.none))
    has('payload', t.payload, match.payload, (code: string) => code)
    has('name', t.eventName, match.name, (name: string) => name)
    has('tag', t.tag, match.tag, (key: string) => d.tag(key))
    has('field', t.field, match.field, (key: string) => d.field(key))
    return out
  }

  /* ---- what depends on the steps of one side: the names its lines lead to ---- */
  const sideOf = ({ side, links, titles }: typeof titled[number]) => {
    const names = new Map(titles.map(([id, title]) => {
      const type = (side[id] as Obj | null)?.type
      return [id, type === 'start' ? t.beginning : type !== 'end' && twins.has(title) ? `${title} (${id})` : title]
    }))
    return { names, links, target: (id: unknown) => typeof id !== 'string' || !id ? t.stops : names.get(id) ?? t.noStep(id) }
  }
  const [liveSide, nextSide] = titled.map(sideOf)

  const step = ({ target, links }: typeof liveSide, weigh: boolean): View => (value) => {
    const node = value as Obj
    const way = (id: unknown) => `→ ${target(id)}`
    const { out, add, has } = sheet()
    add('kind', t.step, d.kind(node as FlowNodeSpec), true)
    const link = (key: string, label: string) => has(key, label, node[key], (id) => [way(id)])
    const words = (key: string, label: string) => has(key, label, node[key], text)
    const button = (item: Obj): Part[] => {
      const goes: Part[] = item.type === 'postback' ? [target(item.next)] : item.type !== 'url' ? [] : [
        ...(item.product !== undefined ? [t.payment(products.find((one) => one.key === item.product)?.name ?? String(item.product))] : []),
        ...(item.url !== undefined ? [{ url: String(item.url) }] : [])]
      return [`${String(item.title ?? '')} → `, ...goes]
    }
    switch (node.type) {
      case 'start': case 'action': case 'delay': {
        list<Obj>(node.actions).forEach((action, at) => {
          add(`do${at}`, t.does(at + 1), d.action(action as never))
          if (action.type !== 'http_request') return
          add(`url${at}`, t.address, [`${String(action.method)} `, { url: String(action.url) }])
          has(`body${at}`, t.data, action.body, (body) => JSON.stringify(body, null, 1))
          has(`map${at}`, t.saves, action.response_map, (map) => JSON.stringify(map))
        })
        // With the year: a date long past or far ahead must not read like next week.
        if (node.type === 'delay') add('wait', t.pause, Number.isNaN(Date.parse(String(node.until))) ? d.wait(node as never) : t.date(Date.parse(String(node.until))))
        link('next', t.next)
        break
      }
      case 'message': {
        has('delivery', t.delivery, node.delivery, (how) => how === 'auto' ? t.auto : how === 'comment_reply' ? d.kind(node as FlowNodeSpec) : String(how))
        has('channel', t.channel, node.channel, (name: string) => name === 'instagram' ? 'Instagram' : name)
        has('when', t.onlyFrom, (node.when as Obj | undefined)?.source, (source) => source === 'comment' ? t.comment : source === 'dm' ? t.dm : String(source))
        for (const block of list<Obj>(node.blocks)) {
          if (block.type === 'text') {
            add('text', t.text, text(block.text))
            list(block.variants).forEach((variant, at) => add(`variant${at}`, t.wording(at + 2), text(variant)))
          }
          if (block.type === 'image') add('image', t.image, [{ url: String(block.url) }])
          if (block.type === 'buttons') list<Obj>(block.buttons).forEach((item, at) => add(`button${at}`, t.button(at + 1), button(item)))
          if (block.type === 'quick_replies') list<Obj>(block.replies).forEach((item, at) => add(`reply${at}`, t.reply(at + 1), `${String(item.title)} → ${target(item.next)}`))
          if (block.type === 'cards') list<Obj>(block.cards).forEach((card, at) => {
            add(`card${at}`, t.card(at + 1), text(card.title))
            has(`sub${at}`, t.cardText(at + 1), card.subtitle, text)
            has(`pic${at}`, t.cardImage(at + 1), card.image_url, (url) => [{ url: String(url) }])
            list<Obj>(card.buttons).forEach((item, n) => add(`card${at}.${n}`, t.cardButton(at + 1, n + 1), button(item)))
          })
        }
        link('next', t.next)
        break
      }
      case 'question':
        words('text', t.question)
        has('save', t.saveTo, node.save_to, (path: string) => d.saveTo(path))
        has('format', t.format, node.format, (format: string) => format === 'text' ? t.text_ : format === 'email' || format === 'phone' || format === 'number' ? t[format] : String(format))
        words('retry_text', t.retry)
        has('retries', t.retries, node.max_retries, (count) => String(count))
        has('timeout', t.timeout, node.timeout_s, (seconds) => d.duration(seconds))
        link('next', t.next)
        link('else', t.noAnswer)
        break
      case 'condition':
        list<Obj>(node.branches).forEach((branch, at) => add(`if${at}`, t.if_(at + 1), `${question(branch.when as Predicate, links)} → ${target(branch.next)}`))
        link('else', t.otherwise)
        break
      case 'randomizer': {
        const ways = list<Obj>(node.variants)
        const weights = ways.map((item) => Number(item.weight))
        const shares = percentages(weights)
        const total = weights.reduce((sum, weight) => sum + weight, 0)
        ways.forEach((item, at) => {
          const weight = weights[at]
          // Rounding must not hide a branch that runs, nor make another one the only one.
          const share = weight > 0 && weight * 100 < total ? t.under1 : weight < total && shares[at] === 100 ? t.over99 : `${shares[at]}%`
          const exact = weight * 100 % total === 0
          add(`way${at}`, t.way(at + 1), `${share}${weigh || !exact ? ` (${t.weight(weight, total)})` : ''} → ${target(item.next)}`)
        })
        break
      }
      case 'goto': link('target', t.goto); break
      case 'ai_answer':
        words('instructions', t.ai)
        has('from', t.question_from, node.save_question_from, (from) => from === 'last_message' ? t.lastMessage : String(from))
        for (const exit of ['answered', 'unsure', 'failed'] as const) link(exit, t[exit])
        break
      case 'booking':
        has('manage', t.manage, node.manage, flag)
        has('service', t.service, node.service, (key: string) => d.service(key))
        for (const key of ['day_text', 'time_text', 'confirmed_text', 'pending_text', 'manage_text', 'cancelled_text', 'none_text'] as const) words(key, t[key])
        has('timeout_s', t.timeout, node.timeout_s, (seconds) => d.duration(seconds))
        link('booked', t.booked)
        link('none', t.noTimes)
        link('timeout', t.silent)
        break
    }
    return out
  }

  const settings = ({ target }: typeof liveSide): View => (value) => {
    const doc = value as Obj
    const { out, add, has } = sheet()
    has('name', t.name, doc.name, (name: string) => name)
    has('entry', t.entry, doc.entry, (id) => [target(id)])
    for (const [key, item] of Object.entries((doc.variables ?? {}) as Obj)) add(`variable.${key}`, t.variable(key), JSON.stringify(item))
    return out
  }
  const read = (item: unknown) => d.plain(String(item))

  /* ---- triggers, paired by their ids ---- */
  const keyed = (items: Trigger[]) => new Map(list<Trigger>(items).filter(object).map((item, at, all) => [all.findIndex((other) => other.id === item.id) === at ? String(item.id) : `${item.id}#${at}`, item]))
  const [was, now] = [keyed(review.triggers.before), keyed(review.triggers.after)]
  const ids = [...new Set([...now.keys(), ...was.keys()])]
  // Each side names its triggers as it has them: a changed type must not rename the live one.
  const called = [was, now].map((side) => [...side].map(([id, item]): [string, string] => {
    try { return [id, d.trigger(item).name] } catch { return [id, id] }
  }))
  const same = shared(called.flat())
  const [wasTitles, nowTitles] = called.map((side) => new Map(side.map(([id, name]) => [id, same.has(name) ? `${name} (${id})` : name])))
  const triggers = ids.flatMap<Card>((id) => {
    const [before, after] = [was.get(id), now.get(id)]
    if (before && after && canon(before) === canon(after)) return []
    const rows = compare([trigger, trigger], before, after, ['triggers', id], read)
    return [{ id, change: !before ? 'added' : !after ? 'removed' : 'changed', title: (after ? nowTitles : wasTitles).get(id)!, rows }]
  })

  /* ---- steps, in the order of the conversation; `ui` is only the place of a card ---- */
  const order: string[] = []
  const queue = [String((review.settings.after as Obj).entry)]
  for (let at = 0; at < queue.length; at++) {
    const id = queue[at]
    if (order.includes(id) || !object(nodes[id])) continue
    order.push(id)
    try { queue.push(...linksOf(nodes[id] as FlowNodeSpec).map((found) => found.target)) } catch { /* shown, but it leads nowhere */ }
  }
  const place = (id: string) => (nodes[id] as Obj | null)?.type === 'end' ? order.length + 1 : order.includes(id) ? order.indexOf(id) : order.length
  const drawn = (node: unknown) => { if (node === null || node === undefined) return undefined; if (!object(node)) return node; const { ui: _, ...rest } = node; return rest }
  const steps = [...review.steps].sort((a, b) => place(a.id) - place(b.id)).map<Card>((item) => ({
    id: item.id, change: item.change, title: (item.after ? nextSide : liveSide).names.get(item.id) ?? item.id,
    rows: (([before, after]) => {
      const weigh = reweighed(before, after)
      return compare([step(liveSide, weigh), step(nextSide, weigh)], before, after, ['nodes', item.id], read)
    })([drawn(item.before), drawn(item.after)]),
  }))

  /* ---- everything else ---- */
  const rest = compare([settings(liveSide), settings(nextSide)], review.settings.before ?? undefined, review.settings.after, [], read)
  // The first trigger that fits is taken, so whatever comes, goes or moves is shown inside the whole order.
  const listed = (titles: Map<string, string>): Part[] | undefined => titles.size ? [[...titles.values()].join(', ')] : undefined
  if (Math.max(was.size, now.size) > 1 && canon([...was.keys()]) !== canon([...now.keys()])) rest.push({ label: t.triggerOrder, before: listed(wasTitles), after: listed(nowTitles) })

  const actions = review.steps.flatMap((item) => {
    const old = list((item.before as Obj | null)?.actions).map(canon)
    // Each old action accounts for one new one: a second copy of it is an action of its own.
    const fresh = list((item.after as Obj | null)?.actions).filter((action) => { const at = old.indexOf(canon(action)); if (at >= 0) old.splice(at, 1); return at < 0 })
    return fresh.map((action) => {
      try { return d.action(action as never) } catch { return JSON.stringify(action) }
    })
  })
  return { triggers, steps, settings: rest, actions: [...new Set(actions)] }
}
