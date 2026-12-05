import { useCallback, useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { Trans, useLingui } from '@lingui/react/macro'
import { plural } from '@lingui/core/macro'
import { AlertCircle, ArrowRight, Download, Loader2, X } from 'lucide-react'
import { api } from '@/lib/api'
import { cn } from '@/lib/utils'
import { PRESS } from '@/components/motion/press'
import { Swap, Unfold } from '@/components/motion'
import { Pill, Select, Stat } from '@/components/page'
import { ListRow } from '@/components/CalibreList'
import { useBookTypes } from '@/lib/bookTypes'
import type { Library } from '@/lib/books'
import {
  downloadJson, formatBytes,
  type ImportBook, type ImportPlan, type ImportSkipped, type ImportState,
} from '@/lib/calibre'

const POLL_MS = 1000
const ACTIVE = new Set(['running', 'stopping'])
const FINISHED = new Set(['done', 'cancelled', 'error'])
// The library's sort is kept in localStorage by DashboardPage (no URL form).
const SORT_KEY = 'tome_sort'
const ORDER_KEY = 'tome_order'

type ApiError = Error & { status?: number; reason?: string }

/** One line per listed book. `detail` on a skipped book holds the check's
 * finding codes ("drm, empty_file"); they are shown as words. */
function useBookLine(): (b: ImportBook) => { main: string; sub?: string } {
  const { t } = useLingui()
  const reason = (code: string): string => {
    switch (code) {
      case 'needs_conversion': return t`needs conversion`
      case 'drm': return t`copy-protected`
      case 'empty_file': return t`empty file`
      case 'wrong_type': return t`not the file type its name says`
      case 'corrupt_file': return t`damaged file`
      case 'missing_file': return t`file is missing`
      case 'missing_folder': return t`folder is missing`
      case 'unsafe_path': return t`path leaves the library`
      case 'no_formats': return t`no book file`
      case 'unsupported_format': return t`format Tome cannot read`
      default: return code
    }
  }
  return b => {
    const who = [b.title, b.author].filter(Boolean).join(' · ') || `#${b.book_id}`
    const formats = b.formats?.length ? ` (${b.formats.join(', ')})` : ''
    const detail = b.detail ? b.detail.split(',').map(c => reason(c.trim())).join(', ') : undefined
    return { main: `${who}${formats}`, sub: b.error ?? detail }
  }
}

/** What a skipped group is called and what it means, by its code. */
function useSkippedText(): (g: ImportSkipped) => { title: string; advice: string } {
  const { t } = useLingui()
  return g => {
    const n = g.count
    switch (g.code) {
      case 'already_in_tome': return { title: plural(n, { one: '# book is in Tome already', other: '# books are in Tome already' }), advice: t`Tome has the same files, so nothing was copied for these.` }
      case 'imported_before': return { title: plural(n, { one: '# book was imported before', other: '# books were imported before' }), advice: t`An earlier import brought these in. They are not copied twice.` }
      case 'removed_in_tome': return { title: plural(n, { one: '# book was deleted in Tome', other: '# books were deleted in Tome' }), advice: t`They came from an earlier import and were deleted in Tome since, so they are not brought back. Upload one by hand if you want it again.` }
      case 'needs_conversion': return { title: plural(n, { one: '# book needs conversion', other: '# books need conversion' }), advice: t`They exist only in a format Tome cannot read, such as AZW3 or KEPUB.` }
      case 'not_importable': return { title: plural(n, { one: '# book cannot be imported', other: '# books cannot be imported' }), advice: t`Missing, empty, damaged or copy-protected files. Open this row to see what is wrong with each.` }
      case 'formats_left_out': return { title: plural(n, { one: '# imported book left a format behind', other: '# imported books left a format behind' }), advice: t`The book is in Tome, but one of its formats is not: it needs conversion or the file has a problem.` }
      default: return { title: `${g.code} (${n})`, advice: '' }
    }
  }
}

function SkippedRow({ group }: { group: ImportSkipped }) {
  const text = useSkippedText()(group)
  const bookLine = useBookLine()
  const quiet = group.code === 'already_in_tome' || group.code === 'imported_before' || group.code === 'removed_in_tome' || group.code === 'formats_left_out'
  return (
    <ListRow
      severity={quiet ? 'info' : 'warning'}
      title={text.title}
      advice={text.advice}
      lines={group.items.map(bookLine)}
      hidden={group.count - group.items.length}
    />
  )
}

/** The on/off switch used across Settings and Admin. */
function Switch({ on, onChange, labelledBy, disabled }: { on: boolean; onChange: (v: boolean) => void; labelledBy: string; disabled?: boolean }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      aria-labelledby={labelledBy}
      disabled={disabled}
      onClick={() => onChange(!on)}
      className={cn(
        'relative w-9 h-5 rounded-full transition-colors duration-200 shrink-0 touch-feedback disabled:opacity-50', PRESS,
        on ? 'bg-primary' : 'bg-muted-foreground/30',
      )}
    >
      <span className={cn(
        'absolute left-0 top-0.5 w-4 h-4 rounded-full bg-white transition-transform duration-200 ease-(--spring) motion-reduce:transition-none',
        on ? 'translate-x-[18px]' : 'translate-x-0.5',
      )} />
    </button>
  )
}

