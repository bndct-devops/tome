// "One more chapter" and "Deep reading" on Stats > Habits. Each is one big
// number with its sentence, three figures and one chart; both keep their loaded
// boxes while loading, like the page's other sections.
import { useMemo, type ReactNode } from 'react'
import { Trans } from '@lingui/react/macro'
import { t, plural } from '@lingui/core/macro'
import { BookLink } from '@/components/motion'
import { cn, formatDuration } from '@/lib/utils'
import { DOCS, docsLink } from '@/lib/docs'
import { CountUp } from '@/components/stats/kit/CountUp'
import { Heading, Ph } from '@/components/stats/kit/Kit'
import { useEntryRef } from '@/components/stats/kit/motion'
import { tipAttrs } from '@/components/stats/kit/tip'
import { HAIR, dec1, fmtDay, num } from '@/components/stats/kit/tokens'
import { readingDayOf } from '@/components/stats/overview/model'
import type { CustomRange } from '@/components/stats/range'
import { Bedtime } from './Bedtime'
import { ChartEmpty } from '@/components/stats/habits/charts'
import { DeepHours, Nights } from './charts'
import { hourCols, nightChart, nightSpan, wholePct } from './model'
import type { DepthAnswer } from './types'

const CHART_H = 132

/* eslint-disable lingui/no-unlocalized-strings -- placeholder text: drawn as blocks
   while loading and never read; it only gives each line its loaded width. */
const PH = {
  count: '000', share: '00', lead: 'chapter ends you read past after your usual lights-out, 00:00.', deep: 'of your reading time was in unbroken stretches of 20 minutes or more.', lead2: 'You stop mid-chapter 00 % of the time.',
  fig: '000h', foot: 'of 000 with reading', title: 'The Glass Orchard', caption: 'Chapters per night', bed: 'No bedtime set. With one, your reader asks at chapter ends after it.',
}
/* eslint-enable lingui/no-unlocalized-strings */

type Fig = { key: string; label: ReactNode; value: ReactNode; foot: ReactNode; foot2?: ReactNode }
type Common = {
  /** Side by side in narrow columns: both sentences keep room for a third line, so the figures under them stay level. */
  tight: boolean
  data: DepthAnswer | null; width: number; desktop: boolean; dim: string; sig: string | null }

/** Hours alone from ten hours on: minutes say nothing beside "134h". */
const longDur = (s: number) => {
  if (s < 36_000) return formatDuration(s)
  const h = num(Math.round(s / 3600))
  return t`${h}h`
}
const DASH = '–'

/** The section's one big number, its sentence beside it and a quieter line under that. */
function Lead({ big, unit, desktop, tight, children, more }: { big: ReactNode; unit?: ReactNode; desktop: boolean; tight: boolean; children: ReactNode; more: ReactNode }) {
  return (
    <div className={cn('flex items-center', desktop ? cn('gap-5', tight ? 'min-h-[88px]' : 'min-h-[72px]') : 'min-h-[88px] gap-4')}>
      <div className={cn('flex shrink-0 items-baseline whitespace-nowrap font-display font-bold tabular-nums text-foreground', desktop ? 'text-[60px]' : 'text-[48px]', 'leading-none')}>
        {big}{unit}
      </div>
      <div className="min-w-0 max-w-[340px] text-[15px] leading-[1.45] text-foreground [text-wrap:balance]">
        {children}
        <span className="block text-[14px] text-muted-foreground">{more}</span>
      </div>
    </div>
  )
}

/** Three figures on hairlines, as the page's Sessions: in a row, on a phone two and one under them. */
function Figures({ figs, desktop }: { figs: Fig[]; desktop: boolean }) {
  return (
    <div className={cn('mt-6 grid', desktop ? 'grid-cols-3' : 'grid-cols-2')}>
      {figs.map((f, i) => (
        <div
          key={f.key}
          data-box={`depth-${f.key}`}
          className={cn('min-w-0', desktop
            ? i > 0 ? cn('border-l pl-4', i < 2 && 'pr-3', HAIR) : 'pr-3'
            : i === 1 ? cn('border-l pl-4', HAIR) : i === 2 ? cn('col-span-2 mt-4 border-t pt-4', HAIR) : 'pr-3')}
        >
          <div className="truncate text-[14px] text-muted-foreground">{f.label}</div>
          <div className="mt-1.5 font-display text-[24px] font-bold leading-none tabular-nums text-foreground">{f.value}</div>
          <div className={cn('mt-1.5 text-[13px] leading-[1.4] tabular-nums text-muted-foreground', (desktop || i === 2) && 'min-h-[36px]')}>
            <span className="block truncate">{f.foot}</span>
            {f.foot2 != null && <span className="block truncate">{f.foot2}</span>}
          </div>
        </div>
      ))}
    </div>
  )
}

