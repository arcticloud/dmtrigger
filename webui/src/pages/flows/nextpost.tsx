/** The post behind "the next one": what the published flow waits for, or the post it has found. */
import { call } from '../../client'
import { useResource, type Resource } from '../../lib/data'
import { useCommon, useMessages } from '../../i18n'
import type { Flow, FlowSpec } from '../../types'
import { Button, Skeleton } from '../../ui'
import { usePolling } from '../../ui/hooks'
import type { Editor } from './editor'
import { PostLine } from './posts'
import { M } from './text'

export type NextPosts = Resource<Flow>
const entryOf = (flow: Flow | undefined, triggerId?: string) => flow?.next_media?.find((item) => item.trigger_id === triggerId)
export const nextPostOf = (posts: NextPosts, triggerId?: string) => entryOf(posts.data, triggerId)?.media_id ?? null

/** Reads the flow again after each publication and stop, and while it waits for a post. */
export function useNextPosts({ id, live, running, stopped }: Editor, spec: FlowSpec): NextPosts {
  const wanted = spec.triggers.some((trigger) => trigger.match?.next_media)
  const posts = useResource<Flow>(wanted ? `next-post:${id}:${live?.version ?? (running ? 'live' : stopped ? 'stopped' : 'draft')}` : null,
    (signal) => call<Flow>(`/flows/${encodeURIComponent(id)}`, { signal }))
  const { data } = posts
  usePolling(posts.reload, 30_000, wanted && (!data || (data.status === 'live' && !!data.next_media?.some((item) => !item.media_id))))
  return posts
}

export function NextPost({ posts, triggerId, onAnew }: { posts: NextPosts; triggerId: string; onAnew: () => void }) {
  const t = useMessages(M)
  const common = useCommon()
  const { data: flow, error, reload } = posts
  if (!flow) return error === undefined || posts.loading ? <Skeleton height={38} /> : <>
    <p className="field__error" role="alert">{t.nextPostFailed}</p>
    <Button size="s" className="self-start" onClick={reload}>{common.retry}</Button>
  </>
  const entry = entryOf(flow, triggerId)
  const stopped = flow.status === 'stopped'
  if (!entry?.media_id) return <p className="field__hint" role="status">{!entry ? t.nextPostDraft : stopped ? t.nextPostStopped : t.nextPostWaits}</p>
  return <>
    <PostLine id={entry.media_id} />
    <p className="field__hint" role="status">{stopped ? t.nextPostFoundStopped : t.nextPostFound}</p>
    <Button size="s" className="self-start" onClick={onAnew}>{t.nextPostAnew}</Button>
  </>
}
