import { useState } from 'react'
import { Trans } from '@lingui/react/macro'
import { AlertCircle, AlertTriangle, ChevronRight, Info } from 'lucide-react'
import { cn } from '@/lib/utils'
import { Unfold } from '@/components/motion'

export type Severity = 'error' | 'warning' | 'info'

const ICON: Record<Severity, typeof Info> = { error: AlertCircle, warning: AlertTriangle, info: Info }
const TONE: Record<Severity, string> = { error: 'text-destructive', warning: 'text-warning', info: 'text-muted-foreground' }

/**
 * One expandable row of the Calibre check report or import result: a title,
 * one line on what it means, and the listed books under it (no list: a plain row).
 */
export function ListRow({ severity, title, advice, lines, hidden }: {
  severity: Severity
  title: string
  advice: string
  lines: { main: string; sub?: string }[]
  /** How many were counted but not listed. */
  hidden: number
}) {
  const [open, setOpen] = useState(false)
  const Icon = ICON[severity]
  // Nothing to list (a count without books): a plain row, nothing to open.
  if (lines.length === 0 && hidden <= 0) {
    return (
      <li className="flex items-start gap-3 border-b border-border/70 py-3.5">
        <Icon className={cn('mt-0.5 h-4 w-4 shrink-0', TONE[severity])} />
        <span className="min-w-0 flex-1">
          <span className="block text-[15px] font-medium text-foreground">{title}</span>
          <span className="mt-0.5 block text-[14px] text-muted-foreground">{advice}</span>
        </span>
      </li>
    )
  }
  return (
    <li className="border-b border-border/70">
      <button
        type="button"
        onClick={() => setOpen(o => !o)}
        aria-expanded={open}
        className="flex w-full items-start gap-3 py-3.5 text-left"
      >
        <Icon className={cn('mt-0.5 h-4 w-4 shrink-0', TONE[severity])} />
        <span className="min-w-0 flex-1">
          <span className="block text-[15px] font-medium text-foreground">{title}</span>
          <span className="mt-0.5 block text-[14px] text-muted-foreground">{advice}</span>
        </span>
        <ChevronRight className={cn('mt-1 h-4 w-4 shrink-0 text-muted-foreground transition-transform', open && 'rotate-90')} />
      </button>
      <Unfold open={open}>
        <ul className="max-h-72 space-y-1.5 overflow-y-auto pb-4 pl-7 text-[14px]">
          {lines.map((line, i) => (
            <li key={i} className="min-w-0">
              <span className="text-foreground">{line.main}</span>
              {line.sub && <span className="block truncate font-mono text-[12px] text-muted-foreground">{line.sub}</span>}
            </li>
          ))}
          {hidden > 0 && (
            <li className="text-muted-foreground">
              <Trans>and {hidden} more, in the downloaded report as a count only</Trans>
            </li>
          )}
        </ul>
      </Unfold>
    </li>
  )
}
