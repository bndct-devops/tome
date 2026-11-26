// Library-tab stats widgets - chart/content-only, shared by StatsPage and the Lab.
import { BookLink } from '@/components/motion'
import { Fragment, useState } from 'react'
import { Trans } from '@lingui/react/macro'
import { t } from '@lingui/core/macro'
import {
  ResponsiveContainer,
  ComposedChart,
  Area,
  Bar,
  PieChart,
  Pie,
  Cell,
  XAxis,
  YAxis,
  Tooltip,
  Legend,
} from 'recharts'
import { FileText, ArrowUpDown, ChevronUp, ChevronDown, BookOpen } from 'lucide-react'
import { Link } from 'react-router-dom'
import { useYearbookYears } from '@/lib/yearbookYears'
import { cn, formatDuration } from '@/lib/utils'
import { useChartPalette } from '@/lib/useChartPalette'
import { useChartColors } from '@/lib/useChartAccent'
import { ChartTooltip, type StatsResponse } from '@/components/stats/shared'
import { fig, num } from '@/components/stats/kit/tokens'
import { axisDuration, niceDurationTicks } from '@/components/stats/axis'
import { SessionLog } from '@/components/stats/SessionLog'
import { coverSrc } from '@/lib/covers'

/** Into the Yearbook of the tile's year, when that year has one. */
function YearbookLink({ year }: { year: number | null }) {
  const years = useYearbookYears()
  if (year == null || !years?.includes(year)) return null
  return (
    <Link to={`/yearbook/${year}`} className="mt-4 inline-flex items-center gap-1.5 text-[14px] font-medium text-primary hover:underline underline-offset-4">
      <BookOpen className="h-4 w-4" />
      <Trans>Open your Yearbook {year}</Trans>
    </Link>
  )
}

export function YearInReview({ summary, year = null }: { summary: StatsResponse['year_summary']; year?: number | null }) {
  if (!summary) {
    return (
      <div className="py-2 text-[14px] text-muted-foreground">
        <Trans>Select <span className="mx-1 font-medium text-foreground">1y</span> or <span className="mx-1 font-medium text-foreground">All</span> to see your year in review.</Trans>
        <div><YearbookLink year={year} /></div>
      </div>
    )
  }
  // Six bare numbers (the Stat look at 30px), no nested frames or icons.
  const items: { label: string; value: string }[] = [
    { label: t`Books finished`, value: num(summary.books_finished) },
    { label: t`Total hours`, value: `${fig(summary.total_hours)}h` },
    { label: t`Top genre`, value: summary.top_genre ?? '--' },
    { label: t`Longest streak`, value: `${num(summary.longest_streak_days)}d` },
    { label: t`Total sessions`, value: num(summary.total_sessions) },
    { label: t`Most active month`, value: summary.most_active_month ?? '--' },
  ]
  return (
    <div>
      <div className="grid grid-cols-2 gap-x-6 gap-y-5 pb-1 sm:grid-cols-3">
      {items.map((it) => (
        <div key={it.label} className="min-w-0">
          <div className="truncate text-[13px] text-muted-foreground">{it.label}</div>
          <p className="mt-1.5 truncate font-display text-[30px] font-bold leading-none text-foreground">{it.value}</p>
        </div>
      ))}
      </div>
      <YearbookLink year={year} />
    </div>
  )
}

export function CategoryBreakdown({ data }: { data: StatsResponse['by_category'] }) {
  const palette = useChartPalette()
  if (data.length === 0) return <p className="py-2 text-[14px] text-muted-foreground"><Trans>No category data.</Trans></p>
  const total = data.reduce((s, c) => s + c.seconds, 0)
  return (
    <ResponsiveContainer initialDimension={{ width: 1, height: 1 }} width="100%" height="100%">
      <PieChart>
        <Pie data={data} dataKey="seconds" nameKey="category" cx="50%" cy="50%" outerRadius="90%" label={false} stroke="none" isAnimationActive={false}>
          {data.map((_, i) => (
            <Cell key={i} fill={palette[i % palette.length]} />
          ))}
        </Pie>
        <Tooltip
          cursor={false}
          wrapperStyle={{ outline: 'none' }}
          isAnimationActive={false}
          content={({ active, payload }) => {
            if (!active || !payload?.length) return null
            const d = payload[0].payload
            return (
              <ChartTooltip>
                <div className="font-medium">{d.category}</div>
                <div>{formatDuration(d.seconds)} ({total > 0 ? Math.round((d.seconds / total) * 100) : 0}%)</div>
                <div className="text-muted-foreground">{d.book_count} book{d.book_count !== 1 ? 's' : ''}</div>
              </ChartTooltip>
            )
          }}
        />
        <Legend formatter={(v) => <span style={{ fontSize: 11 }}>{v}</span>} wrapperStyle={{ fontSize: 11, paddingTop: 8 }} />
      </PieChart>
    </ResponsiveContainer>
  )
}

