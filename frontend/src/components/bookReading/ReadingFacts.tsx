// The left rail while "Your reading" is open: the small facts, in the form of the Details.
import { Trans, useLingui } from '@lingui/react/macro'
import { Field } from '@/components/page'
import { wholePct } from '@/components/stats/depth/model'
import type { BookDepthAnswer } from '@/components/stats/depth/types'
import { tipAttrs } from '@/components/stats/kit/tip'
import { num } from '@/components/stats/kit/tokens'
import { sourceLabel } from '@/components/stats/sessions/actions'
import { formatDate, formatDuration } from '@/lib/utils'
import type { BookReadingStats } from './types'

export function ReadingFacts({ own, depth, headClass }: { own: BookReadingStats; depth: BookDepthAnswer | null; headClass: string }) {
  const { t } = useLingui()
  const day = (iso: string) => formatDate(iso.slice(0, 10))
  const facts: { label: string; value: string; hint?: string; wide?: boolean }[] = []
  if (own.first_read) facts.push({ label: t`First read`, value: day(own.first_read) })
  if (own.finished_at) facts.push({ label: t({ message: 'Finished', context: 'reading' }), value: day(own.finished_at) })
  else if (own.last_read) facts.push({ label: t`Last read`, value: day(own.last_read) })
  facts.push({ label: t`Reading days`, value: num(own.session_timeline.length) })
  facts.push({ label: t`Sittings`, value: num(own.sessions) })
  if (own.pace_pages_per_min != null) { const pace = own.pace_pages_per_min; facts.push({ label: t`Pace`, value: t`${pace} pg/min` }) }
  facts.push({ label: t`A sitting`, value: formatDuration(own.avg_session_seconds) })
  if (own.longest_session_seconds) facts.push({ label: t({ message: 'Longest', context: 'sitting' }), value: formatDuration(own.longest_session_seconds) })
  if (depth?.available && depth.deep?.share != null) {
    const pct = wholePct(depth.deep.share)
    facts.push({ label: t`Deep reading`, value: t`${pct} %`, hint: t`Share of the reading time in unbroken stretches of 20 minutes or more, from the page turns of the reading history.` })
  }
  if (own.status === 'reading' && own.estimated_finish_seconds != null) facts.push({ label: t`Est. remaining`, value: formatDuration(own.estimated_finish_seconds) })
  // Date at your recent per-day rate on this book; absent when it's paused.
  if (own.status === 'reading' && own.estimated_finish_date) facts.push({ label: t`Est. finish`, value: formatDate(own.estimated_finish_date) })
  if (depth?.available && depth.one_more) {
    facts.push({ label: t`One more chapter`, value: num(depth.one_more.count), wide: true, hint: t`Chapter ends you read past after your bedtime or your usual lights-out.` })
  }
  // Where the time came from, only when it came from more than one place.
  const sources = own.by_source.filter((s) => s.seconds > 0)
  return (
    <div data-reading-facts>
      <div className={headClass}><Trans>Your reading</Trans></div>
      <div className="grid grid-cols-2 gap-x-4 gap-y-5">
        {facts.map((f) => (
          <div key={f.label} className={f.wide ? 'col-span-2' : undefined} {...(f.hint ? tipAttrs({ title: f.label, note: f.hint }) : {})}>
            <Field label={f.label} value={<span className="tabular-nums">{f.value}</span>} />
          </div>
        ))}
        {sources.length > 1 && (
          <Field className="col-span-2" label={t({ message: 'Read on', context: 'device' })} value={
            <span className="flex flex-col gap-0.5">
              {sources.map((s) => (
                <span key={s.device} className="flex min-w-0 gap-2">
                  <span className="min-w-0 break-words">{sourceLabel(s.device || 'web')}</span>
                  <span className="shrink-0 tabular-nums text-muted-foreground">{formatDuration(s.seconds)}</span>
                </span>
              ))}
            </span>
          } />
        )}
      </div>
    </div>
  )
}
