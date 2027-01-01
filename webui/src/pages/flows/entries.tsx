/** Forms of the triggers that open a chat from outside: a link to the chat and an ad. */
import { useEffect, useRef, useState } from 'react'
import { Plus, X } from 'lucide-react'
import { href } from '../../lib/router'
import { useMessages } from '../../i18n'
import type { TriggerMatch } from '../../types'
import { Button, Field, IconButton, Input, Notice, Segmented } from '../../ui'
import { CopyField } from '../../ui/CopyField'
import { QrButton } from '../../ui/QrCode'
import { useChannel } from '../../lib/channel'
import { useAccountName } from '../../ui/hooks'
import { Chips } from './controls'
import { M } from './text'

type Set = (change: TriggerMatch, key?: string) => void
const LABEL = /^[A-Za-z0-9_=-]{1,2083}$/

export function LinkForm({ match, set }: { match: TriggerMatch; set: Set }) {
  const t = useMessages(M)
  const username = useAccountName()
  const { channel } = useChannel()
  return <>
    <Segmented label={t.links} value={match.ref ? 'some' : 'any'} options={[{ value: 'some', label: t.someLink }, { value: 'any', label: t.anyLink }]} onChange={(next) => set({ ref: next === 'some' ? [] : undefined })} />
    {username === null && <Notice tone="warn" action={<a className="btn btn--secondary btn--s" href={href('settings', 'account')}>{t.toSettings}</a>}>{t.linkNeedsAccount}</Notice>}
    {match.ref ? <Labels value={match.ref} username={username ?? null} onChange={(ref) => set({ ref }, 'ref')} /> : <p className="field__hint">{t.anyLinkHint}</p>}
    {channel === 'instagram' && <p className="field__hint">{t.linkApp}</p>}
  </>
}

/** Every label has its own link. An empty line is not a label yet, so only this form knows about it. */
function Labels({ value, username, onChange }: { value: string[]; username: string | null; onChange: (next: string[]) => void }) {
  const t = useMessages(M)
  const { chat_link, link_label_max } = useChannel()
  const [rows, setRows] = useState(value.length ? value : [''])
  const [wrong, setWrong] = useState<number | null>(null)
  const latest = useRef(rows)
  latest.current = rows
  const linkOf = (label: string) => `${chat_link ?? `https://ig.me/m/${encodeURIComponent(username ?? '')}?ref=`}${label}`
  const filled = (list: string[]) => [...new Set(list.filter(Boolean))]
  // Undo and redo change the trigger from outside.
  useEffect(() => { if (filled(latest.current).join() !== value.join()) setRows(value.length ? value : ['']) }, [value])
  const change = (next: string[]) => { setRows(next); onChange(filled(next)) }
  return (
    <div className="labels">
      {rows.map((row, index) => (
        <div className="label" key={index}>
          <Field label={index ? t.oneMoreLabel : t.linkLabel} error={wrong === index ? t.pLabelWrong : row.length > link_label_max ? t.pLabelLong(link_label_max) : !filled(rows).length && !index ? t.pLabel : null} hint={index ? undefined : t.linkLabelHint}>{(props) => (
            <Input {...props} value={row} maxLength={link_label_max} placeholder="summer" autoFocus={!row} autoCapitalize="none" autoComplete="off" spellCheck={false} onChange={(event) => {
              const typed = event.target.value.trimStart().replace(/\s+/g, '-')
              const right = typed.replace(/[^A-Za-z0-9_=-]/g, '')
              setWrong(right === typed ? null : index)
              change(rows.map((item, i) => i === index ? right : item))
            }} />)}</Field>
          {rows.length > 1 && <IconButton label={t.removeLabel} icon={X} size="s" onClick={() => { setWrong(null); change(rows.filter((_, i) => i !== index)) }} />}
          {row && !(row.length > link_label_max) && username && <CopyField label={t.readyLink(row)} value={linkOf(row)}><QrButton value={linkOf(row)} name={`qr-${row}`} /></CopyField>}
        </div>))}
      <Button size="s" variant="ghost" icon={Plus} className="self-start" disabled={rows.some((row) => !row) || rows.length >= 100} onClick={() => setRows([...rows, ''])}>{t.addLabel}</Button>
    </div>
  )
}

export function AdForm({ match, set }: { match: TriggerMatch; set: Set }) {
  const t = useMessages(M)
  const chosen = !!(match.ad_ids || match.ref)
  const empty = !match.ad_ids?.length && !match.ref?.length
  return <>
    <Notice>{t.adHow}</Notice>
    <Segmented label={t.ads} value={chosen ? 'some' : 'any'} options={[{ value: 'any', label: t.anyAd }, { value: 'some', label: t.someAds }]} onChange={(next) => set(next === 'some' ? { ad_ids: [] } : { ad_ids: undefined, ref: undefined })} />
    {chosen && <>
      <Chips label={t.adIds} hint={t.adIdsHint} error={empty ? t.pAd : null} accept={/^\d{1,40}$/} wrong={t.pAdWrong} value={match.ad_ids ?? []} onChange={(ad_ids) => set({ ad_ids })} placeholder="120210000000000000" />
      <Chips label={t.adLabels} hint={match.ad_ids?.length && match.ref?.length ? t.adBoth : t.adLabelsHint} accept={LABEL} wrong={t.pLabelWrong} value={match.ref ?? []} onChange={(ref) => set({ ad_ids: match.ad_ids ?? [], ref: ref.length ? ref : undefined })} placeholder="summer" />
    </>}
  </>
}
