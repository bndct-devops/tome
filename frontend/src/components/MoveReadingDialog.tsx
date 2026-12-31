import { useEffect, useRef, useState, type KeyboardEvent } from 'react'
import { ArrowLeft, Loader2, Search } from 'lucide-react'
import { Trans, useLingui } from '@lingui/react/macro'
import { api } from '@/lib/api'
import { coverSrc } from '@/lib/covers'
import type { BookBrief, BookStatus } from '@/lib/books'
import { cn } from '@/lib/utils'
import { useToast } from '@/contexts/ToastContext'
import { CoverImage } from '@/components/CoverImage'
import { ModalShell } from '@/components/ModalShell'
import { Input, Pill } from '@/components/page'

function BookLine({ book, lazy }: { book: BookBrief; lazy?: boolean }) {
  const { t } = useLingui()
  const idx = book.series_index
  return (
    <>
      <span className="relative block h-[60px] w-10 shrink-0 overflow-hidden rounded-[5px] bg-muted">
        <CoverImage src={book.cover_path ? coverSrc(book.id, { w: 160, v: book.updated_at }) : null} alt="" loading={lazy ? 'lazy' : 'eager'} color={book.cover_color} iconClassName="h-4 w-4" />
      </span>
      <span className="min-w-0 flex-1">
        <span className="line-clamp-2 text-[14px] font-medium leading-snug text-foreground">{book.title}</span>
        {book.author && <span className="mt-0.5 block truncate text-[13px] text-muted-foreground">{book.author}</span>}
        {/* Volumes are often stored under one title: the number tells them apart, so a long series name gives way to it. */}
        {idx != null && (
          <span className="mt-0.5 flex text-[13px] text-muted-foreground">
            {book.series && <><span className="truncate">{book.series}</span><span className="shrink-0 whitespace-pre"> · </span></>}
            <span className="shrink-0">{t`Vol. ${idx}`}</span>
          </span>
        )}
      </span>
    </>
  )
}

/** Moves the reading of a book without a file to a book in the library: pick
 *  the book (unless `target` already names it), then confirm once. */
