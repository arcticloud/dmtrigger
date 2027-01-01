/** AI answers: is a model connected, the texts it answers from, a box to try a question, and the line that a bot answers. */
import { useEffect, useId, useState } from 'react'
import { Pencil, Plus, Trash2 } from 'lucide-react'
import { ApiError, request } from '../../client'
import { messages, useCommon, useFormat, useMessages } from '../../i18n'
import { useErrorText, useResource, type Resource } from '../../lib/data'
import { useRole } from '../../lib/role'
import { useKeptDraft } from '../../ui/hooks'
import { Badge, Button, Dialog, Field, IconButton, Input, Notice, Skeleton, Switch, Textarea, useFeedback } from '../../ui'
import { loadAI, loadTexts, type AIState, type AITest, type KnowledgeText } from './aimodel'
import { SOURCE_URL } from './source'
import './ai.css'

const M = messages({
  en: {
    off: 'No model is connected, so a flow with the step “AI answer” cannot be published. You can write the texts now.',
    how: 'The model is connected in the settings file on the server. Add these lines with your own address and model name to the end of account.toml and restart the bot. This example is for Ollama, a free program that runs a model on your own server.',
    guide: 'How to connect another service', on: 'The model is connected', used: (used: string, limit: string) => `${used} of ${limit} questions used today`,
    limitHint: 'When the limit is used up, the conversations wait for you until the next day.',
    texts: 'Texts for answers', textsHint: 'The bot looks for paragraphs that share words with the question. Write with the words your customers use, and leave an empty line between topics.',
    empty: 'There are no texts yet. Begin with what people ask most, for example delivery, prices and opening hours.', add: 'Add a text', edit: (name: string) => `Edit “${name}”`, remove: (name: string) => `Delete “${name}”`,
    all: (n: number) => `Show all ${n}`, full: 'You have 200 texts, and this is the most. Delete one to add another.', newText: 'New text', oneText: 'Text for answers',
    name: 'Name', namePlaceholder: 'Delivery', body: 'Text', bodyPlaceholder: 'We deliver around the city in two days. Delivery costs 5 dollars and is free for orders over 50 dollars.',
    left: (n: string) => `${n} characters left`, over: (n: string) => `The text is ${n} characters too long.`, deleted: 'The text is deleted', gone: 'This text was already deleted.',
    deleteTitle: 'Delete this text?', deleteText: (name: string) => `The bot will no longer answer from “${name}”.`,
    trying: 'Try a question', tryHint: 'Nobody gets this answer. The question counts towards the daily limit.', question: 'Question', questionPlaceholder: 'How much is delivery?', ask: 'Ask', asking: 'The model is thinking',
    busy: 'Another question is being answered now. Try again in a moment.', answered: 'Sure', unsure: 'Not sure', failed: 'Did not work', pieces: 'Paragraphs the bot found', toYou: 'In a real conversation the person would wait for your reply.',
    bot: 'Tell people that a bot answers', botHint: 'This line stands at the beginning of the first AI answer to each person. Rules of some messengers and laws of some countries require it.', botText: 'Your own words', botTextHint: 'If you leave this empty, the line is “A bot is answering you.” in the language of the answer.', botPlaceholder: 'A bot is answering you.', botLong: 'The line can have up to 200 characters.',
    no_text: 'Your texts have nothing similar to this question, so the model was not asked.', no_question: 'There is no question here.', not_sure: 'The model did not find the answer in your texts.', wrong_form: 'The model did not answer in the form the bot needs. If this happens again, try another model.', too_long: 'The answer was too long for a message.',
    unknown_link: 'The answer had a link, an address or a name with @ that is not in your texts.', unknown_number: 'The answer had a price, a percentage or a phone number that is not in your texts. In the texts, write the currency next to every price.', recites_rules: 'The model repeated its own rules instead of an answer.', daily_limit: 'The limit for today is used up.', refused: (status: number) => `The model’s server answered with error ${status}.`, refusedKey: 'The model’s server did not accept the access key.', noModel: 'The model’s server does not know this model or address. Check url and model in account.toml.',
    bad_address: 'The bot may not connect to this address of the model. Check url in account.toml.', timeout: 'The model did not answer in time.', stopped: 'The bot is restarting. Try again in a minute.', unreachable: 'The bot could not connect to the model. Check that it is running.', other: 'The answer of the model could not be read.',
  },
  ru: {
    off: 'Модель не подключена, поэтому сценарий с шагом «Ответ ИИ» нельзя опубликовать. Тексты можно написать уже сейчас.',
    how: 'Модель подключают в файле настроек на сервере. Допишите эти строки со своим адресом и названием модели в конец account.toml и перезапустите бота. Это пример для Ollama, бесплатной программы, которая запускает модель на вашем сервере.',
    guide: 'Как подключить другой сервис', on: 'Модель подключена', used: (used: string, limit: string) => `Сегодня задано вопросов: ${used} из ${limit}`,
    limitHint: 'Когда лимит закончится, диалоги будут ждать вас до следующего дня.',
    texts: 'Тексты для ответов', textsHint: 'Бот ищет абзацы, в которых есть слова из вопроса. Пишите теми словами, которыми спрашивают ваши клиенты, и отделяйте темы пустой строкой.',
    empty: 'Текстов пока нет. Начните с того, о чём спрашивают чаще всего, например с доставки, цен и часов работы.', add: 'Добавить текст', edit: (name: string) => `Изменить «${name}»`, remove: (name: string) => `Удалить «${name}»`,
    all: (n: number) => `Показать все, их ${n}`, full: 'У вас уже 200 текстов, больше добавить нельзя. Удалите один, чтобы добавить новый.', newText: 'Новый текст', oneText: 'Текст для ответов',
    name: 'Название', namePlaceholder: 'Доставка', body: 'Текст', bodyPlaceholder: 'По городу доставляем за два дня. Доставка стоит 300 рублей, а для заказов от 5000 рублей она бесплатная.',
    left: (n: string) => `Осталось символов: ${n}`, over: (n: string) => `Текст слишком длинный, лишних символов: ${n}.`, deleted: 'Текст удалён', gone: 'Этот текст уже удалили.',
    deleteTitle: 'Удалить этот текст?', deleteText: (name: string) => `Бот больше не будет отвечать по тексту «${name}».`,
    trying: 'Проверить на вопросе', tryHint: 'Этот ответ никому не отправляется. Вопрос засчитывается в дневной лимит.', question: 'Вопрос', questionPlaceholder: 'Сколько стоит доставка?', ask: 'Спросить', asking: 'Модель думает',
    busy: 'Сейчас бот отвечает на другой вопрос. Попробуйте ещё раз через минуту.', answered: 'Уверен', unsure: 'Не уверен', failed: 'Не сработало', pieces: 'Абзацы, которые нашёл бот', toYou: 'В настоящем разговоре человек ждал бы вашего ответа.',
    bot: 'Говорить людям, что отвечает бот', botHint: 'Эта строчка стоит в начале первого ответа ИИ каждому человеку. Её требуют правила некоторых мессенджеров и законы некоторых стран.', botText: 'Своими словами', botTextHint: 'Если оставить поле пустым, в ответе на русском будет строчка «Вам отвечает бот.»', botPlaceholder: 'Вам отвечает бот.', botLong: 'В строчке может быть до 200 символов.',
    no_text: 'В ваших текстах нет ничего похожего на этот вопрос, поэтому модель не спрашивали.', no_question: 'Здесь нет вопроса.', not_sure: 'Модель не нашла ответа в ваших текстах.', wrong_form: 'Модель ответила не в том виде, который нужен боту. Если это повторится, попробуйте другую модель.', too_long: 'Ответ получился слишком длинным для сообщения.',
    unknown_link: 'В ответе была ссылка, адрес или ник через @, которых нет в ваших текстах.', unknown_number: 'В ответе была цена, процент или номер телефона, которых нет в ваших текстах. В текстах пишите валюту рядом с каждой ценой.', recites_rules: 'Модель пересказала свои правила вместо ответа.', daily_limit: 'Лимит на сегодня закончился.', refused: (status: number) => `Сервер модели ответил ошибкой ${status}.`, refusedKey: 'Сервер модели не принял ключ доступа.', noModel: 'Сервер модели не знает такой модели или адреса. Проверьте url и model в account.toml.',
    bad_address: 'Боту нельзя подключаться к этому адресу модели. Проверьте url в account.toml.', timeout: 'Модель не успела ответить.', stopped: 'Бот перезапускается. Попробуйте ещё раз через минуту.', unreachable: 'Бот не смог подключиться к модели. Проверьте, что она запущена.', other: 'Ответ модели не удалось прочитать.',
  },
})
type T = ReturnType<typeof useMessages<typeof M.en>>

