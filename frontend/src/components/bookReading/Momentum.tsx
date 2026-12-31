import { useLingui } from '@lingui/react/macro'
import { Minus, TrendingDown, TrendingUp } from 'lucide-react'
import { tipAttrs } from '@/components/stats/kit/tip'
import { cn, formatDuration } from '@/lib/utils'
import type { BookReadingStats } from './types'

/** Whether the reading is picking up or slowing down against the week before. */
export function MomentumChip({ momentum }: { momentum: NonNullable<BookReadingStats['momentum']> }) {
  const { t } = useLingui()
  const Icon = momentum.direction === 'up' ? TrendingUp : momentum.direction === 'down' ? TrendingDown : Minus
  const tone =
    // eslint-disable-next-line lingui/no-unlocalized-strings -- Tailwind classes
    momentum.direction === 'up' ? 'text-emerald-600 dark:text-emerald-400'
      : momentum.direction === 'down' ? 'text-muted-foreground'
        : 'text-muted-foreground'
  const deltaStr = momentum.delta_pct != null ? `${momentum.delta_pct > 0 ? '+' : ''}${momentum.delta_pct}` : ''
  const label = momentum.delta_pct != null
    ? t`${deltaStr}% vs last week`
    : t`new this week`
  const recent = formatDuration(momentum.recent_seconds), prior = formatDuration(momentum.prior_seconds)
  return (
    <span
      className={cn('inline-flex items-center whitespace-nowrap align-middle gap-1 text-[13px] font-medium', tone)}
      {...tipAttrs({ title: label, note: t`${recent} in the last 7 days vs ${prior} the week before` })}
    >
      <Icon className="w-3.5 h-3.5" />
      {label}
    </span>
  )
}
