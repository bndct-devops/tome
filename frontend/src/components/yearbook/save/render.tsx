// Saved images: each page is rendered off-screen through <YearbookFrame> at
// exactly the chosen size (so the window size and the phone or desktop layout
// never matter), then drawn to a PNG with html-to-image. The backdrop is a real
// <img> and every image is decoded before the page is drawn, so a saved image
// never misses its cover.
import { flushSync } from 'react-dom'
import { createRoot } from 'react-dom/client'
import { I18nProvider } from '@lingui/react'
import { i18n } from '@lingui/core'
import { t } from '@lingui/core/macro'
import { YearbookFrame } from '../YearbookStory'
import type { PageId, YearbookData } from '../types'

export type Shape = 'wide' | 'tall'
export const SIZES: Record<Shape, [number, number]> = { wide: [1920, 1080], tall: [1080, 1920] }

export interface RenderedPage { id: PageId; index: number; blob: Blob }

const nextFrame = () => new Promise<void>(r => requestAnimationFrame(() => r()))

/** Renders the given pages (indexes into the story's page list) one after the
 *  other. `onPage(k)` is called when the k-th of them is actually done. */
export async function renderPages(
  data: YearbookData,
  pages: { id: PageId; index: number }[],
  shape: Shape,
  onPage?: (k: number) => void,
): Promise<RenderedPage[]> {
  return drawPages(data, pages, SIZES[shape], onPage)
}

/** The link preview picture: the summary card at 1200x630 as a JPEG (a PNG
 *  of the blurred cover backdrop can pass the server's 1 MB cap). `data` is
 *  the link's stored public copy, never the live Yearbook. */
export const PREVIEW_SIZE: [number, number] = [1200, 630]
export async function renderPreviewCard(data: YearbookData): Promise<Blob> {
  const [page] = await drawPages(data, [{ id: 'card', index: 0 }], PREVIEW_SIZE, undefined,
    { type: 'image/jpeg', quality: 0.92 }, true)
  return page.blob
}

async function drawPages(
  data: YearbookData,
  pages: { id: PageId; index: number }[],
  [width, height]: [number, number],
  onPage?: (k: number) => void,
  encode?: { type: string; quality: number },
  preview = false,
): Promise<RenderedPage[]> {
  const { toSvg } = await import('html-to-image')
  const host = document.createElement('div')
  host.setAttribute('aria-hidden', 'true')
  // Off-screen but laid out and painted normally (html-to-image reads computed styles).
  host.style.cssText = `position:fixed;left:-${width + 200}px;top:0;width:${width}px;height:${height}px;pointer-events:none;overflow:hidden;z-index:-1`
  document.body.appendChild(host)
  const root = createRoot(host)
  const out: RenderedPage[] = []
  try {
    for (const [k, p] of pages.entries()) {
      flushSync(() => root.render(
        <I18nProvider i18n={i18n}>
          <YearbookFrame data={data} page={p.id} width={width} height={height} preview={preview} />
        </I18nProvider>,
      ))
      const node = host.firstElementChild as HTMLElement | null
      // The page's place in the story, as the reader counts it.
      const pageNumber = p.index + 1
      if (!node) throw new Error(t`Page ${pageNumber} could not be laid out.`)
      await Promise.all([...node.querySelectorAll('img')].map(im => im.decode().catch(() => undefined)))
      await document.fonts.ready
      await nextFrame()
      // html-to-image can reject with a bare Event (an image that failed to
      // load), which has no message a reader could make sense of.
      const svg = await toSvg(node, { width, height, cacheBust: false }).catch(() => null)
      const blob = svg ? await drawStable(svg, width, height, encode).catch(() => null) : null
      if (!blob) throw new Error(t`Page ${pageNumber} could not be drawn.`)
      out.push({ id: p.id, index: p.index, blob })
      onPage?.(k)
    }
  } finally {
    root.unmount()
    host.remove()
  }
  return out
}

const STAGE = '#0c0b0a'
const MAX_DRAWS = 8
/** Learnt from the first image drawn in this visit: whether the browser's first
 *  draw of a page misses pictures (Safari) or not (Chromium, Firefox). */
let lazyDecode: boolean | null = null

/** Draws the page's SVG (made by html-to-image) onto a canvas until two draws
 *  in a row come out the same. Safari decodes the pictures inside an SVG
 *  image only when that image is drawn, so its first draws miss covers and the
 *  backdrop; Chromium and Firefox are complete from the first draw. A small
 *  fingerprint of each draw is compared, not the full pixels. In a browser
 *  that showed the lazy decoding once, a page is never taken before its third
 *  draw, so two equally unfinished draws on a slow device cannot end it early. */
