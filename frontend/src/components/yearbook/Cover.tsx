import { useContext, useRef, useState, type CSSProperties } from 'react'
import type { BookId } from './types'
import type { Model } from './model'
import { bookName, coverTip } from './format'
import { CoverContext, coverUrl, type CoverSlot } from './covers'
import { StoryMotionContext } from './motion'

/** A cover that arrives this soon after it is put on the page came from the
 *  browser's cache: it is shown as is, without the fade. */
const INSTANT_MS = 80

/** One cover. Its hover label is the title, the series and volume and one
 *  line from the reader's year (format.ts coverTip), unless `tip` is false,
 *  where the element around it already says what it is. A book without a cover, or
 *  whose cover fails to load, is a plain coloured block with its title.
 *  `slot` says where it sits, which decides the file it is drawn from (covers.ts).
 *  In the story a cover holds the book's own colour until its picture has
 *  loaded and fades in then; a still render (saved images) draws the plain
 *  original picture, which the renderer waits for. */
export function Cover({ m, id, slot, className = '', tip = true, style }: {
  m: Model
  id: BookId | null | undefined
  slot: CoverSlot
  className?: string
  tip?: boolean
  style?: CSSProperties
}) {
  const env = useContext(CoverContext)
  const b = m.book(id)
  const name = bookName(b)
  const src = b?.cover
  const [failed, setFailed] = useState<string | null>(null)
  const dataTip = tip && name ? coverTip(b) : undefined
  if (!src || failed === src) {
    return (
      <div className={`cv blank ${className}`} data-tip={dataTip}
        style={{ ...style, ['--h' as string]: m.hue(id) }}>
        <span>{name}</span>
      </div>
    )
  }
  if (!env) {
    return (
      <img className={`cv ${className}`} src={src} alt={name} draggable={false}
        data-tip={dataTip} decoding="async" style={style} />
    )
  }
  const url = coverUrl(src, slot, env.stage)
  return (
    <LiveCover key={url} src={url} ready={env.ready.has(url)} name={name} className={className} dataTip={dataTip}
      style={{ ...style, backgroundColor: b?.color || `oklch(0.42 0.06 ${m.hue(id)})` }}
      onFail={() => setFailed(src)} />
  )
}

function LiveCover({ src, ready, name, className, dataTip, style, onFail }: {
  src: string
  /** Loaded and decoded ahead: shown at once. */
  ready: boolean
  name: string
  className: string
  dataTip: string | undefined
  style: CSSProperties
  onFail: () => void
}) {
  const { animate } = useContext(StoryMotionContext)
  const img = useRef<HTMLImageElement>(null)
  const [mountedAt] = useState(() => performance.now())
  // wait: not loaded, the colour shows; fade: came over the network, fades in; shown: drawn as is.
  // (Class names ld-*: a bare "in" is the pages' entrance animation.)
  const [phase, setPhase] = useState<'wait' | 'fade' | 'shown'>(() => (ready ? 'shown' : 'wait'))
  function loaded() {
    const im = img.current
    if (!im) return
    const quick = performance.now() - mountedAt < INSTANT_MS
    // Shown once decoded, so a large picture never paints in pieces.
    im.decode().catch(() => undefined).then(() => {
      setPhase(p => (p === 'wait' ? (animate && !quick ? 'fade' : 'shown') : p))
    })
  }
  return (
    <div className={`cv ld ld-${phase} ${className}`} data-tip={dataTip} style={style}>
      <img ref={img} src={src} alt={name} draggable={false} decoding="async"
        onLoad={loaded} onError={onFail} />
    </div>
  )
}
