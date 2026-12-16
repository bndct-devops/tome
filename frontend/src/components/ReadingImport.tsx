// Settings → Import reading history: upload a Goodreads or StoryGraph export,
// preview what matches the library, apply. Applying is fill-gaps-only server-
// side - an import can never overwrite an existing status/rating/review.
import { useRef, useState } from 'react'
import { CheckCircle2, FileUp, Loader2, Upload } from 'lucide-react'
import { api } from '@/lib/api'
import { cn } from '@/lib/utils'
import { Plural, Trans } from '@lingui/react/macro'
import { t, msg } from '@lingui/core/macro'
import { i18n } from '@lingui/core'
import type { MessageDescriptor } from '@lingui/core'
import { Checkbox, Pill, Swap } from '@/components/page'
import { SameWidth } from '@/components/FormMotion'

interface MatchedRow {
  title: string
  author: string
  status: string
  rating: number | null
  finished_on: string | null
  review: string | null
  book_id: number
  matched_title: string
  match_via: 'isbn' | 'title' | 'fuzzy'
  // How many rows of the export are this one book (two editions of a title).
  entries?: number
  will_apply: { status: boolean; rating: boolean; finished_on: boolean; review: boolean }
}

interface Preview {
  dialect: string
  matched: MatchedRow[]
  unmatched: { title: string; author: string }[]
  skipped_unread: number
}

const VIA_LABEL: Record<string, MessageDescriptor> = { isbn: msg`ISBN`, title: msg`title`, fuzzy: msg`fuzzy` }