export function MoveReadingDialog({ entry, open, target, candidates, more, onClose, onMoved, onGone }: {
  entry: { id: number; title: string }
  open: boolean
  /** The book to confirm right away; without one the dialog starts with the search. */
  target: BookBrief | null
  /** The likely books, listed until something is typed. */
  candidates: BookBrief[]
  /** There are more likely books than `candidates` lists. */
  more: boolean
  onClose: () => void
  onMoved: (book: BookBrief) => void
  /** The entry is not there any more (its reading moved in an earlier request, or it was deleted). */
  onGone: () => void
}) {
  const { t } = useLingui()
  const { toast } = useToast()
  const [picked, setPicked] = useState<BookBrief | null>(target)
  const [q, setQ] = useState('')
  // A search's books, with the term they answer.
  const [found, setFound] = useState<{ term: string; rows: BookBrief[]; failed?: boolean } | null>(null)
  const [attempt, setAttempt] = useState(0)
  const [moving, setMoving] = useState(false)
  // The picked book, once it is known to have a rating of the user's own.
  const [ratedId, setRatedId] = useState<number | null>(null)
  const input = useRef<HTMLInputElement>(null)
  const back = useRef<HTMLButtonElement>(null)
  const list = useRef<HTMLDivElement>(null)

  // Each opening starts afresh; on close the panel keeps what it showed.
  const [wasOpen, setWasOpen] = useState(open)
  if (open !== wasOpen) {
    setWasOpen(open)
    if (open) { setPicked(target); setQ(''); setFound(null); setMoving(false) }
  }

  const term = q.trim()
  useEffect(() => {
    if (!open || !term) return
    let live = true
    const timer = window.setTimeout(() => {
      api.get<BookBrief[]>(`/books?q=${encodeURIComponent(term)}&limit=100`)  // a long series under one title in full
        .then(rows => { if (live) setFound({ term, rows }) })
        .catch(() => { if (live) setFound({ term, rows: [], failed: true }) })
    }, 200)
    return () => { live = false; window.clearTimeout(timer) }
  }, [open, term, attempt])

  // Only says more about the move; moving never waits for it.
  const pickedId = picked?.id
  useEffect(() => {
    if (!open || pickedId == null) return
    let live = true
    api.get<BookStatus>(`/books/${pickedId}/status`)
      .then(s => { if (live) setRatedId(s.rating != null ? pickedId : null) })
      .catch(() => {})
    return () => { live = false }
  }, [open, pickedId])

  const mounted = useRef(false)
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])

  const confirming = picked != null
  useEffect(() => {
    if (!open) return
    // The way back, not the move: a held Enter must not confirm.
    if (confirming) back.current?.focus({ preventScroll: true })
    else input.current?.focus({ preventScroll: true })
  }, [open, confirming])

  const searching = !!term && found?.term !== term
  // Earlier results stay (dimmed) until the new ones land.
  const rows = term ? (found?.rows ?? []) : candidates

  // Arrow keys walk the rows from the search field and back to it.
  function onArrows(e: KeyboardEvent) {
    if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return
    const buttons = [...(list.current?.querySelectorAll('button') ?? [])]
    const at = buttons.indexOf(document.activeElement as HTMLButtonElement)
    if (at < 0 && e.key === 'ArrowUp') return
    e.preventDefault()
    if (e.key === 'ArrowUp' && at === 0) input.current?.focus()
    else buttons[Math.min(buttons.length - 1, at + (e.key === 'ArrowDown' ? 1 : -1))]?.focus()
  }

  function retry() {
    setFound(null)
    setAttempt(n => n + 1)
    input.current?.focus({ preventScroll: true })  // the button goes with the message
  }

  async function move() {
    if (!picked || moving) return
    setMoving(true)
    // Whoever left the page meanwhile (Back, another book) stays where they are.
    const page = window.location.pathname
    const left = () => !mounted.current || window.location.pathname !== page
    try {
      await api.post(`/books/${entry.id}/move-reading`, { target_book_id: picked.id })
      if (!left()) onMoved(picked)
    } catch (e) {
      // 404 is said of either book: ask which one is gone.
      const isMissing = (err: unknown) => (err as { status?: number } | null)?.status === 404
      const gone = isMissing(e) && await api.get(`/books/${entry.id}`).then(() => false, isMissing)
      if (left()) return
      if (gone) { onGone(); return }
      toast.error(e instanceof Error ? e.message : t`Could not move the reading`)
      setMoving(false)
    }
  }

  if (picked) {
    return (
      <ModalShell
        open={open}
        onClose={moving ? undefined : onClose}
        size="md"
        eyebrow={entry.title}
        title={<Trans>Move your reading to this book?</Trans>}
        aria-label={t`Move your reading to this book?`}
        footer={
          <>
            {target ? (
              <Pill ref={back} variant="quiet" onClick={onClose} disabled={moving}><Trans>Cancel</Trans></Pill>
            ) : (
              <Pill ref={back} variant="quiet" onClick={() => setPicked(null)} disabled={moving}>
                <ArrowLeft className="h-4 w-4" /><Trans>Back</Trans>
              </Pill>
            )}
            <Pill variant="primary" onClick={move} disabled={moving}>
              {moving && <Loader2 className="h-4 w-4 animate-spin" />}
              <Trans>Move my reading</Trans>
            </Pill>
          </>
        }
      >
        <div className="flex items-center gap-3 rounded-xl bg-secondary p-3"><BookLine book={picked} /></div>
        <p className="mt-4 text-[15px] leading-relaxed text-muted-foreground">
          {ratedId === picked.id ? (
            // The library book's own rating stays, so the sentence must not promise the entry's.
            <Trans>Sessions, progress and highlights move to that book. That book keeps the rating you gave it. This entry is removed.</Trans>
          ) : (
            <Trans>Sessions, progress, highlights and rating move to that book. This entry is removed.</Trans>
          )}
        </p>
      </ModalShell>
    )
  }

  return (
    <ModalShell
      open={open}
      onClose={onClose}
      size="md"
      eyebrow={entry.title}
      title={<Trans>Which book in your library is it?</Trans>}
      aria-label={t`Which book in your library is it?`}
      footer={<Pill variant="quiet" onClick={onClose}><Trans>Cancel</Trans></Pill>}
    >
      <div onKeyDown={onArrows}>
        <div className="relative m-px">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
          <Input
            ref={input}
            value={q}
            onChange={e => setQ(e.target.value)}
            placeholder={t`Search your library`}
            aria-label={t`Search your library`}
            className="pl-9 pr-9"
          />
          {searching && <Loader2 className="absolute right-3 top-1/2 -mt-2 h-4 w-4 animate-spin text-muted-foreground" />}
        </div>
        {/* One height in every state, so the dialog never jumps while typing. */}
        <div ref={list} aria-busy={searching} className="mt-3 h-[min(46vh,372px)] overflow-y-auto overscroll-contain [scrollbar-width:thin]">
          {!term && candidates.length > 0 && (
            <p className="px-2 pb-1 text-[13px] text-muted-foreground"><Trans>Likely in your library</Trans></p>
          )}
          <div className={cn('transition-opacity', searching && 'opacity-50')}>
            {rows.map((b, i) => (
              <button
                key={b.id}
                type="button"
                onClick={() => setPicked(b)}
                className="flex w-full items-center gap-3 rounded-xl p-2 text-left transition-colors hover:bg-secondary focus:outline-none focus-visible:bg-secondary focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
              >
                <BookLine book={b} lazy={i >= 10} />
              </button>
            ))}
          </div>
          {!term && more && (
            <p className="px-2 pb-1 pt-2 text-[13px] text-muted-foreground"><Trans>More match. Search to find the right one.</Trans></p>
          )}
          {rows.length === 0 && !searching && (found?.failed && term ? (
            <div className="flex flex-wrap items-center gap-x-1 px-2 py-1 text-[14px] text-muted-foreground">
              <Trans>The search did not work.</Trans>
              <Pill variant="quiet" onClick={retry}><Trans>Try again</Trans></Pill>
            </div>
          ) : (
            <p className="px-2 py-3 text-[14px] text-muted-foreground">
              {!term ? <Trans>Type a title, an author or a series.</Trans> : <Trans>No book in your library matches.</Trans>}
            </p>
          ))}
        </div>
      </div>
    </ModalShell>
  )
}
