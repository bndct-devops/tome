// The cover card: a click on the book page's cover opens the cover large, as
// a card that can be turned over. The back is the reader's own reading of the
// book (time, a chart per day, the hours, a few figures, the first highlight)
// or, for a book the reader has nothing of their own on, its blurb like the
// back of a real book. A book with neither has no back.
//
// The card travels from the page cover into place and back on close. The front
// tilts a little with the pointer; the back holds still, lies flat once turned
// (no 3D transform left on it, so hovering its chart is reliable in Safari)
// and turns back only by its round button, "Turn over" or F.
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties } from 'react'
import { Trans, useLingui } from '@lingui/react/macro'
import { Download, ImageUp, RefreshCw, X } from 'lucide-react'
import { Pill } from '@/components/page'
import { CoverImage } from '@/components/CoverImage'
import { heroCoverSrc } from '@/components/motion/nav'
import { useRegisterOverlay } from '@/components/ModalShell'
import { useToast } from '@/contexts/ToastContext'
import { useTilt } from '@/lib/tilt'
import { backKind, backPaper, bezierTimeAt, cardAspect, firstHighlight, pickAccent, type BackKind, type HighlightLike, type Rgb, type TimelineDay } from '@/lib/coverCard'
import { BlurbBack, ReadingBack, Wash, type BlurbData, type ReadingData } from '@/components/coverCard/Backs'
import '@/components/coverCard/coverCard.css'

// ── The feel, in one place ───────────────────────────────────────────────────
/** The turn: a rotation around the vertical axis on the app's spring curve. */
const TURN_MS = 650
const TURN_BEZIER = [0.2, 0.8, 0.2, 1] as const
/** The card lifts while it turns: a little larger, a deeper shadow, peaking at this point of the turn. */
const TURN_LIFT_SCALE = 1.045
const TURN_LIFT_PEAK = 0.32
const TURN_SHADOW = '0 34px 90px -18px rgba(0, 0, 0, 0.55)'
/** Opening and closing: the card travels between the page cover and its place. */
const TRAVEL_MS = 440
const TRAVEL_BACK_MS = 360
const SCRIM_MS = 220
/** The front's tilt toward the pointer. */
const TILT_DEGREES = 5
// The back tilts too, but less: it is read and pointed at. 0 holds it still.
const BACK_TILT_DEGREES = 2
const TILT_SCALE = 1.012
/** The card's size: the window less the room for the buttons, never above this. */
const CARD_MAX_HEIGHT = 940
const CHROME_Y = 150
const SIDE_GUTTER = 32

const EASE_CSS = `cubic-bezier(${TURN_BEZIER.join(', ')})`
// eslint-disable-next-line lingui/no-unlocalized-strings -- media query
const reduced = () => typeof window !== 'undefined' && window.matchMedia('(prefers-reduced-motion: reduce)').matches

export interface CoverCardBook {
  id: number
  title: string
  author: string | null
  series: string | null
  series_index: number | null
  publisher: string | null
  year: number | null
  description: string | null
  cover_path: string | null
  cover_color?: string | null
  updated_at: string
  hardcover_pages?: number | null
  tags?: { tag: string }[]
}

export interface CoverCardOwn {
  total_seconds: number
  sessions: number
  pace_pages_per_min: number | null
  session_timeline: TimelineDay[]
  hour_seconds?: number[]
  longest_session_seconds?: number | null
}

export interface CoverCardProps {
  book: CoverCardBook
  own: CoverCardOwn | null
  rating: number | null
  annotations: (HighlightLike & { chapter: string | null })[]
  username: string
  canEdit: boolean
  /** The page cover the card grows out of and goes back into. */
  origin: HTMLElement | null
  onClose: () => void
  onChangeCover: () => void
}

/** A CSS colour (custom properties included) as sRGB, read back from a canvas. */
function resolveColor(css: string, within: HTMLElement): Rgb | null {
  try {
    const probe = document.createElement('span')
    probe.style.color = css
    within.appendChild(probe)
    const value = getComputedStyle(probe).color
    probe.remove()
    const c = document.createElement('canvas')
    c.width = c.height = 1
    const x = c.getContext('2d', { willReadFrequently: true })
    if (!x) return null
    x.fillStyle = value
    x.fillRect(0, 0, 1, 1)
    const [r, g, b] = x.getImageData(0, 0, 1, 1).data
    return [r, g, b]
  } catch { return null }
}

