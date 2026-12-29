// "One more chapter" and "Deep reading" on Stats > Habits: two rows built like
// the page's others, a lead sentence over a chart on the left and a column of
// figures on the right. Both keep their loaded boxes while loading.
import { useMemo, type CSSProperties, type ReactNode } from 'react'
import { Trans } from '@lingui/react/macro'
import { t, plural } from '@lingui/core/macro'
import { BookLink } from '@/components/motion'
import { cn, formatDuration } from '@/lib/utils'
import { DOCS, docsLink } from '@/lib/docs'
import { CountUp } from '@/components/stats/kit/CountUp'
import { Heading, Ph } from '@/components/stats/kit/Kit'
import { useEntryRef } from '@/components/stats/kit/motion'
import { tipAttrs } from '@/components/stats/kit/tip'
import { dec1, fmtDay, num } from '@/components/stats/kit/tokens'
import { readingDayOf } from '@/components/stats/overview/model'
import type { CustomRange } from '@/components/stats/range'
import { ChartEmpty } from '@/components/stats/habits/charts'
import { Figures, type Figure } from '@/components/stats/habits/Figures'
import { Bedtime } from './Bedtime'
import { DeepHours, Nights } from './charts'
import { hourCols, nightChart, nightSpan, wholePct } from './model'
import type { DepthAnswer } from './types'

// Chart heights: on desktop each left column ends level with its three figures.
const NIGHTS_H = 225
const HOURS_H = 273
const H_PHONE = 200
// Under this width a lead sentence takes two lines.
const LEAD_WRAPS = 628

/* eslint-disable lingui/no-unlocalized-strings -- placeholder text: drawn as blocks
   while loading and never read; it only gives each line its loaded width. */
const PH = {
  more: '000 chapter ends read past after your usual lights-out (00:00), on 00 of 000 nights.',
  deep: '00 % of your reading was in unbroken stretches of 20 minutes or more: 00h of 000h.',
  caption: 'Chapters per night', bed: 'No bedtime set. With one, your reader asks at chapter ends after it.',
  count: '00', fig: '000h', small: '0.0', date: 'Sep 20, 2026, until 00:00', day: 'Sep 20, 2026', title: 'The Glass Orchard', short: 'without a break',
  past: 'past the first chapter end of a night', mid: 'of your sittings end inside a chapter',
}
/* eslint-enable lingui/no-unlocalized-strings */

type Common = {
  data: DepthAnswer | null
  /** The chart's width: the left column's, on a phone the page's. */
  width: number
  /** The page's two columns; null on a phone, where the figures go under the chart. */
  cols: CSSProperties | null
  dim: string
  sig: string | null
}

/** Hours alone from ten hours on: minutes say nothing beside "134h". */
const longDur = (s: number) => {
  if (s < 36_000) return formatDuration(s)
  const h = num(Math.round(s / 3600))
  return t`${h}h`
}
const DASH = '—'
const NBSP = '\u00a0'

/** One row of the page: heading, lead sentence, the chart's key line and chart on the left, the figures
 *  on the right, level with the sentence. */
function Row({ box, enter, dim, cols, width, title, lead, caption, chart, figs, children }: {
  box: string; enter: (el: Element | null) => void; dim: string; cols: CSSProperties | null; width: number
  title: ReactNode; lead: ReactNode; caption: ReactNode; chart: ReactNode; figs: Figure[]; children?: ReactNode
}) {
  const wraps = width < LEAD_WRAPS
  return (
    <section ref={enter} data-box={box} className={cn('min-w-0', dim, cols ? 'grid items-start' : 'flex flex-col gap-6')} style={cols ?? undefined}>
      <div className="min-w-0">
        <Heading>{title}</Heading>
        <p data-box={`${box}-lead`} className={cn('mb-2 text-[15px] leading-[1.45] text-foreground', wraps ? 'min-h-[44px]' : 'truncate')}>{lead}</p>
        <div className="mb-3 truncate text-[12px] text-muted-foreground">{caption}</div>
        {chart}
        {children}
      </div>
      <div data-box={`${box}-figs`} className={cn('min-w-0', cols && 'pt-14')}><Figures box={box} figs={figs} desktop={!!cols} /></div>
    </section>
  )
}

