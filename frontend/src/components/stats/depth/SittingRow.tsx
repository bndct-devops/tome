// One sitting as a line with its small picture; a click opens the full picture
// with its legend in the same place. `inline` (wide boxes): time, picture and
// length on one line, the full picture unfolds under it. Otherwise the small
// picture sits under the line and the full one takes its place in one step
// (the calendar's card glides its own edge).
import { useState } from 'react'
import { ChevronDown } from 'lucide-react'
import { t } from '@lingui/core/macro'
import { cn, formatDuration } from '@/lib/utils'
import { Unfold } from '@/components/motion'
import { clock } from './clock'
import { SittingPicture } from './SittingPicture'
import type { Sitting } from './types'


export function FullPicture({ sitting }: { sitting: Sitting }) {
  return <div className="min-h-[150px]"><SittingPicture sitting={sitting} legend className="w-full" /></div>
}

export function SittingRow({ sitting, date, title, inline = false }: {
  sitting: Sitting
  /** The day, where the rows span several. */
  date?: string
  /** The book, where the rows are of several. */
  title?: string | null
  inline?: boolean
}) {
  const [open, setOpen] = useState(false)
  const from = clock(sitting.started_at), to = clock(sitting.ended_at)
  const span = t`${from} to ${to}`
  const dur = formatDuration(sitting.seconds)
  const small = <SittingPicture sitting={sitting} compact className="w-full" />
  const chevron = <ChevronDown aria-hidden="true" className={cn('h-4 w-4 shrink-0 text-muted-foreground transition-transform duration-200 ease-(--spring)', open && 'rotate-180')} />
  // eslint-disable-next-line lingui/no-unlocalized-strings -- class names
  const button = 'group block w-full rounded-lg text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring'
  if (inline) {
    return (
      <div data-sitting-row>
        <button type="button" aria-expanded={open} onClick={() => setOpen((o) => !o)} className={cn(button, 'grid h-12 grid-cols-[56px_150px_minmax(0,1fr)_56px_16px] items-center gap-x-4 text-[14px] tabular-nums')}>
          <span className="truncate text-foreground">{date}</span>
          <span className="truncate text-muted-foreground">{span}</span>
          <span className="block min-h-[28px] min-w-0">{!open && small}</span>
          <span className="text-right font-medium text-foreground">{dur}</span>
          {chevron}
        </button>
        <Unfold open={open}><div className="pb-5 pt-1"><FullPicture sitting={sitting} /></div></Unfold>
      </div>
    )
  }
  return (
    <div data-sitting-row>
      <button type="button" aria-expanded={open} onClick={() => setOpen((o) => !o)} className={button}>
        <span className="flex items-center gap-2 text-xs tabular-nums text-muted-foreground">
          {date && <span className="shrink-0 text-foreground">{date}</span>}
          <span className="shrink-0">{span}</span>
          {title && <span className="min-w-0 truncate">{title}</span>}
          <span className="ml-auto shrink-0 font-medium text-foreground">{dur}</span>
          {chevron}
        </span>
        {!open && <span className="mt-1.5 block min-h-[28px]">{small}</span>}
      </button>
      {open && <div className="mt-2"><FullPicture sitting={sitting} /></div>}
    </div>
  )
}
