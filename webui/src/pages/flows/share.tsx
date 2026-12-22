/** A flow as a file: download it, open one, and see what is left to do after opening. */
import { useRef, useState, type ReactNode } from 'react'
import { Plus } from 'lucide-react'
import { ApiError, call, request } from '../../client'
import { messages, useMessages } from '../../i18n'
import { useChannel } from '../../lib/channel'
import { useErrorText } from '../../lib/data'
import { fileName, saveFile } from '../../lib/download'
import { go } from '../../lib/router'
import type { Field, Flow, TriggerType } from '../../types'
import { Button, Dialog, useFeedback } from '../../ui'
import { useRegistry } from './registry'
import { M as FLOWS } from './text'

export const M = messages({
  en: {
    download: 'Download as a file', open: 'Open a file', openText: 'A flow that somebody shared with you.',
    notSaved: 'The latest changes are not saved yet, so they would not get into the file. Try again in a moment.',
    badFile: 'This file has no flow in it, or it is damaged.', newer: 'This file was made in a newer version of the program. Update your server and open the file again.',
    opened: 'The flow is open as a draft. Look through it and publish.', title: 'The flow is open as a draft',
    lead: 'The file does not carry anything that belongs to the account of its author. This is what is left for you.',
    missing: 'Tags and fields that are not here yet', missingText: 'The flow relies on them and will not work until you create them.', create: 'Create them', created: 'The tags and fields are created.',
    number: 'number', bool: 'yes or no', cannot: (title: string) => `What ${title} cannot do`, triggers: (names: string) => `These triggers will never start here: ${names}. Choose another one.`,
    publicReply: 'There are no public comments here, so nobody gets the replies under a comment.', follower: 'Nobody can see here who follows you, so everyone goes to “Otherwise” in this condition.',
    choose: 'What to fill in', posts: 'Choose the posts the flow listens to.', lives: 'Add the number of your live.', link: 'Write a label for your link to the chat.', ad: 'Add the number or the label of your ad.', menuButton: 'Write the code of your menu button.',
    event: (name: string) => `Your site or service has to send the event “${name}”.`, value: 'Finish the condition: write what to compare with.', request: 'Write the address of your service and the data to send there.', flow: 'Choose the flow to start.', sequence: 'Choose your sequence.', assignee: 'Choose who takes the conversation. For now it is nobody.', product: 'Choose your own product in the steps about payment.', service: 'Choose the service people can book.',
    go: 'Go to the flow',
  },
  ru: {
    download: 'Скачать файлом', open: 'Открыть файл', openText: 'Сценарий, которым с вами поделились.',
    notSaved: 'Последние правки ещё не сохранены и не попали бы в файл. Попробуйте через пару секунд.',
    badFile: 'В этом файле нет сценария, или файл повреждён.', newer: 'Этот файл сделан в более новой версии программы. Обновите сервер и откройте файл снова.',
    opened: 'Сценарий открыт как черновик. Посмотрите его и опубликуйте.', title: 'Сценарий открыт как черновик',
    lead: 'В файл не попадает ничего, что относится к аккаунту автора. Вот что осталось сделать вам.',
    missing: 'Тегов и полей из сценария здесь ещё нет', missingText: 'Они нужны сценарию, и без них он не заработает.', create: 'Создать их', created: 'Теги и поля созданы.',
    number: 'число', bool: 'да или нет', cannot: (title: string) => `Чего не умеет ${title}`, triggers: (names: string) => `Эти запуски здесь никогда не сработают: ${names}. Выберите другой.`,
    publicReply: 'Здесь нет открытых комментариев, поэтому ответы под комментарием никому не придут.', follower: 'Здесь не видно, кто на вас подписан, поэтому в этом условии все пойдут по линии «Иначе».',
    choose: 'Что нужно заполнить', posts: 'Выберите посты, под которыми сценарий ждёт комментарии.', lives: 'Добавьте номер своего эфира.', link: 'Напишите метку для своей ссылки на чат.', ad: 'Добавьте номер или метку своей рекламы.', menuButton: 'Напишите код своей кнопки меню.',
    event: (name: string) => `Ваш сайт или сервис должен присылать событие «${name}».`, value: 'Допишите условие: с чем сравнивать.', request: 'Напишите адрес своего сервиса и данные, которые туда отправлять.', flow: 'Выберите, какой сценарий запустить.', sequence: 'Выберите свою цепочку.', assignee: 'Выберите, кто возьмёт диалог. Пока его не берёт никто.', product: 'Выберите свой товар в шагах, где говорится об оплате.', service: 'Выберите услугу, на которую записываются люди.',
    go: 'Перейти к сценарию',
  },
})

/** What an opened file still needs on this account, see FlowNeed in docs/openapi.yaml. */
interface Need { kind: string; path?: string; key?: string; type?: string }

/** The list opens a file, the constructor tells what is left: it waits here in between. */
let arrived: { id: string; needs: Need[] } | null = null
/** A flow cannot be larger than what the server accepts; indents may make the file bigger. */
const MAX_BYTES = 8 * 1024 * 1024

