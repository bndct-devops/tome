// Time per chapter: page-stat dwell bucketed into the book's own chapters, as a
// line and, on request, as a list. Shown under "Chapters" on the reading tab.
import { useState } from 'react'
import { Trans, useLingui } from '@lingui/react/macro'
import { t } from '@lingui/core/macro'
import { InfoHint } from '@/components/InfoHint'
import { Unfold } from '@/components/motion'
import { formatDuration } from '@/lib/utils'
import type { ChapterTime } from './types'

// When a chapter was actually read, honest about sittings:
//   one sitting  → "Jun 2, 17:40 - 18:54"
//   two or three → "Jun 2 17:40-18:10 · Jun 3 21:00-21:34"
//   more         → "5 sittings · Jun 2 - Jun 8"
function chapterReadSpan(c: ChapterTime): string {
  const s = c.sittings
  if (!s || s.length === 0) return ''
  const day = (ts: number) =>
    new Date(ts * 1000).toLocaleDateString(undefined, { day: 'numeric', month: 'short' })
  const clock = (ts: number) =>
    new Date(ts * 1000).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })
  if (s.length === 1) {
    const d = day(s[0].start_ts), from = clock(s[0].start_ts), to = clock(s[0].end_ts)
    return t`read ${d}, ${from} to ${to}`
  }
  if (s.length <= 3) {
    const span = s.map(x => `${day(x.start_ts)} ${clock(x.start_ts)}-${clock(x.end_ts)}`).join(' · ')
    return t`read ${span}`
  }
  const count = s.length, from = day(s[0].start_ts), to = day(s[s.length - 1].end_ts)
  return t`${count} sittings · ${from} to ${to}`
}

// Short variant for the line-chart tooltip (dates only, no clock times).
function chapterReadSpanShort(c: ChapterTime): string {
  const s = c.sittings
  if (!s || s.length === 0) return ''
  const day = (ts: number) =>
    new Date(ts * 1000).toLocaleDateString(undefined, { day: 'numeric', month: 'short' })
  const a = day(s[0].start_ts)
  const b = day(s[s.length - 1].end_ts)
  return a === b ? t`read ${a}` : t`read ${a} to ${b}`
}

export function ChapterTimes({ chapters }: { chapters: ChapterTime[] }) {
  const { t } = useLingui()
  const [showDetails, setShowDetails] = useState(false)
  const max = Math.max(...chapters.map(c => c.seconds), 1)
  const total = chapters.reduce((s, c) => s + c.seconds, 0)
  return (
    <div>
      <div className="flex items-center gap-1.5 text-[14px] text-muted-foreground">
        {(() => { const dur = formatDuration(total); const n = chapters.length; return <span className="tabular-nums">{t`${dur} across ${n} chapters`}</span> })()}
        <InfoHint text={t`Device reading time mapped into the book's chapters. Hover the line for a chapter's time; a flat stretch hasn't been read on a synced device.`} />
      </div>
      <ChapterLineChart chapters={chapters} />
      <Unfold open={showDetails}>
        <ul className="space-y-1.5 pt-3">
          {chapters.map(c => (
            <li
              key={c.idx}
              className="flex items-center gap-3 -mx-2 px-2 py-0.5 rounded-md hover:bg-muted/50 transition-colors"
              title={[c.title, chapterReadSpan(c)].filter(Boolean).join(' · ')}
            >
              <span className="w-40 sm:w-56 shrink-0 truncate text-[13px] text-muted-foreground">
                {c.title}
              </span>
              <span className="flex-1 h-2 rounded bg-muted/60 overflow-hidden">
                <span
                  className="block h-full rounded bg-primary/60"
                  style={{ width: c.seconds > 0 ? `${Math.max(Math.round((c.seconds / max) * 100), 3)}%` : '0%' }}
                />
              </span>
              <span className="w-14 shrink-0 text-right text-[13px] tabular-nums text-muted-foreground">
                {c.seconds <= 0 ? '-' : c.seconds < 60 ? '<1m' : formatDuration(c.seconds)}
              </span>
            </li>
          ))}
        </ul>
      </Unfold>
      <button
        onClick={() => setShowDetails(v => !v)}
        className="mt-3 text-[14px] font-medium text-primary hover:underline underline-offset-4"
      >
        {showDetails ? t`Hide details` : t`Show details`}
      </button>
    </div>
  )
}

