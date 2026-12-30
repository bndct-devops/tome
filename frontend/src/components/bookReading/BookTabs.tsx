// The tab row under a book's title: Book, Your reading, Highlights.
import { useRef, type KeyboardEvent } from 'react'
import { Trans, useLingui } from '@lingui/react/macro'
import { EASE } from '@/components/motion'
import { Glide, GlideGroup } from '@/components/page'
import { cn } from '@/lib/utils'
import type { Pane } from './panes'

const LINE = { duration: 0.2, ease: EASE }

/** One stop for the Tab key; the arrows, Home and End move between the tabs and open them. */
export function BookTabs({ id, panes, shown, highlights, onPick }: {
  /** Prefix of the ids: `{id}-{pane}` for a tab, `{id}-panel` for the panel. */
  id: string
  panes: Pane[]
  shown: Pane
  highlights: number
  onPick: (p: Pane) => void
}) {
  const { t } = useLingui()
  const row = useRef<HTMLDivElement>(null)
  const onKeyDown = (e: KeyboardEvent) => {
    if (e.metaKey || e.ctrlKey || e.altKey || e.shiftKey) return
    const at = panes.indexOf(shown), n = panes.length
    const to = { ArrowRight: (at + 1) % n, ArrowLeft: (at + n - 1) % n, Home: 0, End: n - 1 }[e.key]
    if (to === undefined) return
    e.preventDefault()
    onPick(panes[to])
    row.current?.querySelectorAll<HTMLElement>('[role="tab"]')[to]?.focus()
  }
  return (
    <GlideGroup value={shown}>
    <div ref={row} role="tablist" aria-label={t`About this book`} onKeyDown={onKeyDown} className="flex gap-7 border-b border-border">
      {panes.map((p) => (
        <button
          key={p}
          id={`${id}-${p}`}
          type="button"
          role="tab"
          aria-selected={shown === p}
          aria-controls={`${id}-panel`}
          tabIndex={shown === p ? 0 : -1}
          onClick={() => onPick(p)}
          className={cn(
            'relative -mb-px whitespace-nowrap rounded-sm pb-3 text-[16px] font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background',
            shown === p ? 'text-foreground' : 'text-muted-foreground hover:text-foreground',
          )}
        >
          {p === 'book' ? <Trans>Book</Trans> : p === 'reading' ? <Trans>Your reading</Trans>
            : <><Trans>Highlights</Trans> <span className="ml-0.5 text-[14px] text-muted-foreground">{highlights}</span></>}
          {shown === p && (
            <Glide className="-bottom-px top-auto h-[2px] bg-foreground" transition={LINE} />
          )}
        </button>
      ))}
    </div>
    </GlideGroup>
  )
}
