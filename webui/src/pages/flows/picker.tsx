/** "What happens next?": the list of steps that opens at a connector, on a line or above the toolbar. */
import { useEffect, useLayoutEffect, useRef } from 'react'
import { useMessages } from '../../i18n'
import { useChannel } from '../../lib/channel'
import { place } from './controls'
import { KindIcon, NEW_COLOR, NEW_ICON } from './kinds'
import type { NewStep } from './spec'
import { M, type T } from './text'

type Words = { [K in keyof T]: T[K] extends string ? K : never }[keyof T]
const GROUPS: [Words, [NewStep, Words, Words][]][] = [
  ['pickTalk', [['message', 'kMessage', 'dMessage'], ['question', 'kQuestion', 'dQuestion'], ['ai', 'kAi', 'dAi'], ['public', 'kPublic', 'dPublic'], ['booking', 'kBooking', 'dBooking'], ['manage', 'kManage', 'dManage']]],
  ['pickRoute', [['delay', 'kDelay', 'dDelay'], ['condition', 'kCondition', 'dCondition'], ['randomizer', 'kRandomizer', 'dRandomizer'], ['goto', 'kGoto', 'dGoto']]],
  ['pickDo', [['tag', 'kTag', 'dTag'], ['notify', 'kNotify', 'dNotify'], ['action', 'kAction', 'dAction']]],
]

export function StepPicker({ box, hide, onPick, onClose }: { box: DOMRect; hide: NewStep[]; onPick: (kind: NewStep) => void; onClose: () => void }) {
  const t = useMessages(M)
  const { allows_mailings } = useChannel()
  const node = useRef<HTMLDivElement>(null)
  const close = useRef(onClose)
  close.current = onClose
  useLayoutEffect(() => {
    const menu = node.current!
    menu.showPopover()
    place(menu, box.width > 60 ? { left: box.left, top: box.top - 14, bottom: box.bottom } : box.width ? { left: box.right + 10, top: box.top, bottom: box.top - 24 } : { left: box.left + 14, top: box.top, bottom: box.top - 30 }, 0)
    menu.querySelector<HTMLElement>('button')?.focus({ preventScroll: true })
  }, [box])
  useEffect(() => {
    const menu = node.current!
    const toggled = (event: Event) => { if ((event as ToggleEvent).newState === 'closed') close.current() }
    menu.addEventListener('toggle', toggled)
    return () => menu.removeEventListener('toggle', toggled)
  }, [])
  return (
    <div ref={node} popover="auto" className="menu picker" role="dialog" aria-label={t.pickTitle}
      onKeyDown={(event) => {
        const step = { ArrowRight: 1, ArrowLeft: -1, ArrowDown: 2, ArrowUp: -2 }[event.key]
        if (!step) return
        event.preventDefault()
        const all = [...event.currentTarget.querySelectorAll('button')]
        all[Math.min(all.length - 1, Math.max(0, all.indexOf(document.activeElement as HTMLButtonElement) + step))]?.focus()
      }}>
      <h3>{t.pickTitle}</h3>
      {GROUPS.map(([group, items]) => (
        <section key={group}><h4>{t[group]}</h4>
          <div className="picker__grid">{items.filter(([kind]) => !hide.includes(kind)).map(([kind, name, hint]) => (
            <button key={kind} type="button" data-step={kind} onClick={() => onPick(kind)}><KindIcon icon={NEW_ICON[kind]} color={NEW_COLOR[kind]} size={34} /><span><b>{t[name]}</b><small>{hint === 'dAction' && !allows_mailings ? t.dActionShort : t[hint]}</small></span></button>))}</div>
        </section>))}
    </div>
  )
}
