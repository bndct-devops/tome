import { useEffect, useId, useRef } from 'react'
import { useIsPresent } from 'motion/react'
import { Trans, useLingui } from '@lingui/react/macro'
import { ModalShell } from '@/components/ModalShell'
import { Pill } from '@/components/page'
import { clock } from '@/components/stats/depth/clock'
import type { ChapterAsk } from './useChapterEndCard'

/** The tap that turned the page must not answer the question. */
const DEAF_MS = 400

/** "Chapter done" after bedtime: good night, or one more chapter. Escape closes
 *  it like the reader's other panels, which here means reading on. */
export function ChapterEndCard({ ask, onNight, onMore }: {
  ask: ChapterAsk | null
  onNight: () => void
  onMore: () => void
}) {
  return (
    <ModalShell open={ask !== null} onClose={onMore} closeOnBackdrop={false} className="w-full max-w-[400px]">
      {ask && <Card key={ask.at} ask={ask} onNight={onNight} onMore={onMore} />}
    </ModalShell>
  )
}

function Card({ ask, onNight, onMore }: { ask: ChapterAsk; onNight: () => void; onMore: () => void }) {
  const { t } = useLingui()
  const heading = useId()
  const box = useRef<HTMLDivElement>(null)
  const nightButton = useRef<HTMLButtonElement>(null)
  const moreButton = useRef<HTMLButtonElement>(null)
  const openedAt = useRef(0)
  const act = useRef({ onNight, onMore })
  useEffect(() => { act.current = { onNight, onMore } })

  // Answered, it is still drawn while it fades: the keys are the reader's again.
  const present = useIsPresent()
  useEffect(() => {
    if (!present) return
    openedAt.current = performance.now()
    // After foliate has put the focus back into the book's frame.
    const timer = window.setTimeout(() => box.current?.focus({ preventScroll: true }), 50)
    // Keys belong to the card: the reader's own (page turns) must not run behind it.
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') return // ModalShell
      e.stopImmediatePropagation()
      const focused = document.activeElement
      const onButton = focused === nightButton.current || focused === moreButton.current
      if (e.key === 'Tab') {
        e.preventDefault()
        const next = focused === nightButton.current ? moreButton : nightButton
        next.current?.focus()
      } else if (e.key === 'Enter' && !onButton) {
        e.preventDefault()
        if (!e.repeat) act.current.onNight()
      } else if (!onButton || (e.key !== 'Enter' && e.key !== ' ')) {
        if (!e.ctrlKey && !e.metaKey && !e.altKey) e.preventDefault()
      }
    }
    window.addEventListener('keydown', onKey, true)
    return () => { window.clearTimeout(timer); window.removeEventListener('keydown', onKey, true) }
  }, [present])

  const answer = (fn: () => void) => () => { if (performance.now() - openedAt.current > DEAF_MS) fn() }

  const h = Math.floor(ask.sitting / 3600)
  const min = Math.floor((ask.sitting % 3600) / 60)
  const sitting = h === 0 ? t`${min} min` : min === 0 ? t`${h} h` : t`${h} h ${min} min`
  const { title, more } = ask

  return (
    <div
      ref={box}
      role="dialog"
      aria-modal="true"
      aria-labelledby={heading}
      tabIndex={-1}
      className="rounded-[var(--radius-panel)] bg-card px-5 pb-5 pt-8 text-center shadow-2xl shadow-black/40 ring-1 ring-border outline-none sm:px-6 sm:pb-6"
    >
      <p className="font-display text-[56px] font-bold leading-none tracking-tight tabular-nums text-foreground">{clock(ask.at)}</p>
      <h2 id={heading} className="mt-5 line-clamp-3 text-[17px] font-medium leading-snug text-foreground text-balance">
        {title ? <Trans>Chapter done: {title}</Trans> : <Trans>Chapter done</Trans>}
      </h2>
      {ask.sitting >= 60 && <p className="mt-1.5 text-[15px] text-muted-foreground"><Trans>{sitting} this sitting</Trans></p>}
      {more > 0 && <p className="mt-1 text-[15px] text-muted-foreground"><Trans>One more chapter: {more} so far tonight</Trans></p>}
      <div className="mt-7 grid grid-cols-2 gap-2.5">
        <Pill ref={nightButton} size="lg" variant="primary" className="whitespace-nowrap px-3" onClick={answer(onNight)}>
          <Trans>Good night</Trans>
        </Pill>
        <Pill ref={moreButton} size="lg" className="whitespace-nowrap px-3 font-semibold" onClick={answer(onMore)}>
          <Trans>One more chapter</Trans>
        </Pill>
      </div>
    </div>
  )
}