function Title({ id, title }: { id: number | null; title: string | null }) {
  if (!title) return null
  if (id == null) return <>{title}</>
  return (
    <BookLink book={{ id, title }} cover={null} {...tipAttrs({ title })} className="underline-offset-4 transition-colors hover:text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">{title}</BookLink>
  )
}

const Caption = ({ children }: { children: ReactNode }) => <div className="mb-1 mt-5 truncate text-[13px] leading-[1.4] text-muted-foreground">{children}</div>

/** No page turns at all: one quiet sentence in place of the figures. */
function NoPages({ children }: { children: ReactNode }) {
  return (
    <p className="max-w-[460px] text-[15px] leading-[1.5] text-muted-foreground">
      {children}{' '}
      <a href={docsLink(DOCS.oneMoreChapter)} target="_blank" rel="noopener noreferrer" className="whitespace-nowrap font-medium text-primary underline-offset-4 hover:underline"><Trans>How it works</Trans></a>
    </p>
  )
}

export function OneMoreChapter({ data, width, desktop, tight, dim, sig, days, custom, onBedtime }: Common & { days: number; custom: CustomRange | null; onBedtime: (b: string | null) => void }) {
  const [e, enter] = useEntryRef('habits/one-more', sig)
  const m = data?.one_more ?? null
  const chart = useMemo(() => (m ? nightChart(m.by_night, nightSpan(m.by_night, days, custom, readingDayOf(Date.now())), width) : null), [m, days, custom, width])
  const none = !!data && !data.available
  const loading = !m

  let lead: ReactNode = <Ph on>{PH.lead}</Ph>
  if (m) {
    const bed = m.bedtime, usual = m.usual_lights_out
    if (bed) lead = plural(m.count, { one: `chapter end you read past after your bedtime, ${bed}.`, other: `chapter ends you read past after your bedtime, ${bed}.` })
    else if (usual) lead = plural(m.count, { one: `chapter end you read past after your usual lights-out, ${usual}.`, other: `chapter ends you read past after your usual lights-out, ${usual}.` })
    else if (m.count > 0) lead = plural(m.count, { one: 'chapter end you read past after lights-out.', other: 'chapter ends you read past after lights-out.' })
    else lead = t`Tome finds your usual lights-out after seven evenings of reading, or you set a bedtime.`
  }
  let mid: ReactNode = <Ph on>{PH.lead2}</Ph>
  if (m) {
    const pct = m.stops_at_chapter_end_share != null ? 100 - wholePct(m.stops_at_chapter_end_share) : null
    mid = pct != null ? t`You stop mid-chapter ${pct} % of the time.` : null
  }
  const rec = m?.record ?? null
  const until = rec?.until ?? ''
  const nights = m?.reading_nights ?? 0
  const figs: Fig[] = [
    { key: 'nights', label: <Trans>Nights</Trans>, value: m ? <CountUp entry={e} value={m.nights} format={num} /> : <Ph on>{PH.count}</Ph>, foot: m ? (nights > 0 ? plural(nights, { one: 'of # with reading', other: 'of # with reading' }) : null) : <Ph on>{PH.foot}</Ph> },
    { key: 'past', label: <Trans>Extra reading</Trans>, value: m ? <CountUp entry={e} value={m.past_seconds} format={longDur} /> : <Ph on>{PH.fig}</Ph>, foot: m ? t`past the first one` : <Ph on>{PH.foot}</Ph> },
    {
      key: 'record', label: <Trans>Record night</Trans>,
      value: m ? (rec ? <CountUp entry={e} value={rec.count} format={num} /> : DASH) : <Ph on>{PH.count}</Ph>,
      foot: m ? (rec ? (() => { const day = fmtDay(rec.date); return <span {...tipAttrs({ title: day, value: t`until ${until}` })}>{t`${day}, until ${until}`}</span> })() : null) : <Ph on>{PH.foot}</Ph>,
      foot2: m ? (rec ? <Title id={rec.book_id} title={rec.title} /> : null) : <Ph on>{PH.title}</Ph>,
    },
  ]
  return (
    <section ref={enter} data-box="one-more" className={cn('min-w-0', dim)}>
      <Heading><Trans>One more chapter</Trans></Heading>
      {none ? (
        <NoPages><Trans>Chapter ends are counted from the timing of page turns, which comes from KOReader&apos;s reading history.</Trans></NoPages>
      ) : (
        <>
          <Lead desktop={desktop} tight={tight} more={mid} big={m ? <CountUp entry={e} value={m.count} format={num} /> : <Ph on>{PH.count}</Ph>}>{lead}</Lead>
          <Figures figs={figs} desktop={desktop} />
          <Caption>{!chart ? <Ph on>{PH.caption}</Ph> : chart.unit === 'night' ? <Trans>Chapters per night</Trans> : chart.unit === 'week' ? <Trans>Chapters per week</Trans> : <Trans>Chapters per month</Trans>}</Caption>
          <div data-box="one-more-chart" style={{ height: CHART_H }}>
            {m?.count === 0
              ? <ChartEmpty H={CHART_H}>{t`No chapter ends read past lights-out in this range.`}</ChartEmpty>
              : <Nights entry={e} W={width} H={CHART_H} chart={chart} loading={loading} />}
          </div>
          {m
            ? <Bedtime bedtime={m.bedtime} usual={m.usual_lights_out} desktop={desktop} onSaved={onBedtime} />
            : <div className={cn('mt-3 flex items-center text-[14px] leading-[1.4]', desktop ? 'min-h-[40px]' : 'min-h-[60px]')}><span><Ph on>{PH.bed}</Ph></span></div>}
        </>
      )}
    </section>
  )
}

