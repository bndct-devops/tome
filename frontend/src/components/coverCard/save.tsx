// "Save as picture" for the cover card: the side that shows is drawn again
// off-screen at a fixed size (so the window size never matters) and turned
// into a PNG with html-to-image, the way the Yearbook saves its pages
// (components/yearbook/save/render.tsx). The blurred wash is made by hand on
// a canvas first: a CSS blur inside the SVG html-to-image makes is not drawn
// the same in every browser, and a picture with a missing background would be
// worse than one with a softer one.
import type { ReactNode } from 'react'
import { flushSync } from 'react-dom'
import { createRoot } from 'react-dom/client'
import { I18nProvider } from '@lingui/react'
import { i18n } from '@lingui/core'
import { t } from '@lingui/core/macro'
import { drawStable } from '@/lib/drawStable'

/** Width of the saved card in CSS pixels; the PNG is drawn at twice that. */
export const EXPORT_WIDTH = 640
const EXPORT_SCALE = 2

const nextFrame = () => new Promise<void>(r => requestAnimationFrame(() => r()))

function loadImage(src: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const img = new Image()
    img.onload = () => resolve(img)
    img.onerror = () => reject(new Error('image'))
    img.src = src
  })
}

/** The cover softened by hand: shrunk to a few pixels, its colours a little
 *  stronger, then grown back in steps (each step smooths the last), mirrored
 *  like the live wash. Null when the cover cannot be read. */
export async function washPicture(src: string | null): Promise<string | null> {
  if (!src) return null
  try {
    const img = await loadImage(src)
    let w = 12, h = Math.max(12, Math.round(12 * img.naturalHeight / Math.max(1, img.naturalWidth)))
    let c = document.createElement('canvas')
    c.width = w; c.height = h
    let x = c.getContext('2d', { willReadFrequently: true })
    if (!x) return null
    x.translate(w, 0); x.scale(-1, 1)
    x.drawImage(img, 0, 0, w, h)
    const px = x.getImageData(0, 0, w, h)
    for (let k = 0; k < px.data.length; k += 4) {
      const r = px.data[k], g = px.data[k + 1], b = px.data[k + 2]
      const grey = 0.2126 * r + 0.7152 * g + 0.0722 * b
      px.data[k] = Math.max(0, Math.min(255, grey + (r - grey) * 1.5))
      px.data[k + 1] = Math.max(0, Math.min(255, grey + (g - grey) * 1.5))
      px.data[k + 2] = Math.max(0, Math.min(255, grey + (b - grey) * 1.5))
    }
    x.putImageData(px, 0, 0)
    for (let step = 0; step < 5; step++) {
      const n = document.createElement('canvas')
      n.width = w * 2; n.height = h * 2
      const nx = n.getContext('2d')
      if (!nx) return null
      nx.imageSmoothingEnabled = true
      nx.imageSmoothingQuality = 'high'
      nx.drawImage(c, 0, 0, n.width, n.height)
      c = n; x = nx as CanvasRenderingContext2D; w = n.width; h = n.height
    }
    return c.toDataURL('image/png')
  } catch {
    return null
  }
}

/** Draws `node` (a card face, laid out at `width` x `height`) to a PNG blob. */
export async function renderCardPicture(face: ReactNode, width: number, height: number): Promise<Blob> {
  const { toSvg } = await import('html-to-image')
  const host = document.createElement('div')
  host.setAttribute('aria-hidden', 'true')
  host.style.cssText = `position:fixed;left:-${width + 200}px;top:0;width:${width}px;height:${height}px;pointer-events:none;overflow:hidden;z-index:-1`
  document.body.appendChild(host)
  const root = createRoot(host)
  try {
    flushSync(() => root.render(<I18nProvider i18n={i18n}>{face}</I18nProvider>))
    const node = host.firstElementChild as HTMLElement | null
    if (!node) throw new Error(t`The picture could not be drawn.`)
    await Promise.all([...node.querySelectorAll('img')].map(im => im.decode().catch(() => undefined)))
    await document.fonts.ready
    await nextFrame()
    const svg = await toSvg(node, { width, height, cacheBust: false }).catch(() => null)
    const blob = svg ? await drawStable(svg, width * EXPORT_SCALE, height * EXPORT_SCALE, undefined, null).catch(() => null) : null
    if (!blob) throw new Error(t`The picture could not be drawn.`)
    return blob
  } finally {
    root.unmount()
    host.remove()
  }
}

/** A file name from the book title: "lanterns-under-harrow-cover.png". */
export function pictureName(title: string, side: 'front' | 'back'): string {
  const slug = title.normalize('NFKD').replace(/[\u0300-\u036f]/g, '').toLowerCase()
    .replace(/[^\p{L}\p{N}]+/gu, '-').replace(/^-+|-+$/g, '').slice(0, 80) || 'book'
  return `${slug}-${side === 'front' ? 'cover' : 'back'}.png`
}

export function download(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = name
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 4000)
}