const EXAMPLE = '[ai]\nprovider = "ollama"\nurl = "http://127.0.0.1:11434"\nmodel = "qwen3:8b"'
const MOST = 200
const SHOWN = 8
const TITLE = 120
const BODY = 10_000
const LINE = 200
const chars = (text: string) => [...text].length

export function AIAnswers() {
  const common = useCommon()
  const errorText = useErrorText()
  const { canEdit } = useRole()
  const state = useResource('ai', loadAI)
  const texts = useResource('knowledge', loadTexts)
  const failed = state.error ?? texts.error
  if (!state.data || !texts.data) return failed === undefined ? <Skeleton height={280} />
    : <Notice tone="danger" action={<Button size="s" onClick={() => { state.reload(); texts.reload() }}>{common.retry}</Button>}>{errorText(failed)}</Notice>
  return <div className="ai">
    <Model state={state.data} />
    <Texts texts={texts} />
    {canEdit && state.data.configured && <Try reload={state.reload} />}
    {canEdit && <BotLine state={state.data} onSaved={(notice) => state.setData((now) => now && { ...now, notice })} />}
  </div>
}

function Model({ state }: { state: AIState }) {
  const t = useMessages(M)
  const { number } = useFormat()
  if (state.configured) return (
    <div className="ai__model">
      <div className="ai__on"><Badge tone="ok">{t.on}</Badge><b>{state.model}</b></div>
      <p>{t.used(number(state.used_today), number(state.daily_limit ?? 0))}</p><p className="field__hint">{t.limitHint}</p>
    </div>
  )
  return <>
    <Notice tone="warn">{t.off}</Notice>
    <div className="ai__how"><p>{t.how}</p><pre tabIndex={0}>{EXAMPLE}</pre>
      <p><a href={`${SOURCE_URL}/blob/main/docs/ai-answers.md`} target="_blank" rel="noreferrer">{t.guide}</a></p></div>
  </>
}

