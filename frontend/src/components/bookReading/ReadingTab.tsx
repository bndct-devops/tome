// The "Your reading" tab of a book page: three figures of one form (the time, the
// pages, the hours), then the sessions and the chapters, folded.
import { useEffect, useRef, useState } from 'react'
import { ChevronDown, History as HistoryIcon, Trash2 } from 'lucide-react'
import { Trans, useLingui } from '@lingui/react/macro'
import { plural } from '@lingui/core/macro'
import { Pill } from '@/components/page'
import { RunningNumber, Unfold } from '@/components/motion'
import { SessionLog, SessionLogHint } from '@/components/stats/SessionLog'
import { wallClock } from '@/components/stats/depth/clock'
import { wholePct } from '@/components/stats/depth/model'
import type { BookDepthAnswer } from '@/components/stats/depth/types'
import { reducedMotion } from '@/components/stats/kit/motion'
import { num } from '@/components/stats/kit/tokens'
import { dropStatsCache } from '@/components/stats/kit/useStatsGet'
import { api } from '@/lib/api'
import type { Bar } from '@/lib/coverCard'
import { cn, formatDuration } from '@/lib/utils'
import { firstJsDay } from '@/lib/weekStart'
import { ChapterTimes } from './ChapterTimes'
import { ManualLogControls } from './ManualLog'
import { NOON_TO_NOON, busiestHours, daysIn, foldCurve, progressPoints, timeBars } from './model'
import { MomentumChip } from './Momentum'
import type { ReadingStatsResponse } from './types'
import { Unit } from './Unit'

// eslint-disable-next-line lingui/no-unlocalized-strings -- ISO time part
const dateOf = (iso: string) => new Date(iso + 'T00:00:00')
const shortDay = (iso: string) => dateOf(iso).toLocaleDateString(undefined, { day: 'numeric', month: 'short' })
const longDay = (iso: string) => dateOf(iso).toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short' })
const hour = (h: number) => wallClock(`${String(h).padStart(2, '0')}:00`)
/** A bar's time: never "0m" for a few seconds. */
const time = (s: number) => (s > 0 && s < 60 ? '<1m' : formatDuration(Math.round(s)))

/** Everyone's reading of the book, when that says more than your own. */
export function AllReaders({ stats, className }: { stats: ReadingStatsResponse; className?: string }) {
  const { t } = useLingui()
  const all = stats.aggregate
  if (!all || !(all.distinct_readers > 1 || (all.distinct_readers > 0 && stats.own.total_seconds === 0))) return null
  const dur = formatDuration(all.total_seconds)
  const days = plural(all.total_sessions, { one: '# reading day', other: '# reading days' })
  const readers = plural(all.distinct_readers, { one: '# reader', other: '# readers' })
  return <p className={cn('text-[14px] text-muted-foreground', className)}>{t`All readers: ${dur} · ${days} · ${readers}`}</p>
}