export function DeepReading({ data, width, desktop, tight, dim, sig }: Common) {
  const [e, enter] = useEntryRef('habits/deep', sig)
  const d = data?.deep ?? null
  const cols = useMemo(() => hourCols(d?.by_hour ?? []), [d])
  const none = !!data && !data.available
  const loading = !d
  const long = d?.longest ?? null
  const some = !!d && d.share != null && d.total_seconds > 0
  let mid: ReactNode = <Ph on>{PH.lead2}</Ph>
  if (d) {
    const deep = longDur(d.seconds), all = longDur(d.total_seconds)
    mid = some ? t`${deep} of ${all}.` : null
  }
  const figs: Fig[] = [
    { key: 'typical', label: <Trans>Typical stretch</Trans>, value: d ? (d.typical_stretch_seconds != null ? <CountUp entry={e} value={d.typical_stretch_seconds} format={formatDuration} /> : DASH) : <Ph on>{PH.fig}</Ph>, foot: d ? t`without a break` : <Ph on>{PH.foot}</Ph> },
    { key: 'breaks', label: <Trans>Breaks</Trans>, value: d ? (d.breaks_per_hour != null ? <CountUp entry={e} value={Math.round(d.breaks_per_hour * 10)} format={(n) => dec1(n / 10)} /> : DASH) : <Ph on>{PH.share}</Ph>, foot: d ? t`per hour` : <Ph on>{PH.foot}</Ph> },
    {
      key: 'longest', label: <Trans>Longest stretch</Trans>,
      value: d ? (long ? <CountUp entry={e} value={long.seconds} format={formatDuration} /> : DASH) : <Ph on>{PH.fig}</Ph>,
      foot: d ? (long ? fmtDay(readingDayOf(long.started_at)) : null) : <Ph on>{PH.foot}</Ph>,
      foot2: d ? (long ? <Title id={long.book_id} title={long.title} /> : null) : <Ph on>{PH.title}</Ph>,
    },
  ]
  return (
    <section ref={enter} data-box="deep" className={cn('min-w-0', dim)}>
      <Heading><Trans>Deep reading</Trans></Heading>
      {none ? (
        <NoPages><Trans>Unbroken stretches are measured from the timing of page turns, which comes from KOReader&apos;s reading history.</Trans></NoPages>
      ) : (
        <>
          <Lead
            desktop={desktop} tight={tight} more={mid}
            big={d ? (some ? <CountUp entry={e} value={wholePct(d.share!)} format={num} /> : DASH) : <Ph on>{PH.share}</Ph>}
            unit={some ? <span className={cn('ml-1.5', desktop ? 'text-[36px]' : 'text-[30px]')}>%</span> : null}
          >
            {!d ? <Ph on>{PH.deep}</Ph> : some ? t`of your reading time was in unbroken stretches of 20 minutes or more.` : t`No reading with page turns in this range.`}
          </Lead>
          <Figures figs={figs} desktop={desktop} />
          <Caption>{d ? <Trans>Deep share by hour, faint with under an hour read</Trans> : <Ph on>{PH.caption}</Ph>}</Caption>
          <div data-box="deep-chart" style={{ height: CHART_H }}>
            {d && !some
              ? <ChartEmpty H={CHART_H}>{t`The hours appear once reading with page turns arrives.`}</ChartEmpty>
              : <DeepHours entry={e} W={width} H={CHART_H} cols={cols} loading={loading} />}
          </div>
        </>
      )}
    </section>
  )
}