function Texts({ texts }: { texts: Resource<KnowledgeText[]> }) {
  const t = useMessages(M)
  const common = useCommon()
  const errorText = useErrorText()
  const { toast, confirm } = useFeedback()
  const { canEdit } = useRole()
  const [editing, setEditing] = useState<Partial<KnowledgeText> | null>(null)
  const [all, setAll] = useState(false)
  const rows = texts.data ?? []
  const remove = async ({ id, title }: KnowledgeText) => {
    if (!await confirm({ title: t.deleteTitle, text: t.deleteText(title), action: common.delete, danger: true })) return
    try { await request('DELETE', `/knowledge/${id}`); toast(t.deleted) } catch (error) { toast(error instanceof ApiError && error.status === 404 ? t.gone : errorText(error), 'danger') }
    texts.reload()
  }
  return (
    <section className="ai__part">
      <h3>{t.texts}</h3>
      <p className="muted">{rows.length && canEdit ? t.textsHint : rows.length ? null : t.empty}</p>
      {rows.length > 0 && <ul className="ai__texts">{(all ? rows : rows.slice(0, SHOWN)).map((row) => (
        <li key={row.id}><div><b className="truncate">{row.title}</b><p>{row.body}</p></div>
          {canEdit && <><IconButton label={t.edit(row.title)} icon={Pencil} size="s" onClick={() => setEditing(row)} /><IconButton label={t.remove(row.title)} icon={Trash2} size="s" onClick={() => void remove(row)} /></>}</li>))}</ul>}
      <div className="settings__actions">
        {canEdit && <Button icon={Plus} disabled={rows.length >= MOST} onClick={() => setEditing({})}>{t.add}</Button>}
        {!all && rows.length > SHOWN && <Button variant="ghost" onClick={() => setAll(true)}>{t.all(rows.length)}</Button>}
      </div>
      {canEdit && rows.length >= MOST && <p className="field__hint">{t.full}</p>}
      <Editor editing={editing} onClose={() => setEditing(null)} onChanged={texts.reload} />
    </section>
  )
}

