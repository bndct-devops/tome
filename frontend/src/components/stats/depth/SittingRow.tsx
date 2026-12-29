// One sitting as a line with its small picture; a click opens the full picture
// with its legend in the same place. The full one takes the small one's place in
// one step (the calendar's card glides its own edge).
import { useState } from 'react'
import { ChevronDown } from 'lucide-react'
import { t } from '@lingui/core/macro'
import { cn, formatDuration } from '@/lib/utils'
import { clock } from './clock'
import { SittingPicture } from './SittingPicture'
import type { Sitting } from './types'

export function SittingRow({ sitting, title }: {
  sitting: Sitting
  /** The book, where the rows are of several. */
  title?: string | null
}) {
  const [open, setOpen] = useState(false)
  const from = clock(sitting.started_at), to = clock(sitting.ended_at)
  return (
    <div data-sitting-row>
      <button type="button" aria-expanded={open} onClick={() => setOpen((o) => !o)} className="group block w-full rounded-lg text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
        <span className="flex items-center gap-2 text-xs tabular-nums text-muted-foreground">
          <span className="shrink-0">{t`${from} to ${to}`}</span>
          {title && <span className="min-w-0 truncate">{title}</span>}
          <span className="ml-auto shrink-0 font-medium text-foreground">{formatDuration(sitting.seconds)}</span>
          <ChevronDown aria-hidden="true" className={cn('h-4 w-4 shrink-0 text-muted-foreground transition-transform duration-200 ease-(--spring)', open && 'rotate-180')} />
        </span>
        {!open && <span className="mt-1.5 block"><SittingPicture sitting={sitting} compact className="w-full" /></span>}
      </button>
      {open && <div className="mt-2"><SittingPicture sitting={sitting} legend className="w-full" /></div>}
    </div>
  )
}