/**
 * Step 2 of the Calibre import: copy the importable books of a checked
 * library into Tome. Shows the plan after a check, the running job, or the
 * result of the last one (also after a reload, without a check).
 */
export function CalibreImport({ report, checkRunning, hasReport, onActiveChange, onCoversChange, onDone }: {
  /** The finished check of this page visit, if any. */
  report?: { path: string; plan?: ImportPlan; untestedSchema: boolean }
  /** Told when an import starts or stops running (the check's button waits). */
  onActiveChange: (active: boolean) => void
  /** A check was started: a finished result on screen makes way for it. */
  checkRunning: boolean
  /** The check on screen is finished (no plan is offered while one runs). */
  hasReport: boolean
  /** The result was put away: the page checks the library again, so its numbers are current. */
  onDone: () => void
  /** True while the import's progress or result stands in for the check report. */
  onCoversChange: (covers: boolean) => void
}) {
  const { t } = useLingui()
  const bookLine = useBookLine()
  const navigate = useNavigate()
  const bookTypes = useBookTypes()
  const [libraries, setLibraries] = useState<Library[]>([])
  const [job, setJob] = useState<ImportState | null>(null)
  const [libraryId, setLibraryId] = useState<number | null>(null)
  const [bookTypeId, setBookTypeId] = useState<number | null>(null)
  const [reviewed, setReviewed] = useState(true)
  const [confirming, setConfirming] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  // The check an import already ran from: its plan is spent once that import is put away.
  const [usedReport, setUsedReport] = useState<typeof report>(undefined)

  const load = useCallback(() => api.get<ImportState>('/admin/calibre/import').then(setJob).catch(() => {}), [])

  useEffect(() => { void load() }, [load, report])
  useEffect(() => {
    api.get<Library[]>('/libraries').then(setLibraries).catch(() => {})
  }, [])

  const status = job?.status ?? 'idle'
  const active = ACTIVE.has(status)
  useEffect(() => { onActiveChange(active) }, [active, onActiveChange])
  const finished = FINISHED.has(status)
  useEffect(() => { onCoversChange(active || finished) }, [active, finished, onCoversChange])
  useEffect(() => {
    if (!checkRunning || !finished) return
    api.delete('/admin/calibre/import').catch(() => {}).finally(() => { setError(null); void load() })
  }, [checkRunning, finished, load])
  useEffect(() => {
    if (!active) return
    const id = window.setInterval(() => { void load() }, POLL_MS)
    return () => window.clearInterval(id)
  }, [active, load])
  if (status !== 'idle' && report && usedReport !== report) setUsedReport(report)

  function reasonText(e: ApiError): string {
    switch (e.reason) {
      case 'running': return t`An import is running already. Wait for it to finish, or stop it.`
      case 'library_busy': return t`Calibre is writing to this library right now. Close Calibre, then start the import again.`
      case 'integrity_failed': return t`The Calibre database is damaged. In Calibre: Library maintenance > Restore database. Then run the check again.`
      case 'schema_untested': return t`This library was written by a Calibre version Tome was not tested with. Confirm to import it anyway.`
      case 'read_only': return t`Tome's library folder is read-only, so nothing can be copied into it. Mount it writable; the Calibre folder can stay read-only.`
      case 'no_space': return t`There is not enough free space in Tome's library folder for these books. Free some space, then try again.`
      case 'nothing_to_import': return t`There is nothing left to import: every book is in Tome already or cannot be imported. Run the check again to see the current state.`
    }
    if (e.status === 404) return t`The Calibre folder was not found on the server. Check the path and run the check again.`
    if (e.status === 422) { const detail = e.message; return t`Tome cannot use this folder as a Calibre library: ${detail}` }
    return e.message || t`The import could not start`
  }

  async function start(confirmSchema: boolean) {
    if (!report) return
    setError(null)
    setBusy(true)
    try {
      const next = await api.post<ImportState>('/admin/calibre/import', {
        path: report.path,
        library_id: libraryId,
        book_type_id: bookTypeId,
        reviewed,
        confirm_untested_schema: confirmSchema,
      })
      setConfirming(false)
      setJob(next)
    } catch (err) {
      const e = err as ApiError
      if (e.reason === 'schema_untested' && !confirmSchema) setConfirming(true)
      else setError(reasonText(e))
      if (e.reason === 'running') void load()
    } finally {
      setBusy(false)
    }
  }

  async function stop() {
    try { setJob(await api.post<ImportState>('/admin/calibre/import/cancel', {})) } catch { /* the poll shows the state */ }
  }

  async function dismiss() {
    try {
      await api.delete('/admin/calibre/import')
    } catch { /* load() below shows what the server has */ }
    setError(null)
    void load()
    onDone()
  }

  function showImported() {
    localStorage.setItem(SORT_KEY, 'added_at')
    localStorage.setItem(ORDER_KEY, 'desc')
    const libId = job?.options?.library_id
    navigate(libId ? `/?tab=books&library_id=${libId}` : '/?tab=books')
  }

  // One block in one place: the plan, then the progress, then the result.
  const body = (() => {
    if (!job) return null

    // ── Running ──────────────────────────────────────────────────────────────
    if (active) {
      const p = job.progress
      const pct = p.bytes_total > 0 ? Math.min(100, (p.bytes_done / p.bytes_total) * 100) : 0
      const done = p.books_done
      const total = p.books_total
      return (
        <section className="space-y-4" aria-live="polite">
          <h3 className="border-b border-border/70 pb-3 text-[17px] font-semibold"><Trans>Importing from Calibre</Trans></h3>
          <div className="h-1.5 rounded-full overflow-hidden" style={{ background: 'var(--rail)' }} role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(pct)} aria-label={t`Import progress`}>
            <div className="h-full bg-primary rounded-full transition-[width] duration-300 ease-(--spring) motion-reduce:transition-none" style={{ width: `${pct}%` }} />
          </div>
          <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2">
            <div className="min-w-0 flex-1 text-[14px]">
              <p className="text-foreground">
                <Trans>{done} of {total} books</Trans>
                {p.bytes_total > 0 && <span className="text-muted-foreground">{' · '}{formatBytes(p.bytes_done)} / {formatBytes(p.bytes_total)}</span>}
              </p>
              {status === 'stopping' ? (
                <p className="mt-0.5 flex items-center gap-2 text-muted-foreground">
                  <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin" /><Trans>Stopping after this book</Trans>
                </p>
              ) : p.current ? (
                <p className="mt-0.5 truncate text-muted-foreground">{p.current}</p>
              ) : null}
            </div>
            <Pill variant="secondary" onClick={() => void stop()} disabled={status === 'stopping'}><Trans>Stop</Trans></Pill>
          </div>
          <p className="text-[13px] text-muted-foreground">
            <Trans>It runs on the server: you can leave this page and come back. Stopping keeps what was imported so far.</Trans>
          </p>
        </section>
      )
    }

    // ── Finished ─────────────────────────────────────────────────────────────
    if (FINISHED.has(status)) {
      const r = job.result
      // Books that stayed behind. Not counted: books Tome already has, books an
      // earlier import brought over, and single formats of imported books.
      const BEHIND = new Set(['needs_conversion', 'not_importable', 'removed_in_tome'])
      const skippedTotal = (r?.skipped.reduce((s, g) => s + (BEHIND.has(g.code) ? g.count : 0), 0) ?? 0) + (r?.failed.count ?? 0)
      return (
        <section className="space-y-6">
          <h3 className="border-b border-border/70 pb-3 text-[17px] font-semibold">
            {status === 'done' ? <Trans>Import finished</Trans> : status === 'cancelled' ? <Trans>Import stopped</Trans> : <Trans>Import ended with an error</Trans>}
          </h3>
          {status === 'cancelled' && (
            <p className="text-[14px] text-muted-foreground"><Trans>What was imported before the stop stays in Tome. Run the check and the import again to bring in the rest.</Trans></p>
          )}
          {status === 'error' && job.error && (
            <p className="flex items-start gap-2 text-[14px] text-destructive">
              <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" /><span>{job.error}</span>
            </p>
          )}
          {r && (
            <>
              <div className="grid grid-cols-3 gap-4 sm:gap-6">
                <Stat label={<Trans>Books imported</Trans>} value={r.imported.books} tone="success" size={30} />
                <Stat label={<Trans>Files copied</Trans>} value={r.imported.files} size={30} />
                <Stat label={<Trans>Not imported</Trans>} value={skippedTotal} tone={skippedTotal > 0 ? 'warning' : 'foreground'} size={30} />
              </div>
              <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 text-[14px] text-muted-foreground">
                <p className="min-w-0">
                  {formatBytes(r.imported.bytes)}
                  {r.added_formats > 0 && (
                    <>{' · '}{plural(r.added_formats, { one: '# format added to a book already in Tome', other: '# formats added to books already in Tome' })}</>
                  )}
                </p>
                <Pill variant="quiet" onClick={() => downloadJson(job, 'tome-calibre-import.json')}>
                  <Download className="h-3.5 w-3.5" /><Trans>Download report</Trans>
                </Pill>
              </div>
              {(r.skipped.some(g => g.count > 0) || r.failed.count > 0) && (
                <div>
                  <h4 className="border-b border-border/70 pb-3 text-[15px] font-semibold"><Trans>Details</Trans></h4>
                  <ul>
                    {r.failed.count > 0 && (
                      <ListRow
                        severity="error"
                        title={plural(r.failed.count, { one: '# book failed', other: '# books failed' })}
                        advice={t`Something went wrong while copying these. The error is under each book; run the import again to retry them.`}
                        lines={r.failed.items.map(bookLine)}
                        hidden={r.failed.count - r.failed.items.length}
                      />
                    )}
                    {r.skipped.filter(g => g.count > 0).map(g => <SkippedRow key={g.code} group={g} />)}
                  </ul>
                </div>
              )}
            </>
          )}
          <div className="flex flex-wrap items-center gap-3">
            {r && r.imported.books > 0 && (
              <Pill variant="secondary" onClick={showImported}>
                <Trans>Show imported books</Trans><ArrowRight className="h-3.5 w-3.5" />
              </Pill>
            )}
            {r && r.imported.books > 0 && job.options?.reviewed === false && (
              <Link to="/bindery" className="text-[14px] text-muted-foreground hover:text-foreground"><Trans>Open the review queue</Trans></Link>
            )}
            <Pill variant="primary" className="ml-auto" onClick={() => void dismiss()}><Trans>Done</Trans></Pill>
          </div>
        </section>
      )
    }

    // ── Idle: the plan of the check, if there is one ─────────────────────────
    if (!report) return null
    if (usedReport === report) {
      return (
        <p className="text-[14px] text-muted-foreground">
          <Trans>Run the check again to see what is left to import.</Trans>
        </p>
      )
    }
    const plan = report.plan
    if (!plan) return null
    const before = plan.imported_before ?? 0
    if (plan.books <= 0) {
      if (before <= 0) return null
      return (
        <p className="text-[14px] text-muted-foreground">
          <Trans>Everything in this library that can be imported is in Tome already. New books in Calibre show up here after the next check.</Trans>
        </p>
      )
    }

    const tooBig = plan.bytes > job.free_bytes
    const blocked = !job.library_writable
      ? t`Tome's library folder is read-only, so nothing can be copied into it. Mount it writable; the Calibre folder can stay read-only.`
      : tooBig
        ? (() => { const need = formatBytes(plan.bytes); const free = formatBytes(job.free_bytes); return t`Not enough free space: the books need ${need} and ${free} is free.` })()
        : null
    const filesLine = plural(plan.files, { one: '# file', other: '# files' })
    const sizeLine = formatBytes(plan.bytes)
    const freeLine = formatBytes(job.free_bytes)

    return (
      <section className="space-y-6">
        <div className="border-t border-border/70 pt-6">
          <p className="font-display text-[30px] font-bold leading-none text-foreground">
            {plural(plan.books, { one: 'Import # book', other: 'Import # books' })}
          </p>
          <p className="mt-2 text-[14px] text-muted-foreground">
            <Trans>{filesLine}, {sizeLine}. Free space: {freeLine}.</Trans>
          </p>
        </div>

        <div className="grid gap-4 sm:grid-cols-2">
          <label className="block min-w-0">
            <span className="mb-1.5 block text-[13px] text-muted-foreground"><Trans>Add to library</Trans></span>
            <Select value={libraryId ?? ''} onChange={e => setLibraryId(e.target.value ? Number(e.target.value) : null)} disabled={busy}>
              <option value=""><Trans>No library</Trans></option>
              {libraries.map(l => <option key={l.id} value={l.id}>{l.name}</option>)}
            </Select>
          </label>
          <label className="block min-w-0">
            <span className="mb-1.5 block text-[13px] text-muted-foreground"><Trans>Book type</Trans></span>
            <Select value={bookTypeId ?? ''} onChange={e => setBookTypeId(e.target.value ? Number(e.target.value) : null)} disabled={busy}>
              <option value=""><Trans>Detect automatically</Trans></option>
              {bookTypes.map(bt => <option key={bt.id} value={bt.id}>{bt.label}</option>)}
            </Select>
          </label>
        </div>

        <div className="flex items-center justify-between gap-3">
          <div className="min-w-0">
            <p id="calibre-import-reviewed" className="text-sm text-foreground"><Trans>Mark as reviewed</Trans></p>
            <p className="text-[13px] text-muted-foreground mt-0.5">
              <Trans>Off puts the imported books in the Bindery's review queue, to look over one by one.</Trans>
            </p>
          </div>
          <Switch on={reviewed} onChange={setReviewed} labelledBy="calibre-import-reviewed" disabled={busy} />
        </div>

        <div className="space-y-3">
          <p className="text-[13px] text-muted-foreground">
            <Trans>Tome copies the books into its own library and takes Calibre's metadata with them. The Calibre folder is only read: nothing in it is changed, moved or deleted.</Trans>
          </p>
          {blocked ? (
            <p className="flex items-start gap-2 text-[14px] text-destructive">
              <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" /><span>{blocked}</span>
            </p>
          ) : null}
          <Swap id={confirming ? 'confirm' : 'start'}>
            {confirming ? (
              <div className="space-y-3">
                <p className="text-[14px] text-foreground">
                  <Trans>This library was written by a Calibre version Tome was not tested with. Read the report below first. Import anyway?</Trans>
                </p>
                <div className="flex items-center gap-1">
                  <Pill variant="primary" onClick={() => void start(true)} disabled={busy || !!blocked}>
                    {busy && <Loader2 className="h-3.5 w-3.5 animate-spin" />}<Trans>Import anyway</Trans>
                  </Pill>
                  <Pill variant="quiet" icon aria-label={t`Cancel`} title={t`Cancel`} onClick={() => setConfirming(false)}>
                    <X className="h-4 w-4" />
                  </Pill>
                </div>
              </div>
            ) : (
              <Pill
                variant="primary"
                disabled={busy || !!blocked}
                onClick={() => { if (report.untestedSchema) setConfirming(true); else void start(false) }}
              >
                {busy && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
                <Trans>Start import</Trans>
              </Pill>
            )}
          </Swap>
          <Unfold open={!!error}>
            <p className="flex items-start gap-2 text-[14px] text-destructive">
              <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" /><span>{error}</span>
            </p>
          </Unfold>
        </div>
      </section>
    )
  })()

  return (
    <Unfold open={!!body && (active || finished || hasReport)} gap={32}>
      <Swap id={active ? 'running' : finished ? 'finished' : 'plan'}>{body}</Swap>
    </Unfold>
  )
}