async function drawStable(svg: string, width: number, height: number,
  encode?: { type: string; quality: number }): Promise<Blob> {
  const img = new Image()
  img.src = svg
  await img.decode()
  const c = document.createElement('canvas')
  c.width = width
  c.height = height
  const x = c.getContext('2d')
  const f = document.createElement('canvas')
  f.width = 64
  f.height = 64
  const fx = f.getContext('2d', { willReadFrequently: true })
  if (!x || !fx) throw new Error(t`This browser cannot draw images.`)
  const minDraws = lazyDecode === false ? 2 : 3
  let last = ''
  let first = ''
  let k = 0
  for (; k < MAX_DRAWS; k++) {
    x.fillStyle = STAGE
    x.fillRect(0, 0, width, height)
    x.drawImage(img, 0, 0, width, height)
    fx.clearRect(0, 0, 64, 64)
    fx.drawImage(c, 0, 0, 64, 64)
    const sig = Array.from(fx.getImageData(0, 0, 64, 64).data, v => v >> 3).join()
    if (k === 0) first = sig
    if (sig === last && k + 1 >= minDraws) break
    last = sig
    // Give the browser time to decode what the draw asked for.
    await nextFrame()
    await new Promise(r => setTimeout(r, 60 * (k + 1)))
  }
  if (lazyDecode === null) lazyDecode = last !== first
  const blob = await new Promise<Blob | null>(r => c.toBlob(r, encode?.type ?? 'image/png', encode?.quality))
  if (!blob) throw new Error(t`This browser cannot draw images.`)
  return blob
}

/** All chosen pages in one picture: a heading, the pages in three columns, the mark. */
export async function combine(items: Blob[], shape: Shape, heading: string, mark: string): Promise<Blob> {
  const [w, h] = SIZES[shape]
  const cols = Math.min(3, items.length)
  const tw = shape === 'wide' ? 640 : 360
  const th = Math.round((tw * h) / w)
  const gap = 12, pad = 36, head = 118, foot = 64
  const rows = Math.ceil(items.length / cols)
  const c = document.createElement('canvas')
  const x = c.getContext('2d')
  if (!x) throw new Error(t`This browser cannot draw images.`)
  /* eslint-disable lingui/no-unlocalized-strings -- canvas font names */
  await Promise.all([document.fonts.load('800 52px Onest'), document.fonts.load('500 20px Onest')])
  const headFont = '800 52px Onest, system-ui, sans-serif'
  const markFont = '500 20px Onest, system-ui, sans-serif'
  /* eslint-enable lingui/no-unlocalized-strings */
  x.font = headFont
  const headW = Math.ceil(x.measureText(heading).width)
  // Setting the size resets the context, so it comes after measuring.
  c.width = Math.max(pad * 2 + cols * tw + (cols - 1) * gap, pad * 2 + headW)
  c.height = head + rows * th + (rows - 1) * gap + foot + pad
  x.fillStyle = '#0d0c0b'
  x.fillRect(0, 0, c.width, c.height)
  x.fillStyle = '#f4f1ec'
  x.font = headFont
  x.fillText(heading, pad, 80)
  x.imageSmoothingEnabled = true
  x.imageSmoothingQuality = 'high'
  for (const [k, blob] of items.entries()) {
    const bm = await createImageBitmap(blob)
    const cx = pad + (k % cols) * (tw + gap), cy = head + Math.floor(k / cols) * (th + gap)
    x.save()
    x.beginPath()
    x.roundRect(cx, cy, tw, th, 10)
    x.clip()
    x.drawImage(bm, cx, cy, tw, th)
    x.restore()
    bm.close()
  }
  x.fillStyle = 'rgba(244,241,236,.6)'
  x.font = markFont
  x.fillText(mark, pad, c.height - pad - 8)
  const blob = await new Promise<Blob | null>(r => c.toBlob(r, 'image/png'))
  if (!blob) throw new Error(t`The combined image could not be drawn.`)
  return blob
}

export const pageFileName = (year: number, index: number, id: PageId, shape: Shape) =>
  `tome-yearbook-${year}-${String(index + 1).padStart(2, '0')}-${id}-${shape}.png`
export const combinedFileName = (year: number, shape: Shape) => `tome-yearbook-${year}-${shape}.png`
export const zipFileName = (year: number, shape: Shape) => `tome-yearbook-${year}-${shape}.zip`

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
