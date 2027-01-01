/** Code words: the list, and the way to the three views of one word. */
import { useState } from 'react'
import { MessageSquareQuote, Plus, Search } from 'lucide-react'
import { messages, plural, useCommon, useFormat, useMessages } from '../../i18n'
import { useErrorText, useResource } from '../../lib/data'
import { useRole } from '../../lib/role'
import { go, href, useRoute } from '../../lib/router'
import type { WordSpec, WordSummary } from '../../types'
import { Badge, Button, Dialog, Empty, Field, Input, Notice, PageHead, Segmented, Skeleton, Switch } from '../../ui'
import { dropKeptDraft, hasKeptDraft, keptDrafts } from '../../ui/hooks'
import { Editor } from './editor'
import { filterWords, fold, KEY_PATTERN, matchesFilter, ownerOf, proposeKey, shortLink, type Filter } from './model'
import { loadWords, M as PARTS, SwitchUnknown, useSwitch, useSwitchState } from './parts'
import { Review } from './review'
import { WordPage } from './word'
import '../../ui/compose.css'
import '../../ui/message.css'
import './words.css'

const M = messages({
  en: {
    title: 'Code words', hint: 'A person writes such a word in a comment under your reel, and gets a message in Direct with a button, then the material.',
    add: 'New word', search: 'Search by word or text', filters: 'Which words to show', all: 'All', on: 'On', off: 'Off', waiting: 'Waiting for review',
    colWord: 'Code word', colLink: 'First link', colWrote: 'Wrote it', colGot: 'Received it', colOn: 'On', wrote: (_: number) => 'wrote it', got: (_: number) => 'received it', unpublished: 'Not published yet', showAll: 'Show all words', noLink: 'No link yet', unsaved: 'Unsaved changes',
    open: (word: string) => `Open the code word “${word}”`, nothing: 'Nothing found', nothingText: 'Change the search or choose another filter.',
    emptyTitle: 'No code words yet', emptyText: 'A code word is a word a person writes under your reel to get your material in Direct. A flow can start with a word too.',
    begun: (word: string) => `You did not finish the word “${word}”. The text is still here while this tab is open.`, goOn: 'Continue',
    newTitle: 'New code word', word: 'Code word', wordHint: 'What a person writes in the comment. You can add other spellings next.', wordPlaceholder: 'guide',
    wordShort: 'A word needs at least two letters or digits.', wordTaken: (key: string) => `This word already belongs to the code word “${key}”.`,
    key: 'Name in the address', keyHint: 'Latin letters, digits and dashes. People do not see it.', keyWrong: 'From 2 to 32 latin lowercase letters, digits or dashes.', keyTaken: 'Another word has this name.', next: 'Continue',
  },
  ru: {
    title: 'Кодовые слова', hint: 'Человек пишет такое слово в комментарии под вашим рилсом и получает в директ сообщение с кнопкой, а потом материал.',
    add: 'Новое слово', search: 'Поиск по слову или тексту', filters: 'Какие слова показать', all: 'Все', on: 'Включены', off: 'Выключены', waiting: 'Ждут проверки',
    colWord: 'Кодовое слово', colLink: 'Первая ссылка', colWrote: 'Написали', colGot: 'Получили', colOn: 'Вкл.', wrote: (n: number) => plural(n, 'написал', 'написали', 'написали'), got: (n: number) => plural(n, 'получил', 'получили', 'получили'), unpublished: 'Ещё не опубликовано', showAll: 'Показать все слова', noLink: 'Ссылки пока нет', unsaved: 'Не сохранено',
    open: (word: string) => `Открыть слово «${word}»`, nothing: 'Ничего не найдено', nothingText: 'Измените запрос или выберите другой фильтр.',
    emptyTitle: 'Кодовых слов пока нет', emptyText: 'Кодовое слово человек пишет под вашим рилсом, чтобы получить материал в директ. Начинаться со слова может и сценарий.',
    begun: (word: string) => `Вы не дописали слово «${word}». Текст сохранится, пока открыта эта вкладка.`, goOn: 'Продолжить',
    newTitle: 'Новое кодовое слово', word: 'Кодовое слово', wordHint: 'То, что человек напишет в комментарии. Другие написания вы добавите на следующем шаге.', wordPlaceholder: 'гайд',
    wordShort: 'В слове должно быть хотя бы две буквы или цифры.', wordTaken: (key: string) => `Это слово уже занято кодовым словом «${key}».`,
    key: 'Имя в адресе', keyHint: 'Латинские буквы, цифры и дефис. Люди его не видят.', keyWrong: 'От 2 до 32 строчных латинских букв, цифр или дефисов.', keyTaken: 'Такое имя уже есть у другого слова.', next: 'Продолжить',
  },
})

