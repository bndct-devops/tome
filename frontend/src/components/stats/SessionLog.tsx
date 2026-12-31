// The per-book session list (BookDetailPage, the Stats Recent Sessions tile).
// Its own file, apart from the chart widgets, so the book page does not pull
// the chart library into the main bundle.
import { useEffect, useRef, useState, type MouseEvent, type ReactNode } from 'react'
import { Plural, Trans } from '@lingui/react/macro'
import { t } from '@lingui/core/macro'
import { Loader2, ChevronDown, ArrowUpDown, TriangleAlert } from 'lucide-react'
import { cn, formatDuration } from '@/lib/utils'
import { api } from '@/lib/api'
import { InfoHint } from '@/components/InfoHint'
import { Pill } from '@/components/page'
import type { SessionEntry } from '@/components/stats/shared'
import { AttributedPagesMark } from '@/components/stats/AttributedPagesMark'
import { num } from '@/components/stats/kit/tokens'
import { dropStatsCache } from '@/components/stats/kit/useStatsGet'
import { sourceLabel, useSessionActions } from '@/components/stats/sessions/actions'
import { SessionTools, TrimPanel } from '@/components/stats/sessions/SessionTools'
import { AnimatePresence, m } from 'motion/react'
import { BookLink, listItem } from '@/components/motion'
import { SittingPanel, SittingPicture } from '@/components/stats/depth/SittingPicture'
import { matchOpenable } from '@/components/stats/depth/model'
import { useSittings } from '@/components/stats/depth/useSittings'

// Legend for the session log's labels and actions, rendered as an InfoHint
// beside whatever heads the list (the "Sessions (N)" header on BookDetailPage,
// the Recent Sessions tile title on Stats). Kept next to SessionLog so the
// explanation and the rows it explains stay in one file.
export function SessionLogHint() {
  return (
    <InfoHint wide>
      <span className="flex flex-col gap-1.5 text-left font-normal normal-case">
        <span><Trans>Each row is one reading session.</Trans></span>
        <span>
          <Trans><span className="font-medium text-foreground">Device name</span> (e.g. Kindle): recorded
          live by the KOReader plugin. <span className="font-medium text-foreground">Web reader</span> /{' '}
          <span className="font-medium text-foreground">Manual</span>: the web reader, or logged by
          hand.</Trans>
        </span>
        <span>
          <Trans><span className="font-medium text-foreground">Imported</span>: from KOReader&apos;s synced
          reading history. Delete only: KOReader already caps idle time, so there is nothing to trim.</Trans>
        </span>
        <span>
          <Trans><span className="font-medium text-foreground">Not counted</span>: a live device session
          whose sitting is also described by imported history. Listed for completeness,
          excluded from the totals so nothing is counted twice.</Trans>
        </span>
        <span>
          <Trans>The triangle marks an implausibly long session. Scissors shorten a session, the bin
          deletes it.</Trans>
        </span>
      </span>
    </InfoHint>
  )
}

