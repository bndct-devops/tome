// "One more chapter" and "Deep reading" on Stats > Habits: one row of the page's
// two columns, built like Pace and Reading speed. On the left a lead sentence, a
// chart and its figures; on the right one big number over two figures. Both keep
// their loaded boxes while loading.
import { useEffect, useMemo, useState, type ReactNode } from 'react'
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
import { ChartEmpty } from '@/components/stats/habits/charts'
import { Figures, FigureStrip, type Figure } from '@/components/stats/habits/Figures'
import { Bedtime, BedtimePlaceholder } from './Bedtime'
import { Nights } from './charts'
import { nightChart, nightSpan, wholePct } from './model'
import type { DepthAnswer } from './types'

// The chart's height: on desktop the bedtime line ends level with Deep reading's second figure.
const NIGHTS_H = 104
// Beside a lead sentence of two lines the chart gives up part of the second one.
const NIGHTS_H_WRAPS = 90
const NIGHTS_H_PHONE = 200
// Under this width a lead sentence takes two lines.
const LEAD_WRAPS = 628

/* eslint-disable lingui/no-unlocalized-strings -- placeholder text: drawn as blocks
   while loading and never read; it only gives each line its loaded width. */
const PH = {
  more: '000 chapter ends read past after your usual lights-out (00:00), on 00 of 000 nights.',
  share: '00 %', unit: 'of your reading', deep: 'in unbroken stretches of 20 minutes or more: 000h of 000h',
  caption: 'Chapters per night', bed: 'Bedtime 00:00',
  count: '00', fig: '000h', small: '0.0', date: 'Sep 20, 2026, until 00:00', title: 'The Glass Orchard', short: 'without a break',
  asked: 'Good night 00, One more chapter 00', past: 'past the first chapter end of a night', mid: 'of your sittings end inside a chapter',
}
/* eslint-enable lingui/no-unlocalized-strings */

