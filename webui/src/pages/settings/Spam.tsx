/** Spam under posts: the stop words, what the bot does with a match, and what it has found. */
import { useState } from 'react'
import { callPage, call, request } from '../../client'
import { messages, plural, useCommon, useFormat, useMessages } from '../../i18n'
import { useErrorText, useResource } from '../../lib/data'
import { useRole } from '../../lib/role'
import { href } from '../../lib/router'
import { Badge, Button, Field, Notice, Segmented, Skeleton, Switch, Textarea, useFeedback } from '../../ui'
import { useKeptDraft, usePolling } from '../../ui/hooks'
import './spam.css'

const M = messages({
  en: {
    mode: 'What to do with spam', off: 'Leave comments alone', offText: 'The bot does not look for spam.',
    dry: 'Only show me', dryText: 'The bot hides nothing and shows below what it would hide. Start with this and check that it finds only spam.',
    on: 'Hide at once', onText: 'The bot hides spam by itself, new comments and those of the last three days. It never deletes a comment, and you can bring each one back. Comments that already wait below stay visible until you decide.',
    words: 'Stop words', wordsHint: 'Write every word or phrase on its own line. The bot looks for whole words. Capital letters, punctuation and symbols do not count, so “18+” is the same as “18”.',
    wordsExample: 'casino\neasy money', links: 'Links and invitations to other messengers count as spam too',
    linksHint: 'For example shop.com, t.me/shop or “telegram @shop”. When somebody only mentions a friend with @, the comment stays.',
    never: 'The bot does not touch comments with your code words and comments that start a flow.',
    nothingSet: 'There are no stop words yet, so the bot will not find anything. Add a word or switch on links.',
    short: (word: string) => `“${word}” is too short. A stop word needs at least two letters or digits.`,
    long: (word: string) => `“${word}…” is too long. A stop word can have up to 60 characters.`,
    many: (n: number) => `There are ${n} stop words, and 200 is the most. Delete some of them.`,
    found: 'Found comments', filter: 'Which comments to show', waiting: 'To decide', hidden: 'Hidden', failed: 'Not hidden', all: 'All',
    none: 'There is nothing here.', noneYet: 'The bot has not found any spam yet.',
    word: (word: string) => `Stop word: ${word}`, link: 'Link or invitation', hide: 'Hide', restore: 'Bring back', ignore: 'Not spam', more: 'Show more',
    would_hide: 'Visible', toHide: 'Waiting to be hidden', toRestore: 'Waiting to come back', isHidden: 'Hidden', isFailed: 'Not hidden', restored: 'Brought back', ignored: 'Not spam',
    failedText: (n: number) => `Instagram did not hide ${n === 1 ? '1 comment' : `${n} comments`}. The comment may be deleted already, or the bot is not allowed to manage comments.`,
    restoreFailed: 'Instagram did not bring this comment back. Try again or show it in the app.', someone: 'Unknown person',
    noWords: 'There are none yet.', linksShort: 'Links and invitations', linksOn: 'Count as spam', linksOff: 'Do not count as spam',
  },
  ru: {
    mode: 'Что делать со спамом', off: 'Не трогать комментарии', offText: 'Бот не ищет спам.',
    dry: 'Только показывать мне', dryText: 'Бот ничего не скрывает и показывает ниже, что он бы скрыл. Начните с этого и проверьте, что он находит только спам.',
    on: 'Сразу скрывать', onText: 'Бот сам скрывает спам среди новых комментариев и комментариев за последние три дня. Он никогда их не удаляет, и любой можно вернуть. Те, что уже ждут ниже, останутся видны, пока вы не решите.',
    words: 'Стоп-слова', wordsHint: 'Пишите каждое слово или фразу с новой строки. Бот ищет слово целиком. Большие буквы, знаки и символы не учитываются, поэтому «18+» для него то же самое, что «18».',
    wordsExample: 'казино\nлёгкие деньги', links: 'Ссылки и приглашения в другие мессенджеры тоже считать спамом',
    linksHint: 'Например, shop.ru, t.me/shop или «телеграм @shop». Если человек просто отметил друга через @, комментарий останется.',
    never: 'Бот не трогает комментарии с вашими кодовыми словами и комментарии, которые запускают сценарий.',
    nothingSet: 'Стоп-слов пока нет, поэтому бот ничего не найдёт. Добавьте слово или включите ссылки.',
    short: (word: string) => `«${word}» – это слишком коротко. В стоп-слове должно быть хотя бы две буквы или цифры.`,
    long: (word: string) => `«${word}…» – это слишком длинно. В стоп-слове может быть до 60 символов.`,
    many: (n: number) => `Сейчас стоп-слов ${n}, а можно не больше 200. Удалите лишние.`,
    found: 'Найденные комментарии', filter: 'Какие комментарии показать', waiting: 'Ждут решения', hidden: 'Скрытые', failed: 'Не скрылись', all: 'Все',
    none: 'Здесь пусто.', noneYet: 'Бот пока не нашёл спама.',
    word: (word: string) => `Стоп-слово: ${word}`, link: 'Ссылка или приглашение', hide: 'Скрыть', restore: 'Вернуть', ignore: 'Не спам', more: 'Показать ещё',
    would_hide: 'Виден всем', toHide: 'Скоро скроется', toRestore: 'Скоро вернётся', isHidden: 'Скрыт', isFailed: 'Не скрылся', restored: 'Возвращён', ignored: 'Не спам',
    failedText: (n: number) => `Instagram не скрыл ${n} ${plural(n, 'комментарий', 'комментария', 'комментариев')}. Возможно, комментарий уже удалили или у бота нет разрешения управлять комментариями.`,
    restoreFailed: 'Instagram не вернул этот комментарий. Попробуйте ещё раз или верните его в приложении.', someone: 'Неизвестный человек',
    noWords: 'Их пока нет.', linksShort: 'Ссылки и приглашения', linksOn: 'Считаются спамом', linksOff: 'Спамом не считаются',
  },
})