export function GenreOverTime({ data, chartType = 'area' }: { data: StatsResponse['genre_over_time']; chartType?: 'area' | 'bar' }) {
  const palette = useChartPalette()
  const { tick, cursor } = useChartColors()
  const categories = Array.from(new Set(data.flatMap((d) => Object.keys(d).filter((k) => k !== 'month')))).sort()
  if (categories.length === 0) return <p className="py-2 text-[14px] text-muted-foreground"><Trans>No category data.</Trans></p>

  const chartData = data.map((d) => {
    const entry: Record<string, number | string> = { month: d.month as string }
    for (const cat of categories) entry[cat] = Math.round(((d[cat] as number) || 0) / 60)
    return entry
  })
  // Stacked: the top tick covers the busiest month's total, in round hours.
  const stackMax = Math.max(0, ...chartData.map((e) => categories.reduce((sum, c) => sum + ((e[c] as number) || 0), 0)))
  const yTicks = niceDurationTicks(stackMax * 60).map((sec) => sec / 60)
  const formatMonth = (m: string) => {
    try {
      return new Date(m + '-01T00:00:00').toLocaleDateString(undefined, { month: 'short' })
    } catch {
      return m
    }
  }
  return (
    <ResponsiveContainer initialDimension={{ width: 1, height: 1 }} width="100%" height="100%">
      <ComposedChart data={chartData} margin={{ top: 4, right: 4, bottom: 0, left: 0 }}>
        <XAxis dataKey="month" tickFormatter={formatMonth} tick={{ fontSize: 10, fill: tick }} axisLine={false} tickLine={false} />
        <YAxis ticks={yTicks} domain={[0, yTicks[yTicks.length - 1]]} interval={0} tick={{ fontSize: 10, fill: tick }} width={36} axisLine={false} tickLine={false} tickFormatter={(v: number) => axisDuration(v * 60)} />
        <Tooltip
          cursor={cursor}
          wrapperStyle={{ outline: 'none' }}
          isAnimationActive={false}
          content={({ active, payload }) => {
            if (!active || !payload?.length) return null
            const month = payload[0]?.payload?.month
            return (
              <ChartTooltip>
                <div className="font-medium mb-1">{formatMonth(month)}</div>
                {payload
                  .filter((p) => (p.value as number) > 0)
                  .sort((a, b) => (b.value as number) - (a.value as number))
                  .map((p) => (
                    <div key={p.dataKey as string} className="flex items-center gap-1.5">
                      <div className="w-2 h-2 rounded-full shrink-0" style={{ backgroundColor: p.color }} />
                      <span>{p.dataKey as string}: {(() => { const v = p.value as number; if (v >= 60) { const h = Math.round(v / 60); const m = v % 60; return t`${h}h ${m}m` } return t`${v}m` })()}</span>
                    </div>
                  ))}
              </ChartTooltip>
            )
          }}
        />
        <Legend formatter={(v) => <span style={{ fontSize: 11 }}>{v}</span>} wrapperStyle={{ fontSize: 11, paddingTop: 8 }} />
        {categories.map((cat, i) =>
          chartType === 'bar' ? (
            <Bar key={cat} dataKey={cat} stackId="1" fill={palette[i % palette.length]} fillOpacity={0.75} isAnimationActive={false} />
          ) : (
            <Area key={cat} type="monotone" dataKey={cat} stackId="1" fill={palette[i % palette.length]} fillOpacity={0.6} stroke={palette[i % palette.length]} strokeWidth={1.5} isAnimationActive={false} />
          ),
        )}
      </ComposedChart>
    </ResponsiveContainer>
  )
}

// One series, front and center - config picks which. Cover, progress, counts.
export function SeriesSpotlight({ data, series }: { data: StatsResponse['series_completion']; series?: string }) {
  const { accent } = useChartColors()
  const entry = (series ? data.find((s) => s.series === series) : undefined) ?? data[0]
  if (!entry) return <p className="py-2 text-[14px] text-muted-foreground"><Trans>No series read yet.</Trans></p>
  return (
    <div className="flex h-full items-center gap-3">
      <img
        src={coverSrc(entry.sample_book_id, { w: 400 })}
        alt=""
        className="h-full max-h-36 w-auto rounded-md object-cover shadow-sm"
        onError={(e) => { (e.target as HTMLImageElement).style.display = 'none' }}
      />
      <div className="min-w-0 flex-1">
        <p className="truncate text-sm font-semibold text-foreground">{entry.series}</p>
        <p className="mt-0.5 text-[13px] text-muted-foreground">
          {(() => { const read = entry.read; const total = entry.total; return <Trans>{read} of {total} read</Trans> })()}{entry.reading > 0 ? (() => { const n = entry.reading; return t` · ${n} reading` })() : ''}
        </p>
        <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-muted">
          <div className="h-full rounded-full" style={{ width: `${Math.min(entry.pct, 100)}%`, backgroundColor: accent }} />
        </div>
        <p className="mt-1 text-right text-[12px] text-muted-foreground">{entry.pct}%</p>
      </div>
    </div>
  )
}

type BookTimeSortKey = 'seconds' | 'sessions' | 'pages_turned'

