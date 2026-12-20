// The two backs of the cover card (components/CoverCard.tsx): the reader's own
// reading of the book, and the blurb of a book the reader has nothing of their
// own on. Both are also drawn off-screen for "Save as picture" (save.tsx), with
// `still` set: no hover, and the wash given as a ready picture.
import { useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type PointerEvent as ReactPointerEvent, type ReactNode } from 'react'
import { Trans, useLingui } from '@lingui/react/macro'
import { plural } from '@lingui/core/macro'
import { RotateCcw, Star } from 'lucide-react'
import { bestBar, blurbParts, buildBars, hourOpacity, labelledBars, peakHour, readingDays, type Bar, type TimelineDay } from '@/lib/coverCard'
import { firstJsDay } from '@/lib/weekStart'
import { cn } from '@/lib/utils'

/** What the reading back shows; every part is optional. */
export interface ReadingData {
  totalSeconds: number
  sessions: number
  timeline: TimelineDay[]
  hourSeconds: number[] | null
  pagesPerHour: number | null
  longestSeconds: number | null
  highlights: number
  rating: number | null
  quote: { text: string; chapter: string | null } | null
}

export interface BlurbData {
  description: string
  title: string
  author: string | null
  facts: string[]
  /** The cover's colour as the back's paper, with its ink; null without a cover colour. */
  paper: { paper: string; ink: string; dark: boolean } | null
  publisher: string | null
  /** The line at the top, like the category on a paperback: the book's first tags. */
  shelf: string[]
}

/** The cover, enlarged and blurred, behind a veil in the card colour. `sharp`
 *  is a picture already softened by hand (the saved picture cannot rely on a
 *  CSS blur in every browser). With `paper` (the blurb back) the face is the
 *  cover's own colour and the picture only tints it. */
export function Wash({ src, sharp, color, paper }: { src: string | null; sharp?: boolean; color?: string | null; paper?: string | null }) {
  return (
    <>
      <div className={cn('cc-wash', paper && 'cc-paper')} aria-hidden style={{ background: paper ?? color ?? 'var(--muted)' }}>
        {src && <img src={src} alt="" decoding="async" className={sharp ? 'cc-sharp' : undefined} />}
      </div>
      <div className={paper ? 'cc-shade' : 'cc-veil'} aria-hidden />
    </>
  )
}

export function TurnBack({ onClick, alone, still }: { onClick?: () => void; alone?: boolean; still?: boolean }) {
  const { t } = useLingui()
  // A saved picture has nothing to press.
  if (still) return null
  return (
    <button type="button" className={cn('cc-turnback', alone && 'cc-alone')} onClick={onClick}
      aria-label={t`Back to the cover`} title={t`Back to the cover`}>
      <RotateCcw aria-hidden />
    </button>
  )
}

// ── Formatting ───────────────────────────────────────────────────────────────

function useFormat() {
  const { t, i18n } = useLingui()
  const locale = i18n.locale
  const h = t({ message: 'h', comment: 'Hours, the short unit after a number (9 h 42 min)' })
  const min = t({ message: 'min', comment: 'Minutes, the short unit after a number (9 h 42 min)' })
  const parts = (sec: number) => {
    const hours = Math.floor(sec / 3600)
    const mins = Math.floor((sec % 3600) / 60)
    return { hours, mins: hours === 0 ? Math.max(sec > 0 ? 1 : 0, mins) : mins }
  }
  /** "1 h 48 min" as plain text. */
  const duration = (sec: number) => {
    const p = parts(sec)
    const hours = p.hours, mins = p.mins
    return p.hours > 0 ? t`${hours} h ${mins} min` : t`${mins} min`
  }
  /** The number large, the units small. */
  const big = (sec: number): ReactNode => {
    const p = parts(sec)
    return p.hours > 0
      ? <>{p.hours.toLocaleString(locale)}<small>{h}</small>{p.mins}<small>{min}</small></>
      : <>{p.mins}<small>{min}</small></>
  }
  const day = (iso: string, o: Intl.DateTimeFormatOptions) => new Date(`${iso}T00:00:00`).toLocaleDateString(locale, o)
  const hour = (hr: number, o: Intl.DateTimeFormatOptions = { hour: '2-digit', minute: '2-digit' }) =>
    new Date(2000, 0, 1, hr).toLocaleTimeString(locale, o)
  return { locale, duration, big, day, hour }
}