const MODES = ['off', 'dry', 'on'] as const
type State = 'would_hide' | 'queued' | 'hidden' | 'failed' | 'restored' | 'ignored'
type Action = 'hide' | 'restore' | 'ignore'
interface Settings { mode: (typeof MODES)[number]; words: string[]; links: boolean }
interface Moderation extends Settings { counts: Record<State, number> }
interface Found {
  comment_id: string; contact: { id: string | null; username: string | null; first_name: string | null }
  text: string; reason: 'word' | 'link'; word: string | null; state: State
  waiting_for: 'hide' | 'restore' | null; restore_failed: boolean; created_at: number
}
interface Draft { mode: Settings['mode']; words: string; links: boolean }

const PAGE = 20
const toDraft = ({ mode, words, links }: Settings): Draft => ({ mode, words: words.join('\n'), links })
const listed = (text: string) => text.split(/[\n,;]/).map((word) => word.trim().replace(/\s+/g, ' ')).filter(Boolean)

export function Spam() {
  const common = useCommon()
  const errorText = useErrorText()
  const { canEdit } = useRole()
  const settings = useResource('moderation', (signal) => call<Moderation>('/moderation', { signal }))
  if (!settings.data) return settings.error === undefined ? <Skeleton height={320} />
    : <Notice tone="danger" action={<Button size="s" onClick={settings.reload}>{common.retry}</Button>}>{errorText(settings.error)}</Notice>
  return <>
    {canEdit ? <Rules saved={settings.data} onSaved={settings.setData} /> : <Reading {...settings.data} />}
    <FoundList settings={settings.data} reload={settings.reload} />
  </>
}

/** The same rules as text, for a key that may not change them. */
function Reading({ mode, words, links }: Settings) {
  const t = useMessages(M)
  return <>
    <dl className="facts">
      <dt>{t.mode}</dt><dd>{t[mode]}</dd>
      <dt>{t.words}</dt><dd>{words.join(', ') || t.noWords}</dd>
      <dt>{t.linksShort}</dt><dd>{links ? t.linksOn : t.linksOff}</dd>
    </dl>
    <p className="muted">{t.never}</p>
  </>
}

function Rules({ saved, onSaved }: { saved: Moderation; onSaved: (next: Moderation) => void }) {
  const t = useMessages(M)
  const common = useCommon()
  const errorText = useErrorText()
  const { toast } = useFeedback()
  const { draft, setDraft, dirty, reset } = useKeptDraft<Draft>('moderation', toDraft(saved))
  const [busy, setBusy] = useState(false)
  const words = listed(draft.words)
  const short = words.find((word) => (word.match(/[\p{L}\p{N}]/gu)?.length ?? 0) < 2)
  const long = words.find((word) => [...word].length > 60)
  const problem = short ? t.short(short) : long ? t.long([...long].slice(0, 30).join('')) : words.length > 200 ? t.many(words.length) : null
  const save = async () => {
    setBusy(true)
    try {
      const next = await request<Moderation>('PUT', '/moderation', { body: { mode: draft.mode, words, links: draft.links } })
      onSaved(next)
      reset(toDraft(next))
      toast(common.saved)
    } catch (error) { toast(errorText(error), 'danger') }
    setBusy(false)
  }
  return (
    <form className="spam" onSubmit={(event) => { event.preventDefault(); if (dirty && !problem) void save() }}>
      <fieldset><legend className="field__label">{t.mode}</legend>
        {MODES.map((mode) => (
          <label key={mode} className="scope"><input type="radio" name="spam-mode" checked={draft.mode === mode} onChange={() => setDraft((now) => ({ ...now, mode }))} />
            <span><strong>{t[mode]}</strong><span>{t[`${mode}Text`]}</span></span></label>
        ))}
      </fieldset>
      <Field label={t.words} hint={t.wordsHint} error={problem}>
        {(props) => <Textarea {...props} rows={5} value={draft.words} placeholder={t.wordsExample} spellCheck={false} onChange={(event) => setDraft((now) => ({ ...now, words: event.target.value }))} />}
      </Field>
      <div className="spam__links"><Switch checked={draft.links} label={t.links} onChange={(links) => setDraft((now) => ({ ...now, links }))} /><p>{t.linksHint}</p></div>
      {draft.mode !== 'off' && !words.length && !draft.links && <Notice tone="warn">{t.nothingSet}</Notice>}
      <p className="muted">{t.never}</p>
      <div><Button variant="primary" type="submit" busy={busy} disabled={!dirty || !!problem}>{common.save}</Button></div>
    </form>
  )
}