/** A date and a book under a figure, as under the longest session. */
function DateAndBook({ date, id, title }: { date: string; id: number | null; title: string | null }) {
  return (
    <>
      <span className="block">{date}</span>
      <span className="block truncate">
        {id != null && title
          ? <BookLink book={{ id, title }} cover={null} {...tipAttrs({ title })} className="underline-offset-4 transition-colors hover:text-primary hover:underline focus-visible:rounded-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">{title}</BookLink>
          : title ?? NBSP}
      </span>
    </>
  )
}
const twoLines = (a: string, b: string) => <><span className="block"><Ph on>{a}</Ph></span><span className="block"><Ph on>{b}</Ph></span></>
const none2 = (text: string) => <><span className="block">{text}</span><span className="block">{NBSP}</span></>

/** No page turns at all: one quiet sentence in place of both rows. */
export function NoPageTurns() {
  return (
    <p data-box="no-page-turns" className="max-w-[640px] text-[15px] leading-[1.45] text-muted-foreground">
      <Trans>Chapter ends and unbroken stretches are measured from the timing of page turns, which comes from KOReader&apos;s reading history and from the web reader.</Trans>{' '}
      <a href={docsLink(DOCS.oneMoreChapter)} target="_blank" rel="noopener noreferrer" className="whitespace-nowrap font-medium text-primary underline-offset-4 hover:underline"><Trans>How it works</Trans></a>
    </p>
  )
}

export function OneMoreChapter({ data, width, cols, dim, sig, days, custom, onBedtime }: Common & { days: number; custom: CustomRange | null; onBedtime: (b: string | null) => void }) {
  const [e, enter] = useEntryRef('habits/one-more', sig)
  const m = data?.one_more ?? null
  const chart = useMemo(() => (m ? nightChart(m.by_night, nightSpan(m.by_night, days, custom, readingDayOf(Date.now())), width) : null), [m, days, custom, width])
  const H = cols ? NIGHTS_H : H_PHONE

  let lead: ReactNode = <Ph on>{PH.more}</Ph>
  if (m) {
    const bed = m.bedtime, usual = m.usual_lights_out
    const nights = num(m.nights), of = num(m.reading_nights)
    if (m.count === 0 && !bed && !usual) lead = t`Tome finds your usual lights-out after seven evenings of reading, or you set a bedtime.`
    else if (m.count === 0 && bed) lead = t`No chapter ends read past after your bedtime (${bed}).`
    else if (m.count === 0 && usual) lead = t`No chapter ends read past after your usual lights-out (${usual}).`
    else if (bed) lead = plural(m.count, { one: `# chapter end read past after your bedtime (${bed}), on ${nights} of ${of} nights.`, other: `# chapter ends read past after your bedtime (${bed}), on ${nights} of ${of} nights.` })
    else if (usual) lead = plural(m.count, { one: `# chapter end read past after your usual lights-out (${usual}), on ${nights} of ${of} nights.`, other: `# chapter ends read past after your usual lights-out (${usual}), on ${nights} of ${of} nights.` })
    else lead = plural(m.count, { one: `# chapter end read past after lights-out, on ${nights} of ${of} nights.`, other: `# chapter ends read past after lights-out, on ${nights} of ${of} nights.` })
  }

  const rec = m?.record ?? null
  const mid = m?.stops_at_chapter_end_share != null ? 100 - wholePct(m.stops_at_chapter_end_share) : null
  const figs: Figure[] = [
    {
      key: 'record', label: <Trans>Record night</Trans>,
      value: m ? (rec ? <CountUp entry={e} value={rec.count} format={num} /> : DASH) : <Ph on>{PH.count}</Ph>,
      foot: !m ? twoLines(PH.date, PH.title) : rec ? (() => { const day = fmtDay(rec.date), until = rec.until; return <DateAndBook date={t`${day}, until ${until}`} id={rec.book_id} title={rec.title} /> })() : none2(t`none in this range`),
    },
    {
      key: 'past', label: <Trans>Read on</Trans>,
      value: m ? (m.past_seconds > 0 ? <CountUp entry={e} value={m.past_seconds} format={longDur} /> : DASH) : <Ph on>{PH.fig}</Ph>,
      foot: m ? t`past the first chapter end of a night` : <Ph on>{PH.past}</Ph>,
    },
    {
      key: 'mid', label: <Trans>Mid-chapter stops</Trans>,
      value: m ? (mid != null ? <CountUp entry={e} value={mid} format={(n) => { const p = num(n); return t`${p} %` }} /> : DASH) : <Ph on>{PH.count}</Ph>,
      foot: m ? t`of your sittings end inside a chapter` : <Ph on>{PH.mid}</Ph>,
    },
  ]
  const taps = m?.taps
  const asked = taps ? taps.more + taps.night + taps.stop : 0
  if (taps && asked > 0) {
    const night = num(taps.night), more = num(taps.more)
    figs.push({ key: 'asked', label: <Trans>Asked by your reader</Trans>, value: <CountUp entry={e} value={asked} format={num} />, foot: t`Good night ${night}, One more chapter ${more}` })
  }
  return (
    <Row
      box="one-more" enter={enter} dim={dim} cols={cols} width={width} title={<Trans>One more chapter</Trans>} lead={lead} figs={figs}
      caption={!chart ? <Ph on>{PH.caption}</Ph> : chart.unit === 'night' ? <Trans>Chapters per night</Trans> : chart.unit === 'week' ? <Trans>Chapters per week</Trans> : <Trans>Chapters per month</Trans>}
      chart={
        <div data-box="one-more-chart" style={{ height: H }}>
          {m?.count === 0
            ? <ChartEmpty H={H}>{t`Nothing to draw in this range.`}</ChartEmpty>
            : <Nights entry={e} W={width} H={H} chart={chart} loading={!m} />}
        </div>
      }
    >
      {m
        ? <Bedtime bedtime={m.bedtime} usual={m.usual_lights_out} desktop={!!cols} onSaved={onBedtime} />
        : <div className={cn('mt-2 flex items-center text-[14px] leading-[1.4]', cols ? 'min-h-[40px]' : 'min-h-[60px]')}><span><Ph on>{PH.bed}</Ph></span></div>}
    </Row>
  )
}

