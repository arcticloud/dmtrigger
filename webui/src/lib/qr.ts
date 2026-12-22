/**
 * QR code for a link: byte mode, error correction M (15 % of the picture may be damaged), versions 1 to 10.
 * ISO/IEC 18004. Returns rows of modules, true is black, without the quiet zone; null when the text is over 213 bytes.
 */
export type QrMatrix = boolean[][]

/** Error correction codewords in a block and the number of blocks, by version. */
const EC_WORDS = [10, 16, 26, 18, 24, 16, 18, 22, 22, 26]
const BLOCKS = [1, 1, 1, 2, 2, 4, 4, 4, 5, 5]
const TOTAL_WORDS = [26, 44, 70, 100, 134, 172, 196, 242, 292, 346]
const ALIGNMENT = [[], [6, 18], [6, 22], [6, 26], [6, 30], [6, 34], [6, 22, 38], [6, 24, 42], [6, 26, 46], [6, 28, 50]]

const MASKS: ((row: number, column: number) => boolean)[] = [
  (r, c) => (r + c) % 2 === 0,
  (r) => r % 2 === 0,
  (_, c) => c % 3 === 0,
  (r, c) => (r + c) % 3 === 0,
  (r, c) => (Math.floor(r / 2) + Math.floor(c / 3)) % 2 === 0,
  (r, c) => (r * c) % 2 + (r * c) % 3 === 0,
  (r, c) => ((r * c) % 2 + (r * c) % 3) % 2 === 0,
  (r, c) => ((r + c) % 2 + (r * c) % 3) % 2 === 0,
]

export function qrMatrix(text: string): QrMatrix | null {
  const bytes = new TextEncoder().encode(text)
  const version = TOTAL_WORDS.findIndex((_, index) => bytes.length <= capacity(index + 1)) + 1
  if (!version) return null
  const words = interleave(dataWords(bytes, version), version)
  const { modules, reserved } = frame(version)
  place(modules, reserved, words)
  let best: QrMatrix = modules
  let lowest = Infinity
  MASKS.forEach((mask, index) => {
    const tried = modules.map((line, r) => line.map((dark, c) => reserved[r][c] ? dark : dark !== mask(r, c)))
    writeFormat(tried, index)
    const score = penalty(tried)
    if (score < lowest) { lowest = score; best = tried }
  })
  return best
}

/* ---------- data ---------- */

const dataLength = (version: number) => TOTAL_WORDS[version - 1] - EC_WORDS[version - 1] * BLOCKS[version - 1]
const countBits = (version: number) => version < 10 ? 8 : 16
const capacity = (version: number) => Math.floor((dataLength(version) * 8 - 4 - countBits(version)) / 8)

function dataWords(bytes: Uint8Array, version: number): number[] {
  const size = dataLength(version)
  const bits: number[] = []
  const push = (value: number, length: number) => { for (let i = length - 1; i >= 0; i--) bits.push((value >>> i) & 1) }
  push(0b0100, 4)
  push(bytes.length, countBits(version))
  for (const byte of bytes) push(byte, 8)
  push(0, Math.min(4, size * 8 - bits.length))
  while (bits.length % 8) bits.push(0)
  const words: number[] = []
  for (let i = 0; i < bits.length; i += 8) words.push(bits.slice(i, i + 8).reduce((word, bit) => word << 1 | bit, 0))
  for (let pad = 0xEC; words.length < size; pad ^= 0xEC ^ 0x11) words.push(pad)
  return words
}

/** Splits the data into blocks, adds error correction to each and deals the words out in turn. */
function interleave(data: number[], version: number): number[] {
  const count = BLOCKS[version - 1]
  const short = Math.floor(data.length / count)
  const longFrom = count - data.length % count            // the last blocks are one word longer
  const generator = generatorOf(EC_WORDS[version - 1])
  const blocks: number[][] = []
  for (let i = 0, at = 0; i < count; i++) {
    const length = short + (i >= longFrom ? 1 : 0)
    blocks.push(data.slice(at, at + length))
    at += length
  }
  const corrections = blocks.map((block) => remainder(block, generator))
  const out: number[] = []
  for (const list of [blocks, corrections]) {
    const longest = Math.max(...list.map((block) => block.length))
    for (let i = 0; i < longest; i++) for (const block of list) if (i < block.length) out.push(block[i])
  }
  return out
}

/* ---------- Reed-Solomon over GF(256), polynomial 0x11D ---------- */

function multiply(a: number, b: number): number {
  let out = 0
  for (let bit = 7; bit >= 0; bit--) {
    out = (out << 1) ^ ((out >>> 7) * 0x11D)
    if ((b >>> bit) & 1) out ^= a
  }
  return out
}

/** Coefficients of (x - 1)(x - 2)(x - 4)..., the leading one is left out. */
function generatorOf(degree: number): number[] {
  const out = [...Array<number>(degree - 1).fill(0), 1]
  let root = 1
  for (let i = 0; i < degree; i++) {
    for (let j = 0; j < degree; j++) out[j] = multiply(out[j], root) ^ (out[j + 1] ?? 0)
    root = multiply(root, 2)
  }
  return out
}

