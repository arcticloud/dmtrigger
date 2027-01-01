/** Side sheet of the first card: everything that can start the flow. */
import { useState } from 'react'
import { ChevronDown, Plus, Trash2 } from 'lucide-react'
import { useMessages } from '../../i18n'
import { useChannel } from '../../lib/channel'
import type { Trigger, TriggerMatch } from '../../types'
import { Button, Field, Input, Segmented, Select, Switch } from '../../ui'
import { triggerProblem } from './checks'
import { Chips, Combo, Duration, FieldKind } from './controls'
import { TRIGGER_TYPES, WORD_GROUPS } from './describe'
import { AdForm, LinkForm } from './entries'
import { KindIcon, triggerIcon } from './kinds'
import { NextPost, type NextPosts } from './nextpost'
import { PostsField } from './posts'
import { useRegistry } from './registry'
import { freshId } from './spec'
import { M } from './text'

type Group = typeof WORD_GROUPS[number]
const clean = (match: TriggerMatch): TriggerMatch => Object.fromEntries(Object.entries(match).filter(([, value]) => value !== undefined))

/** A tag or a field chosen for a trigger. A new one is made by the server first, and its answer may come after other edits:
 *  it goes into the trigger of that id as it is now, and only if that still has the choice it had when the person asked.
 *  Otherwise the list comes back as it is. */
export const picked = (asked: Trigger, key: 'tag' | 'field', value: string) => (all: Trigger[]): Trigger[] => {
  const still = (item: Trigger) => item.id === asked.id && item.type === asked.type && (item.match?.[key] ?? '') === (asked.match?.[key] ?? '')
  return all.some(still) ? all.map((item) => still(item) ? { ...item, match: clean({ ...item.match, [key]: value }) } : item) : all
}

export function TriggersForm({ nextPosts, triggers, opened, onOpen, onChange, onAdd }: {
  nextPosts: NextPosts; triggers: Trigger[]; opened: string | null; onOpen: (id: string | null) => void
  /** A change of the list as it is at that moment, not as it was drawn. */
  onChange: (change: (current: Trigger[]) => Trigger[], key?: string) => void; onAdd: (type: Trigger['type']) => void
}) {
  const t = useMessages(M)
  const { describe } = useRegistry()
  const { missing_triggers } = useChannel()
  const picking = !triggers.length || opened === ''
  return (
    <>
      {triggers.length > 0 && <p className="sheet__lead">{t.triggersText}</p>}
      <div className="stack">
        {triggers.map((trigger) => {
          const active = opened === trigger.id
          const words = describe.triggerChips(trigger) ?? []
          const about = describe.trigger(trigger)
          return (
            <section className="fold" key={trigger.id} data-open={active || undefined}>
              <button type="button" className="fold__head" aria-expanded={active} onClick={() => onOpen(active ? null : trigger.id)}>
                <KindIcon icon={triggerIcon(trigger.type)} color="--trigger" size={30} />
                <span className="fold__text"><b>{about.name}</b>{!active && words.length > 0 && !words.includes('…') && <small className="truncate">{words.join(', ')}</small>}</span><ChevronDown size={16} aria-hidden />
              </button>
              {active && <div className="fold__body">
                <TriggerForm nextPosts={nextPosts} trigger={trigger} onPick={(key, value) => onChange(picked(trigger, key, value))} onChange={(next, key) => { onChange((all) => all.map((item) => item.id === trigger.id ? next : item), key && `${trigger.id}:${key}`); if (next.id !== trigger.id) onOpen(next.id) }} />
                <Button size="s" variant="ghost" icon={Trash2} onClick={() => { onChange((all) => all.filter((item) => item.id !== trigger.id)); onOpen(null) }}>{t.removeTrigger}</Button>
              </div>}
            </section>)
        })}
      </div>
      {picking ? (
        <div className="choices">
          <h3>{t.triggerPick}</h3>
          {TRIGGER_TYPES.filter((type) => !missing_triggers.includes(type)).map((type) => { const about = describe.trigger({ id: '', type }); return (
            <button key={type} type="button" data-trigger={type} className="choice" onClick={() => onAdd(type)}><KindIcon icon={triggerIcon(type)} color="--trigger" size={34} /><span><b>{about.name}</b><small>{about.hint}</small></span></button>) })}
        </div>
      ) : <Button icon={Plus} onClick={() => onOpen('')}>{t.addTrigger}</Button>}
    </>
  )
}

