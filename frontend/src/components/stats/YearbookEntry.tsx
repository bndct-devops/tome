// The way into Yearbook from Stats: a "Yearbook" button beside the Stats title
// with the years that have one. Its menu hangs from the button's left edge and
// is pulled back inside a narrow screen by Pop.
import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Trans, useLingui } from '@lingui/react/macro'
import { BookOpen, ChevronDown } from 'lucide-react'
import { useYearbookYears } from '@/lib/yearbookYears'
import { cn } from '@/lib/utils'
import { Pill, PRESS } from '@/components/page'
import { Pop } from '@/components/motion'
import { useEscape } from '@/components/ModalShell'

export function YearbookEntry() {
  const { t } = useLingui()
  const years = useYearbookYears()
  const [open, setOpen] = useState(false)
  const navigate = useNavigate()
  useEscape(open, () => setOpen(false))
  if (!years || years.length === 0) return null
  const now = new Date().getFullYear()
  const go = (y: number) => { setOpen(false); navigate(`/yearbook/${y}`) }
  return (
    // -my-px: the pill is 2px taller than the title line; without it the header
    // grows when the years arrive and everything below moves.
    <div className="relative -my-px">
      <Pill variant={open ? 'secondary' : 'quiet'} className="max-sm:gap-1 max-sm:px-3" onClick={() => setOpen(o => !o)} aria-haspopup="menu" aria-expanded={open}
        title={t`Your reading year as pages to click through`}>
        <BookOpen className="h-4 w-4" />
        <Trans>Yearbook</Trans>
        <ChevronDown className="h-3.5 w-3.5 opacity-70" />
      </Pill>
      {open && <div className="fixed inset-0 z-40" onPointerDown={() => setOpen(false)} />}
      <Pop open={open} origin="top-left" className="absolute left-0 top-full z-50 mt-1.5 w-56 rounded-xl bg-card p-1.5 text-[14px] shadow-lg ring-1 ring-panel-ring">
        <div role="menu" aria-label={t`Yearbook years`}>
          {years.map(y => (
            <button key={y} type="button" role="menuitem" onClick={() => go(y)}
              className={cn('touch-feedback flex w-full items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-left text-foreground hover:bg-secondary', PRESS)}>
              <span className="font-medium tabular-nums">{y}</span>
              {y === now && <span className="text-[13px] text-muted-foreground"><Trans>so far</Trans></span>}
            </button>
          ))}
        </div>
        <p className="px-2.5 pb-1 pt-1 text-[12px] leading-snug text-muted-foreground">
          <Trans>Your year in books, as pages to click through.</Trans>
        </p>
      </Pop>
    </div>
  )
}