type Common = {
  data: DepthAnswer | null
  desktop: boolean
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

// Whether the reader had asked last time: a fourth figure, which the placeholder then keeps a place for.
const ASKED_KEY = 'tome_stats_habits_asked'
function rememberedAsked(): boolean {
  try {
    return localStorage.getItem(ASKED_KEY) === '1'
  } catch {
    return false
  }
}

export function OneMoreChapter({ data, width, desktop, dim, sig, days, custom, onBedtime }: Common & { width: number; days: number; custom: CustomRange | null; onBedtime: (b: string | null) => void }) {
  const [e, enter] = useEntryRef('habits/one-more', sig)
  const m = data?.one_more ?? null
  const chart = useMemo(() => (m ? nightChart(m.by_night, nightSpan(m.by_night, days, custom, readingDayOf(Date.now())), width) : null), [m, days, custom, width])
  const wraps = width < LEAD_WRAPS
  const H = !desktop ? NIGHTS_H_PHONE : wraps ? NIGHTS_H_WRAPS : NIGHTS_H

  let lead: ReactNode = <Ph on>{PH.more}</Ph>
  if (m) {
    const bed = m.bedtime, usual = m.usual_lights_out
    const nights = num(m.nights), of = num(m.reading_nights)
    // A bedtime counts from the day it was set: a range with nights from before
    // it names neither time. An answer without `measured` reads as it did.
    const by = m.measured !== undefined ? m.measured : bed ? 'bedtime' : usual ? 'usual' : null
    if (m.count === 0 && !bed && !usual) lead = t`Tome finds your usual lights-out after seven evenings of reading, or you set a bedtime.`
    else if (m.count === 0 && bed && by !== 'usual' && by !== 'mixed') lead = t`No chapter ends read past after your bedtime (${bed}).`
    else if (m.count === 0 && usual && by !== 'mixed') lead = t`No chapter ends read past after your usual lights-out (${usual}).`
    else if (m.count === 0) lead = t`No chapter ends read past after lights-out.`
    else if (bed && by === 'bedtime') lead = plural(m.count, { one: `# chapter end read past after your bedtime (${bed}), on ${nights} of ${of} nights.`, other: `# chapter ends read past after your bedtime (${bed}), on ${nights} of ${of} nights.` })
    else if (usual && by === 'usual') lead = plural(m.count, { one: `# chapter end read past after your usual lights-out (${usual}), on ${nights} of ${of} nights.`, other: `# chapter ends read past after your usual lights-out (${usual}), on ${nights} of ${of} nights.` })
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
  const [askedMem] = useState(rememberedAsked)
  useEffect(() => {
    if (!m) return
    try {
      localStorage.setItem(ASKED_KEY, asked > 0 ? '1' : '0')
    } catch {
      // storage unavailable: the placeholder shows three figures
    }
  }, [m, asked])
  if (taps && asked > 0) {
    const night = num(taps.night), more = num(taps.more)
    figs.push({ key: 'asked', label: <Trans>Asked by your reader</Trans>, value: <CountUp entry={e} value={asked} format={num} />, foot: t`Good night ${night}, One more chapter ${more}` })
  } else if (!m && askedMem) figs.push({ key: 'asked', label: <Trans>Asked by your reader</Trans>, value: <Ph on>{PH.count}</Ph>, foot: <Ph on>{PH.asked}</Ph> })
  const bed = m
    ? <Bedtime bedtime={m.bedtime} usual={m.usual_lights_out} nights={m.recent_nights ?? []} desktop={desktop} onSaved={onBedtime} />
    : <BedtimePlaceholder desktop={desktop}><Ph on>{PH.bed}</Ph></BedtimePlaceholder>
  return (
    <section ref={enter} data-box="one-more" className={cn('min-w-0', dim)}>
      <Heading><Trans>One more chapter</Trans></Heading>
      <p data-box="one-more-lead" className={cn('mb-2 text-[15px] leading-[1.45] text-foreground', wraps ? 'min-h-[44px]' : 'truncate')}>{lead}</p>
      <div className="mb-3 truncate text-[12px] text-muted-foreground">
        {!chart ? <Ph on>{PH.caption}</Ph> : chart.unit === 'night' ? <Trans>Chapters per night</Trans> : chart.unit === 'week' ? <Trans>Chapters per week</Trans> : <Trans>Chapters per month</Trans>}
      </div>
      <div data-box="one-more-chart" style={{ height: H }}>
        {m?.count === 0
          ? <ChartEmpty H={H}>{t`Nothing to draw in this range.`}</ChartEmpty>
          : <Nights entry={e} W={width} H={H} chart={chart} loading={!m} />}
      </div>
      {!desktop && bed}
      <div data-box="one-more-figs" className={desktop ? 'mt-4' : 'mt-6'}>
        {desktop ? <FigureStrip box="one-more" figs={figs} /> : <Figures box="one-more" figs={figs} desktop={false} />}
      </div>
      {desktop && bed}
    </section>
  )
}

export function DeepReading({ data, desktop, dim, sig }: Common) {
  const [e, enter] = useEntryRef('habits/deep', sig)
  const d = data?.deep ?? null
  const none = !!d && (d.share == null || d.total_seconds <= 0)
  let note: ReactNode = <Ph on>{PH.deep}</Ph>
  if (d) {
    const deep = longDur(d.seconds), all = longDur(d.total_seconds)
    note = t`in unbroken stretches of 20 minutes or more: ${deep} of ${all}`
  }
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
  ]
  return (
    <section ref={enter} data-box="deep" className={cn('min-w-0', desktop && 'flex flex-col self-stretch', dim)}>
      <Heading><Trans>Deep reading</Trans></Heading>
      {/* As tall without a number as with one: the number and a note of two lines. */}
      <div data-box="deep-lead" className="min-h-[86px]">
        {none ? (
          <p className="text-[15px] leading-[1.45] text-foreground">{t`No reading with page turns in this range.`}</p>
        ) : (
          <>
            <div className="font-display text-[40px] font-bold leading-none tabular-nums text-foreground">
              {d ? <CountUp entry={e} value={wholePct(d.share!)} format={(n) => { const p = num(n); return t`${p} %` }} /> : <Ph on>{PH.share}</Ph>}
              <span className="ml-1.5 font-sans text-[16px] font-semibold tracking-normal">{d ? <Trans>of your reading</Trans> : <Ph on>{PH.unit}</Ph>}</span>
            </div>
            <p className="mt-1.5 min-h-[2.8em] text-[14px] leading-[1.4] tabular-nums text-muted-foreground">{note}</p>
          </>
        )}
      </div>
      {/* On desktop the figures end level with the other half of the row, whatever its height. */}
      {desktop && <div className="flex-1" />}
      <div data-box="deep-figs" className={cn('mt-4 border-t pt-4', HAIR)}><Figures box="deep" figs={figs} desktop={desktop} /></div>
    </section>
  )
}