type Filter = 'would_hide' | 'hidden' | 'failed' | 'all'

function FoundList({ settings: { mode, counts }, reload }: { settings: Moderation; reload: () => void }) {
  const t = useMessages(M)
  const common = useCommon()
  const errorText = useErrorText()
  const format = useFormat()
  const { toast } = useFeedback()
  const { canAnswer } = useRole()
  const [chosen, setChosen] = useState<Filter | null>(null)
  const [limit, setLimit] = useState(PAGE)
  const [busy, setBusy] = useState<string | null>(null)
  const filter = chosen ?? (counts.would_hide ? 'would_hide' : 'all')
  const list = useResource(`moderation-${filter}`, (signal) => callPage<Found>('/moderation/comments', { signal, query: { limit, ...(filter === 'all' ? {} : { state: filter }) } }))
  const refresh = () => { list.reload(); reload() }
  usePolling(refresh, counts.queued ? 4000 : 30_000)
  const total = Object.values(counts).reduce((sum, n) => sum + n, 0)
  if (!total) return mode === 'off' ? null : <p className="muted">{t.noneYet}</p>

  const decide = async (row: Found, action: Action) => {
    setBusy(row.comment_id)
    try { await request('POST', `/moderation/comments/${encodeURIComponent(row.comment_id)}`, { body: { action } }) } catch (error) { toast(errorText(error), 'danger') }
    refresh()
    setBusy(null)
  }
  const options = ([['would_hide', t.waiting, counts.would_hide], ['hidden', t.hidden, counts.hidden], ['failed', t.failed, counts.failed], ['all', t.all, total]] as const)
    .filter(([value, , n]) => value !== 'failed' || n > 0 || filter === 'failed')
    .map(([value, label, n]) => ({ value, label: <>{label} <span className="spam__count num">{format.number(n)}</span></> }))
  return (
    <section className="found" aria-label={t.found}>
      <h3>{t.found}</h3>
      {counts.failed > 0 && <Notice tone="warn">{t.failedText(counts.failed)}</Notice>}
      <div className="found__filter"><Segmented<Filter> label={t.filter} value={filter} onChange={(next) => { setChosen(next); setLimit(PAGE) }} options={options} /></div>
      {list.error !== undefined && !list.data ? <Notice tone="danger" action={<Button size="s" onClick={list.reload}>{common.retry}</Button>}>{errorText(list.error)}</Notice>
        : !list.data ? <Skeleton height={140} />
          : !list.data.rows.length ? <p className="muted">{t.none}</p>
            : <ul className="found__list">{list.data.rows.map((row) => {
              const badge = BADGES[row.waiting_for ?? row.state]
              const name = row.contact.username ? `@${row.contact.username}` : row.contact.first_name || t.someone
              const actions = ACTIONS[row.waiting_for ?? row.state]
              return (
                <li key={row.comment_id}>
                  <div className="found__who">
                    {row.contact.id ? <a className="truncate" href={href('contacts', row.contact.id)}>{name}</a> : <span className="truncate">{name}</span>}
                    <time dateTime={new Date(row.created_at * 1000).toISOString()} title={format.dateTime(row.created_at)}>{format.ago(row.created_at)}</time>
                    <Badge tone={badge.tone}>{t[badge.label]}</Badge>
                  </div>
                  <p className="found__text">{row.text}</p>
                  <div className="found__foot">
                    <span className="found__why">{row.word ? t.word(row.word) : t.link}</span>
                    {canAnswer && actions.map((action) => <Button key={action} size="s" variant={action === 'ignore' ? 'ghost' : 'secondary'} disabled={busy === row.comment_id} onClick={() => void decide(row, action)}>{t[action]}</Button>)}
                  </div>
                  {row.restore_failed && <p className="field__error">{t.restoreFailed}</p>}
                </li>
              )
            })}</ul>}
      {list.data && list.data.total > list.data.rows.length && limit < 200 && <div><Button onClick={() => { setLimit(Math.min(200, limit + 2 * PAGE)); list.reload() }}>{t.more}</Button></div>}
    </section>
  )
}

const BADGES = {
  would_hide: { tone: undefined, label: 'would_hide' }, queued: { tone: 'info', label: 'toHide' }, hide: { tone: 'info', label: 'toHide' }, restore: { tone: 'info', label: 'toRestore' },
  hidden: { tone: 'ok', label: 'isHidden' }, failed: { tone: 'danger', label: 'isFailed' }, restored: { tone: undefined, label: 'restored' }, ignored: { tone: undefined, label: 'ignored' },
} as const
const ACTIONS: Record<State | 'hide' | 'restore', Action[]> = {
  would_hide: ['hide', 'ignore'], failed: ['hide', 'ignore'], queued: [], hide: ['ignore'], restore: [], hidden: ['restore'], restored: ['hide'], ignored: ['hide'],
}
