import { useEffect, useRef, useState } from 'react'
import { Download, FileUp } from 'lucide-react'
import { useCommon, useMessages } from '../../i18n'
import { Button, Dialog, Notice } from '../../ui'
import { useProblem, type Registry } from '../inbox/api'
import { decode, download, importRows, plan, toCsv, type Plan, type RowError } from './csv'
import { C } from './texts'

const SHOWN = 100

export function ImportDialog({ open, registry, onClose, onDone }: { open: boolean; registry: Registry; onClose: () => void; onDone: () => void }) {
  const t = useMessages(C)
  const common = useCommon()
  const problem = useProblem()
  const file = useRef<HTMLInputElement>(null)
  const [over, setOver] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [ready, setReady] = useState<Plan | null>(null)
  const [progress, setProgress] = useState<number | null>(null)
  const [result, setResult] = useState<{ created: number; updated: number; stopped: number; errors: RowError[] } | null>(null)
  useEffect(() => { if (open) { setError(null); setReady(null); setProgress(null); setResult(null) } }, [open])

  const take = async (picked: File | undefined) => {
    if (!picked) return
    setError(null)
    setReady(null)
    if (picked.size > 20 * 1024 * 1024) { setError(t.tooBig); return }
    try {
      const next = plan(decode(await picked.arrayBuffer()), registry, t)
      if (next === 'no-id') setError(t.noId)
      else if (next === 'no-rows') setError(t.noRows)
      else setReady(next)
    } catch { setError(t.badFile) }
  }
  const run = async () => {
    if (!ready) return
    setProgress(0)
    setError(null)
    try {
      const keys = new Map(registry.tags.flatMap((tag) => [[tag.key.toLowerCase(), tag.key], [tag.name.trim().toLowerCase(), tag.key]]))
      let known = registry.tags
      for (const name of ready.newTags) {
        const tag = await registry.createTag(name, known)
        known = [...known, tag]
        keys.set(name.toLowerCase(), tag.key)
      }
      setResult(await importRows(ready.rows, (low) => keys.get(low) ?? low, t, setProgress))
    } catch (reason) { setError(`${t.stopped} ${problem(reason)}`) }
    setProgress(null)
    onDone()
  }
  const busy = progress !== null
  const sample = () => download('contacts-example.csv', toCsv([
    ['id', 'username', 'first_name', 'email', 'optin', 'tags', ...registry.fields.slice(0, 2).map((field) => field.name)],
    ['17841400000000001', 'maya.bakes', 'Maya', 'maya@example.com', 'in', registry.tags.slice(0, 2).map((tag) => tag.name).join(', '), ...registry.fields.slice(0, 2).map(() => '')],
  ]))

  const foot = result ? <Button variant="primary" onClick={onClose}>{t.done}</Button>
    : ready ? <><Button variant="ghost" disabled={busy} onClick={() => setReady(null)}>{t.another}</Button>
      <Button variant="primary" busy={busy} disabled={!ready.rows.length} onClick={() => void run()}>{busy ? t.running(progress, ready.rows.length) : t.run(ready.rows.length)}</Button></>
      : <Button variant="ghost" onClick={onClose}>{common.cancel}</Button>
  return (
    <Dialog wide open={open} onClose={() => { if (!busy) onClose() }} title={t.importTitle} footer={foot}>
      {error && <Notice tone="danger">{error}</Notice>}
      {result ? <>
        <Notice tone="ok">{t.result(result.created, result.updated)}</Notice>
        {result.stopped > 0 && <Notice>{t.keptStop(result.stopped)}</Notice>}
        {result.errors.length > 0 && <><h3 className="import__head">{t.refused(result.errors.length)}</h3><Errors rows={result.errors} /></>}
      </> : ready ? <>
        <div className="import__counts">
          <span data-tone="ok">{t.ready(ready.rows.length)}</span>
          {ready.errors.length > 0 && <span data-tone="danger">{t.broken(ready.errors.length)}</span>}
        </div>
        {ready.newTags.length > 0 && <Notice>{t.newTags(ready.newTags.slice(0, 20).join(', '))}</Notice>}
        {ready.skipped.length > 0 && <Notice tone="warn">{t.skipped(ready.skipped.join(', '))}</Notice>}
        {ready.errors.length > 0 && <div className="import__part"><Errors rows={ready.errors} /><p className="field__hint">{t.brokenHint}</p></div>}
        <div className="import__part">
          <h3 className="import__head">{t.preview}</h3>
          <div className="table-wrap import__table" tabIndex={0}>
            <table className="table"><thead><tr>{ready.header.map((name, at) => <th key={at}>{name}</th>)}</tr></thead>
              <tbody>{ready.sample.map((cells, at) => <tr key={at}>{cells.map((cell, column) => <td key={column}><span className="truncate" title={cell}>{cell}</span></td>)}</tr>)}</tbody></table>
          </div>
        </div>
      </> : <>
        <div className="import__drop" data-over={over || undefined}
          onDragOver={(event) => { event.preventDefault(); setOver(true) }} onDragLeave={() => setOver(false)}
          onDrop={(event) => { event.preventDefault(); setOver(false); void take(event.dataTransfer.files[0]) }}>
          <FileUp size={28} strokeWidth={1.5} aria-hidden />
          <p>{t.drop}</p>
          <Button variant="primary" onClick={() => file.current?.click()}>{t.choose}</Button>
          <input ref={file} type="file" hidden accept=".csv,text/csv,text/plain" onChange={(event) => { void take(event.target.files?.[0]); event.target.value = '' }} />
        </div>
        <div className="import__part">
          <h3 className="import__head">{t.about}</h3>
          <dl className="import__about">
            <div><dt>id</dt><dd>{t.aId}</dd></div><div><dt>username, first_name</dt><dd>{t.aName}</dd></div><div><dt>email</dt><dd>{t.aEmail}</dd></div>
            <div><dt>optin</dt><dd>{t.aOptin}</dd></div><div><dt>tags</dt><dd>{t.aTags}</dd></div>
            <div><dt>{registry.fields.slice(0, 3).map((field) => field.name).join(', ') || '…'}</dt><dd>{t.aFields}</dd></div>
          </dl>
          <p className="muted">{t.aEmpty}</p>
          <div><Button size="s" icon={Download} onClick={sample}>{t.sample}</Button></div>
        </div>
      </>}
    </Dialog>
  )
}

function Errors({ rows }: { rows: RowError[] }) {
  const t = useMessages(C)
  return (
    <div className="table-wrap import__table import__errors" tabIndex={0}>
      <table className="table"><thead><tr><th>{t.row}</th><th>{t.problem}</th></tr></thead>
        <tbody>{rows.slice(0, SHOWN).map((row) => <tr key={`${row.line}-${row.text}`}><td className="num">{row.line}</td><td>{row.text}</td></tr>)}</tbody></table>
      {rows.length > SHOWN && <p className="import__more faint">{t.andMore(rows.length - SHOWN)}</p>}
    </div>
  )
}