function Editor({ editing, onClose, onChanged }: { editing: Partial<KnowledgeText> | null; onClose: () => void; onChanged: () => void }) {
  const t = useMessages(M)
  const common = useCommon()
  const errorText = useErrorText()
  const { number } = useFormat()
  const { toast } = useFeedback()
  const form = useId()
  const [title, setTitle] = useState('')
  const [body, setBody] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => { setTitle(editing?.title ?? ''); setBody(editing?.body ?? ''); setError(null); setBusy(false) }, [editing])
  const left = BODY - chars(body)
  const ready = !!title.trim() && !!body.trim() && left >= 0
  const save = async () => {
    setBusy(true)
    setError(null)
    const values = { title: title.trim(), body }
    try {
      await (editing?.id === undefined ? request('POST', '/knowledge', { body: values }) : request('PATCH', `/knowledge/${editing.id}`, { body: values }))
      onChanged()
      onClose()
      toast(common.saved)
    } catch (failure) {
      setError(failure instanceof ApiError && failure.status === 404 ? t.gone : errorText(failure))
      setBusy(false)
    }
  }
  return (
    <Dialog open={editing !== null} onClose={onClose} title={editing?.id === undefined ? t.newText : t.oneText} wide
      footer={<><Button variant="ghost" onClick={onClose}>{common.cancel}</Button><Button variant="primary" type="submit" form={form} busy={busy} disabled={!ready}>{common.save}</Button></>}>
      <form id={form} className="ai__form" onSubmit={(event) => { event.preventDefault(); if (ready && !busy) void save() }}>
        {error && <Notice tone="danger">{error}</Notice>}
        <Field label={t.name}>{(props) => <Input {...props} value={title} maxLength={TITLE} autoComplete="off" placeholder={t.namePlaceholder} onChange={(event) => setTitle(event.target.value)} />}</Field>
        <Field label={t.body} hint={<>{t.textsHint}{left < BODY / 5 && <><br />{t.left(number(left))}</>}</>} error={left < 0 ? t.over(number(-left)) : null}>
          {(props) => <Textarea {...props} rows={12} value={body} placeholder={t.bodyPlaceholder} onChange={(event) => setBody(event.target.value)} />}</Field>
      </form>
    </Dialog>
  )
}

function why(t: T, { reason, http_status: status }: AITest): string {
  switch (reason) {
    case 'no_text': case 'no_question': case 'not_sure': case 'too_long': case 'unknown_link': case 'unknown_number': case 'recites_rules':
    case 'daily_limit': case 'bad_address': case 'timeout': case 'stopped': case 'unreachable': return t[reason]
    case 'empty': case 'bad_json': case 'bad_characters': return t.wrong_form
    case 'model_refused': return status === 401 || status === 403 ? t.refusedKey : status === 404 ? t.noModel : status ? t.refused(status) : t.other
    default: return t.other
  }
}

