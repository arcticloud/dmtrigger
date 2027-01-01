/** One code word as it works now: what a person gets, in the order they get it. */
import { useEffect, type ReactNode } from 'react'
import { ChevronRight, Clapperboard, ExternalLink, Gift, MessageCircle, Pencil, Reply, Send, UserRoundPlus, type LucideIcon } from 'lucide-react'
import { messages, plural, useFormat, useMessages } from '../../i18n'
import { useChannel } from '../../lib/channel'
import { useRole } from '../../lib/role'
import { href } from '../../lib/router'
import { Badge, Notice, Switch } from '../../ui'
import { buttons, strings, text } from './model'
import { BackLink, Bubble, M as PARTS, Sample, SwitchUnknown, useSwitch, useWord, Waiting } from './parts'

const M = messages({
  en: {
    edit: 'Edit', review: 'Review the draft', see: 'See the draft',
    waits: (name: string) => `A new version prepared by ${name} waits for a check. People still get the one below.`,
    draft: 'There is a draft that is not published yet. People still get the version below.',
    waitsOff: (name: string) => `A new version prepared by ${name} waits for a check. This word is switched off, so nobody receives anything until it is switched on.`,
    draftOff: 'There is a draft that is not published yet. This word is switched off, so nobody receives anything until it is switched on. The published version is shown below.',
    waitsUnknown: (name: string) => `A new version prepared by ${name} waits for a check.`,
    draftUnknown: 'There is a draft that is not published yet. The published version is shown below.',
    comment: 'A person comments under your reel', first: 'They get a message in Direct', others: (n: number) => `${n} other ${n === 1 ? 'version' : 'versions'}`,
    notFollowing: 'If they do not follow you yet', material: 'Then comes the material', replies: 'You reply under their comment', noReplies: 'No reply under the comment.',
    where: 'Where it works', anywhere: 'Under all your posts.', only: (n: number) => `Only under ${n} ${n === 1 ? 'post' : 'posts'}:`,
    results: 'Results', started: 'wrote the word', delivered: 'got the material', spellings: 'Words that start it', changed: (ago: string) => `Changed ${ago}`,
  },
  ru: {
    edit: 'Изменить', review: 'Проверить черновик', see: 'Посмотреть черновик',
    waits: (name: string) => `Новый вариант от ${name} ждёт проверки. Люди пока получают то, что показано ниже.`,
    draft: 'Есть черновик, который ещё не опубликован. Люди пока получают то, что показано ниже.',
    waitsOff: (name: string) => `Новый вариант от ${name} ждёт проверки. Слово выключено, поэтому никто ничего не получает, пока его не включат.`,
    draftOff: 'Есть черновик, который ещё не опубликован. Слово выключено, поэтому никто ничего не получает, пока его не включат. Ниже показано опубликованное.',
    waitsUnknown: (name: string) => `Новый вариант от ${name} ждёт проверки.`,
    draftUnknown: 'Есть черновик, который ещё не опубликован. Ниже показан опубликованный вариант.',
    comment: 'Человек пишет комментарий под рилсом', first: 'Ему приходит сообщение в директ', others: (n: number) => `Ещё ${n} ${plural(n, 'вариант', 'варианта', 'вариантов')}`,
    notFollowing: 'Если он на вас ещё не подписан', material: 'Потом приходит материал', replies: 'Вы отвечаете под комментарием', noReplies: 'Под комментарием ответа нет.',
    where: 'Где работает слово', anywhere: 'Под всеми вашими постами.', only: (n: number) => `Только под ${n} ${plural(n, 'постом', 'постами', 'постами')}:`,
    results: 'Результаты', started: 'написали слово', delivered: 'получили материал', spellings: 'Слова, которые его запускают', changed: (ago: string) => `Изменено ${ago}`,
  },
})

