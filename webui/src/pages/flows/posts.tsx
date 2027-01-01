/** Which posts a comment trigger listens to: chosen by picture and caption, or by the number when there is nothing to choose from. */
import { useEffect, useMemo, useRef, useState } from 'react'
import { Check, ChevronDown, Images, Search, X } from 'lucide-react'
import { ApiError, call } from '../../client'
import { useChannel } from '../../lib/channel'
import { useErrorText } from '../../lib/data'
import { href } from '../../lib/router'
import { useCommon, useFormat, useLang, useMessages } from '../../i18n'
import type { MediaPage, Post } from '../../types'
import { Button, Dialog, Empty, Field, IconButton, Input, Notice, Skeleton } from '../../ui'
import { postNumber } from './checks'
import { Shot } from './steps'
import { M } from './text'

/** A person sees the first posts at once; the rest comes in big pages, and by itself only so far. */
const FIRST = 12, NEXT = 50, BY_ITSELF = 5

/** Loads page after page while `wanted` says that the right posts are not here yet. */
function usePosts(wanted: (posts: Post[]) => boolean) {
  const [state, setState] = useState<{ posts: Post[]; next: string | null; pages: number }>({ posts: [], next: null, pages: 0 })
  const [error, setError] = useState<unknown>(null)
  const [asked, setAsked] = useState(false)
  const { posts, next, pages } = state
  const more = pages === 0 || next !== null
  const loading = error === null && more && (asked || (pages < BY_ITSELF && wanted(posts)))
  useEffect(() => {
    if (!loading) return
    const abort = new AbortController()
    call<MediaPage>('/media', { signal: abort.signal, query: { limit: next ? NEXT : FIRST, after: next } }).then((page) => {
      if (abort.signal.aborted) return
      setAsked(false)
      setState((current) => {
        const known = new Set(current.posts.map((post) => post.id))
        return { posts: [...current.posts, ...page.items.filter((post) => !known.has(post.id))], next: page.next, pages: current.pages + 1 }
      })
    }, (reason: unknown) => { if (!abort.signal.aborted) { setAsked(false); setError(reason) } })
    return () => abort.abort()
  }, [loading, next, pages])
  return { posts, more, loading, error, first: pages === 0, load: () => { setError(null); setAsked(true) } }
}

const KIND = { image: 'postImage', video: 'postVideo', carousel: 'postCarousel', reel: 'postReel' } as const
const SHORTCODE = /instagram\.com\/(?:[\w.]+\/)?(?:p|reels?|tv)\/([\w-]+)/i

export function PostsField({ value, onChange }: { value: string[]; onChange: (next: string[]) => void }) {
  const t = useMessages(M)
  const { lang } = useLang()
  const { date } = useFormat()
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const link = SHORTCODE.exec(query)?.[1]
  const needle = link ?? query.trim().toLocaleLowerCase(lang)
  const fits = (post: Post) => link ? SHORTCODE.exec(post.permalink ?? '')?.[1] === link : post.caption.toLocaleLowerCase(lang).includes(needle)
  const feed = usePosts((posts) => open ? !posts.length || (!!needle && posts.filter(fits).length < (link ? 1 : FIRST)) : value.some((id) => !posts.some((post) => post.id === id)))
  const known = useMemo(() => new Map(feed.posts.map((post) => [post.id, post])), [feed.posts])
  const about = (post: Post) => [t[KIND[post.type]], post.timestamp !== null && date(post.timestamp)].filter(Boolean).join(', ')
  const toggle = (id: string) => onChange(value.includes(id) ? value.filter((item) => item !== id) : [...value, id])
  const shown = needle ? feed.posts.filter(fits) : feed.posts
  return (
    <>
      {value.length > 0 && <ul className="posts-chosen">
        {value.map((id) => {
          const post = known.get(id)
          return (
            <li key={id}>
              <Shot trusted url={post?.thumbnail_url ?? undefined} />
              <div><b className="truncate">{post ? post.caption || t.noCaption : t.postUnknown}</b><small className="truncate">{post ? about(post) : id}</small></div>
              <IconButton label={t.removePost} icon={X} size="s" onClick={() => toggle(id)} />
            </li>)
        })}
      </ul>}
      <Button icon={Images} className="self-start" onClick={() => setOpen(true)}>{t.choosePosts}</Button>
      {!value.length && <p className="field__error">{t.pPosts}</p>}
      <Dialog open={open} onClose={() => { setOpen(false); setQuery('') }} title={t.postsTitle} wide
        footer={<><span className="posts__count" role="status">{t.postsChosen(value.length)}</span><Button variant="primary" onClick={() => { setOpen(false); setQuery('') }}>{t.postsDone}</Button></>}>
        <Input icon={Search} type="search" value={query} aria-label={t.searchPosts} placeholder={t.searchPosts} onChange={(event) => setQuery(event.target.value)} />
        <div className="posts" aria-busy={feed.loading || undefined}>
          {shown.map((post) => (
            <button key={post.id} type="button" className="post" aria-pressed={value.includes(post.id)} onClick={() => toggle(post.id)}>
              <Shot trusted url={post.thumbnail_url ?? undefined} /><span className="post__mark" aria-hidden><Check size={14} /></span>
              <b>{post.caption || t.noCaption}</b><small>{about(post)}</small>
            </button>))}
          {feed.loading && Array.from({ length: feed.first ? 8 : 4 }, (_, index) => <div key={index} className="post" aria-hidden><Skeleton height={180} /><Skeleton width="80%" /></div>)}
        </div>
        {feed.error !== null && <Trouble error={feed.error} onRetry={feed.load} />}
        {!feed.loading && feed.error === null && !shown.length && <Empty icon={Images} title={needle ? t.postNotFound : t.noPosts} text={needle ? feed.more ? t.postNotFoundYet : t.postNotFoundText : t.noPostsText} />}
        {feed.more && !feed.loading && feed.error === null && <Button className="posts__more" onClick={feed.load}>{t.olderPosts}</Button>}
        <ByNumber key={String(feed.error !== null)} opened={feed.error !== null} onAdd={(id) => { if (!value.includes(id)) onChange([...value, id]) }} />
      </Dialog>
    </>
  )
}

