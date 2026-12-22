/** A QR code of a link and the button that shows it with both downloads. */
import { useMemo, useState } from 'react'
import { Download, QrCode as Icon } from 'lucide-react'
import { messages, useMessages } from '../i18n'
import { fileName, saveFile } from '../lib/download'
import { qrMatrix, type QrMatrix } from '../lib/qr'
import { Button, Dialog, Notice, useFeedback } from './index'
import './qr.css'

const M = messages({
  en: {
    qr: 'QR code', title: 'QR code of the link', hint: 'Point a phone camera at the code, and the link opens. Print it or put it on a slide.',
    svg: 'Download SVG', png: 'Download PNG', tooLong: 'This label is too long for a QR code. Make it shorter.', failed: 'The browser could not make the picture. Try the SVG.',
  },
  ru: {
    qr: 'QR-код', title: 'QR-код ссылки', hint: 'Наведите на код камеру телефона, и ссылка откроется. Код можно напечатать или поставить на слайд.',
    svg: 'Скачать SVG', png: 'Скачать PNG', tooLong: 'Для QR-кода эта метка слишком длинная. Сделайте её короче.', failed: 'Браузер не смог сделать картинку. Попробуйте SVG.',
  },
})

/** Light modules around the code that scanners need. */
const QUIET = 4
const PNG_SIDE = 1024

function drawing(matrix: QrMatrix): { side: number; path: string } {
  const path = matrix.map((line, r) => {
    let out = ''
    for (let c = 0; c < line.length; c++) {
      if (!line[c]) continue
      const from = c
      while (line[c + 1]) c++
      out += `M${from + QUIET} ${r + QUIET}h${c - from + 1}v1H${from + QUIET}z`
    }
    return out
  }).join('')
  return { side: matrix.length + QUIET * 2, path }
}

/** Black on white in both themes: many scanners do not read an inverted code. */
export function QrCode({ matrix, label }: { matrix: QrMatrix; label: string }) {
  const { side, path } = useMemo(() => drawing(matrix), [matrix])
  return <svg className="qr" viewBox={`0 0 ${side} ${side}`} shapeRendering="crispEdges" role="img" aria-label={label}><path fill="#fff" d={`M0 0h${side}v${side}H0z`} /><path fill="#000" d={path} /></svg>
}

function svgFile(matrix: QrMatrix): string {
  const { side, path } = drawing(matrix)
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${side} ${side}" width="${PNG_SIDE}" height="${PNG_SIDE}" shape-rendering="crispEdges"><path fill="#fff" d="M0 0h${side}v${side}H0z"/><path fill="#000" d="${path}"/></svg>\n`
}

/** Every module takes a whole number of pixels, so the edges stay sharp. */
function pngFile(matrix: QrMatrix): Promise<Blob | null> {
  const side = matrix.length + QUIET * 2
  const scale = Math.ceil(PNG_SIDE / side)
  const canvas = document.createElement('canvas')
  canvas.width = canvas.height = side * scale
  const pen = canvas.getContext('2d')
  if (!pen) return Promise.resolve(null)
  pen.fillStyle = '#fff'
  pen.fillRect(0, 0, canvas.width, canvas.height)
  pen.fillStyle = '#000'
  matrix.forEach((line, r) => line.forEach((dark, c) => { if (dark) pen.fillRect((c + QUIET) * scale, (r + QUIET) * scale, scale, scale) }))
  return new Promise((done) => canvas.toBlob(done, 'image/png'))
}

/** `name` is what the downloaded files are called. */
export function QrButton({ value, name }: { value: string; name: string }) {
  const t = useMessages(M)
  const { toast } = useFeedback()
  const [open, setOpen] = useState(false)
  const matrix = useMemo(() => open ? qrMatrix(value) : null, [open, value])
  const png = async () => {
    const blob = matrix && await pngFile(matrix)
    if (blob) saveFile(blob, fileName(name, 'png', 'qr'))
    else toast(t.failed, 'danger')
  }
  return <>
    <Button icon={Icon} aria-haspopup="dialog" onClick={() => setOpen(true)}>{t.qr}</Button>
    <Dialog open={open} onClose={() => setOpen(false)} title={t.title}
      footer={matrix && <><Button icon={Download} onClick={() => saveFile(svgFile(matrix), fileName(name, 'svg', 'qr'), 'image/svg+xml')}>{t.svg}</Button>
        <Button variant="primary" icon={Download} onClick={() => void png()}>{t.png}</Button></>}>
      {matrix ? <><QrCode matrix={matrix} label={`${t.qr}: ${value}`} /><p className="qr__link">{value}</p><p className="muted">{t.hint}</p></> : <Notice tone="warn">{t.tooLong}</Notice>}
    </Dialog>
  </>
}