export function useDownloadFlow() {
  const { toast } = useFeedback()
  const errorText = useErrorText()
  return async (id: string, version?: number) => {
    try {
      const file = await call<{ title: string }>(`/flows/${encodeURIComponent(id)}/export`, { query: { version } })
      saveFile(`${JSON.stringify(file, null, 2)}\n`, fileName(file.title, 'json', id), 'application/json')
    } catch (error) { toast(errorText(error), 'danger') }
  }
}

/** `input` has to be on the page; `pick` opens the file chooser. */
export function useOpenFlow(): { input: ReactNode; pick: () => void; busy: boolean } {
  const t = useMessages(M)
  const { toast } = useFeedback()
  const errorText = useErrorText()
  const ref = useRef<HTMLInputElement>(null)
  const [busy, setBusy] = useState(false)
  const open = async (file: File | undefined) => {
    if (!file) return
    setBusy(true)
    try {
      if (file.size > MAX_BYTES) { toast(t.badFile, 'danger'); return }
      let body: unknown
      try { body = JSON.parse(await file.text()) } catch { toast(t.badFile, 'danger'); return }
      const { flow, needs } = await request<{ flow: Flow; needs: Need[] }>('POST', '/flows/import', { body })
      arrived = needs.length ? { id: flow.id, needs } : null
      if (!needs.length) toast(t.opened)
      go('flows', flow.id)
    } catch (error) {
      const refused = error instanceof ApiError && [400, 413, 422].includes(error.status)
      toast(!refused ? errorText(error) : error.details[0]?.path === '/version' && /newer/.test(error.details[0].message) ? t.newer : t.badFile, 'danger')
    } finally { setBusy(false) }
  }
  return {
    busy, pick: () => ref.current?.click(),
    input: <input ref={ref} type="file" accept="application/json,.json" hidden onChange={(event) => { void open(event.target.files?.[0]); event.target.value = '' }} />,
  }
}

/** Shown once over the constructor after a file was opened. */
export function Arrival({ id }: { id: string }) {
  const t = useMessages(M)
  const names = useMessages(FLOWS)
  const { title, channel } = useChannel()
  const { describe, createTag, createField } = useRegistry()
  const { toast } = useFeedback()
  const errorText = useErrorText()
  const [needs, setNeeds] = useState(() => arrived?.id === id ? arrived.needs : null)
  const [state, setState] = useState<'missing' | 'busy' | 'created'>('missing')
  if (!needs) return null
  const of = (kind: string) => needs.filter((need) => need.kind === kind)
  const missing = [...of('tag'), ...of('field')]
  const triggers = [...new Set(of('trigger').map((need) => describe.trigger({ id: '', type: need.type as TriggerType }).name))]
  const cannot = [triggers.length ? t.triggers(triggers.join(', ')) : '', of('public_reply').length ? t.publicReply : '', of('follower').length ? t.follower : ''].filter(Boolean)
  const SAY: Record<string, (need: Need) => string> = {
    posts: (need) => need.type === 'live_comment' ? t.lives : t.posts, link: () => t.link, ad: () => t.ad, menu_button: () => t.menuButton, event: (need) => t.event(need.key ?? ''), value: () => t.value,
    request: () => t.request, flow: () => t.flow, sequence: () => t.sequence, assignee: () => t.assignee, product: () => t.product, service: () => t.service,
  }
  const choose = [...new Set(needs.flatMap((need) => SAY[need.kind]?.(need) ?? []))]
  const close = () => { arrived = null; setNeeds(null) }
  const create = async () => {
    setState('busy')
    try {
      for (const { kind, key = '', type } of missing) {
        try { await (kind === 'tag' ? createTag(key, key) : createField(key, (type ?? 'text') as Field['type'], key)) } catch (error) {
          if (!(error instanceof ApiError && error.status === 409)) throw error         // somebody has just created it
        }
      }
      setState('created')
    } catch (error) { setState('missing'); toast(errorText(error), 'danger') }
  }
  return (
    <Dialog open onClose={close} title={t.title} footer={<Button variant="primary" onClick={close}>{t.go}</Button>}>
      <p className="muted">{t.lead}</p>
      {missing.length > 0 && <section className="arrival">
        <h3 role="status">{state === 'created' ? t.created : t.missing}</h3>
        <p className="arrival__chips">{missing.map((need) => <span key={`${need.kind}:${need.key}`} className="chip chip--plain">{need.key}<small>{need.kind === 'tag' ? names.tag.toLowerCase() : need.type === 'number' ? t.number : need.type === 'bool' ? t.bool : names.field.toLowerCase()}</small></span>)}</p>
        {state !== 'created' && <><p className="muted">{t.missingText}</p><Button size="s" icon={Plus} className="self-start" busy={state === 'busy'} onClick={() => void create()}>{t.create}</Button></>}
      </section>}
      {cannot.length > 0 && <section className="arrival"><h3>{t.cannot(channel === 'instagram' || channel === 'web' ? 'Instagram' : title)}</h3><ul>{cannot.map((text) => <li key={text}>{text}</li>)}</ul></section>}
      {choose.length > 0 && <section className="arrival"><h3>{t.choose}</h3><ul>{choose.map((text) => <li key={text}>{text}</li>)}</ul></section>}
    </Dialog>
  )
}