export default function WordsPage() {
  const { path: [, key, view, word] } = useRoute()
  const { canEdit } = useRole()
  if (!key) return <List />
  if (view === 'new' && canEdit) return <Editor key={`new:${key}`} id={key} newWord={word ?? key} />
  if (view === 'edit' && canEdit) return <Editor key={key} id={key} />
  return view === 'review' ? <Review key={key} id={key} /> : <WordPage key={key} id={key} />
}

function List() {
  const t = useMessages(M)
  const common = useCommon()
  const errorText = useErrorText()
  const { canEdit } = useRole()
  const list = useResource('words', loadWords)
  const stateOf = useSwitchState()
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState<Filter>('all')
  const [naming, setNaming] = useState(false)
  // A switch may have ended after the list was asked for: the filters count by what it found.
  const all = (list.data ?? []).map((item) => {
    const { active, unknown } = stateOf(item)
    return item.live && !unknown ? { ...item, active } : item
  })
  const [, setForgotten] = useState(0)
  // A new word that was never saved is in no list of the server, only in this tab.
  const begun = !canEdit || !list.data ? [] : keptDrafts<{ spec: WordSpec; revision: string | null; live: string | null }>('word:')
    .filter(([key, { revision, live }]) => revision === null && live === null && !all.some((item) => item.key === key))
  const forget = (key: string) => { dropKeptDraft(`word:${key}`); setForgotten((now) => now + 1) }
  const shown = filterWords(all, query, filter)
  const waiting = all.filter((item) => matchesFilter(item, 'waiting')).length
  const filters: Filter[] = waiting ? ['waiting', 'all', 'on', 'off'] : ['all', 'on', 'off', 'waiting']
  const add = <Button variant="primary" icon={Plus} onClick={() => setNaming(true)}>{t.add}</Button>
  return (
    <div className="page words">
      <PageHead title={t.title} hint={t.hint}>{canEdit && !!all.length && add}</PageHead>
      {list.error !== undefined && <Notice tone="danger" action={<Button size="s" onClick={list.reload}>{common.retry}</Button>}>{errorText(list.error)}</Notice>}
      {begun.map(([key, { spec }]) => {
        const word = Array.isArray(spec.aliases) && spec.aliases.length ? String(spec.aliases[0]) : key
        return <div key={key} className="words-begun"><Notice action={<span className="words-begun__do"><Button size="s" onClick={() => go('words', key, 'new', word)}>{t.goOn}</Button><Button size="s" variant="ghost" onClick={() => forget(key)}>{common.delete}</Button></span>}>{t.begun(word)}</Notice></div>
      })}
      {!list.data ? list.error === undefined && <div className="panel word-list" aria-busy>{[0, 1, 2, 3, 4].map((row) => <div className="word-row" key={row}><Skeleton height={38} /></div>)}</div>
        : !all.length ? <div className="panel"><Empty icon={MessageSquareQuote} title={t.emptyTitle} text={t.emptyText}>{canEdit && add}</Empty></div>
          : <>
            <div className="words-tools">
              <div className="words-tools__search"><Input icon={Search} type="search" value={query} placeholder={t.search} aria-label={t.search} onChange={(event) => setQuery(event.target.value)} /></div>
              <Segmented label={t.filters} value={filter} onChange={setFilter} options={filters.map((id) => ({ value: id,
                label: <>{t[id]}{id === 'waiting' && <span className="words-count" data-some={waiting > 0 || undefined}>{waiting}</span>}</> }))} />
            </div>
            {!shown.length ? <div className="panel"><Empty icon={Search} title={t.nothing} text={t.nothingText}><Button size="s" onClick={() => { setQuery(''); setFilter('all') }}>{t.showAll}</Button></Empty></div> : (
              <ul className="panel word-list" data-read={!canEdit || undefined}>
                <li className="word-row word-row--head" aria-hidden><span>{t.colWord}</span><span>{t.colLink}</span><span className="word-row__count">{t.colWrote}</span><span className="word-row__count">{t.colGot}</span><span className="word-row__switch">{t.colOn}</span></li>
                {shown.map((item) => <Row key={item.key} item={item} />)}
              </ul>)}
          </>}
      {naming && <NewWord items={all} onClose={() => setNaming(false)} />}
    </div>
  )
}