export function DeepReading({ data, width, cols, dim, sig }: Common) {
  const [e, enter] = useEntryRef('habits/deep', sig)
  const d = data?.deep ?? null
  const hours = useMemo(() => hourCols(d?.by_hour ?? []), [d])
  const long = d?.longest ?? null
  const some = !!d && d.share != null && d.total_seconds > 0
  const H = cols ? HOURS_H : H_PHONE
  let lead: ReactNode = <Ph on>{PH.deep}</Ph>
  if (d && some) {
    const pct = wholePct(d.share!), deep = longDur(d.seconds), all = longDur(d.total_seconds)
    lead = t`${pct} % of your reading was in unbroken stretches of 20 minutes or more: ${deep} of ${all}.`
  } else if (d) lead = t`No reading with page turns in this range.`
  const figs: Figure[] = [
    {
      key: 'typical', label: <Trans>Typical stretch</Trans>,
      value: d ? (d.typical_stretch_seconds != null ? <CountUp entry={e} value={d.typical_stretch_seconds} format={formatDuration} /> : DASH) : <Ph on>{PH.fig}</Ph>,
      foot: d ? t`without a break` : <Ph on>{PH.short}</Ph>,
    },
    {
      key: 'breaks', label: <Trans>Breaks</Trans>,
      value: d ? (d.breaks_per_hour != null ? <CountUp entry={e} value={Math.round(d.breaks_per_hour * 10)} format={(n) => dec1(n / 10)} /> : DASH) : <Ph on>{PH.small}</Ph>,
      foot: d ? t`per hour` : <Ph on>{PH.short}</Ph>,
    },
    {
      key: 'longest', label: <Trans>Longest stretch</Trans>,
      value: d ? (long ? <CountUp entry={e} value={long.seconds} format={formatDuration} /> : DASH) : <Ph on>{PH.fig}</Ph>,
      foot: !d ? twoLines(PH.day, PH.title) : long ? <DateAndBook date={fmtDay(readingDayOf(long.started_at))} id={long.book_id} title={long.title} /> : none2(t`none in this range`),
    },
  ]
  return (
    <Row
      box="deep" enter={enter} dim={dim} cols={cols} width={width} title={<Trans>Deep reading</Trans>} lead={lead} figs={figs}
      caption={d ? <Trans>Deep share by hour, faint with under an hour read</Trans> : <Ph on>{PH.caption}</Ph>}
      chart={
        <div data-box="deep-chart" style={{ height: H }}>
          {d && !some
            ? <ChartEmpty H={H}>{t`The hours appear once reading with page turns arrives.`}</ChartEmpty>
            : <DeepHours entry={e} W={width} H={H} cols={hours} phone={!cols} loading={!d} />}
        </div>
      }
    />
  )
}