function remainder(data: number[], generator: number[]): number[] {
  const out = generator.map(() => 0)
  for (const word of data) {
    const factor = word ^ out.shift()!
    out.push(0)
    generator.forEach((coefficient, i) => { out[i] ^= multiply(coefficient, factor) })
  }
  return out
}

/* ---------- picture ---------- */

function frame(version: number): { modules: QrMatrix; reserved: boolean[][] } {
  const size = version * 4 + 17
  const grid = () => Array.from({ length: size }, () => Array<boolean>(size).fill(false))
  const modules = grid()
  const reserved = grid()
  const set = (r: number, c: number, dark: boolean) => { if (r >= 0 && c >= 0 && r < size && c < size) { modules[r][c] = dark; reserved[r][c] = true } }
  for (let i = 0; i < size; i++) { set(6, i, i % 2 === 0); set(i, 6, i % 2 === 0) }
  for (const [r, c] of [[3, 3], [3, size - 4], [size - 4, 3]]) {
    for (let y = -4; y <= 4; y++) for (let x = -4; x <= 4; x++) { const ring = Math.max(Math.abs(x), Math.abs(y)); set(r + y, c + x, ring !== 2 && ring !== 4) }
  }
  const centres = ALIGNMENT[version - 1]
  const last = centres.length - 1
  centres.forEach((r, i) => centres.forEach((c, j) => {
    if ((i === 0 && j === 0) || (i === 0 && j === last) || (i === last && j === 0)) return       // the corners are taken
    for (let y = -2; y <= 2; y++) for (let x = -2; x <= 2; x++) set(r + y, c + x, Math.max(Math.abs(x), Math.abs(y)) !== 1)
  }))
  if (version >= 7) {
    const bits = version << 12 | checksum(version, 12, 0x1F25)
    for (let i = 0; i < 18; i++) {
      const dark = ((bits >>> i) & 1) === 1
      const near = Math.floor(i / 3)
      const far = size - 11 + i % 3
      set(near, far, dark)
      set(far, near, dark)
    }
  }
  // Keeps the place of the format; the mask decides what is written there.
  for (const [r, c] of formatPlaces(size).flat()) set(r, c, false)
  set(size - 8, 8, true)
  return { modules, reserved }
}

/** BCH check bits: what is left of value * x^length after the division by the polynomial. */
function checksum(value: number, length: number, polynomial: number): number {
  let rest = value
  for (let i = 0; i < length; i++) rest = (rest << 1) ^ ((rest >>> (length - 1)) * polynomial)
  return rest
}

/** Two copies of the 15 format bits, the lowest bit first. */
function formatPlaces(size: number): [number, number][][] {
  const corner: [number, number][] = []
  const split: [number, number][] = []
  for (let i = 0; i < 15; i++) {
    corner.push(i < 6 ? [i, 8] : i < 8 ? [i + 1, 8] : i === 8 ? [8, 7] : [8, 14 - i])
    split.push(i < 8 ? [8, size - 1 - i] : [size - 15 + i, 8])
  }
  return [corner, split]
}

function writeFormat(modules: QrMatrix, mask: number): void {
  const data = mask                                       // level M is 00, so only the mask is left
  const bits = (data << 10 | checksum(data, 10, 0x537)) ^ 0x5412
  for (const copy of formatPlaces(modules.length)) copy.forEach(([r, c], i) => { modules[r][c] = ((bits >>> i) & 1) === 1 })
}

/** Two columns at a time from the right, up and down in turn, past the vertical timing line. */
function place(modules: QrMatrix, reserved: boolean[][], words: number[]): void {
  const size = modules.length
  let at = 0
  let up = true
  for (let right = size - 1; right > 0; right -= 2) {
    if (right === 6) right = 5
    for (let step = 0; step < size; step++) {
      const r = up ? size - 1 - step : step
      for (const c of [right, right - 1]) {
        if (reserved[r][c]) continue
        modules[r][c] = at < words.length * 8 && ((words[at >>> 3] >>> (7 - (at & 7))) & 1) === 1
        at++
      }
    }
    up = !up
  }
}

/** How hard the picture is to read: long runs, squares, shapes like the corner marks, too much of one colour. */
function penalty(modules: QrMatrix): number {
  const size = modules.length
  const lines = [...modules, ...modules.map((_, c) => modules.map((line) => line[c]))]
  let score = 0
  for (const line of lines) {
    let run = 1
    for (let i = 1; i <= size; i++) {
      if (i < size && line[i] === line[i - 1]) { run++; continue }
      if (run >= 5) score += run - 2
      run = 1
    }
    const drawn = line.map((dark) => dark ? '1' : '0').join('')
    for (const mark of ['10111010000', '00001011101']) for (let at = drawn.indexOf(mark); at >= 0; at = drawn.indexOf(mark, at + 1)) score += 40
  }
  for (let r = 1; r < size; r++) for (let c = 1; c < size; c++) {
    const dark = modules[r][c]
    if (dark === modules[r - 1][c] && dark === modules[r][c - 1] && dark === modules[r - 1][c - 1]) score += 3
  }
  const dark = modules.flat().filter(Boolean).length
  return score + Math.floor(Math.abs(dark * 100 / (size * size) - 50) / 5) * 10
}
