/** Hands a file to the browser. */
export function saveFile(content: Blob | string, name: string, type = 'application/octet-stream'): void {
  const url = URL.createObjectURL(typeof content === 'string' ? new Blob([content], { type }) : content)
  const link = document.createElement('a')
  link.href = url
  link.download = name
  link.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

/** A name every system accepts, made from a title a person wrote. */
export function fileName(title: string, extension: string, fallback: string): string {
  const plain = [...title.replace(/[\p{C}\\/:*?"<>|]+/gu, ' ').replace(/\s+/g, ' ')].slice(0, 80).join('').replace(/^[. ]+|[. ]+$/g, '')
  // Windows keeps these names for devices, whatever the extension is.
  return `${!plain || /^(con|prn|aux|nul|com\d|lpt\d)(\.|$)/i.test(plain) ? fallback : plain}.${extension}`
}