/** One post that is already decided. */
export function PostLine({ id }: { id: string }) {
  const t = useMessages(M)
  const { date } = useFormat()
  const post = usePosts((posts) => !posts.some((item) => item.id === id)).posts.find((item) => item.id === id)
  return (
    <ul className="posts-chosen">
      <li><Shot trusted url={post?.thumbnail_url ?? undefined} />
        <div><b className="truncate">{post ? post.caption || t.noCaption : t.postNumber}</b><small className="truncate">{post ? [t[KIND[post.type]], post.timestamp !== null && date(post.timestamp)].filter(Boolean).join(', ') : id}</small></div></li>
    </ul>
  )
}

function Trouble({ error, onRetry }: { error: unknown; onRetry: () => void }) {
  const t = useMessages(M)
  const common = useCommon()
  const errorText = useErrorText()
  const code = error instanceof ApiError ? error.code : ''
  if (code === 'not_connected' || code === 'token_rejected') return (
    <Notice tone="warn" action={<a className="btn btn--secondary btn--s" href={href('settings', 'account')}>{t.toSettings}</a>}>{code === 'not_connected' ? t.postsNotConnected : t.postsRejected}</Notice>)
  return (
    <Notice tone="danger" action={<Button size="s" onClick={onRetry}>{common.retry}</Button>}>
      {code === 'meta_rate_limited' ? t.postsWait : code === 'meta_error' || code === 'meta_unavailable' ? t.postsNoAnswer : errorText(error)}
    </Notice>)
}

function ByNumber({ opened, onAdd }: { opened: boolean; onAdd: (id: string) => void }) {
  const t = useMessages(M)
  const common = useCommon()
  const [text, setText] = useState('')
  const [wrong, setWrong] = useState<'number' | 'foreign' | null>(null)
  const input = useRef<HTMLInputElement>(null)
  const { post_link } = useChannel()
  const add = () => {
    const found = postNumber(text, post_link)
    if ('problem' in found) { setWrong(found.problem); input.current?.focus(); return }
    onAdd(found.id)
    setText('')
  }
  return (
    <details className="extras" open={opened}><summary>{t.byNumber}<ChevronDown size={15} aria-hidden /></summary>
      <form className="posts__number" onSubmit={(event) => { event.preventDefault(); add() }}>
        <Field label={t.postNumber} hint={post_link ? t.vkPostHint : t.postIdsHint} error={wrong === 'foreign' ? t.pPostForeign : wrong ? t.pPostNumber : null}>{(props) => (
          <div><input {...props} ref={input} className="input" inputMode={post_link ? 'text' : 'numeric'} value={text} placeholder={post_link ? 'vk.com/wall-1_25' : '17900000000000001'} onChange={(event) => { setText(event.target.value); setWrong(null) }} />
            <Button type="submit" disabled={!text.trim()}>{common.add}</Button></div>)}</Field>
      </form>
    </details>
  )
}
