import { useState } from 'react'
import { Ban, Copy, Pause, Pencil, Play, Trash2 } from 'lucide-react'
import { messages, plural, useCommon, useFormat, useMessages } from '../../i18n'
import { useErrorText } from '../../lib/data'
import { useRole } from '../../lib/role'
import { go } from '../../lib/router'
import type { Broadcast } from '../../types'
import { Badge, Button, IconButton, Notice, useFeedback } from '../../ui'
import { useChannel } from '../../lib/channel'
import { useAccountName } from '../../ui/hooks'
import { ChatPreview } from '../../ui/Message'
import { BackLink, Meter } from './parts'
import { act, create, isPlanned, remove, results, toForm, TONE, useAudienceText, useStatusWords, type Registries } from './model'

const M = messages({
  en: {
    pause: 'Pause', resume: 'Continue', cancel: 'Cancel', copy: 'Make a copy', copyName: (name: string) => `${name} (copy)`,
    pauseDone: 'Paused. Nobody gets the message until you continue.', resumeDone: 'The broadcast continues', cancelDone: 'The broadcast is cancelled', copyDone: 'Here is a copy to edit',
    cancelTitle: 'Cancel this broadcast?', cancelText: 'Those who have already received the message keep it. Nobody else will get it, and the broadcast cannot be started again.', cancelAction: 'Cancel the broadcast', keep: 'Keep it',
    soon: (at: string, ago: string) => `Goes out ${at} (${ago}). People are chosen at that moment.`, starting: 'Starting now.',
    pausedSoon: 'It will not start until you continue. If its time passes, it goes out right after you continue.',
    pausedNow: 'Nobody gets the message until you continue. Those whose 24 hours run out meanwhile will not get it.',
    change: 'Change', late: 'This broadcast has already started, so it can no longer be changed.',
    remove: 'Delete the broadcast', removeTitle: 'Delete this broadcast?', removeText: 'It disappears from the list together with its results. The messages people have received stay with them.', removed: 'The broadcast is deleted',
    got: (n: number): string => n === 1 ? 'person got the message' : 'people got the message', ofAll: (total: string) => `out of ${total}`,
    nobody: 'Nobody could be reached', nobodyText: 'At the moment of sending none of the chosen people had written to you in the last 24 hours. Send it again when there are fresh conversations.',
    pausedFree: 'Nobody gets the message until you continue.', nobodyFree: 'At the moment of sending nobody matched the conditions.', failedFree: 'Instagram refused the message. It does that when a person blocked the bot.',
    before: 'It was cancelled before anyone got it.',
    notAllowed: 'The server cancelled this broadcast, because Instagram allows broadcasts only under a contract.',
    waiting: 'Still waiting', waitingText: 'They get the message in turn, so Instagram does not limit your account.',
    failed: 'Not delivered', failedText: 'Their 24 hours ran out before their turn came, or Instagram refused the message. It does that when a person closed their messages or blocked the account.',
    unconfirmed: 'Not confirmed', unconfirmedText: 'The connection broke while sending. The message may have arrived, so it is not sent again.',
    cancelled: 'Not sent', cancelledText: 'The broadcast was cancelled, or these people no longer matched.',
    broken: 'The broadcast stopped because of an error on the server. Make a copy and send it to those who are left.',
    who: 'Who', when: 'When', started: 'Started', finished: 'Finished', message: 'Message',
  },
  ru: {
    pause: 'На паузу', resume: 'Продолжить', cancel: 'Отменить', copy: 'Сделать копию', copyName: (name: string) => `${name} (копия)`,
    pauseDone: 'Рассылка на паузе. Пока вы её не продолжите, сообщение никому не придёт.', resumeDone: 'Рассылка продолжается', cancelDone: 'Рассылка отменена', copyDone: 'Это копия, её можно менять',
    cancelTitle: 'Отменить рассылку?', cancelText: 'У тех, кто уже получил сообщение, оно останется. Остальным оно не придёт, и запустить эту рассылку снова будет нельзя.', cancelAction: 'Отменить рассылку', keep: 'Оставить',
    soon: (at: string, ago: string) => `Уйдёт ${at} (${ago}). Кому написать, бот определит в этот момент.`, starting: 'Сейчас начнётся.',
    pausedSoon: 'Рассылка не начнётся, пока вы её не продолжите. Если её время пройдёт, она уйдёт сразу после этого.',
    pausedNow: 'Пока вы не продолжите, сообщение никому не придёт. Если у кого-то за это время закончатся 24 часа, он его не получит.',
    change: 'Изменить', late: 'Эта рассылка уже началась, поэтому изменить её нельзя.',
    remove: 'Удалить рассылку', removeTitle: 'Удалить эту рассылку?', removeText: 'Она исчезнет из списка вместе с результатами. Сообщения, которые люди уже получили, останутся у них.', removed: 'Рассылка удалена',
    got: (n: number) => plural(n, 'человек получил сообщение', 'человека получили сообщение', 'человек получили сообщение'), ofAll: (total: string) => `из ${total}`,
    nobody: 'Написать было некому', nobodyText: 'В момент отправки никто из выбранных людей не писал вам последние 24 часа. Отправьте рассылку снова, когда появятся свежие диалоги.',
    pausedFree: 'Пока вы не продолжите, сообщение никому не придёт.', nobodyFree: 'В момент отправки под условия никто не подошёл.', failedFree: 'Instagram не принял сообщение. Так бывает, когда человек заблокировал бота.',
    before: 'Рассылку отменили раньше, чем её кто-то получил.',
    notAllowed: 'Сервер отменил эту рассылку, потому что Instagram разрешает рассылки только по договору.',
    waiting: 'Ещё ждут', waitingText: 'Сообщения уходят по очереди, чтобы Instagram не ограничил ваш аккаунт.',
    failed: 'Не доставлено', failedText: 'Их 24 часа закончились раньше, чем подошла очередь, или Instagram не принял сообщение. Так бывает, когда человек закрыл личные сообщения или заблокировал аккаунт.',
    unconfirmed: 'Без подтверждения', unconfirmedText: 'Во время отправки пропала связь. Сообщение могло дойти, поэтому повторно бот его не отправляет.',
    cancelled: 'Не отправлено', cancelledText: 'Рассылку отменили, или эти люди перестали подходить под условия.',
    broken: 'Рассылка остановилась из-за ошибки на сервере. Сделайте копию и отправьте её тем, кто остался.',
    who: 'Кому', when: 'Когда', started: 'Началась', finished: 'Закончилась', message: 'Сообщение',
  },
})