// Paginated session log: same rows as the Stats page's "Recent Sessions" card,
// without the card frame. Self-contained: fetches, paginates, deletes and trims
// via the API, so it works as a dashboard tile without pushing state upward.
// With `bookId` it becomes the per-book drill-down inside the time table and on
// BookDetailPage (#150); `onChange` lets that host refresh its own aggregates
// after a trim or delete. `days` (reading-day strings from session_timeline)
// narrows it to sittings that started on those days (a bar of the book page's
// time chart); `lead` stands at the start of the line with the sort button.
// `expected`: how many rows the host knows there are; the first load holds
// that many (at most a page) at the rows' height, so the log lands without growing.
// `pictures` (the book page, for a book with page turns): a row whose sitting has
// them and a chapter end shows its small picture and opens to the full one.
export function SessionLog({ bookId, days, onChange, expected, pictures = false, lead }: { bookId?: number; days?: string[]; onChange?: () => void; expected?: number; pictures?: boolean; lead?: ReactNode } = {}) {
  const [sessions, setSessions] = useState<SessionEntry[]>([])
  const [total, setTotal] = useState(0)
  const [loaded, setLoaded] = useState(0)
  // Loading from the first render, so the empty line never shows before the first answer.
  const [loading, setLoading] = useState(true)
  const [first, setFirst] = useState(true)
  const [sort, setSort] = useState<'recent' | 'longest'>('recent')
  const dayKey = days?.join()
  const seq = useRef(0)
  const load = (offset: number, replace: boolean) => {
    setLoading(true)
    const n = ++seq.current
    const bookParam = bookId != null ? `&book_id=${bookId}` : ''
    // Reading-day bucketing needs the client timezone; sent always so `day`
    // filtering and the server's day labels agree.
    const tzParam = `&tz_offset=${new Date().getTimezoneOffset()}`
    type Answer = { total: number; sessions: SessionEntry[] }
    const ask = (limit: number, day = '') => api.get<Answer>(`/stats/sessions?offset=${offset}&limit=${limit}&sort=${sort}${bookParam}${day}${tzParam}`)
    // The server takes one day at a time; a bar's few days come whole and are put in order here.
    const answer: Promise<Answer> = days
      ? Promise.all(days.map((d) => ask(200, `&day=${d}`))).then((all) => {
          const rows = all.flatMap((a) => a.sessions)
          rows.sort(sort === 'longest'
            ? (a, b) => (b.duration_seconds ?? 0) - (a.duration_seconds ?? 0)
            : (a, b) => Date.parse(b.started_at ?? '') - Date.parse(a.started_at ?? ''))
          return { total: rows.length, sessions: rows }
        })
      : ask(20)
    answer
      .then((res) => {
        if (n !== seq.current) return
        setSessions((prev) => (replace ? res.sessions : [...prev, ...res.sessions]))
        setTotal(res.total)
        setLoaded(offset + res.sessions.length)
      })
      .catch(() => {})
      .finally(() => { if (n === seq.current) { setLoading(false); setFirst(false) } })
  }
  useEffect(() => {
    load(0, true)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sort, bookId, dayKey])

  const sittings = useSittings(sessions, pictures)
  const [openIds, setOpenIds] = useState<ReadonlySet<SessionEntry['id']>>(new Set())

  const actions = useSessionActions({
    onTrimmed: (s, seconds) => {
      setSessions((prev) =>
        prev.map((row) =>
          row.id === s.id
            ? { ...row, duration_seconds: seconds, suspect: false, suggested_seconds: null }
            : row,
        ),
      )
      // Every stats total counted this session; the Stats page asks again on the drop.
      dropStatsCache('/stats')
      onChange?.()
    },
    onDeleted: (s) => {
      setSessions((prev) => prev.filter((row) => row.id !== s.id))
      setTotal((prev) => prev - 1)
      setLoaded((prev) => prev - 1)
      dropStatsCache('/stats')
      onChange?.()
    },
  })

  // One panel under a row at a time: while a session is being trimmed its picture
  // is away, and opening the picture puts the trim away.
  const isOpen = (id: SessionEntry['id']) => openIds.has(id) && actions.trimId !== id
  const toggle = (id: SessionEntry['id']) => {
    const opening = !isOpen(id)
    if (actions.trimId === id) actions.closeTrim()
    setOpenIds((old) => {
      const next = new Set(old)
      if (opening) next.add(id)
      else next.delete(id)
      return next
    })
  }

  if (sessions.length === 0 && !loading) {
    return (
      <>
        {lead && <div className="flex min-h-7 items-center gap-3">{lead}</div>}
        <p className="py-8 text-center text-[14px] text-muted-foreground"><Trans>No sessions recorded.</Trans></p>
      </>
    )
  }
  const holding = first && sessions.length === 0
  // On a book's own page the book column would repeat one title on every row.
  const showBook = bookId == null
  const cols = showBook
    ? 'sm:grid-cols-[minmax(0,1.4fr)_150px_96px_minmax(0,1fr)_72px]'
    : pictures
      ? 'sm:grid-cols-[132px_96px_minmax(0,1fr)_minmax(0,2fr)_72px]'
      : 'sm:grid-cols-[170px_110px_minmax(0,1fr)_72px]'
  const when = (s: SessionEntry) =>
    s.started_at ? new Date(s.started_at).toLocaleDateString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : '-'
  const dur = (s: SessionEntry) => (s.duration_seconds != null ? formatDuration(s.duration_seconds) : '-')
  const pages = (s: SessionEntry) =>
    s.pages_turned != null && s.pages_turned > 0 ? (
      <span className="inline-flex items-center gap-1 whitespace-nowrap">
        <Plural value={s.pages_turned} one="# page" other="# pages" />
        {s.pages_attributed && <AttributedPagesMark />}
      </span>
    ) : null
  const deviceTitle = (s: SessionEntry) =>
    s.kind === 'imported'
      ? t`Imported from KOReader reading history`
      : !s.counted
        ? t`Not in totals: this book's imported KOReader history already covers this reading`
        : undefined
  const deviceNote = (s: SessionEntry) =>
    s.kind === 'imported' ? <Trans>Imported</Trans> : !s.counted ? <Trans>Not counted</Trans> : null

  return (
    <div className="flex flex-col">
      <div className="flex items-center gap-3 pb-2">
        {lead}
        <button
          type="button"
          onClick={() => setSort(sort === 'recent' ? 'longest' : 'recent')}
          className="ml-auto inline-flex shrink-0 items-center gap-1.5 rounded-full px-2 py-1 text-[13px] text-muted-foreground transition-colors hover:bg-secondary hover:text-foreground"
          title={t`Toggle sort order`}
        >
          <ArrowUpDown className="h-3.5 w-3.5" />
          {sort === 'recent' ? t`Newest first` : t`Longest first`}
        </button>
      </div>
      <div className={cn('hidden gap-3 border-b border-border/70 pb-2 text-[12px] font-bold uppercase tracking-[0.1em] text-muted-foreground sm:grid', cols)}>
        {showBook && <span><Trans>Book</Trans></span>}
        <span><Trans>Date</Trans></span>
        <span><Trans>Duration</Trans></span>
        <span><Trans>Device</Trans></span>
        {pictures && <span />}
        <span />
      </div>
      {holding && Array.from({ length: Math.min(Math.max(expected ?? 3, 1), 20) }, (_, i) => (
        <div key={i} aria-hidden className="flex items-center gap-3 border-b border-border/70 py-2.5">
          <div className="flex h-[42px] min-w-0 flex-1 flex-col justify-center gap-1.5 sm:h-[37px]">
            <div className="h-3.5 w-32 rounded bg-muted" />
            <div className="h-3 w-20 rounded bg-muted/70" />
          </div>
        </div>
      ))}
      <AnimatePresence initial={false}>
      {sessions.map((s) => {
        const sitting = pictures ? matchOpenable(s, sittings) : null
        const open = !!sitting && isOpen(s.id)
        const length = dur(s)
        const small = sitting && !open && <SittingPicture sitting={sitting} compact className="w-full" />
        // A row with page turns: the length is the button, and a click anywhere on the
        // row that is no link or button does the same (as on Stats > Sessions).
        const opener = (label: ReactNode) => sitting ? (
          <button type="button" aria-expanded={open} aria-label={open ? t`Hide how this sitting went, ${length}` : t`Show how this sitting went, ${length}`} onClick={() => toggle(s.id)}
            className="inline-flex items-center gap-1 rounded-sm align-middle focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
            {label}
            <ChevronDown aria-hidden="true" className={cn('h-3.5 w-3.5 shrink-0 text-muted-foreground transition-transform duration-200 ease-(--spring)', open && 'rotate-180')} />
          </button>
        ) : label
        const onRow = sitting ? (e: MouseEvent) => {
          // eslint-disable-next-line lingui/no-unlocalized-strings -- CSS selector
          if (!(e.target as Element).closest('a, button')) toggle(s.id)
        } : undefined
        return (
        <m.div key={s.id} {...listItem} data-session-row className="border-b border-border/70">
          <div onClick={onRow} className={cn('flex items-start gap-3 py-2.5 sm:grid sm:items-center', cols, sitting && 'cursor-pointer')}>
            {/* Phones: one block, the date (or book) on top, the rest under it. */}
            <div className="min-w-0 flex-1 sm:contents">
              {showBook && (
                <div className="truncate text-[15px] font-medium text-foreground">
                  {s.book_id ? (
                    <BookLink book={{ id: s.book_id, title: s.book_title ?? '' }} className="transition-colors hover:text-primary">{s.book_title}</BookLink>
                  ) : (
                    <span className="text-muted-foreground">{s.book_title}</span>
                  )}
                </div>
              )}
              <div className={cn(showBook ? 'text-[14px] text-muted-foreground' : 'text-[15px] text-foreground')}>
                {when(s)}
              </div>
              <div className="text-[13px] text-muted-foreground sm:hidden">
                {dur(s)}
                {pages(s) && <>{' · '}{pages(s)}</>}
                {' · '}{sourceLabel(s.device)}
                {deviceNote(s) && <> · {deviceNote(s)}</>}
                {sitting && <>{' '}{opener(null)}</>}
              </div>
              <div className="hidden text-[14px] text-muted-foreground sm:block">
                <div className="inline-flex items-center gap-1.5">
                  {opener(length)}
                  {s.suspect && (
                    <TriangleAlert className="h-3.5 w-3.5 shrink-0 text-warning" aria-label={t`Unusually long session`} />
                  )}
                </div>
                {pages(s) && <div className="text-[13px] text-muted-foreground/70">{pages(s)}</div>}
              </div>
              <div className="hidden min-w-0 text-[14px] text-muted-foreground sm:block" title={deviceTitle(s)}>
                <span className="break-words">{sourceLabel(s.device)}</span>
                {deviceNote(s) && <span className="block text-[13px] text-muted-foreground/70">{deviceNote(s)}</span>}
              </div>
              {pictures && <div className="hidden min-w-0 sm:block">{small}</div>}
            </div>
            <div className="-my-1 flex shrink-0 items-center justify-end gap-0.5">
              {s.suspect && (
                <TriangleAlert className="mr-1 h-3.5 w-3.5 shrink-0 text-warning sm:hidden" aria-label={t`Unusually long session`} />
              )}
              <SessionTools s={s} a={actions} />
            </div>
          </div>
          {small && <div onClick={onRow} className="cursor-pointer pb-3 sm:hidden">{small}</div>}
          {sitting && <SittingPanel sitting={sitting} open={open} />}
          <TrimPanel s={s} a={actions} />
        </m.div>
        )
      })}
      </AnimatePresence>
      {loaded < total && (
        <div className="flex justify-center pt-3">
          <Pill variant="quiet" onClick={() => load(loaded, false)} disabled={loading}>
            {loading ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <>
                <ChevronDown className="h-4 w-4" />
                {(() => { const left = num(total - loaded); return <span><Trans>Show more ({left} remaining)</Trans></span> })()}
              </>
            )}
          </Pill>
        </div>
      )}
    </div>
  )
}