export function Row({ item }: { item: WordSummary & { asked?: number } }) {
  const t = useMessages(M)
  const parts = useMessages(PARTS)
  const format = useFormat()
  const { canEdit } = useRole()
  const toggle = useSwitch()
  const [word = item.key, ...others] = item.words
  const agent = item.draft?.agent
  const { active, unknown, busy } = toggle.stateOf(item)
  return (
    <li className="word-row" data-off={(item.live && !active && !unknown) || undefined}>
      <a className="word-row__link" href={href('words', item.key, ...(agent ? ['review'] : []))} aria-label={t.open(word)} />
      <div className="word-row__name">
        <div className="word-row__word"><b className="truncate">{word}</b>
          {agent ? <Badge tone="warn"><span className="truncate">{parts.preparedBy(agent.name)}</span></Badge>
            : item.draft && <Badge>{item.live ? parts.unpublished : t.unpublished}</Badge>}
          {canEdit && hasKeptDraft(`word:${item.key}`) && <Badge tone="warn">{t.unsaved}</Badge>}
        </div>
        {others.length > 0 && <span className="truncate">{others.join(', ')}</span>}
      </div>
      <span className="word-row__url">{item.links.length ? <><span className="truncate">{shortLink(item.links[0])}</span>{item.links.length > 1 && <span>+{item.links.length - 1}</span>}</> : <span>{t.noLink}</span>}</span>
      <span className="word-row__numbers">{item.live && <>
        <span className="word-row__count"><b>{format.number(item.results.started)}</b> <small>{t.wrote(item.results.started)}</small></span>
        <span className="word-row__count"><b>{format.number(item.results.delivered)}</b> <small>{t.got(item.results.delivered)}</small></span>
      </>}</span>
      <span className="word-row__switch">
        {item.live && !unknown && (canEdit
          ? <Switch checked={active} disabled={busy} label={<span className="sr-only">{parts.switchLabel(word)}</span>} onChange={(next) => void toggle(item.key, word, next)} />
          : <Badge tone={active ? 'ok' : undefined}>{active ? parts.on : parts.off}</Badge>)}
      </span>
      {item.live && unknown && <SwitchUnknown busy={busy} onCheck={() => void toggle.check(item.key)} />}
    </li>
  )
}

function NewWord({ items, onClose }: { items: WordSummary[]; onClose: () => void }) {
  const t = useMessages(M)
  const common = useCommon()
  const [word, setWord] = useState('')
  const [typed, setTyped] = useState<string | null>(null)
  const [tried, setTried] = useState(false)
  const taken = new Set(items.map((item) => item.key))
  const clean = word.trim()
  const key = typed ?? (clean ? proposeKey(clean, taken) : '')
  const owner = ownerOf(clean, items)
  const wordError = owner ? t.wordTaken(owner.key) : fold(clean).replaceAll(' ', '').length < 2 ? t.wordShort : null
  const keyError = !KEY_PATTERN.test(key) ? t.keyWrong : taken.has(key) ? t.keyTaken : null
  const submit = () => {
    setTried(true)
    if (!wordError && !keyError) go('words', key, 'new', clean)
  }
  return (
    <Dialog open onClose={onClose} title={t.newTitle}
      footer={<><Button variant="ghost" onClick={onClose}>{common.cancel}</Button><Button variant="primary" type="submit" form="new-word" disabled={!clean}>{t.next}</Button></>}>
      <form id="new-word" className="words-new" onSubmit={(event) => { event.preventDefault(); if (clean) submit() }}>
        <Field label={t.word} hint={t.wordHint} error={owner || tried ? wordError : null}>
          {(props) => <Input {...props} autoFocus maxLength={60} autoCapitalize="none" value={word} placeholder={t.wordPlaceholder} onChange={(event) => setWord(event.target.value)} />}
        </Field>
        <Field label={t.key} hint={t.keyHint} error={key && (typed !== null || tried) ? keyError : null}>
          {(props) => <Input {...props} maxLength={32} autoCapitalize="none" spellCheck={false} value={key} onChange={(event) => setTyped(event.target.value)} />}
        </Field>
      </form>
    </Dialog>
  )
}