export function Results({ broadcast, known, late, onChange }: { broadcast: Broadcast; known?: Registries; late: boolean; onChange: (next: Broadcast) => void }) {
  const t = useMessages(M)
  const common = useCommon()
  const status = useStatusWords()
  const format = useFormat()
  const errorText = useErrorText()
  const audienceText = useAudienceText()
  const account = useAccountName()
  const { window_hours } = useChannel()
  const { canEdit } = useRole()
  const { toast, confirm } = useFeedback()
  const [busy, setBusy] = useState<string | null>(null)
  const form = toForm(broadcast)
  const { total, delivered, ...rest } = results(broadcast)
  const { status: state, scheduled_at: at, started_at: started, finished_at: finished } = broadcast

  const run = async (action: 'pause' | 'resume' | 'cancel', done: string) => {
    setBusy(action)
    try { onChange(await act(broadcast.id, action)); toast(done) } catch (error) { toast(errorText(error), 'danger') } finally { setBusy(null) }
  }
  const cancel = async () => {
    if (await confirm({ title: t.cancelTitle, text: t.cancelText, action: t.cancelAction, keep: t.keep, danger: true })) await run('cancel', t.cancelDone)
  }
  const copy = async () => {
    if (!broadcast.spec) return
    setBusy('copy')
    try {
      const next = await create({ ...broadcast.spec, name: t.copyName(broadcast.name).slice(0, 120) })
      toast(t.copyDone)
      go('broadcasts', next.id)
    } catch (error) { toast(errorText(error), 'danger'); setBusy(null) }
  }

  const erase = async () => {
    if (!await confirm({ title: t.removeTitle, text: t.removeText, action: common.delete, danger: true })) return
    try { await remove(broadcast.id); toast(t.removed); go('broadcasts') } catch (error) { toast(errorText(error), 'danger') }
  }

  const live = state === 'scheduled' || state === 'running' || state === 'paused'
  const groups = (['waiting', 'failed', 'unconfirmed', 'cancelled'] as const).filter((key) => rest[key] > 0)
  return (
    <div className="page">
      <BackLink />
      <header className="compose-head">
        <h1 className="compose-head__title">{broadcast.name}</h1>
        <Badge tone={TONE[state]}>{status[state]}</Badge>
        <span className="compose-head__space" />
        {canEdit && <>
          {isPlanned(broadcast) && <Button icon={Pencil} onClick={() => go('broadcasts', broadcast.id, 'edit')}>{t.change}</Button>}
          {state === 'paused' ? <Button variant="primary" icon={Play} busy={busy === 'resume'} onClick={() => void run('resume', t.resumeDone)}>{t.resume}</Button>
            : live && <Button icon={Pause} busy={busy === 'pause'} onClick={() => void run('pause', t.pauseDone)}>{t.pause}</Button>}
          {live ? <Button variant="danger" icon={Ban} busy={busy === 'cancel'} onClick={() => void cancel()}>{t.cancel}</Button>
            : <><Button icon={Copy} busy={busy === 'copy'} onClick={() => void copy()}>{t.copy}</Button><IconButton label={t.remove} icon={Trash2} onClick={() => void erase()} /></>}
        </>}
      </header>
      <div className="compose">
        <div className="results">
          {late && <Notice tone="warn">{t.late}</Notice>}
          {state === 'failed' && <Notice tone="danger">{t.broken}</Notice>}
          {broadcast.reason === 'mailings_not_allowed' && <Notice tone="warn">{t.notAllowed}</Notice>}
          {state === 'paused' && <Notice tone="warn">{started ? window_hours ? t.pausedNow : t.pausedFree : t.pausedSoon}</Notice>}
          {state === 'scheduled' && at && <Notice>{at > Date.now() / 1000 ? t.soon(format.dateTime(at), format.ago(at)) : t.starting}</Notice>}
          {total > 0 ? (
            <section className="results__main">
              <p><strong>{format.number(delivered)}</strong> {t.got(delivered)} <span className="faint">{t.ofAll(format.number(total))}</span></p>
              <Meter share={delivered / total} />
              {groups.length > 0 && <dl>{groups.map((key) => <div key={key}><dt>{t[key]}<strong className="num">{format.number(rest[key])}</strong></dt><dd>{key === 'failed' && !window_hours ? t.failedFree : t[`${key}Text`]}</dd></div>)}</dl>}
            </section>
          ) : state === 'done' ? <section className="results__main"><h2>{t.nobody}</h2><p className="muted">{window_hours ? t.nobodyText : t.nobodyFree}</p></section>
            : state === 'cancelled' && <section className="results__main"><p className="muted">{t.before}</p></section>}
          <dl className="summary">
            <dt>{t.who}</dt><dd>{audienceText(form.audience, known)}</dd>
            {started ? <><dt>{t.started}</dt><dd>{format.dateTime(started)}</dd></> : at && <><dt>{t.when}</dt><dd>{format.dateTime(at)}</dd></>}
            {finished && <><dt>{state === 'cancelled' ? status.cancelled : t.finished}</dt><dd>{format.dateTime(finished)}</dd></>}
          </dl>
        </div>
        <aside className="compose__side"><h2>{t.message}</h2><ChatPreview label={t.message} account={account} fields={known?.fields} items={[{ id: broadcast.id, message: form.message }]} /></aside>
      </div>
    </div>
  )
}