export function ReadingTab({ stats, depth, bookId, onChange, onHistory }: {
  stats: ReadingStatsResponse
  depth: BookDepthAnswer | null
  bookId: number
  /** After anything here changed the book's reading. */
  onChange: () => void
  onHistory: () => void
}) {
  const { t } = useLingui()
  const { own, intensity } = stats
  const chapters = stats.chapters ?? []
  const timeline = own.session_timeline
  const [open, setOpen] = useState<'sessions' | 'chapters' | null>(null)
  // The days whose sessions the log shows (a bar was opened), or null for all.
  const [only, setOnly] = useState<{ label: string; days: string[] } | null>(null)
  const folds = useRef<HTMLDivElement>(null)

  const bars = timeBars(timeline, firstJsDay())
  const nameOf = (b: Bar) => {
    if (b.unit === 'day') return longDay(b.start)
    if (b.unit === 'month') return dateOf(b.start).toLocaleDateString(undefined, { month: 'long', year: 'numeric' })
    const from = shortDay(b.start), to = shortDay(b.end)
    return t`${from} to ${to}`
  }
  const barTip = (b: Bar) => {
    const day = b.unit === 'day' ? timeline.find((d) => d.date === b.start) : undefined
    const prog = day?.progress_pct
    const notes = [
      b.pages > 0 ? plural(b.pages, { one: '# page', other: '# pages' }) : null,
      prog != null ? t`${prog}% in` : null,
    ].filter(Boolean)
    return { title: nameOf(b), value: b.seconds > 0 ? time(b.seconds) : t`no reading`, note: notes.join(' · ') || undefined }
  }
  const openBar = (i: number) => {
    setOnly({ label: nameOf(bars[i]), days: daysIn(bars[i], timeline) })
    setOpen('sessions')
  }
  // The log opens under the charts: brought into view when it would open below the window.
  useEffect(() => {
    const el = folds.current
    if (only && el && el.getBoundingClientRect().top > window.innerHeight - 260) {
      el.scrollIntoView({ block: 'center', behavior: reducedMotion() ? 'auto' : 'smooth' })
    }
  }, [only])
  const toggle = (which: 'sessions' | 'chapters') => {
    if (open === 'sessions') setOnly(null)
    setOpen((o) => (o === which ? null : which))
  }

  const first = timeline[0], last = timeline[timeline.length - 1]
  const busiest = first && timeline.reduce((a, b) => (b.seconds > a.seconds ? b : a), first)
  const curve = intensity ? foldCurve(intensity.curve) : []
  const points = intensity ? [] : progressPoints(timeline)
  const best = busiestHours(own.hour_seconds)

  const timeUnit = (() => {
    const day = busiest ? shortDay(busiest.date) : ''
    return (
      <Unit id="time" label={t`Time reading`} value={<RunningNumber arrive className="proportional-nums" value={own.total_seconds} format={(n) => formatDuration(Math.round(n))} />}
        chart={t`Reading time by day. Enter on a bar opens its sessions.`}
        bars={bars.map((b) => ({ value: b.seconds, tip: barTip(b) }))} onOpen={openBar}
        peak={bars.length > 1 ? time : undefined}
        from={first ? shortDay(first.date) : ''} to={timeline.length > 1 ? shortDay(last.date) : ''}
        note={<>
          {timeline.length > 1 ? <Trans>Most on {day}</Trans> : <Trans>All on one day</Trans>}
          {own.status === 'reading' && own.momentum && <>{' · '}<MomentumChip momentum={own.momentum} /></>}
        </>} />
    )
  })()

  const pagesUnit = intensity ? (() => {
    const total = num(intensity.total_pages)
    return (
      <Unit id="pages" label={t`Pages read`} value={<RunningNumber arrive className="proportional-nums" value={intensity.pages_read} format={(n) => num(Math.round(n))} />}
        chart={t`Reading time from the start of the book to its end`}
        bars={curve.map((v, i) => {
          const at = Math.round((i / curve.length) * 100)
          return { value: v, tip: { title: t`${at} % into the book`, value: v > 0 ? time(v) : t`not read` } }
        })}
        peak={time} from={t`start of the book`} to={t`end`}
        note={intensity.reread_bins > 0
          ? plural(intensity.reread_bins, { one: `of ${total}, # stretch read twice`, other: `of ${total}, # stretches read twice` })
          : <Trans>of {total}</Trans>} />
    )
  })() : points.length > 0 ? (
    <Unit id="progress" label={t`Progress`} unit="%" value={<RunningNumber arrive className="proportional-nums" value={points[points.length - 1].pct} />}
      chart={t`How far each reading day got`}
      bars={points.map((p) => { const pct = p.pct; return { value: pct, tip: { title: longDay(p.date), value: t`${pct}% in` } } })}
      peak={(pct) => `${pct}%`} from={shortDay(points[0].date)} to={points.length > 1 ? shortDay(points[points.length - 1].date) : ''}
      note={<Trans>where each reading day ended</Trans>} />
  ) : null

  const hoursUnit = best && (() => {
    const from = hour(best.from), to = hour(best.to), share = wholePct(best.share)
    return (
      <Unit id="hours" label={t`Between ${from} and ${to}`} value={<RunningNumber arrive className="proportional-nums" value={best.seconds} format={(n) => formatDuration(Math.round(n))} />}
        chart={t`Reading time by hour of the day, from noon to noon`}
        bars={NOON_TO_NOON.map((h) => {
          const s = own.hour_seconds[h] ?? 0
          const a = hour(h), b = hour((h + 1) % 24)
          return { value: s, tip: { title: t`${a} to ${b}`, value: s > 0 ? time(s) : t`no reading` } }
        })}
        peak={time} from={hour(12)} mid={hour(0)} to={hour(12)}
        note={<Trans>{share} % of the reading time</Trans>} />
    )
  })()

  const head = (which: 'sessions' | 'chapters') => ({
    type: 'button' as const, onClick: () => toggle(which), 'aria-expanded': open === which,
     
    className: 'flex items-center gap-2 rounded-sm text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-4 focus-visible:ring-offset-background',
  })
  // eslint-disable-next-line lingui/no-unlocalized-strings -- classes
  const h2 = 'font-display text-[20px] font-bold leading-none text-foreground'
  const chevron = (which: 'sessions' | 'chapters') => (
    <ChevronDown aria-hidden="true" className={cn('h-5 w-5 text-muted-foreground transition-transform duration-200 ease-(--spring)', open === which && 'rotate-180')} />
  )
  const nSessions = own.sessions, nChapters = chapters.length
  return (
    <div className="@container flex flex-col gap-8">
      <div className="grid gap-x-8 gap-y-9 @[640px]:grid-cols-3 @[800px]:gap-x-10">
        {timeUnit}
        {pagesUnit}
        {hoursUnit}
      </div>
      <AllReaders stats={stats} className="-mt-2" />
      <div ref={folds} className="border-t border-border pt-5">
        <div className="flex flex-wrap items-center gap-x-8 gap-y-3">
          <button {...head('sessions')}>
            <h2 className={h2}><Trans>Sessions <span className="font-semibold text-muted-foreground">({nSessions})</span></Trans></h2>
            {chevron('sessions')}
          </button>
          {nChapters > 0 && (
            <button {...head('chapters')}>
              <h2 className={h2}><Trans>Chapters <span className="font-semibold text-muted-foreground">({nChapters})</span></Trans></h2>
              {chevron('chapters')}
            </button>
          )}
        </div>
        <Unfold open={open === 'sessions'}>
          <Sessions bookId={bookId} own={own} pictures={!!depth?.available} imported={!!intensity} only={only} onAll={() => setOnly(null)} onChange={onChange} onHistory={onHistory} />
        </Unfold>
        <Unfold open={open === 'chapters'}><div className="pt-4"><ChapterTimes chapters={chapters} /></div></Unfold>
      </div>
    </div>
  )
}

