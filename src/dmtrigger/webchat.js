/* DM Trigger: a chat for a site. No dependencies, no cookies, no requests to anybody but its own server. */
(() => {
  'use strict'
  const LOOK = /* settings */ {}
  const script = document.currentScript || document.querySelector('script[src*="/chat.js"]')
  if (!script || document.querySelector('site-chat')) return
  const BASE = new URL('chat/', script.src).href
  const STATE = 'site-chat:' + BASE
  const ru = /^ru\b/i.test(document.documentElement.lang || navigator.language)
  const T = ru ? {
    title: 'Чат', open: 'Открыть чат', unread: 'Открыть чат, есть новые сообщения', close: 'Закрыть чат', write: 'Напишите сообщение', send: 'Отправить',
    failed: 'Сообщение не отправлено.', busy: 'Чат сейчас перегружен. Попробуйте через минуту.',
    dead: 'Эта кнопка больше не работает. Напишите нам сообщение.', again: 'Отправить ещё раз', offline: 'Связь прервалась, подключаемся снова.',
    privacy: 'Как мы обращаемся с вашими данными',
  } : {
    title: 'Chat', open: 'Open the chat', unread: 'Open the chat, there are new messages', close: 'Close the chat', write: 'Write a message', send: 'Send',
    failed: 'The message was not sent.', busy: 'The chat is busy now. Please try again in a minute.',
    dead: 'This button does not work any more. Please write a message.', again: 'Send again', offline: 'The connection was lost. Trying again.',
    privacy: 'How we use your data',
  }

  const CSS = `
[hidden]{display:none !important}
*{box-sizing:border-box;margin:0}
.chat{all:initial;display:block;--bg:#fff;--soft:#f1f2f4;--line:#e0e2e6;--edge:#c6c9d0;--text:#17181b;--muted:#5d606a;--danger:#c93a30;--focus:#2166d6;
  --accent:var(--text);--ink:var(--bg);color:var(--text);font:15px/1.45 system-ui, sans-serif;color-scheme:light}
.chat[data-theme=dark]{--bg:#1b1c20;--soft:#2d2f35;--line:#2f3137;--edge:#4a4d55;--text:#f1f0ec;--muted:#a2a4ab;--danger:#ff7a70;--focus:#7fb2ff;color-scheme:dark}
button, textarea{font:inherit;color:inherit}
button{border:0;background:none;cursor:pointer}
svg{display:block;fill:none;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round}
:focus-visible{outline:2px solid var(--focus);outline-offset:2px}
.launcher, .icon, .send{display:grid;flex:none;place-items:center}
.launcher{position:fixed;z-index:2147483646;right:20px;bottom:calc(20px + env(safe-area-inset-bottom));width:56px;height:56px;border-radius:50%;
  background:var(--accent);color:var(--ink);box-shadow:0 0 0 1px rgb(255 255 255 / .16), 0 10px 28px -8px rgb(0 0 0 / .45), 0 2px 6px rgb(0 0 0 / .2)}
.badge{position:absolute;top:-2px;right:-2px;min-width:20px;height:20px;padding:0 5px;border-radius:10px;background:#c93a30;color:#fff;box-shadow:0 0 0 2px var(--bg);font-size:12px;font-weight:600;line-height:20px;text-align:center}
.panel{position:fixed;z-index:2147483647;right:20px;bottom:calc(88px + env(safe-area-inset-bottom));display:flex;flex-direction:column;width:384px;height:min(620px, calc(100vh - 112px));overflow:hidden;
  border:1px solid var(--line);border-radius:18px;background:var(--bg);box-shadow:0 28px 72px -16px rgb(0 0 0 / .4), 0 3px 12px rgb(0 0 0 / .12);animation:in .2s cubic-bezier(.2, .8, .2, 1)}
@keyframes in{from{opacity:0;transform:translateY(10px)} }
header{display:flex;align-items:center;gap:8px;min-height:56px;padding:8px 8px 8px 18px;border-bottom:1px solid var(--line)}
h2{flex:1;min-width:0;overflow:hidden;font-size:16px;font-weight:600;text-overflow:ellipsis;white-space:nowrap}
.icon{width:40px;height:40px;border-radius:10px;color:var(--muted)}
.icon:hover{background:var(--soft);color:var(--text)}
.log{flex:1;min-height:0;padding:18px 16px;overflow-y:auto;overscroll-behavior:contain}
.log > * + *{margin-top:6px}
.log > .own + .row:not(.own), .log > .row:not(.own) + .own{margin-top:14px}
.row{display:flex;flex-direction:column;align-items:flex-start}
.own{align-items:flex-end}
.bubble{max-width:85%;padding:9px 13px;border-radius:18px 18px 18px 6px;background:var(--soft);overflow-wrap:anywhere;white-space:pre-wrap}
.own .bubble{border-radius:18px 18px 6px 18px;background:var(--accent);color:var(--ink)}
.own.sending .bubble{opacity:.65}
.bubble a{color:inherit;text-underline-offset:2px}
.wide{width:85%}
.actions{display:grid;gap:6px;margin:9px -5px -1px}
.action{display:flex;align-items:center;justify-content:center;gap:7px;width:100%;min-height:40px;padding:7px 12px;border-radius:11px;background:var(--bg);color:var(--text) !important;font-size:14px;font-weight:600;line-height:1.3;text-decoration:none;white-space:normal}
.action:hover{box-shadow:inset 0 0 0 1px var(--edge)}
.action svg{flex:none;color:var(--muted)}
.replies{display:flex;flex-wrap:wrap;justify-content:flex-end;gap:6px}
.log > .replies{margin-top:12px}
.replies button{min-height:38px;padding:6px 15px;border:1px solid var(--edge);border-radius:19px;font-size:14px;font-weight:600}
.replies button:hover{background:var(--soft)}
.photo{display:block;max-width:85%;max-height:320px;border-radius:18px 18px 18px 6px;background:var(--soft)}
.cards{display:flex;gap:8px;width:calc(100% + 32px);margin:0 -16px;padding:3px 16px 6px;overflow-x:auto;scrollbar-width:thin}
.card{display:flex;flex:0 0 232px;flex-direction:column;overflow:hidden;border:1px solid var(--line);border-radius:14px}
.card img{display:block;width:100%;aspect-ratio:1.6;object-fit:cover;background:var(--soft)}
.card div{padding:11px 13px;overflow-wrap:anywhere}
.card strong{font-weight:600}
.card p{margin-top:3px;color:var(--muted);font-size:14px}
.card .actions{margin:auto 0 0;padding:0 8px 8px}
.card .action{background:var(--soft)}
.problem{margin-top:5px;color:var(--danger);font-size:13px;text-align:right}
.problem button{min-height:28px;padding:0 2px;color:var(--text);font-weight:600;text-decoration:underline;text-underline-offset:3px}
footer{padding:10px 12px 12px;border-top:1px solid var(--line)}
form{display:flex;align-items:flex-end;gap:4px;padding:4px;border:1px solid var(--edge);border-radius:14px}
form:focus-within{border-color:var(--focus);box-shadow:0 0 0 1px var(--focus)}
textarea{flex:1;min-width:0;height:36px;padding:7px 8px;border:0;background:none;resize:none}
.panel:focus, textarea:focus-visible{outline:none}
textarea::placeholder{color:var(--muted);opacity:1}
.send{width:36px;height:36px;border-radius:10px;background:var(--accent);color:var(--ink)}
.send:disabled{background:var(--soft);color:var(--muted);cursor:default}
.note{padding:0 6px 8px;color:var(--muted);font-size:13px}
.privacy{display:block;margin-top:9px;color:var(--muted);font-size:12px;text-align:center;text-underline-offset:2px}
@media (max-width: 479.98px) {
  .panel{inset:0;width:auto;height:100%;border:0;border-radius:0;padding:env(safe-area-inset-top) 0 env(safe-area-inset-bottom)}
  .open .launcher{display:none}
  textarea{font-size:16px}
}
@media (prefers-reduced-motion: reduce){.panel{animation:none} }`

  /* every text goes in as text, never as markup */
  const el = (tag, name, ...inside) => {
    const node = document.createElement(tag)
    if (name) node.className = name
    node.append(...inside)
    return node
  }
  const set = (node, attributes) => {
    for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value)
    return node
  }
  const shape = (tag, attributes) => set(document.createElementNS('http://www.w3.org/2000/svg', tag), attributes)
  const icon = (path, size = 20) => {
    const svg = shape('svg', { viewBox: '0 0 24 24', width: size, height: size, 'aria-hidden': true })
    svg.append(shape('path', { d: path }))
    return svg
  }
  const ICONS = { chat: 'M7.9 20A9 9 0 1 0 4 16.1L2 22Z', close: 'M18 6 6 18M6 6l12 12', send: 'M12 19V5M5 12l7-7 7 7', out: 'M7 17 17 7M8 7h9v9' }
  const button = (name, inside, press) => {
    const node = el('button', name, inside)
    node.type = 'button'
    node.addEventListener('click', press)
    return node
  }
  const safe = (address) => {
    try {
      const url = new URL(address)
      return /^https?:$/.test(url.protocol) ? url.href : null
    } catch { return null }
  }
  const link = (address, name, ...inside) =>
    set(el('a', name, ...inside), { href: address, target: '_blank', rel: 'noopener noreferrer' })
  const withLinks = (text) => text.split(/(https?:\/\/[^\s<>"]*[^\s<>".,!?;:)\]}'»])/).map((part, n) => n % 2 && safe(part) ? link(safe(part), '', part) : part)

  /* what the browser remembers: the key of the conversation and the last message seen */
  let memory = {}, stored = true
  const read = () => { try { return JSON.parse(localStorage.getItem(STATE)) || {} } catch { return {} } }
  const load = () => stored ? read() : memory
  const save = (state) => {
    memory = state
    try {
      localStorage.setItem(STATE, JSON.stringify(state))
      stored = true
    } catch {  // full or forbidden: this page remembers by itself, and a dead key must not come back
      stored = false
      try { if (read().key !== state.key) localStorage.removeItem(STATE) } catch { /* forbidden */ }
    }
  }

  async function api(method, path, body, limit = 15000, stop = new AbortController()) {
    const headers = {}, { key } = load()
    let late = false
    const clock = setTimeout(() => { late = true; stop.abort() }, limit)  // a lost network leaves a request open for ever
    if (key) headers.Authorization = 'Bearer ' + key
    if (body) headers['Content-Type'] = 'application/json'
    try {
      const answer = await fetch(BASE + path, { method, headers, body: body && JSON.stringify(body), signal: stop.signal, cache: 'no-store', credentials: 'omit' })
      if (answer.ok) return await answer.json()
      throw { status: answer.status, wait: Number(answer.headers.get('Retry-After')) }
    } catch (reason) { throw late ? { late } : reason } finally { clearTimeout(clock) }
  }
  const send = (path, body) => api('POST', path, body).catch((reason) => {
    if (reason.late) return api('POST', path, body)
    throw reason
  })
  async function session() {
    if (load().key) return
    const { key } = await send('session')
    if (!load().key) save({ key, seen: 0 })  // unless another tab was faster
    if (shown) start()
    shown = load().key
  }

  const host = el('site-chat')  // a name of its own: the styles of the site for a div do not reach it
  const root = host.attachShadow({ mode: 'open' })
  try {
    const sheet = new CSSStyleSheet()  // works under a strict Content-Security-Policy
    sheet.replaceSync(CSS)
    root.adoptedStyleSheets = [sheet]
  } catch { root.append(el('style', '', CSS)) }
  const title = LOOK.title || T.title
  const chat = el('div', 'chat'), panel = el('section', 'panel'), log = el('div', 'log'), note = el('p', 'note'), field = el('textarea'), form = el('form')
  const launcher = button('launcher', icon(ICONS.chat, 25), () => toggle(!open)), badge = el('span', 'badge'), shut = button('icon', icon(ICONS.close), () => toggle(false)), submit = el('button', 'send', icon(ICONS.send))
  const footer = el('footer', '', note, form)
  chat.lang = ru ? 'ru' : 'en'
  launcher.append(badge)
  set(launcher, { 'aria-expanded': false })
  set(panel, { role: 'dialog', 'aria-label': title, tabindex: -1 })
  set(log, { role: 'log', 'aria-live': 'polite' })
  set(note, { role: 'status' })
  set(field, { rows: 1, maxlength: 1000, placeholder: T.write, 'aria-label': T.write })
  set(shut, { 'aria-label': T.close })
  set(submit, { 'aria-label': T.send })
  form.append(field, submit)
  if (safe(LOOK.privacy_url)) footer.append(link(safe(LOOK.privacy_url), 'privacy', T.privacy))
  panel.append(el('header', '', el('h2', '', title), shut), log, footer)
  chat.append(launcher, panel)
  root.append(chat)
  badge.hidden = note.hidden = panel.hidden = true
  submit.disabled = true

  /* the site decides between light and dark, the owner's colour gets readable text */
  const light = (r, g, b) => [r, g, b].reduce((sum, part, n) => sum + (part <= .04045 ? part / 12.92 : ((part + .055) / 1.055) ** 2.4) * [.2126, .7152, .0722][n], 0)
  const isDark = () => {
    for (const node of [document.body, document.documentElement]) {
      const color = getComputedStyle(node).backgroundColor, [a, b, c, alpha = 1] = (color.match(/[\d.]+(?:e-?\d+)?/g) || [0, 0, 0, 0]).map(Number)
      if (alpha < .5) continue
      if (color.startsWith('rgb')) return light(a / 255, b / 255, c / 255) < .2
      return color.startsWith('ok') ? a < .55 : color.startsWith('l') ? a < 50 : light(a, b, c) < .2
    }
    const scheme = getComputedStyle(document.documentElement).colorScheme
    return /dark/.test(scheme) && (!/light/.test(scheme) || matchMedia('(prefers-color-scheme: dark)').matches)
  }
  const paint = () => { chat.dataset.theme = isDark() ? 'dark' : 'light' }
  if (/^#[\da-f]{6}$/i.test(LOOK.color)) {
    const shine = light(...[1, 3, 5].map((at) => parseInt(LOOK.color.slice(at, at + 2), 16) / 255))
    chat.style.setProperty('--accent', LOOK.color)
    chat.style.setProperty('--ink', 1.05 / (shine + .05) >= (shine + .05) / .0588 ? '#fff' : '#17181b')
  }

  const phone = matchMedia('(max-width: 479.98px)')
  const waiting = new Map()  // our messages the server has not given back yet, by their own id
  let shown  // the key of the conversation on the screen
  let open = false, last = 0, unread = [], queue = Promise.resolve(), poller = null, timer = 0, fails = 0, beat = Date.now()

  const aim = () => (matchMedia('(pointer: coarse)').matches ? panel : field).focus()  // no keyboard unasked
  const toEnd = () => { log.scrollTop = log.scrollHeight }
  const nearEnd = () => log.scrollHeight - log.scrollTop - log.clientHeight < 120
  const steady = (change) => {  // who reads the end stays there
    const stay = nearEnd()
    change()
    if (stay) toEnd()
  }
  const picture = (address, name) => {
    if (!(address = safe(address))) return ''
    const image = set(el('img', name), { alt: '', referrerpolicy: 'no-referrer' })
    image.addEventListener('load', () => { if (nearEnd() || image.height > 100) toEnd() }, { once: true })
    image.addEventListener('error', () => image.remove(), { once: true })
    image.src = address
    return image
  }
  /* first what the server has numbered, in its order, then our messages it has not given back yet */
  function add(node) {
    const next = node.matches('.pending') ? null : log.querySelector('.pending')
    steady(() => {
      log.querySelectorAll('.replies').forEach((old) => old.remove())
      if (node.parentNode !== log || next?.compareDocumentPosition(node) & 4) log.insertBefore(node, next)
    })
  }
  const actions = (message, buttons) => el('div', 'actions', ...buttons.map((item) => {
    const address = 'url' in item && safe(item.url)
    if (address) return link(address, 'action', item.title, icon(ICONS.out, 15))
    return button('action', item.title, () => press(message, item))
  }))
  function show(message) {
    if (message.id <= last) return
    last = message.id
    if (message.from === 'visitor') {
      const mine = waiting.get(message.client_id)
      waiting.delete(message.client_id)
      mine?.classList.remove('pending', 'sending')
      mine?.querySelector('.problem')?.remove()
      return add(mine || said(message.text, 'row own'))
    }
    const row = el('div', 'row'), { text, image, buttons = [], replies = [], cards = [] } = message
    if (text) {
      const bubble = el('div', buttons.length ? 'bubble wide' : 'bubble', ...withLinks(text))
      if (buttons.length) bubble.append(actions(message, buttons))
      row.append(bubble)
    }
    row.append(picture(image, 'photo'))
    if (cards.length) {
      const strip = el('div', 'cards', ...cards.map((card) => {
        const about = el('div', '', el('strong', '', card.title))
        if (card.subtitle) about.append(el('p', '', card.subtitle))
        const node = el('article', 'card', picture(card.image_url, ''), about)
        if (card.buttons.length) node.append(actions(message, card.buttons))
        return node
      }))
      if (cards.length > 1) strip.tabIndex = 0
      row.append(strip)
    }
    add(row)
    if (replies.length) steady(() => row.after(el('div', 'replies', ...replies.map((item) => button('', item.title, () => { press(message, item); aim() })))))
    unread.push(message.id)
  }
  const said = (text, name) => el('div', name, el('div', 'bubble', ...withLinks(text)))
  function look() {  // what is on the screen now counts as seen
    let { key, seen = 0 } = load()
    if (open && !document.hidden && key && key === shown && last > seen) save({ key, seen: seen = last })
    unread = unread.filter((id) => id > seen)  // another tab may have shown them
    badge.hidden = !unread.length
    badge.textContent = unread.length > 9 ? '9+' : unread.length
    set(launcher, { 'aria-label': open ? T.close : unread.length ? T.unread : T.open })
  }
  function start() {  // an empty conversation; what has not reached the server yet stays
    rest()
    const kept = [...waiting].filter(([, row]) => row.matches('.sending') || row.querySelector('.problem'))
    log.replaceChildren(...LOOK.greeting ? [said(LOOK.greeting, 'row')] : [])
    waiting.clear()
    for (const [id, row] of kept) { waiting.set(id, row); add(row) }
    shown = load().key
    last = 0
    unread = []
    look()
  }

  /* sending: one after another; a repeat carries the same id, so nothing arrives twice */
  const press = (message, item) => post({ message: message.id, button: item.press }, item.title)
  function post(body, text) {
    const id = Array.from(crypto.getRandomValues(new Uint8Array(12)), (part) => part.toString(16).padStart(2, '0')).join('')
    const row = said(text, 'row own pending'), { key } = load()
    waiting.set(id, row)
    add(row)
    toEnd()
    const attempt = () => {
      row.classList.add('sending')
      row.querySelector('.problem')?.remove()
      queue = queue.then(() => deliver({ id, ...body }, key, row, attempt))
    }
    attempt()
  }
  async function deliver(body, key, row, again) {
    const press = 'button' in body
    const go = async () => {
      if (press && load().key !== key) throw { status: 422 }  // its message went with the old conversation
      await session()
      const used = load().key
      await send('messages', body).catch((reason) => {
        if (reason.status === 401 && load().key === used) { save({}); start() }  // deleted on the server
        throw reason
      })
    }
    try {
      await go().catch((reason) => { if (reason.status === 401) return go(); throw reason })
      if (!poller) poll()
    } catch (reason) {
      if (waiting.has(body.id)) {  // otherwise it has arrived after all
        const dead = reason.status === 422, text = dead && press ? T.dead : reason.status === 429 ? T.busy : T.failed
        const problem = set(el('p', 'problem', text), { role: 'alert' })
        if (dead) { waiting.delete(body.id); row.classList.remove('pending') } else problem.append(' ', button('', T.again, () => { aim(); again() }))
        steady(() => row.append(problem))
      }
    }
    row.classList.remove('sending')
  }

  /* an open chat waits for the answer, a closed one looks in every half a minute; `poller` is the request on its way */
  function rest() {
    clearTimeout(timer)
    poller?.abort()
    poller = null
  }
  async function poll() {
    rest()
    const { key } = load(), live = open, began = Date.now()
    if (document.hidden || !key) return
    const mine = poller = new AbortController()
    const got = await api('GET', `messages?after=${last}${live ? '' : '&wait=0'}`, null, live ? 30000 : 15000, mine).catch((reason) => ({ reason }))
    if (poller !== mine) return  // stopped, or another one has begun
    poller = null
    let pause
    try {
      if (got.reason) throw got.reason
      set(log, { 'aria-busy': !last })
      got.messages.forEach(show)
      set(log, { 'aria-busy': false })
      fails = 0
      note.hidden = true
      look()
      pause = got.messages.length || (live && Date.now() - began > 1500) ? 0 : live ? 4000 : 30000
    } catch (reason) {
      if (reason.status === 401) {
        if (load().key === key) save({})
        start()
        return poll()  // where another tab has begun a new conversation
      }
      pause = Math.max((reason.wait || 0) * 1000, Math.min(30000, 1000 * 2 ** fails++))
      note.textContent = T.offline
      note.hidden = fails < 2
    }
    timer = setTimeout(poll, pause)
  }
  function wake() {
    beat = Date.now()
    look()
    poll()
  }

  let scroll = null
  function fit() {  // the keyboard of a phone must not cover the field
    const full = open && phone.matches, view = window.visualViewport, page = document.documentElement.style
    Object.assign(panel.style, full && view ? { height: view.height + 'px', top: view.offsetTop + 'px', bottom: 'auto' } : { height: '', top: '', bottom: '' })
    set(panel, { 'aria-modal': full })
    if (full && scroll === null) { scroll = page.overflow; page.overflow = 'hidden' }
    if (!full && scroll !== null) { page.overflow = scroll; scroll = null }
  }
  function toggle(next) {
    if (open === next) return
    open = next
    panel.hidden = !open
    chat.classList.toggle('open', open)
    set(launcher, { 'aria-expanded': open })
    set(launcher.querySelector('path'), { d: open ? ICONS.close : ICONS.chat })
    paint()
    fit()
    look()
    if (open) {
      toEnd()
      aim()
    } else launcher.focus()
    poll()
  }
  const grow = () => {
    submit.disabled = !field.value.trim()
    steady(() => {
      field.style.height = '36px'
      field.style.height = Math.min(132, field.scrollHeight) + 'px'
    })
  }
  field.addEventListener('input', grow)
  field.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) { event.preventDefault(); form.requestSubmit() }
  })
  form.addEventListener('submit', (event) => {
    event.preventDefault()
    const text = field.value.trim()
    if (!text) return
    field.value = ''
    grow()
    field.focus()
    post({ text }, text)
  })
  chat.addEventListener('keydown', (event) => {
    event.stopPropagation()  // shortcuts of the site must not catch what a person types here
    if (event.key === 'Escape' && open) return toggle(false)
    if (event.key !== 'Tab' || !open || !phone.matches) return
    const stops = [...panel.querySelectorAll('button:not(:disabled), a[href], textarea, [tabindex="0"]')], at = event.shiftKey ? 0 : stops.length - 1
    if (root.activeElement === stops[at] || (event.shiftKey && root.activeElement === panel)) { event.preventDefault(); stops[stops.length - 1 - at].focus() }
  })
  document.addEventListener('visibilitychange', wake)
  window.addEventListener('online', wake)
  setInterval(() => { if (Date.now() - beat > 30000) wake(); else beat = Date.now() }, 5000)  // a gap: the computer has slept
  window.addEventListener('storage', () => {
    if (load().key === shown) return look()
    start()
    poll()
  })
  phone.addEventListener('change', fit)
  for (const event of ['resize', 'scroll']) window.visualViewport?.addEventListener(event, fit)
  matchMedia('(prefers-color-scheme: dark)').addEventListener('change', paint)

  function mount() {
    document.body.append(host)
    const watch = new MutationObserver(() => { paint(); setTimeout(paint, 400) })
    for (const node of [document.documentElement, document.body]) watch.observe(node, { attributes: true, attributeFilter: ['class', 'style', 'data-theme'] })
    paint()
    start()
    poll()
  }
  document.body ? mount() : document.addEventListener('DOMContentLoaded', mount)
})()
