/** Whether Instagram already shows the questions and the menu, in words. */
import { messages, useFormat, useMessages } from '../../i18n'
import { href } from '../../lib/router'
import type { MessagingProfile, ProfileSyncError } from '../../types'
import { Button, Notice } from '../../ui'

type Sync = MessagingProfile['sync']

const M = messages({
  en: {
    dry: 'Rehearsal mode is on, so Instagram is not touched', dryText: 'You can change and save everything here, but people will not see it in Instagram until the mode is switched off.', dryLink: 'About rehearsal mode',
    none: 'Nothing has been set from here yet', noneText: 'If another service has already set questions or a menu for this account, your version replaces them after you save.',
    sending: 'Your changes are being sent to Instagram', sendingText: 'This message changes by itself when Instagram answers.',
    done: 'Instagram has accepted everything', doneAt: (at: string) => `It was updated on ${at}.`, cleared: 'Your questions and menu are removed from Instagram',
    again: 'Send again', settings: 'Open the connection', details: 'Technical details', code: (n: number) => `Error number from Meta: ${n}`,
    next: (at: string) => `The server tries again by itself on ${at}.`, soon: 'The server tries again by itself.', stopped: 'The server has stopped trying. Press “Send again” to repeat.',
    offTitle: 'Saved here, but Instagram is not connected', off: 'Connect the account, and your changes go to Instagram by themselves.',
    tokenTitle: 'Instagram does not accept the access any more', token: 'Connect the account again, and your changes go to Instagram by themselves.',
    limitTitle: 'Instagram asked to wait', limit: 'It limits how often questions and menus can be changed.',
    downTitle: 'Instagram has not confirmed the change', down: 'The server could not reach Meta or did not get a clear answer.',
    rightTitle: 'The bot has no permission to manage messages', right: 'Connect the account again and leave all permissions on. After that your changes go to Instagram by themselves.',
    refusedTitle: 'Instagram refused your questions or menu', refused: 'Change the wording or the link and save again.',
  },
  ru: {
    dry: 'Включён режим репетиции, поэтому в Instagram ничего не меняется', dryText: 'Здесь можно всё менять и сохранять, но люди не увидят этого в Instagram, пока вы не выключите режим.', dryLink: 'Про режим репетиции',
    none: 'Отсюда пока ничего не настроено', noneText: 'Если вопросы или меню для этого аккаунта уже настроил другой сервис, после сохранения их заменит ваш вариант.',
    sending: 'Изменения отправляются в Instagram', sendingText: 'Когда Instagram ответит, эта надпись сменится сама.',
    done: 'Instagram всё принял', doneAt: (at: string) => `Последнее обновление: ${at}.`, cleared: 'Ваши вопросы и меню убраны из Instagram',
    again: 'Отправить ещё раз', settings: 'Открыть подключение', details: 'Технические подробности', code: (n: number) => `Номер ошибки от Meta: ${n}`,
    next: (at: string) => `Сервер сам попробует ещё раз ${at}.`, soon: 'Сервер сам попробует ещё раз.', stopped: 'Больше сервер сам не пробует. Чтобы повторить, нажмите «Отправить ещё раз».',
    offTitle: 'Здесь всё сохранено, но Instagram не подключён', off: 'Подключите аккаунт, и изменения сами уйдут в Instagram.',
    tokenTitle: 'Instagram больше не принимает доступ', token: 'Подключите аккаунт заново, и изменения сами уйдут в Instagram.',
    limitTitle: 'Instagram попросил подождать', limit: 'Он ограничивает, как часто можно менять вопросы и меню.',
    downTitle: 'Instagram не подтвердил изменения', down: 'Сервер не смог связаться с Meta или не получил понятного ответа.',
    rightTitle: 'У бота нет разрешения управлять сообщениями', right: 'Подключите аккаунт заново и оставьте все разрешения включёнными. После этого изменения сами уйдут в Instagram.',
    refusedTitle: 'Instagram не принял ваши вопросы или меню', refused: 'Измените текст или ссылку и сохраните ещё раз.',
  },
})

/** `login`: a new login repairs it, and the server then starts again without being asked. */
const CAUSES = {
  not_connected: { title: 'offTitle', text: 'off', login: true }, token_rejected: { title: 'tokenTitle', text: 'token', login: true },
  missing_permission: { title: 'rightTitle', text: 'right', login: true }, rate_limited: { title: 'limitTitle', text: 'limit', login: false },
  meta_unavailable: { title: 'downTitle', text: 'down', login: false }, rejected_by_meta: { title: 'refusedTitle', text: 'refused', login: false },
} as const satisfies Record<ProfileSyncError, object>

/** `dry`: the server is in rehearsal mode. `empty`: nothing is saved. `onAgain` is absent while there are unsaved changes. */
export function ProfileSync({ sync, dry, empty, busy, onAgain }: { sync: Sync; dry: boolean; empty: boolean; busy: boolean; onAgain?: () => void }) {
  const t = useMessages(M)
  const format = useFormat()
  const text = (title: string, more?: string) => <><strong>{title}</strong>{more && <p className="muted">{more}</p>}</>
  if (sync.status === 'applied' ? sync.dry_run : dry) return <Notice action={<a className="btn btn--secondary btn--s" href={href('settings', 'rehearsal')}>{t.dryLink}</a>}>{text(t.dry, t.dryText)}</Notice>
  if (sync.status === 'not_set') return <Notice>{text(t.none, t.noneText)}</Notice>
  if (sync.status === 'applied') return <Notice tone="ok">{text(empty ? t.cleared : t.done, sync.applied_at ? t.doneAt(format.dateTime(sync.applied_at)) : undefined)}</Notice>
  if (!sync.error) return <Notice>{text(t.sending, t.sendingText)}</Notice>

  const failed = sync.status === 'failed'
  const { code } = sync.error
  const cause = CAUSES[code]
  const next = sync.next_attempt_at ?? 0
  const then = failed ? (cause.login || code === 'rejected_by_meta' ? '' : t.stopped) : code === 'not_connected' ? '' : next > Date.now() / 1000 ? t.next(format.dateTime(next)) : t.soon
  return (
    <Notice tone={failed ? 'danger' : 'warn'}>
      {text(t[cause.title], `${t[cause.text]} ${then}`.trim())}
      {(cause.login || (failed && onAgain)) && <div className="notice__more settings__actions">
        {cause.login && <a className="btn btn--secondary btn--s" href={href('settings', 'account')}>{t.settings}</a>}
        {failed && onAgain && <Button size="s" busy={busy} onClick={onAgain}>{t.again}</Button>}
      </div>}
      {sync.meta_code !== null && <details className="more-info notice__more"><summary>{t.details}</summary><p>{t.code(sync.meta_code)}</p></details>}
    </Notice>
  )
}