// Line/area rendering of time-per-chapter: one series, so no legend - the
// block title names it. Hover snaps to the nearest chapter and shows a styled
// tooltip (name + time) with a marker dot; both are HTML overlays positioned
// in percent, because the SVG stretches (preserveAspectRatio="none") and
// would distort anything drawn inside it.
function ChapterLineChart({ chapters }: { chapters: ChapterTime[] }) {
  const { t } = useLingui()
  const W = 600, H = 80, PAD = 2
  const n = chapters.length
  const max = Math.max(...chapters.map(c => c.seconds), 1)
  const [hover, setHover] = useState<number | null>(null)
  const x = (i: number) => n === 1 ? W / 2 : PAD + (i / (n - 1)) * (W - 2 * PAD)
  const y = (s: number) => H - PAD - (s / max) * (H - 2 * PAD)
  const pts = chapters.map((c, i) => `${x(i).toFixed(1)},${y(c.seconds).toFixed(1)}`).join(' ')
  const area = `${PAD},${H - PAD} ${pts} ${(W - PAD).toFixed(1)},${H - PAD}`

  const onMove = (e: React.MouseEvent<HTMLDivElement>) => {
    const rect = e.currentTarget.getBoundingClientRect()
    const frac = (e.clientX - rect.left) / rect.width
    setHover(Math.min(Math.max(Math.round(frac * (n - 1)), 0), n - 1))
  }
  const h = hover !== null ? chapters[hover] : null
  const hx = hover !== null ? (x(hover) / W) * 100 : 0
  const hy = h ? (y(h.seconds) / H) * 100 : 0

  return (
    <div className="mt-3">
      <div className="relative" onMouseMove={onMove} onMouseLeave={() => setHover(null)}>
        <svg viewBox={`0 0 ${W} ${H}`} className="w-full h-20 block" preserveAspectRatio="none" role="img" aria-label={t`Time per chapter, line view`}>
          <line x1={PAD} y1={H - PAD} x2={W - PAD} y2={H - PAD} className="stroke-border/60" strokeWidth="1" />
          <polygon points={area} className="fill-primary/15" />
          <polyline points={pts} className="stroke-primary/70 fill-none" strokeWidth="2" strokeLinejoin="round" vectorEffect="non-scaling-stroke" />
        </svg>
        {h && (
          <>
            <span
              className="pointer-events-none absolute w-2 h-2 rounded-full bg-primary ring-2 ring-card -translate-x-1/2 -translate-y-1/2"
              style={{ left: `${hx}%`, top: `${hy}%` }}
            />
            <div
              className="pointer-events-none absolute z-10 whitespace-nowrap rounded-lg bg-card px-2.5 py-1.5 text-[13px] shadow-lg ring-1 ring-panel-ring"
              style={{
                left: `${Math.min(Math.max(hx, 10), 90)}%`,
                top: `${Math.max(hy - 8, 0)}%`,
                transform: 'translate(-50%, -100%)',
              }}
            >
              <span className="text-foreground">{h.title}</span>
              <span className="text-muted-foreground tabular-nums">
                {' · '}{h.seconds <= 0 ? t`not read` : h.seconds < 60 ? '<1m' : formatDuration(h.seconds)}
                {chapterReadSpanShort(h) && ` · ${chapterReadSpanShort(h)}`}
              </span>
            </div>
          </>
        )}
      </div>
      <div className="flex justify-between text-[13px] text-muted-foreground/50 mt-1">
        <span><Trans>ch. 1</Trans></span>
        <span><Trans>ch. {n}</Trans></span>
      </div>
    </div>
  )
}
