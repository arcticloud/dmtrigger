import { useState, type ReactElement } from 'react'
import { Check, Plus, X } from 'lucide-react'
import { useMessages } from '../../i18n'
import type { Tag } from '../../types'
import { Popover, useFeedback } from '../../ui'
import { useProblem, type Registry } from './api'
import { T } from './texts'

export function TagChip({ name, onRemove }: { name: string; onRemove?: () => void }) {
  const t = useMessages(T)
  return (
    <span className="tag"><span className="truncate">{name}</span>
      {onRemove && <button type="button" aria-label={t.removeTag(name)} title={t.removeTag(name)} onClick={onRemove}><X size={13} aria-hidden /></button>}
    </span>
  )
}

/** Type to find a tag; a name that does not exist yet is created in place. */
export function TagPicker({ registry, selected, onPick, canCreate, single, trigger }: {
  registry: Registry; selected: string[]; onPick: (tag: Tag) => void; canCreate?: boolean; single?: boolean
  trigger: (props: { onClick: (event: React.MouseEvent<HTMLElement>) => void }) => ReactElement
}) {
  const t = useMessages(T)
  const { toast } = useFeedback()
  const problem = useProblem()
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const wanted = text.trim().toLowerCase()
  const shown = registry.tags.filter((tag) => tag.name.toLowerCase().includes(wanted))
  const exact = registry.tags.some((tag) => tag.name.trim().toLowerCase() === wanted)
  const offerNew = canCreate && !!wanted && !exact
  const create = async (close: () => void) => {
    setBusy(true)
    try { onPick(await registry.createTag(text.trim())); setText(''); if (single) close() } catch (error) { toast(problem(error), 'danger') }
    setBusy(false)
  }
  return (
    <Popover label={t.findTag} trigger={(props) => trigger({ ...props, onClick: (event) => { setText(''); props.onClick(event) } })}>
      {(close) => {
        const pick = (tag: Tag) => { onPick(tag); setText(''); if (single) close() }
        return <>
          <input className="input picker__find" data-autofocus maxLength={120} value={text} placeholder={canCreate ? t.findTag : t.tags} aria-label={canCreate ? t.findTag : t.tags}
            onChange={(event) => setText(event.target.value)}
            onKeyDown={(event) => {
              if (event.key !== 'Enter') return
              event.preventDefault()
              if (wanted && shown[0] && (exact || !offerNew)) pick(shown.find((tag) => tag.name.trim().toLowerCase() === wanted) ?? shown[0])
              else if (offerNew && !busy) void create(close)
            }} />
          {shown.map((tag) => (
            <button key={tag.key} type="button" className="menu__item" aria-pressed={selected.includes(tag.key)} onClick={() => pick(tag)}>
              <span className="truncate" style={{ flex: 1 }}>{tag.name}</span>{selected.includes(tag.key) && <Check size={16} aria-hidden />}
            </button>
          ))}
          {offerNew && <button type="button" className="menu__item" disabled={busy} onClick={() => void create(close)}><Plus size={16} aria-hidden /><span className="truncate">{t.createTag(text.trim())}</span></button>}
          {!shown.length && !offerNew && <p className="picker__none">{registry.tags.length || !canCreate ? t.nothingFound : t.noTags}</p>}
        </>
      }}
    </Popover>
  )
}