function TriggerForm({ nextPosts, trigger, onChange, onPick }: { nextPosts: NextPosts; trigger: Trigger; onChange: (next: Trigger, key?: string) => void; onPick: (key: 'tag' | 'field', value: string) => void }) {
  const t = useMessages(M)
  const { names, createTag, createField, describe } = useRegistry()
  const [kind, setKind] = useState<'text' | 'number' | 'bool' | 'date' | 'enum'>('text')
  const { channel, has_comments } = useChannel()
  const nextPost = has_comments && channel !== 'vk'          // VK does not tell a bot which posts there are
  const match = trigger.match ?? {}
  const set = (change: TriggerMatch, key?: string) => onChange({ ...trigger, match: clean({ ...match, ...change }) }, key)
  const comment = trigger.type === 'comment_keyword' || trigger.type === 'live_comment'
  if (!TRIGGER_TYPES.includes(trigger.type)) return <p className="field__hint">{t.unknownHint}</p>
  const live = trigger.type === 'live_comment'
  const problem = triggerProblem(trigger, t)?.text
  const groups = WORD_GROUPS.filter((group) => match[group] !== undefined)
  const texted = comment || ['dm_keyword', 'story_reply', 'story_mention', 'welcome', 'default_reply'].includes(trigger.type)
  const names4: Record<Group, string> = { whole_word: t.mWhole, equals: t.mEquals, starts_with: t.mStarts, contains: t.mContains }
  return (
    <div className="form">
      <p className="field__hint">{describe.trigger(trigger).hint}</p>
      {trigger.type === 'tag_added' && <Combo label={t.tag} value={match.tag ?? ''} options={names.tags.map(({ key, name }) => ({ value: key, label: name }))} onChange={(tag) => onPick('tag', tag)} onCreate={createTag} placeholder={t.pTriggerTag} />}
      {trigger.type === 'field_changed' && <Combo label={t.field} value={match.field ?? ''} options={names.fields.map(({ key, name }) => ({ value: key, label: name }))} onChange={(field) => onPick('field', field)} onCreate={(name) => createField(name, kind)} createExtra={<FieldKind value={kind} onChange={setKind} />} placeholder={t.pTriggerField} />}
      {trigger.type === 'external_event' && <Field label={t.eventName} hint={t.eventHint}>{(props) => <Input {...props} value={match.name ?? ''} placeholder="order_paid" onChange={(event) => set({ name: event.target.value }, 'name')} />}</Field>}
      {trigger.type === 'postback' && <Field label={t.payload} hint={t.payloadHint}>{(props) => <Input {...props} value={match.payload ?? ''} placeholder="MENU_PRICES" onChange={(event) => set({ payload: event.target.value }, 'payload')} />}</Field>}
      {trigger.type === 'ref_link' && <LinkForm match={match} set={set} />}
      {trigger.type === 'ad_click' && <AdForm match={match} set={set} />}
      {texted && <>
        <Segmented label={t.words} value={groups.length ? 'word' : 'any'} options={[{ value: 'word', label: t.withWord }, { value: 'any', label: comment ? t.anyCommentWord : t.anyWord }]}
          onChange={(next) => next === 'any' ? set({ whole_word: undefined, equals: undefined, starts_with: undefined, contains: undefined }) : set({ whole_word: match.whole_word ?? [] })} />
        {groups.map((group, index) => (
          <div className="stack stack--tight" key={group}>
            <Chips label={index ? names4[group] : t.words} value={match[group] ?? []} placeholder={t.wordsPlaceholder} hint={index ? undefined : t.wordsHint} error={!index && match[group]?.length === 0 ? problem : null} onChange={(next) => set({ [group]: next.length || group === 'whole_word' ? next : undefined })} autoFocus={!index && !match[group]?.length} />
            <Select aria-label={t.matchAs} value={group} onChange={(event) => { const to = event.target.value as Group; if (to !== group) set({ [group]: undefined, [to]: [...match[to] ?? [], ...match[group] ?? []] }) }}>
              {WORD_GROUPS.map((item) => <option key={item} value={item}>{names4[item]}</option>)}
            </Select>
          </div>))}
      </>}
      {comment && <div className="stack stack--tight">
        <span className="field__label">{live ? t.lives : t.posts}</span>
        <Segmented label={live ? t.lives : t.posts} value={match.media_ids ? 'some' : match.next_media ? 'next' : 'any'} options={[{ value: 'any', label: live ? t.anyLive : t.anyPost }, { value: 'some', label: live ? t.someLives : t.somePosts }, ...live || !nextPost ? [] : [{ value: 'next' as const, label: t.nextPost }]]}
          onChange={(next) => set({ media_ids: next === 'some' ? [] : undefined, next_media: next === 'next' || undefined })} />
        {match.next_media && !live && nextPost && <NextPost posts={nextPosts} triggerId={trigger.id} onAnew={() => onChange({ ...trigger, id: freshId('t') })} />}
        {match.media_ids && !live && <PostsField value={match.media_ids} onChange={(next) => set({ media_ids: next }, 'posts')} />}
        {match.media_ids && live && <Chips label={t.liveIds} hint={t.liveIdsHint} error={match.media_ids.length ? null : t.pLives} value={match.media_ids} onChange={(next) => set({ media_ids: next })} placeholder="17918…" />}
      </div>}
      {comment && <Switch checked={!!match.first_comment_per_user_per_post} onChange={(next) => set({ first_comment_per_user_per_post: next || undefined })} label={live ? t.onceLive : t.once} />}
      <details className="extras"><summary>{t.more}<ChevronDown size={15} aria-hidden /></summary>
        <div className="form">
          <Again value={match.cooldown_s} onChange={(next) => set({ cooldown_s: next })} />
          {texted && <>
            <Chips label={t.except} value={match.exclude ?? []} onChange={(next) => set({ exclude: next.length ? next : undefined })} />
            <Chips label={t.exceptPart} value={match.not_contains ?? []} onChange={(next) => set({ not_contains: next.length ? next : undefined })} />
          </>}
        </div>
      </details>
    </div>
  )
}

function Again({ value = 0, onChange }: { value?: number; onChange: (next: number | undefined) => void }) {
  const t = useMessages(M)
  const { describe } = useRegistry()
  const presets: [number, string][] = [[0, t.againAlways], [600, t.again10m], [3600, t.again1h], [86400, t.again1d], [604800, t.again7d]]
  const known = presets.some(([seconds]) => seconds === value)
  const [own, setOwn] = useState(!known)
  return <>
    <Field label={t.again}>{(props) => (
      <Select {...props} value={own ? 'own' : value} onChange={(event) => { if (event.target.value === 'own') { setOwn(true); return } setOwn(false); onChange(Number(event.target.value) || undefined) }}>
        {presets.map(([seconds, label]) => <option key={seconds} value={seconds}>{label}</option>)}<option value="own">{own && !known ? t.againCustom(describe.duration(value)) : t.againOwn}</option>
      </Select>)}</Field>
    {own && <Duration label={t.again} hideLabel value={value} max={604800} onChange={(next) => onChange(next || undefined)} />}
  </>
}