export function ReadingImport() {
  const [preview, setPreview] = useState<Preview | null>(null)
  const [checked, setChecked] = useState<Set<number>>(new Set())
  const [phase, setPhase] = useState<'idle' | 'previewing' | 'applying' | 'done'>('idle')
  const [error, setError] = useState<string | null>(null)
  const [summary, setSummary] = useState<string | null>(null)
  const fileRef = useRef<HTMLInputElement>(null)

  async function onFile(f: File) {
    setPhase('previewing')
    setError(null)
    setSummary(null)
    const form = new FormData()
    form.append('file', f)
    try {
      const p = await api.upload<Preview>('/import/reading-csv', form)
      setPreview(p)
      setChecked(new Set(p.matched.map((_, i) => i)))
      setPhase('idle')
    } catch (e) {
      setError(e instanceof Error ? e.message : t`Could not read that file`)
      setPhase('idle')
    }
  }

  async function apply() {
    if (!preview || phase === 'applying') return
    setPhase('applying')
    setError(null)
    try {
      const items = preview.matched
        .filter((_, i) => checked.has(i))
        .map(m => ({
          book_id: m.book_id, status: m.status, rating: m.rating,
          finished_on: m.finished_on, review: m.review,
        }))
      const r = await api.post<{ applied: Record<string, number>; skipped: number }>(
        '/import/reading-csv/apply', { items },
      )
      const a = r.applied
      {
        const statuses = a.status, ratings = a.rating, finishes = a.finished_on, reviews = a.review
        setSummary(t`Applied: ${statuses} statuses, ${ratings} ratings, ${finishes} finish dates, ${reviews} reviews.`)
      }
      setPreview(null)
      setPhase('done')
    } catch {
      setError(t`Applying failed. Nothing was changed.`)
      setPhase('idle')
    }
  }

  return (
    <div>
      <p className="-mt-3 text-[14px] text-muted-foreground mb-5 max-w-[70ch]">
        <Trans>Bring your reading history from Goodreads or StoryGraph: upload their CSV
        export, review what matches your library, apply. Importing only fills
        gaps; it never overwrites a status, rating, review, or finish date you
        already have. &quot;To read&quot; shelves are skipped (that&apos;s what the wishlist
        is for).</Trans>
      </p>

      <input
        ref={fileRef}
        type="file"
        accept=".csv,text/csv"
        className="hidden"
        onChange={e => { if (e.target.files?.[0]) onFile(e.target.files[0]); e.target.value = '' }}
      />

      {/* The picker and the preview take turns in one place. */}
      <Swap id={preview ? 'preview' : 'picker'}>
      {!preview && (
        <div className="flex items-center gap-3">
          <Pill
            onClick={() => fileRef.current?.click()}
            disabled={phase === 'previewing'}
            variant="secondary"
          >
            {phase === 'previewing' ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <FileUp className="h-3.5 w-3.5" />}
            <Trans>Choose CSV export</Trans>
          </Pill>
          <Swap id={error ? `e:${error}` : summary ? `s:${summary}` : ''} className="flex items-center gap-3">
          {summary && (
            <span className="flex items-center gap-1.5 text-[13px] text-success">
              <CheckCircle2 className="h-3.5 w-3.5" /> {summary}
            </span>
          )}
          {error && <span className="text-[13px] text-destructive">{error}</span>}
          </Swap>
        </div>
      )}

      {preview && (
        <div className="space-y-3">
          {(() => { const dialect = preview.dialect; const matched = preview.matched.length; const unmatched = preview.unmatched.length; const skipped = preview.skipped_unread; return (
          <p className="text-[13px] text-muted-foreground">
            <Trans>Recognized a <span className="font-semibold text-foreground">{dialect}</span> export:{' '}
            {matched} matched, {unmatched} not in your library,{' '}
            {skipped} rows skipped (not read or currently reading).</Trans>
          </p>
          ) })()}

          {preview.matched.length > 0 && (
            <div className="max-h-72 overflow-y-auto overscroll-contain border-y border-border/70">
              {preview.matched.map((m, i) => {
                const noop = !m.will_apply.status && !m.will_apply.rating &&
                             !m.will_apply.finished_on && !m.will_apply.review
                return (
                  <div
                    key={i}
                    className={cn(
                      'border-b border-border/70 py-2 last:border-b-0',
                      noop && 'opacity-50',
                    )}
                  >
                    <Checkbox
                      checked={checked.has(i)}
                      onChange={() => setChecked(prev => {
                        const next = new Set(prev)
                        if (next.has(i)) next.delete(i)
                        else next.add(i)
                        return next
                      })}
                      className="flex w-full"
                      label={
                        <span className="block min-w-0">
                          <span className="block truncate text-[14px] text-foreground">{m.matched_title}</span>
                          <span className="block truncate text-[13px] text-muted-foreground">
                            {m.status}
                            {m.rating != null ? (() => { const r = m.rating; return t` · ${r} stars` })() : ''}
                            {m.finished_on ? (() => { const d = m.finished_on; return t` · finished ${d}` })() : ''}
                            {(() => { const via = i18n._(VIA_LABEL[m.match_via]); return t` · matched by ${via}` })()}
                            {noop ? t` · nothing to fill (already tracked)` : ''}
                            {(m.entries ?? 1) > 1 && (
                              <>
                                {' · '}
                                <Plural value={m.entries ?? 1} one="# entry in the export" other="# entries in the export" />
                              </>
                            )}
                          </span>
                        </span>
                      }
                    />
                  </div>
                )
              })}
            </div>
          )}

          {preview.unmatched.length > 0 && (
            <details className="text-[13px] text-muted-foreground">
              {(() => { const n = preview.unmatched.length; return <summary className="cursor-pointer"><Trans>Not in your library ({n})</Trans></summary> })()}
              <ul className="mt-1 max-h-32 overflow-y-auto pl-4">
                {preview.unmatched.map((u, i) => (
                  <li key={i} className="truncate">{u.title}, {u.author}</li>
                ))}
              </ul>
            </details>
          )}

          <div className="flex items-center gap-2">
            <Pill
              onClick={apply}
              disabled={checked.size === 0 || phase === 'applying'}
              variant="primary"
            >
              {phase === 'applying' ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Upload className="h-3.5 w-3.5" />}
              {/* As wide as the widest count, so Cancel stays put while boxes are ticked. */}
              <SameWidth className="tabular-nums" active={0}>{[
                (() => { const n = checked.size; return t`Apply ${n} selected` })(),
                (() => { const n = '8'.repeat(String(preview.matched.length).length); return t`Apply ${n} selected` })(),
              ]}</SameWidth>
            </Pill>
            <Pill
              onClick={() => { setPreview(null); setError(null) }}
              variant="secondary"
            >
              <Trans>Cancel</Trans>
            </Pill>
            {error && <span role="alert" className="text-[13px] text-destructive">{error}</span>}
          </div>
        </div>
      )}
      </Swap>
    </div>
  )
}