// ── The reading back ─────────────────────────────────────────────────────────

/** Optional parts, left out in this order while the back does not fit the card. */
const DROP_ORDER = ['quote', 'hours'] as const
/** Below this height (in em of the back) the chart is too squeezed to read, and an optional part goes. */
const CHART_COMFORT_EM = 7

export function ReadingBack({ data, title, author, username, onTurnBack, still, width }: {
  data: ReadingData
  title: string
  author: string | null
  username: string
  onTurnBack?: () => void
  /** Drawn for a saved picture: no hover. */
  still?: boolean
  /** The card's width, so the fitting is done again when it changes. */
  width: number
}) {
  const f = useFormat()
  const { t } = useLingui()
  const bars = useMemo(() => buildBars(data.timeline, firstJsDay()), [data.timeline])
  const best = bestBar(bars)
  const labels = labelledBars(bars.length)
  const max = bars.reduce((m, b) => Math.max(m, b.seconds), 0)
  const [hoverBar, setHoverBar] = useState<number | null>(null)
  const [hoverHour, setHoverHour] = useState<number | null>(null)
  const hours = data.hourSeconds && data.hourSeconds.some(v => v > 0) ? data.hourSeconds : null
  const hourMax = hours ? Math.max(...hours) : 0
  const peak = hours ? peakHour(hours) : -1

  // Fitting: a short window leaves out the quote first, then the hour strip.
  const bodyRef = useRef<HTMLDivElement>(null)
  const [fit, setFit] = useState({ width, drop: 0 })
  if (fit.width !== width) setFit({ width, drop: 0 })
  const drop = fit.width === width ? fit.drop : 0
  // After every render on purpose: the content decides; bounded by DROP_ORDER.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useLayoutEffect(() => {
    const el = bodyRef.current
    if (!el || drop >= DROP_ORDER.length) return
    // Overflowing, or the chart squeezed below a comfortable height.
    const chart = el.querySelector<HTMLElement>('.cc-chart')
    const em = parseFloat(getComputedStyle(el).fontSize) || 14
    const squeezed = !!chart && chart.clientHeight < CHART_COMFORT_EM * em
    if (el.scrollHeight > el.clientHeight + 1 || squeezed) setFit({ width, drop: drop + 1 })
  })
  const dropped = new Set(DROP_ORDER.slice(0, drop))

  const barName = (b: Bar) => b.unit === 'day'
    ? f.day(b.start, { weekday: 'long', day: 'numeric', month: 'long' })
    : b.unit === 'week'
      ? (() => { const d = f.day(b.start, { day: 'numeric', month: 'long' }); return t`Week of ${d}` })()
      : f.day(b.start, { month: 'long', year: 'numeric' })
  const barTick = (b: Bar) => b.unit === 'day'
    ? f.day(b.start, { day: 'numeric' })
    : b.unit === 'week' ? f.day(b.start, { day: 'numeric', month: 'short' }) : f.day(b.start, { month: 'short' })

  const readout = (): ReactNode => {
    if (hoverBar != null && bars[hoverBar]) {
      const b = bars[hoverBar]
      const name = barName(b)
      if (b.seconds <= 0) return <Trans><b>{name}</b> · no reading</Trans>
      const time = f.duration(b.seconds)
      const pages = b.pages
      return pages > 0
        ? <Trans><b>{name}</b> · {time} · {pages} pages</Trans>
        : <Trans><b>{name}</b> · {time}</Trans>
    }
    if (best < 0) return null
    const b = bars[best]
    const name = barName(b)
    const time = f.duration(b.seconds)
    return b.unit === 'day' ? <Trans>Best day: <b>{name}</b>, {time}</Trans>
      : b.unit === 'week' ? <Trans>Best week: <b>{name}</b>, {time}</Trans>
        : <Trans>Best month: <b>{name}</b>, {time}</Trans>
  }

  const days = readingDays(data.timeline)
  const span = (() => {
    const tl = data.timeline.filter(d => d.seconds > 0).map(d => d.date).sort()
    if (!tl.length) return null
    // eslint-disable-next-line lingui/no-unlocalized-strings -- ISO time suffix
    const a = new Date(`${tl[0]}T00:00:00`), b = new Date(`${tl[tl.length - 1]}T00:00:00`)
    const fmt = new Intl.DateTimeFormat(f.locale, { day: 'numeric', month: 'long', year: 'numeric' })
    return tl[0] === tl[tl.length - 1] ? fmt.format(a) : fmt.formatRange(a, b)
  })()
  const sittings = data.sessions
  const sittingsText = plural(sittings, { one: '# sitting', other: '# sittings' })
  const daysText = plural(days, { one: '# day', other: '# days' })
  const sittingsLine = sittings > 0 && days > 0
    ? (sittings === 1 ? sittingsText : t`${sittingsText} on ${daysText}`)
    : null
  const sub = [span, sittingsLine].filter(Boolean).join(' · ')

  const pointer = (k: number | null) => (e: ReactPointerEvent) => {
    if (still) return
    if (e.pointerType !== 'mouse' && k == null) return   // a touch keeps its bar until another is touched
    setHoverBar(k)
  }

  const tiles: { key: string; v: ReactNode; k: string }[] = []
  if (data.pagesPerHour != null && data.pagesPerHour > 0) tiles.push({ key: 'pace', v: Math.round(data.pagesPerHour).toLocaleString(f.locale), k: t`pages an hour` })
  if (data.longestSeconds) tiles.push({ key: 'long', v: f.big(data.longestSeconds), k: t`longest sitting` })
  if (data.highlights > 0) tiles.push({ key: 'hl', v: data.highlights.toLocaleString(f.locale), k: plural(data.highlights, { one: 'highlight', other: 'highlights' }) })
  if (data.rating) tiles.push({ key: 'rating', v: <><Star aria-hidden />{data.rating.toLocaleString(f.locale, { maximumFractionDigits: 1 })}</>, k: t`your rating` })

  return (
    <div className="cc-body" ref={bodyRef}>
      <div className="cc-top">
        <span><Trans>Your reading</Trans></span>
        <TurnBack onClick={onTurnBack} still={still} />
      </div>
      {data.totalSeconds > 0 && (
        <>
          <div className="cc-hero font-display">{f.big(data.totalSeconds)}</div>
          {sub && <div className="cc-sub">{sub}</div>}
        </>
      )}
      {bars.length > 0 ? (
        <>
          <div className="cc-chart" data-hover={hoverBar != null ? '' : undefined}
            onPointerLeave={e => { if (!still && e.pointerType === 'mouse') setHoverBar(null) }}>
            {bars.map((b, k) => (
              <div key={b.start} className={cn('cc-col', b.seconds <= 0 && 'cc-zero', hoverBar === k && 'cc-on')}
                onPointerEnter={pointer(k)} onPointerDown={pointer(k)}>
                <i style={{ height: b.seconds > 0 ? `${(b.seconds / max) * 100}%` : 0 }} />
                <span>{labels[k] ? barTick(b) : ''}</span>
              </div>
            ))}
          </div>
          <div className="cc-readout">{readout()}</div>
        </>
      ) : <div className="cc-gap" />}
      {hours && !dropped.has('hours') && (
        <>
          <div className="cc-sect">
            <span><Trans>When you read it</Trans></span>
            <em>{hoverHour != null
              ? (() => { const hr = f.hour(hoverHour); const time = hours[hoverHour] > 0 ? f.duration(hours[hoverHour]) : t`nothing`; return `${hr} · ${time}` })()
              : (() => { const hr = f.hour(peak); return t`mostly around ${hr}` })()}</em>
          </div>
          <div className="cc-hours" onPointerLeave={() => { if (!still) setHoverHour(null) }}>
            {hours.map((s, hr) => (
              <i key={hr} style={{ opacity: hourOpacity(s, hourMax) }} data-on={hoverHour === hr ? '' : undefined}
                onPointerEnter={() => { if (!still) setHoverHour(hr) }} onPointerDown={() => { if (!still) setHoverHour(hr) }} />
            ))}
          </div>
          <div className="cc-ticks">{[0, 6, 12, 18].map(hr => <span key={hr}>{f.hour(hr, { hour: '2-digit' })}</span>)}</div>
        </>
      )}
      {tiles.length > 0 && (
        <div className="cc-tiles" style={{ ['--cc-tiles' as string]: tiles.length }}>
          {tiles.map(x => <div key={x.key} className="cc-tile"><div className="v">{x.v}</div><div className="k">{x.k}</div></div>)}
        </div>
      )}
      {data.quote && !dropped.has('quote') && (
        <div className="cc-quote">
          {data.quote.text}
          <div>{data.quote.chapter
            ? (() => { const chapter = data.quote.chapter; return <Trans>Your first highlight, {chapter}</Trans> })()
            : <Trans>Your first highlight</Trans>}</div>
        </div>
      )}
      <div className="cc-foot">
        <span>{author ? `${title} · ${author}` : title}</span>
        <span className="cc-mark font-display">{t({ message: `${username} · Tome`, comment: 'The mark at the foot of the cover card: the reader, then the app name' })}</span>
      </div>
    </div>
  )
}