// The card is centred on the window, not on the page area beside the sidebar
// like the dialogs: it is a full-screen view, and it stays put when the sidebar opens.
function useCardSize(aspect: number) {
  const [win, setWin] = useState(() => ({ w: window.innerWidth, h: window.innerHeight }))
  useEffect(() => {
    const on = () => setWin({ w: window.innerWidth, h: window.innerHeight })
    window.addEventListener('resize', on)
    return () => window.removeEventListener('resize', on)
  }, [])
  const availH = Math.max(240, win.h - CHROME_Y)
  const availW = Math.max(200, win.w - SIDE_GUTTER)
  const h = Math.min(CARD_MAX_HEIGHT, availH, availW / aspect)
  return { w: Math.round(h * aspect), h: Math.round(h) }
}

export default function CoverCard({ book, own, rating, annotations, username, canEdit, origin, onClose, onChangeCover }: CoverCardProps) {
  const { t } = useLingui()
  const { toast } = useToast()
  const coverUrl = book.cover_path ? heroCoverSrc(book) : null

  // The page already shows this picture full size: its size gives the card's shape at once.
  const [aspect] = useState(() => {
    const img = origin?.querySelector<HTMLImageElement>(`img[src="${coverUrl}"]`) ?? origin?.querySelector('img')
    return img && img.naturalWidth ? cardAspect(img.naturalWidth, img.naturalHeight) : 2 / 3
  })
  const { w, h } = useCardSize(aspect)

  const quote = useMemo(() => {
    const q = firstHighlight(annotations)
    return q ? { text: q.text, chapter: q.chapter ?? null } : null
  }, [annotations])
  const kind: BackKind = backKind({
    totalSeconds: own?.total_seconds ?? 0, rating, highlights: annotations.length, description: book.description,
  })
  const reading: ReadingData = useMemo(() => ({
    totalSeconds: own?.total_seconds ?? 0,
    sessions: own?.sessions ?? 0,
    timeline: own?.session_timeline ?? [],
    hourSeconds: own?.hour_seconds ?? null,
    pagesPerHour: own?.pace_pages_per_min != null ? own.pace_pages_per_min * 60 : null,
    longestSeconds: own?.longest_session_seconds ?? null,
    highlights: annotations.length,
    rating,
    quote,
  }), [own, annotations.length, rating, quote])
  const blurb: BlurbData = useMemo(() => {
    const facts: string[] = []
    if (book.series) {
      const idx = book.series_index
      const v = idx == null ? null : Number.isInteger(idx) ? String(idx) : idx.toFixed(1)
      const series = book.series
      facts.push(v ? t`${series}, volume ${v}` : series)
    }
    if (book.year) facts.push(String(book.year))
    if (book.hardcover_pages) { const pages = book.hardcover_pages; facts.push(t`${pages} pages`) }
    return {
      description: book.description ?? '', title: book.title, author: book.author, facts,
      paper: backPaper(book.cover_color), publisher: book.publisher,
      shelf: (book.tags ?? []).slice(0, 2).map(x => x.tag),
    }
  }, [book, t])

  // ── State: side, settled, leaving ──
  const [side, setSide] = useState<'front' | 'back'>('front')
  const [settled, setSettled] = useState(true)
  const [leaving, setLeaving] = useState(false)
  const [saving, setSaving] = useState(false)
  const [accent, setAccent] = useState<string>('var(--chart-accent)')

  const rootRef = useRef<HTMLDivElement>(null)
  const scrimRef = useRef<HTMLDivElement>(null)
  const travelRef = useRef<HTMLDivElement>(null)
  const liftRef = useRef<HTMLDivElement>(null)
  const flipRef = useRef<HTMLDivElement>(null)
  const frontRef = useRef<HTMLDivElement>(null)
  const backRef = useRef<HTMLDivElement>(null)
  const chromeRef = useRef<HTMLDivElement>(null)
  const runs = useRef<Animation[]>([])

  useRegisterOverlay(true)
  const tilt = useTilt(settled && !leaving && (side === 'front' || BACK_TILT_DEGREES > 0), side === 'front' ? TILT_DEGREES : BACK_TILT_DEGREES, { lift: 0, scale: side === 'front' ? TILT_SCALE : 1, glare: true })
  const tiltReset = tilt.reset

  // The accent: the cover's own colour when it stands out on the card, else the theme's chart accent.
  useLayoutEffect(() => {
    const el = rootRef.current
    if (!el) return
    const picked = pickAccent(book.cover_color, resolveColor('var(--card)', el))
    if (picked) setAccent(picked)
  }, [book.cover_color])

  // ── Opening: the card travels out of the page cover; the page scrolls no more ──
  const originBox = useCallback((): DOMRect | null => {
    if (!origin || !origin.isConnected) return null
    const r = origin.getBoundingClientRect()
    return r.width && r.height ? r : null
  }, [origin])
  const travelFrom = useCallback((): string | null => {
    const el = travelRef.current, o = originBox()
    if (!el || !o) return null
    const prev = el.style.transform
    el.style.transform = 'none'
    const r = el.getBoundingClientRect()
    el.style.transform = prev
    if (!r.width) return null
    // eslint-disable-next-line lingui/no-unlocalized-strings -- CSS transform
    return `translate(${o.left - r.left}px, ${o.top - r.top}px) scale(${o.width / r.width}, ${o.height / r.height})`
  }, [originBox])

  useLayoutEffect(() => {
    const html = document.documentElement
    const before = html.style.overflow
    html.style.overflow = 'hidden'
    const calm = reduced()
    const from = calm ? null : travelFrom()
    if (from && origin) origin.style.visibility = 'hidden'
    if (from) travelRef.current?.animate([{ transform: from }, { transform: 'none' }], { duration: TRAVEL_MS, easing: EASE_CSS })
    const fade = { duration: calm ? 150 : SCRIM_MS, easing: 'ease-out' }
    scrimRef.current?.animate([{ opacity: 0 }, { opacity: 1 }], fade)
    chromeRef.current?.animate([{ opacity: 0 }, { opacity: 1 }], { ...fade, delay: calm ? 0 : 80, fill: 'backwards' })
    if (!from) travelRef.current?.animate([{ opacity: 0, transform: 'scale(.96)' }, { opacity: 1, transform: 'none' }], fade)
    rootRef.current?.focus({ preventScroll: true })
    return () => {
      html.style.overflow = before
      if (origin) {
        origin.style.visibility = ''
        origin.focus({ preventScroll: true })
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once, on open
  }, [])

  // ── The turn ──
  const firstRender = useRef(true)
  useLayoutEffect(() => {
    if (firstRender.current) { firstRender.current = false; return }
    runs.current.forEach(a => a.cancel())
    runs.current = []
    const flip = flipRef.current, lift = liftRef.current, front = frontRef.current, back = backRef.current
    if (!flip || !lift || !front || !back || reduced()) { setSettled(true); return }
    const toBack = side === 'back'
    const opts = { duration: TURN_MS }
    const turn = flip.animate(
      [{ transform: `rotateY(${toBack ? 0 : 180}deg)` }, { transform: `rotateY(${toBack ? 180 : 0}deg)` }],
      { ...opts, easing: EASE_CSS },
    )
    const liftRun = lift.animate(
      [{ transform: 'scale(1)' }, { transform: `scale(${TURN_LIFT_SCALE})`, offset: TURN_LIFT_PEAK }, { transform: 'scale(1)' }],
      { ...opts, easing: 'ease-in-out' },
    )
    // The faces switch the moment the card stands edge-on: backface-visibility
    // does it, and visibility makes sure (no browser shows or hit-tests the far side).
    const edge = bezierTimeAt(0.5, ...TURN_BEZIER)
    const bloom = getComputedStyle(front).boxShadow
    const deep = bloom && bloom !== 'none' ? `${bloom}, ${TURN_SHADOW}` : TURN_SHADOW
    const faceFrames = (startVisible: boolean): Keyframe[] => {
      const vis = (on: boolean) => (on ? 'visible' : 'hidden')
      const frames: Keyframe[] = [
        { offset: 0, visibility: vis(startVisible), boxShadow: bloom },
        { offset: Math.min(edge, TURN_LIFT_PEAK), visibility: vis(startVisible), boxShadow: edge < TURN_LIFT_PEAK ? undefined : deep },
        { offset: edge, visibility: vis(!startVisible) },
        { offset: Math.max(edge, TURN_LIFT_PEAK), visibility: vis(!startVisible), boxShadow: edge < TURN_LIFT_PEAK ? deep : undefined },
        { offset: 1, visibility: vis(!startVisible), boxShadow: bloom },
      ]
      return frames.map(f => Object.fromEntries(Object.entries(f).filter(([, v]) => v !== undefined)) as Keyframe)
    }
    const f1 = front.animate(faceFrames(toBack), { ...opts, easing: 'linear' })
    const f2 = back.animate(faceFrames(!toBack), { ...opts, easing: 'linear' })
    runs.current = [turn, liftRun, f1, f2]
    turn.onfinish = () => setSettled(true)
  }, [side])

  const turn = useCallback(() => {
    // One turn at a time: a second press mid-turn would make the card jump.
    if (!kind || leaving || !settled) return
    tiltReset()
    setSettled(false)
    setSide(s => (s === 'front' ? 'back' : 'front'))
  }, [kind, leaving, settled, tiltReset])

  // ── Closing: the card travels back into the page cover (turning to its front on the way) ──
  const close = useCallback(() => {
    if (leaving) return
    setLeaving(true)
    tiltReset()
    if (side === 'back') { setSettled(false); setSide('front') }
    const calm = reduced()
    const done = () => onClose()
    const fade = { duration: calm ? 150 : TRAVEL_BACK_MS, easing: 'ease-out', fill: 'forwards' as const }
    scrimRef.current?.animate([{ opacity: 1 }, { opacity: 0 }], fade)
    chromeRef.current?.animate([{ opacity: 1 }, { opacity: 0 }], { ...fade, duration: 140 })
    const to = calm ? null : travelFrom()
    const el = travelRef.current
    if (!el) { done(); return }
    const run = to
      ? el.animate([{ transform: 'none' }, { transform: to }], { duration: TRAVEL_BACK_MS, easing: EASE_CSS, fill: 'forwards' })
      : el.animate([{ opacity: 1 }, { opacity: 0 }], fade)
    run.onfinish = done
    run.oncancel = done
  }, [leaving, side, tiltReset, travelFrom, onClose])

  // ── Keys: Esc closes, F turns, Tab stays inside ──
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented) return
      if (e.key === 'Escape') {
        if (document.querySelector('[data-escape-layer]')) return
        e.preventDefault(); e.stopPropagation(); close(); return
      }
      if ((e.key === 'f' || e.key === 'F') && !e.metaKey && !e.ctrlKey && !e.altKey) {
        e.preventDefault(); e.stopPropagation(); turn(); return
      }
      if (e.key !== 'Tab') return
      const root = rootRef.current
      if (!root) return
      const all = [...root.querySelectorAll<HTMLElement>('button:not([disabled])')].filter(el => el.offsetParent !== null && getComputedStyle(el).visibility !== 'hidden')
      if (!all.length) { e.preventDefault(); return }
      const first = all[0], last = all[all.length - 1]
      const active = document.activeElement as HTMLElement | null
      if (!active || !root.contains(active) || active === root) { e.preventDefault(); (e.shiftKey ? last : first).focus(); return }
      if (e.shiftKey && active === first) { e.preventDefault(); last.focus() }
      else if (!e.shiftKey && active === last) { e.preventDefault(); first.focus() }
    }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  }, [close, turn])

  // ── Save as picture: the side that shows ──
  const save = useCallback(async () => {
    if (saving) return
    setSaving(true)
    try {
      const { renderCardPicture, washPicture, pictureName, download, EXPORT_WIDTH } = await import('@/components/coverCard/save')
      const ew = EXPORT_WIDTH, eh = Math.round(EXPORT_WIDTH / aspect)
      const wash = await washPicture(coverUrl)
      const faceSide = side
      const blob = await renderCardPicture(
        <CardFace side={faceSide} kind={kind} still width={ew} height={eh} accent={accent} wash={wash}
          coverUrl={coverUrl} coverColor={book.cover_color ?? null} title={book.title} author={book.author}
          username={username} reading={reading} blurb={blurb} />,
        ew, eh,
      )
      download(blob, pictureName(book.title, faceSide))
    } catch (e) {
      toast.error(e instanceof Error && e.message ? e.message : t`The picture could not be drawn.`)
    } finally {
      setSaving(false)
    }
  }, [saving, aspect, coverUrl, side, kind, accent, book.cover_color, book.title, book.author, username, reading, blurb, toast, t])

  const radius = Math.round(Math.max(12, w * 0.028))
  const cardStyle = { width: w, height: h, ['--cc-accent' as string]: accent, ['--cc-radius' as string]: `${radius}px` } as CSSProperties
  const showingBack = side === 'back'

  return (
    <div ref={rootRef} className="fixed inset-0 z-50 outline-none" role="dialog" aria-modal="true" tabIndex={-1}
      aria-label={(() => { const title = book.title; return t`Cover of ${title}` })()} inert={leaving || undefined}>
      <div ref={scrimRef} className="cc-scrim" onClick={close} aria-hidden />
      <div className="cc-stage">
        <div ref={travelRef} className="cc-travel" style={{ width: w, height: h }}>
          <div className="cc-card" style={cardStyle} data-side={side} data-settled={settled ? '' : undefined} data-back={kind ? '' : undefined}>
            <div className="cc-tiltwrap" {...tilt.wrapperProps} style={undefined}>
              <div className="cc-tilt" ref={tilt.tiltProps.ref}>
                <div className="cc-lift" ref={liftRef}>
                  <div className="cc-flip" ref={flipRef}>
                    <div ref={frontRef} className="cc-face cc-front" onClick={() => { if (settled) turn() }}
                      aria-hidden={showingBack || undefined}>
                      <FrontInner coverUrl={coverUrl} coverColor={book.cover_color ?? null} title={book.title} />
                      <div className="cc-glare" aria-hidden />
                    </div>
                    <div ref={backRef} className="cc-face cc-back" aria-hidden={!showingBack || undefined}
                      onClick={e => {
                        // A click on the back turns to the cover, like a click on the cover turns to
                        // the back. Not from the chart or the hours: on a phone a tap there reads a bar.
                        if (!settled || (e.target as HTMLElement).closest('.cc-chart, .cc-hours, button')) return
                        turn()
                      }}>
                      {kind && <Wash src={coverUrl} color={book.cover_color} paper={kind === 'blurb' ? blurb.paper?.paper : null} />}
                      {kind === 'reading' && <ReadingBack data={reading} title={book.title} author={book.author} username={username} onTurnBack={turn} width={w} />}
                      {kind === 'blurb' && <BlurbBack data={blurb} onTurnBack={turn} width={w} />}
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>
        <div ref={chromeRef} className="cc-actions">
          {kind && (
            <Pill onClick={turn}><RefreshCw className="h-4 w-4" /><Trans>Turn over</Trans></Pill>
          )}
          {kind && (
            <Pill variant="quiet" onClick={save} disabled={saving} aria-busy={saving || undefined}>
              <Download className="h-4 w-4" /><Trans>Save as picture</Trans>
            </Pill>
          )}
          {canEdit && (
            <Pill variant="quiet" onClick={onChangeCover}><ImageUp className="h-4 w-4" /><Trans>Change cover</Trans></Pill>
          )}
        </div>
      </div>
      <Pill icon variant="secondary" onClick={close} aria-label={t`Close`} title={t`Close`} className="!fixed right-5 top-5 z-10">
        <X className="h-4 w-4" />
      </Pill>
    </div>
  )
}