export function PerBookTimeTable({ data }: { data: StatsResponse['per_book_time'] }) {
  const [sortKey, setSortKey] = useState<BookTimeSortKey>('seconds')
  const [sortAsc, setSortAsc] = useState(false)
  const [expanded, setExpanded] = useState(false)
  // Per-book session drill-down (#150): expand a row to see, trim or delete
  // that book's individual sessions without paging the global session log.
  const [openBook, setOpenBook] = useState<number | null>(null)

  const handleSort = (key: BookTimeSortKey) => {
    if (sortKey === key) setSortAsc(!sortAsc)
    else {
      setSortKey(key)
      setSortAsc(false)
    }
  }

  const sorted = [...data].sort((a, b) => {
    const diff = a[sortKey] - b[sortKey]
    return sortAsc ? diff : -diff
  })
  const visible = expanded ? sorted : sorted.slice(0, 10)
  const hasMore = sorted.length > 10

  const SortIcon = ({ col }: { col: BookTimeSortKey }) => {
    if (sortKey !== col) return <ArrowUpDown className="w-3 h-3 opacity-30" />
    return sortAsc ? <ChevronUp className="w-3 h-3" /> : <ChevronDown className="w-3 h-3" />
  }

  return (
    <div className="overflow-x-auto">
      <table className="w-full text-[13px]">
        <thead>
          <tr className="border-b border-border text-[12px] font-medium text-muted-foreground">
            <th className="text-left py-2 px-2 w-10" />
            <th className="text-left py-2 px-2"><Trans>Title</Trans></th>
            <th className="text-left py-2 px-2 hidden sm:table-cell"><Trans>Author</Trans></th>
            <th className="text-right py-2 px-2 cursor-pointer select-none whitespace-nowrap" onClick={() => handleSort('seconds')}>
              <span className="inline-flex items-center gap-1"><Trans>Time</Trans> <SortIcon col="seconds" /></span>
            </th>
            <th className="text-right py-2 px-2 cursor-pointer select-none whitespace-nowrap" onClick={() => handleSort('sessions')}>
              <span className="inline-flex items-center gap-1"><Trans>Sessions</Trans> <SortIcon col="sessions" /></span>
            </th>
            <th className="text-right py-2 px-2 cursor-pointer select-none whitespace-nowrap" onClick={() => handleSort('pages_turned')}>
              <span className="inline-flex items-center gap-1"><Trans>Pages</Trans> <SortIcon col="pages_turned" /></span>
            </th>
            <th className="w-8 py-2 px-2" />
          </tr>
        </thead>
        <tbody>
          {visible.map((b, idx) => (
            <Fragment key={b.book_id}>
              <tr className={cn('hover:bg-accent/30 transition-colors', idx % 2 === 0 ? 'bg-muted/20' : '')}>
                <td className="py-1.5 px-2">
                  <div data-cover-id={b.has_cover ? b.book_id : undefined} className="w-8 h-12 rounded bg-muted flex items-center justify-center shrink-0 overflow-hidden">
                    {b.has_cover ? <img src={coverSrc(b.book_id, { w: 160 })} alt="" className="w-full h-full object-cover" loading="lazy" /> : <FileText className="w-3.5 h-3.5 text-muted-foreground" />}
                  </div>
                </td>
                <td className="py-1.5 px-2">
                  <BookLink book={{ id: b.book_id, title: b.title }} className="font-medium text-foreground hover:text-primary transition-colors line-clamp-1">{b.title}</BookLink>
                </td>
                <td className="py-1.5 px-2 text-muted-foreground hidden sm:table-cell truncate max-w-[160px]">{b.author || '--'}</td>
                <td className="py-1.5 px-2 text-right text-muted-foreground">{formatDuration(b.seconds)}</td>
                <td className="py-1.5 px-2 text-right text-muted-foreground">{num(b.sessions)}</td>
                <td className="py-1.5 px-2 text-right text-muted-foreground">{num(b.pages_turned)}</td>
                <td className="py-1.5 px-2">
                  <button
                    onClick={() => setOpenBook(openBook === b.book_id ? null : b.book_id)}
                    className="p-1 rounded hover:bg-accent text-muted-foreground hover:text-foreground transition-colors"
                    title={openBook === b.book_id ? t`Hide sessions` : t`Show sessions`}
                  >
                    <ChevronDown className={cn('w-3.5 h-3.5 transition-transform', openBook === b.book_id && 'rotate-180')} />
                  </button>
                </td>
              </tr>
              {openBook === b.book_id && (
                <tr>
                  <td colSpan={7} className="px-2 pb-3 pt-1">
                    <SessionLog bookId={b.book_id} />
                  </td>
                </tr>
              )}
            </Fragment>
          ))}
        </tbody>
      </table>
      {hasMore && (
        <button onClick={() => setExpanded(!expanded)} className="flex items-center justify-center gap-1.5 py-2 text-[13px] text-primary hover:text-primary/80 transition-colors w-full">
          <ChevronDown className={cn('w-3.5 h-3.5 transition-transform', expanded && 'rotate-180')} />
          <span>{expanded ? t`Show less` : (() => { const n = sorted.length; return t`Show all (${n} books)` })()}</span>
        </button>
      )}
    </div>
  )
}
