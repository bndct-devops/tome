// The Habits page's side column: figures on hairlines, each a small label, one
// bold number and a note. Every row of the page that has such a column draws it
// with this, so they cannot drift apart.
import type { ReactNode } from 'react'
import { cn } from '@/lib/utils'
import { HAIR } from '@/components/stats/kit/tokens'

export type Figure = { key: string; label: ReactNode; value: ReactNode; foot: ReactNode }

/** Desktop: one under the other. Phone: two side by side, a third across the row (four: two and two). */
export function Figures({ box, figs, desktop }: { box: string; figs: Figure[]; desktop: boolean }) {
  const phone = (i: number) => cn(
    i % 2 === 1 ? cn('border-l pl-4', HAIR) : i === figs.length - 1 ? 'col-span-2' : 'pr-3',
    i > 1 && cn('mt-4 border-t pt-4', HAIR),
  )
  return (
    <div className={desktop ? '' : 'grid grid-cols-2'}>
      {figs.map((f, i) => (
        <div key={f.key} data-box={`${box}-${f.key}`} className={cn('min-w-0', desktop ? i > 0 && cn('mt-4 border-t pt-4', HAIR) : phone(i))}>
          <div className="text-[14px] text-muted-foreground">{f.label}</div>
          <div className={cn('mt-1.5 font-display font-bold tabular-nums text-foreground', desktop ? 'text-[30px]' : 'text-[28px]', 'leading-none')}>{f.value}</div>
          <div className={cn('mt-1.5 text-muted-foreground tabular-nums', desktop ? 'text-[14px]' : 'text-[13px]', 'leading-[1.4]')}>{f.foot}</div>
        </div>
      ))}
    </div>
  )
}

/** Desktop, under a chart: the same figures side by side in equal columns. The rows are shared,
 *  so a label or note that wraps in one column keeps the numbers of all on one line. */
export function FigureStrip({ box, figs }: { box: string; figs: Figure[] }) {
  return (
    <div className="grid grid-rows-[auto_auto_auto]" style={{ gridTemplateColumns: `repeat(${figs.length}, minmax(0, 1fr))` }}>
      {figs.map((f, i) => (
        <div key={f.key} data-box={`${box}-${f.key}`} className={cn('row-span-3 grid min-w-0 grid-rows-subgrid', i > 0 && cn('border-l pl-4', HAIR), i === 0 ? 'pr-1' : i < figs.length - 1 && 'pr-3')}>
          <div className="text-[14px] text-muted-foreground">{f.label}</div>
          <div className="mt-1.5 font-display text-[28px] font-bold leading-none tabular-nums text-foreground">{f.value}</div>
          <div className="mt-1.5 min-w-0 text-[14px] leading-[1.4] text-muted-foreground tabular-nums">{f.foot}</div>
        </div>
      ))}
    </div>
  )
}