/** The opened sessions: the log (of the days a bar was opened for, or all of it), then what can be done with it. */
function Sessions({ bookId, own, pictures, imported, only, onAll, onChange, onHistory }: {
  bookId: number
  own: ReadingStatsResponse['own']
  pictures: boolean
  /** KOReader's page history is part of this book's reading: it can be cleared. */
  imported: boolean
  only: { label: string; days: string[] } | null
  onAll: () => void
  onChange: () => void
  onHistory: () => void
}) {
  const { t } = useLingui()
  // Counts what changed the sessions outside the log itself, which then asks for them again.
  const [version, setVersion] = useState(0)
  const [confirming, setConfirming] = useState(false)
  const [clearing, setClearing] = useState(false)
  const changed = () => { dropStatsCache('/stats'); setVersion((v) => v + 1); onChange() }
  const clear = () => {
    setClearing(true)
    api.delete(`/books/${bookId}/imported-history`)
      .then(() => { setConfirming(false); changed() })
      .catch(() => {})
      .finally(() => setClearing(false))
  }
  return (
    <div className="pt-4">
      <SessionLog key={`${version}|${only?.days.join() ?? ''}`} bookId={bookId} days={only?.days} onChange={onChange}
        expected={only ? only.days.length : own.sessions} pictures={pictures}
        lead={<>
          <span className="inline-flex shrink-0 items-center gap-1.5 text-[14px]">
            {only ? <span className="font-medium text-foreground">{only.label}</span> : <span className="text-muted-foreground"><Trans>All sessions</Trans></span>}
            <SessionLogHint />
          </span>
          {only && (
              <button type="button" onClick={onAll} className="rounded-sm text-left text-[14px] font-medium text-primary underline-offset-4 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
                <Trans>Show all sessions</Trans>
              </button>
          )}
        </>} />
      <div className="pt-3">
        <ManualLogControls bookId={bookId} onChange={changed} exportRows={own.session_timeline}>
          <Pill variant="quiet" onClick={onHistory} title={t`Restore an earlier reading position after a bad sync`}>
            <HistoryIcon className="h-4 w-4" /><Trans>Position history</Trans>
          </Pill>
          {imported && (
            <Pill variant="destructive" onClick={() => setConfirming((c) => !c)} aria-expanded={confirming}
              title={t`Clear imported history: remove this book's KOReader page data`}>
              <Trash2 className="h-4 w-4" /><Trans>Clear imported history</Trans>
            </Pill>
          )}
        </ManualLogControls>
        <Unfold open={confirming}>
          <div className="flex flex-wrap items-center gap-2 pt-3 text-[14px]">
            <span className="text-muted-foreground">
              <Trans>Remove all of this book&apos;s imported KOReader history? Web and manual sessions stay. Reading it on the device again will re-import from there on.</Trans>
            </span>
            <Pill onClick={clear} disabled={clearing} className="bg-destructive text-white hover:bg-destructive/90">
              {clearing ? t`Clearing…` : t`Clear`}
            </Pill>
            <Pill variant="quiet" onClick={() => setConfirming(false)}><Trans>Cancel</Trans></Pill>
          </div>
        </Unfold>
      </div>
    </div>
  )
}