function Try({ reload }: { reload: () => void }) {
  const t = useMessages(M)
  const errorText = useErrorText()
  const [question, setQuestion] = useState('')
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<AITest | null>(null)
  const [error, setError] = useState<string | null>(null)
  const ask = async () => {
    setBusy(true)
    setResult(null)
    setError(null)
    try { setResult(await request<AITest>('POST', '/ai/test', { body: { question } })) } catch (failure) { setError(failure instanceof ApiError && failure.code === 'ai_busy' ? t.busy : errorText(failure)) }
    setBusy(false)
    reload()
  }
  return (
    <section className="ai__part">
      <h3>{t.trying}</h3>
      <form className="ai__ask" onSubmit={(event) => { event.preventDefault(); if (question.trim() && !busy) void ask() }}>
        <Field label={t.question} hint={t.tryHint}>{(props) => <Input {...props} value={question} maxLength={1000} autoComplete="off" placeholder={t.questionPlaceholder} onChange={(event) => setQuestion(event.target.value)} />}</Field>
        <Button type="submit" busy={busy} disabled={!question.trim()}>{t.ask}</Button>
      </form>
      <div role="status">
        {busy && <div aria-label={t.asking}><Skeleton height={84} /></div>}
        {error && <Notice tone="danger">{error}</Notice>}
        {result && <div className="ai__result">
          <div><Badge tone={result.exit === 'answered' ? 'ok' : result.exit === 'unsure' ? 'warn' : 'danger'}>{t[result.exit]}</Badge></div>
          {result.answer ? <p className="ai__answer">{result.answer}</p> : <p>{why(t, result)} {t.toYou}</p>}
          {result.pieces.length > 0 && <details className="more-info" open={result.exit === 'answered'}><summary>{t.pieces}</summary>
            <ul className="ai__pieces">{result.pieces.map((piece, index) => <li key={index}><b>{piece.title}</b><p>{piece.text}</p></li>)}</ul></details>}
        </div>}
      </div>
    </section>
  )
}

function BotLine({ state: { notice }, onSaved }: { state: AIState; onSaved: (notice: AIState['notice']) => void }) {
  const t = useMessages(M)
  const common = useCommon()
  const errorText = useErrorText()
  const { toast } = useFeedback()
  const { draft: { on, text }, setDraft } = useKeptDraft('ai:notice', { on: notice.on, text: notice.text ?? '' })
  const [busy, setBusy] = useState(false)
  const long = chars(text.trim()) > LINE
  const changed = on !== notice.on || text.trim() !== (notice.text ?? '')
  const save = async () => {
    setBusy(true)
    try {
      const next = await request<AIState['notice']>('PUT', '/ai/notice', { body: { on, text: text.trim() || null } })
      onSaved(next)
      setDraft({ on: next.on, text: next.text ?? '' })
      toast(common.saved)
    } catch (error) { toast(errorText(error), 'danger') }
    setBusy(false)
  }
  return (
    <form className="ai__part" onSubmit={(event) => { event.preventDefault(); if (changed && !long) void save() }}>
      <div className="ai__switch"><Switch checked={on} label={t.bot} onChange={(on) => setDraft((now) => ({ ...now, on }))} /><p>{t.botHint}</p></div>
      {on && <Field label={t.botText} hint={t.botTextHint} error={long ? t.botLong : null}>{(props) => <Input {...props} value={text} autoComplete="off" placeholder={t.botPlaceholder} onChange={(event) => setDraft((now) => ({ ...now, text: event.target.value }))} />}</Field>}
      <div><Button variant="primary" type="submit" busy={busy} disabled={!changed || long}>{common.save}</Button></div>
    </form>
  )
}
