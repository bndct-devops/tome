// Draws an SVG made by html-to-image onto a canvas and encodes it, waiting
// out Safari's lazy decoding of the pictures inside it. Shared by the Yearbook's
// saved images (components/yearbook/save/render.tsx) and the cover card's
// "Save as picture" (components/coverCard/save.tsx).
import { t } from '@lingui/core/macro'

const nextFrame = () => new Promise<void>(r => requestAnimationFrame(() => r()))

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
 *  draw, so two equally unfinished draws on a slow device cannot end it early.
 *  `stage` fills the canvas under each draw; null leaves it transparent (the
 *  cover card keeps its rounded corners see-through). */
export async function drawStable(svg: string, width: number, height: number,
  encode?: { type: string; quality: number }, stage: string | null = STAGE): Promise<Blob> {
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
    if (stage) {
      x.fillStyle = stage
      x.fillRect(0, 0, width, height)
    } else x.clearRect(0, 0, width, height)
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