function FrontInner({ coverUrl, coverColor, title, sharpWash }: { coverUrl: string | null; coverColor: string | null; title: string; sharpWash?: string | null }) {
  if (!coverUrl) return <CoverImage src={null} alt={title} color={coverColor} iconClassName="w-16 h-16" />
  return (
    <>
      {/* Behind a picture that does not fill the card's shape: the picture itself, softened. */}
      <Wash src={sharpWash !== undefined ? sharpWash : coverUrl} sharp={sharpWash !== undefined} color={coverColor} />
      <img className="cc-pic" src={coverUrl} alt={title} decoding="sync" draggable={false} />
    </>
  )
}

/** One side of the card on its own, flat, for a saved picture. */
function CardFace({ side, kind, width, height, accent, wash, coverUrl, coverColor, title, author, username, reading, blurb }: {
  side: 'front' | 'back'
  kind: BackKind
  still: true
  width: number
  height: number
  accent: string
  wash: string | null
  coverUrl: string | null
  coverColor: string | null
  title: string
  author: string | null
  username: string
  reading: ReadingData
  blurb: BlurbData
}) {
  const style = { width, height, position: 'relative', ['--cc-accent' as string]: accent, ['--cc-radius' as string]: `${Math.round(width * 0.028)}px` } as CSSProperties
  return (
    <div className="cc-card" style={style}>
      <div className={side === 'front' ? 'cc-face cc-front cc-export' : 'cc-face cc-back cc-export'}>
        {side === 'front'
          ? <FrontInner coverUrl={coverUrl} coverColor={coverColor} title={title} sharpWash={wash} />
          : (
            <>
              <Wash src={wash} sharp color={coverColor} paper={kind === 'blurb' ? blurb.paper?.paper : null} />
              {kind === 'reading' && <ReadingBack data={reading} title={title} author={author} username={username} still width={width} />}
              {kind === 'blurb' && <BlurbBack data={blurb} still width={width} />}
            </>
          )}
      </div>
    </div>
  )
}