export function WordPage({ id }: { id: string }) {
  const item = useWord(id)
  const t = useMessages(M)
  const parts = useMessages(PARTS)
  const format = useFormat()
  const { canEdit } = useRole()
  const toggle = useSwitch()
  const { delivery } = useChannel()
  const word = item.data
  // A word never published has only its draft. It is checked at the address of the review, so publishing leads from there to here.
  const unpublished = !!word && !word.spec
  useEffect(() => { if (unpublished) window.location.replace(href('words', id, 'review')) }, [unpublished, id])
  if (!word?.spec) return <Waiting error={item.error} reload={item.reload} />
  const { spec, draft, results } = word
  const [name = word.key] = word.words
  const [greeting = '', ...greetings] = strings(spec.greetings)
  const [reply = '', ...replies] = strings(spec.comment_replies)
  const material = buttons(spec)
  const posts = strings(spec.media_ids)
  const { active, unknown, busy } = toggle.stateOf(word)
  // Without a word from the server the whole way is drawn: the follow check and the word's own button.
  const follow = delivery?.follow ?? 'gate'
  const askButtons = follow === 'soft_ask' ? delivery!.buttons : [text(spec.recheck_button)]
  return (
    <div className="page words">
      <BackLink />
      <header className="compose-head words-head">
        <h1 className="compose-head__title">{name}</h1>
        {unknown ? <SwitchUnknown busy={busy} onCheck={() => void toggle.check(id)} />
          : canEdit ? <Switch checked={active} disabled={busy} label={<><span className="sr-only">{parts.switchLabel(name)}</span><span aria-hidden>{active ? parts.on : parts.off}</span></>}
            onChange={(next) => void toggle(id, name, next)} />
            : <Badge tone={active ? 'ok' : undefined}>{active ? parts.on : parts.off}</Badge>}
        <span className="compose-head__space" />
        {canEdit && <a className={`btn btn--${draft ? 'secondary' : 'primary'}`} href={href('words', id, 'edit')}><Pencil size={16} aria-hidden />{t.edit}</a>}
      </header>
      {draft && <div className="words-alert"><Notice tone={draft.agent ? 'warn' : 'info'}
        action={<a className="btn btn--primary btn--s" href={href('words', id, 'review')}>{canEdit ? t.review : t.see}</a>}>
        {/* While nobody knows whether the word is on, nothing is said about what people get. */}
        {draft.agent ? (unknown ? t.waitsUnknown : active ? t.waits : t.waitsOff)(draft.agent.name) : unknown ? t.draftUnknown : active ? t.draft : t.draftOff}</Notice></div>}
      <div className="compose">
        <ol className="way">
          <Step icon={MessageCircle} tone="trigger" title={t.comment}>
            <p className="words-chips">{word.words.map((other) => <span key={other} className="words-chip">{other}</span>)}</p>
          </Step>
          <Step icon={Send} tone="message" title={t.first}>
            <Bubble text={greeting} buttons={[text(spec.greeting_button)]} />
            {greetings.length > 0 && <Versions label={t.others(greetings.length)} items={greetings} />}
          </Step>
          {follow !== 'none' && <Step icon={UserRoundPlus} tone="question" title={t.notFollowing}>
            <Bubble text={text(spec.not_subscribed)} buttons={askButtons} />
          </Step>}
          <Step icon={Gift} tone="action" title={t.material}>
            <Bubble text={text(spec.material)} buttons={material.map((button) => button.title)} links />
            <ul className="way__links">
              {material.map((button, index) => <li key={index}><a href={button.url} target="_blank" rel="noreferrer noopener">
                <b>{button.title}</b><span>{button.url}</span><ExternalLink size={15} aria-hidden /></a></li>)}
            </ul>
          </Step>
          <Step icon={Reply} tone="delay" title={t.replies}>
            {reply ? <Bubble text={reply} /> : <p className="muted">{t.noReplies}</p>}
            {replies.length > 0 && <Versions label={t.others(replies.length)} items={replies} />}
          </Step>
          <Step icon={Clapperboard} tone="logic" title={t.where}>
            <p className="muted">{posts.length ? t.only(posts.length) : t.anywhere}</p>
            {posts.length > 0 && <ul className="way__posts">{posts.map((post) => <li key={post} className="mono">{post}</li>)}</ul>}
          </Step>
        </ol>
        <aside className="compose__side words-side">
          <h2>{t.results}</h2>
          <dl className="words-numbers">
            <div><dt>{t.started}</dt><dd>{format.number(results.started)}</dd></div>
            <div><dt>{t.delivered}</dt><dd>{format.number(results.delivered)}</dd></div>
          </dl>
          <p className="faint">{t.changed(format.ago(word.updated_at))}</p>
        </aside>
      </div>
    </div>
  )
}

function Step({ icon: Icon, tone, title, children }: { icon: LucideIcon; tone: string; title: string; children: ReactNode }) {
  return (
    <li className="way__step">
      <span className="way__dot" style={{ ['--c' as string]: `var(--${tone})` }} aria-hidden><Icon size={16} /></span>
      <h2>{title}</h2>
      {children}
    </li>
  )
}

function Versions({ label, items }: { label: string; items: string[] }) {
  return (
    <details className="way__more">
      <summary><ChevronRight size={15} aria-hidden />{label}</summary>
      <ol start={2}>{items.map((item, index) => <li key={index}><Sample>{item}</Sample></li>)}</ol>
    </details>
  )
}
