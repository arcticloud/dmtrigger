/** Loads modules of the panel the way a browser does, over a made-up address, storage and server. No extra packages. */
import { fileURLToPath } from 'node:url'
import { after } from 'node:test'
import { createServer } from 'vite'

const vite = await createServer({
  root: fileURLToPath(new URL('..', import.meta.url)), appType: 'custom', logLevel: 'error',
  server: { middlewareMode: true, hmr: false, ws: false, watch: null }, optimizeDeps: { noDiscovery: true, include: [] },
})
after(() => vite.close())

export class Storage {
  constructor(kept = {}) { this.kept = new Map(Object.entries(kept)) }
  get length() { return this.kept.size }
  key(at) { return [...this.kept.keys()][at] ?? null }
  getItem(name) { return this.kept.get(name) ?? null }
  setItem(name, value) { this.kept.set(name, String(value)) }
  removeItem(name) { this.kept.delete(name) }
  clear() { this.kept.clear() }
}

/** Opens `path` in a tab. `server` answers `METHOD /path` with [status, body], or a promise of it that may never settle;
 *  `asked` lists what it was asked for. */
export function open(path, { session = {}, local = {}, language = 'en-US', server = {} } = {}) {
  const location = { url: new URL(path, 'https://panel.example'), reloads: 0, reload() { this.reloads += 1 } }
  for (const part of ['href', 'origin', 'pathname', 'search', 'hash']) Object.defineProperty(location, part, { get: () => location.url[part] })
  const asked = []
  const tab = {
    location, asked, sessionStorage: new Storage(session), localStorage: new Storage(local),
    history: { replaceState: (_state, _title, to) => { location.url = new URL(to, location.url) } },
    /** A fresh copy of a module, as after loading the page. The modules it uses are shared with the next `load`. */
    load: (file) => vite.ssrLoadModule(`/src/${file}`),
  }
  const fakes = {
    window: Object.assign(new EventTarget(), { location, history: tab.history }), location, history: tab.history,
    sessionStorage: tab.sessionStorage, localStorage: tab.localStorage, navigator: { language },
    fetch: async (url, init = {}) => {
      const name = `${init.method ?? 'GET'} ${new URL(url, location.href).pathname}`
      asked.push({ name, key: new Headers(init.headers).get('Authorization'), body: init.body && JSON.parse(init.body) })
      const [status, body] = await server[name] ?? [404, { ok: false, error: { code: 'not_found', message: '', details: [] } }]
      return new Response(JSON.stringify(body), { status })
    },
  }
  for (const [name, value] of Object.entries(fakes)) Object.defineProperty(globalThis, name, { value, configurable: true, writable: true })
  vite.moduleGraph.invalidateAll()
  return tab
}
