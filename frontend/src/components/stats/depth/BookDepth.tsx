// "How you read it" on a book page: the book's deep reading, its one more chapter
// nights and its latest sittings. The page fetches both answers with its others.
import { Trans, useLingui } from '@lingui/react/macro'
import { plural } from '@lingui/core/macro'
import { InfoHint } from '@/components/InfoHint'
import { SectionTitle, Stat, StatStrip } from '@/components/page'
import { formatDate, formatDuration } from '@/lib/utils'
import { dec1, useWidth } from '@/components/stats/kit/tokens'
import { wholePct } from './model'
import { SittingRow } from './SittingRow'
import type { BookDepthSeed } from './types'

/** Sitting rows go on one line from this width. */
const INLINE_MIN = 600

export function BookDepth({ data }: { data: BookDepthSeed }) {
  const { t } = useLingui()
  const [ref, width] = useWidth<HTMLDivElement>()
  const { deep, one_more: more } = data.depth
  if (!data.depth.available || !deep) return null
  const longest = deep.longest
  const record = more?.record ?? null
  let recordLine: string | undefined
  if (record && more) {
    const day = formatDate(record.date), n = record.count, until = record.until
    recordLine = more.nights === 1
      ? t`${day}, until ${until}`
      : plural(n, { one: `# on ${day}, until ${until}`, other: `# on ${day}, until ${until}` })
  }
  return (
    <section data-book-depth>
      <SectionTitle size={20}>
        <span className="inline-flex items-center gap-2">
          <Trans>How you read it</Trans>
          <span className="font-sans text-[14px] font-normal"><InfoHint text={t`From the page turns in KOReader's reading history. Deep reading is time in unbroken stretches of 20 minutes or more. One more chapter counts the chapter ends you read past after your bedtime or your usual lights-out.`} /></span>
        </span>
      </SectionTitle>
      <StatStrip cols={4} bordered={false} className="mt-5 gap-y-6">
        <Stat size={30} label={t`Deep reading`} value={deep.share != null ? wholePct(deep.share) : '-'} unit={deep.share != null ? '%' : undefined} />
        <Stat size={30} label={t`Breaks per hour`} value={deep.breaks_per_hour != null ? dec1(deep.breaks_per_hour) : '-'} />
        <Stat size={30} label={t`Longest stretch`} value={longest ? formatDuration(longest.seconds) : '-'}
          foot={longest ? new Date(longest.started_at).toLocaleDateString(undefined, { month: 'short', day: 'numeric' }) : undefined} />
        <Stat size={30} label={t`One more chapter`} value={more?.count ?? 0} foot={recordLine && <span className="block [text-wrap:balance]">{recordLine}</span>} />
      </StatStrip>
      {data.sittings.length > 0 && (
        <div ref={ref} className="mt-6">
          <div className="mb-2 text-[14px] text-muted-foreground"><Trans>Latest sittings</Trans></div>
          {width > 0 && (
            <div className={width >= INLINE_MIN ? 'divide-y divide-border/70' : 'space-y-4'}>
              {data.sittings.map((s) => <SittingRow key={s.started_at} sitting={s} date={formatDate(s.date)} inline={width >= INLINE_MIN} />)}
            </div>
          )}
        </div>
      )}
    </section>
  )
}