// ── The blurb back ───────────────────────────────────────────────────────────

export function BlurbBack({ data, onTurnBack, still, width }: {
  data: BlurbData
  onTurnBack?: () => void
  still?: boolean
  width: number
}) {
  const { hook, body } = useMemo(() => blurbParts(data.description), [data.description])
  // As many lines as the room holds, ended with an ellipsis: never scrolled, never smaller.
  const roomRef = useRef<HTMLDivElement>(null)
  const textRef = useRef<HTMLParagraphElement>(null)
  const [lines, setLines] = useState<{ width: number; n: number } | null>(null)
  useLayoutEffect(() => {
    const room = roomRef.current, text = textRef.current
    if (!room || !text) return
    const measure = () => {
      const lh = parseFloat(getComputedStyle(text).lineHeight) || 24
      const top = text.offsetTop - room.offsetTop
      const n = Math.max(1, Math.floor((room.clientHeight - top) / lh))
      setLines(l => (l && l.n === n && l.width === width ? l : { width, n }))
    }
    measure()
    if (still || typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(measure)
    ro.observe(room)
    return () => ro.disconnect()
  }, [width, still, hook])
  // The back is the cover's colour, so its ink is its own, not the theme's.
  const ink = data.paper?.ink
  const inkStyle = ink ? {
    color: ink,
    ['--foreground' as string]: ink,
    // eslint-disable-next-line lingui/no-unlocalized-strings -- CSS colour
    ['--muted-foreground' as string]: `color-mix(in srgb, ${ink} 70%, transparent)`,
  } as CSSProperties : undefined
  return (
    <div className="cc-body cc-blurbbody" style={inkStyle}>
      <div className="cc-top">
        {data.shelf.length > 0 && <span>{data.shelf.join(' · ')}</span>}
        <TurnBack onClick={onTurnBack} alone still={still} />
      </div>
      <div className="cc-blurb-room" ref={roomRef}>
        {hook && <p className="cc-hook font-display">{hook}</p>}
        {body && (
          <p ref={textRef} className="cc-blurb" style={lines ? { WebkitLineClamp: lines.n, lineClamp: lines.n } as CSSProperties : undefined}>
            {body}
          </p>
        )}
      </div>
      <div className="cc-colophon">
        <div className="t font-display">{data.title}</div>
        {data.author && <div className="a">{data.author}</div>}
        {data.facts.length > 0 && <div className="f">{data.facts.join(' · ')}</div>}
      </div>
      <div className="cc-foot">
        <span>{data.publisher}</span>
        <span className="cc-mark font-display">Tome</span>
      </div>
    </div>
  )
}
