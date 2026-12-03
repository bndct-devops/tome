import { useCallback, useEffect, useRef, useState } from 'react'
import { Trans, useLingui } from '@lingui/react/macro'
import { plural } from '@lingui/core/macro'
import { AlertCircle, AlertTriangle, Check, ChevronRight, Download, Info, Loader2 } from 'lucide-react'
import { api } from '@/lib/api'
import { cn } from '@/lib/utils'
import { Input, Pill, Stat } from '@/components/page'
import { Unfold } from '@/components/motion'

type Severity = 'error' | 'warning' | 'info'

interface FindingItem {
  book_id?: number
  title?: string | null
  author?: string | null
  path?: string
  format?: string
  formats?: string[]
  detail?: string
  table?: string
  rows?: number | null
  label?: string
  name?: string
  datatype?: string
  values?: number | null
  series?: string
  series_index?: number
}

interface Finding {
  code: string
  severity: Severity
  summary: string
  count: number
  items: FindingItem[]
  truncated: boolean
}

interface Report {
  library: {
    path: string
    schema_version: number
    schema_tested: boolean
    books: number
    formats: Record<string, number>
    size_bytes: number
  }
  outcome: { importable: number; needs_conversion: number; skipped: number }
  findings: Finding[]
}

interface CheckState {
  status: 'idle' | 'running' | 'done' | 'cancelled' | 'error'
  path?: string
  done?: number
  total?: number
  error?: string
  reason?: string
  report?: Report
  default_path: string
  default_path_exists: boolean
}

function bytes(n: number): string {
  if (n >= 1024 ** 3) return `${(n / 1024 ** 3).toFixed(1)} GB`
  if (n >= 1024 ** 2) return `${Math.round(n / 1024 ** 2)} MB`
  return `${Math.max(1, Math.round(n / 1024))} KB`
}

const ICON: Record<Severity, typeof Info> = { error: AlertCircle, warning: AlertTriangle, info: Info }
const TONE: Record<Severity, string> = { error: 'text-destructive', warning: 'text-warning', info: 'text-muted-foreground' }

/** What a finding is called and what to do about it, by its code. */
function useFindingText(): (f: Finding) => { title: string; advice: string } {
  const { t } = useLingui()
  return f => {
    const n = f.count
    switch (f.code) {
      case 'journal_present': return { title: t`Calibre may be using this library`, advice: t`Close Calibre and run the check again, so Tome reads a finished state.` }
      case 'integrity_failed': return { title: t`The database is damaged`, advice: t`In Calibre: Library maintenance > Restore database. Then run the check again.` }
      case 'schema_newer': return { title: t`Written by a newer Calibre than Tome was tested with`, advice: t`An import will ask you to confirm. Read this report first.` }
      case 'schema_older': return { title: t`Written by an old Calibre`, advice: t`Opening the library once in a current Calibre upgrades it.` }
      case 'unknown_tables': return { title: plural(n, { one: '# table Tome does not know', other: '# tables Tome does not know' }), advice: t`Usually added by a Calibre plugin. Their data is not imported.` }
      case 'custom_columns': return { title: plural(n, { one: '# custom column', other: '# custom columns' }), advice: t`Custom columns are not imported in this version.` }
      case 'unsafe_path': return { title: plural(n, { one: '# book points outside the library', other: '# books point outside the library' }), advice: t`Tome only reads inside the library folder. These are skipped.` }
      case 'missing_folder': return { title: plural(n, { one: '# book has no folder on disk', other: '# books have no folder on disk' }), advice: t`In Calibre: Library maintenance > Check library lists them. An import skips them.` }
      case 'missing_file': return { title: plural(n, { one: '# file is listed but not on disk', other: '# files are listed but not on disk' }), advice: t`In Calibre: Library maintenance > Check library lists them. An import skips these files.` }
      case 'orphan_file': return { title: plural(n, { one: '# book file belongs to no record', other: '# book files belong to no record' }), advice: t`They are not imported. Add them in Calibre first, or drop them into the Bindery.` }
      case 'no_formats': return { title: plural(n, { one: '# record has no book file', other: '# records have no book file' }), advice: t`There is nothing to import for these.` }
      case 'no_title': return { title: plural(n, { one: '# book has no title', other: '# books have no title' }), advice: t`Give them a title in Calibre, or fix them in Tome's review queue after the import.` }
      case 'no_author': return { title: plural(n, { one: '# book has no author', other: '# books have no author' }), advice: t`Give them an author in Calibre, or fix them in Tome's review queue after the import.` }
      case 'bad_date': return { title: plural(n, { one: '# publication date cannot be read', other: '# publication dates cannot be read' }), advice: t`The year stays empty for these books.` }
      case 'duplicate_series_index': return { title: plural(n, { one: '# book shares its series number', other: '# books share a series number' }), advice: t`Two volumes of one series have the same number. Correct the numbers in Calibre, or in Tome after the import.` }
      case 'duplicate_in_calibre': return { title: plural(n, { one: '# book is in the library more than once', other: '# books are in the library more than once' }), advice: t`Same title and author. All of them are imported; Admin > Duplicates can merge them afterwards.` }
      case 'cover_missing': return { title: plural(n, { one: '# cover is missing', other: '# covers are missing' }), advice: t`Tome takes the cover from the book file instead.` }
      case 'cover_unreadable': return { title: plural(n, { one: '# cover is not a readable picture', other: '# covers are not readable pictures' }), advice: t`Tome takes the cover from the book file instead.` }
      case 'empty_file': return { title: plural(n, { one: '# file is empty', other: '# files are empty' }), advice: t`These files are skipped.` }
      case 'wrong_type': return { title: plural(n, { one: '# file is not what its name says', other: '# files are not what their names say' }), advice: t`The content does not match the extension. These files are skipped.` }
      case 'corrupt_file': return { title: plural(n, { one: '# file is damaged', other: '# files are damaged' }), advice: t`The file is cut off or cannot be opened. These files are skipped.` }
      case 'drm': return { title: plural(n, { one: '# file is copy-protected', other: '# files are copy-protected' }), advice: t`Tome cannot read or convert files with DRM. These files are skipped.` }
      case 'needs_conversion': return { title: plural(n, { one: '# book needs conversion', other: '# books need conversion' }), advice: t`They exist only in a format Tome cannot read, such as AZW3 or KEPUB.` }
      case 'unsupported_format': return { title: plural(n, { one: '# book is in a format Tome cannot use', other: '# books are in a format Tome cannot use' }), advice: t`Tome can neither read nor convert these formats. They are skipped.` }
      case 'already_in_tome': return { title: plural(n, { one: '# book seems to be in Tome already', other: '# books seem to be in Tome already' }), advice: t`Same title and author, or the same ISBN. An import compares the files before it adds anything.` }
      default: return { title: `${f.code} (${n})`, advice: f.summary }
    }
  }
}

function itemLine(item: FindingItem): { main: string; sub?: string } {
  if (item.table) return { main: item.table, sub: item.rows != null ? String(item.rows) : undefined }
  if (item.label) return { main: `${item.name} (#${item.label})`, sub: item.datatype }
  const who = [item.title, item.author].filter(Boolean).join(' · ')
  const extra = item.series ? `${item.series} ${item.series_index ?? ''}`.trim() : item.formats?.join(', ') ?? item.detail
  if (who) return { main: extra ? `${who} (${extra})` : who, sub: item.path }
  return { main: item.path ?? item.detail ?? '' }
}

function FindingRow({ finding }: { finding: Finding }) {
  const [open, setOpen] = useState(false)
  const text = useFindingText()(finding)
  const Icon = ICON[finding.severity]
  const hidden = finding.count - finding.items.length
  return (
    <li className="border-b border-border/70">
      <button
        type="button"
        onClick={() => setOpen(o => !o)}
        aria-expanded={open}
        className="flex w-full items-start gap-3 py-3.5 text-left"
      >
        <Icon className={cn('mt-0.5 h-4 w-4 shrink-0', TONE[finding.severity])} />
        <span className="min-w-0 flex-1">
          <span className="block text-[15px] font-medium text-foreground">{text.title}</span>
          <span className="mt-0.5 block text-[14px] text-muted-foreground">{text.advice}</span>
        </span>
        <ChevronRight className={cn('mt-1 h-4 w-4 shrink-0 text-muted-foreground transition-transform', open && 'rotate-90')} />
      </button>
      <Unfold open={open}>
        <ul className="max-h-72 space-y-1.5 overflow-y-auto pb-4 pl-7 text-[14px]">
          {finding.items.map((item, i) => {
            const line = itemLine(item)
            return (
              <li key={i} className="min-w-0">
                <span className="text-foreground">{line.main}</span>
                {line.sub && <span className="block truncate font-mono text-[12px] text-muted-foreground">{line.sub}</span>}
              </li>
            )
          })}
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

export function CalibreCheck() {
  const { t } = useLingui()
  const [state, setState] = useState<CheckState | null>(null)
  const [path, setPath] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const touched = useRef(false)

  const apply = useCallback((next: CheckState) => {
    setState(next)
    if (!touched.current) setPath(next.path ?? (next.default_path_exists ? next.default_path : ''))
  }, [])

  useEffect(() => {
    api.get<CheckState>('/admin/calibre/check').then(apply).catch(() => {})
  }, [apply])

  const running = state?.status === 'running'
  useEffect(() => {
    if (!running) return
    const id = window.setInterval(() => {
      api.get<CheckState>('/admin/calibre/check').then(apply).catch(() => {})
    }, 700)
    return () => window.clearInterval(id)
  }, [running, apply])

  async function start() {
    setError(null)
    setBusy(true)
    try {
      apply(await api.post<CheckState>('/admin/calibre/check', { path }))
    } catch (e) {
      setError(e instanceof Error ? e.message : t`The check could not start`)
    } finally {
      setBusy(false)
    }
  }

  async function stop() {
    try { apply(await api.post<CheckState>('/admin/calibre/check/cancel', {})) } catch { /* the poll shows the state */ }
  }

  function download(report: Report) {
    const blob = new Blob([JSON.stringify(report, null, 2)], { type: 'application/json' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = 'tome-calibre-check.json'
    a.click()
    URL.revokeObjectURL(url)
  }

  const report = state?.status === 'done' ? state.report : undefined
  const done = state?.done ?? 0
  const total = state?.total ?? 0
  const problems = report?.findings.filter(f => f.severity !== 'info') ?? []
  const notes = report?.findings.filter(f => f.severity === 'info') ?? []

  return (
    <div className="space-y-8">
      <form
        className="flex flex-wrap items-end gap-3"
        onSubmit={e => { e.preventDefault(); if (!running && path.trim()) void start() }}
      >
        <label className="min-w-[16rem] flex-1">
          <span className="mb-1.5 block text-[13px] text-muted-foreground"><Trans>Folder of the Calibre library on the server</Trans></span>
          <Input
            value={path}
            onChange={e => { touched.current = true; setPath(e.target.value) }}
            placeholder={state?.default_path ?? '/calibre'}
            spellCheck={false}
            autoCapitalize="off"
            autoCorrect="off"
            disabled={running}
            className="w-full font-mono"
          />
        </label>
        {running ? (
          <Pill type="button" variant="secondary" onClick={() => void stop()}><Trans>Stop</Trans></Pill>
        ) : (
          <Pill type="submit" variant="primary" disabled={busy || !path.trim()}>
            {report ? <Trans>Check again</Trans> : <Trans>Check library</Trans>}
          </Pill>
        )}
      </form>

      {error && (
        <p className="flex items-center gap-2 text-[14px] text-destructive">
          <AlertCircle className="h-3.5 w-3.5 shrink-0" />{error}
        </p>
      )}

      {running && (
        <p className="flex items-center gap-2 text-[14px] text-muted-foreground" role="status">
          <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin" />
          {total > 0 ? <Trans>Checking: {done} of {total} books</Trans> : <Trans>Opening the library</Trans>}
        </p>
      )}

      {state?.status === 'error' && (
        <p className="flex items-start gap-2 text-[14px] text-destructive">
          <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          <span>{state.error}</span>
        </p>
      )}

      {state?.status === 'cancelled' && (
        <p className="text-[14px] text-muted-foreground"><Trans>The check was stopped.</Trans></p>
      )}

      {report && (
        <div className="space-y-8">
          <div className="grid grid-cols-3 gap-4 sm:gap-6">
            <Stat label={<Trans>Can be imported</Trans>} value={report.outcome.importable} tone="success" size={30} />
            <Stat label={<Trans>Need conversion</Trans>} value={report.outcome.needs_conversion} size={30} />
            <Stat label={<Trans>Would be skipped</Trans>} value={report.outcome.skipped} tone={report.outcome.skipped > 0 ? 'warning' : 'foreground'} size={30} />
          </div>

          <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 text-[14px] text-muted-foreground">
            <p className="min-w-0">
              {plural(report.library.books, { one: '# book', other: '# books' })}
              {' · '}{bytes(report.library.size_bytes)}
              {Object.keys(report.library.formats).length > 0 && (
                <>{' · '}{Object.entries(report.library.formats).map(([f, n]) => `${f} ${n}`).join(', ')}</>
              )}
            </p>
            <Pill variant="quiet" onClick={() => download(report)}>
              <Download className="h-3.5 w-3.5" /><Trans>Download report</Trans>
            </Pill>
          </div>

          {report.findings.length === 0 ? (
            <p className="flex items-center gap-2 text-[15px] font-medium text-success">
              <Check className="h-4 w-4" /><Trans>No problems found.</Trans>
            </p>
          ) : (
            <>
              {problems.length > 0 && (
                <div>
                  <h3 className="border-b border-border/70 pb-3 text-[17px] font-semibold"><Trans>Problems</Trans></h3>
                  <ul>{problems.map(f => <FindingRow key={f.code} finding={f} />)}</ul>
                </div>
              )}
              {notes.length > 0 && (
                <div>
                  <h3 className="border-b border-border/70 pb-3 text-[17px] font-semibold"><Trans>Good to know</Trans></h3>
                  <ul>{notes.map(f => <FindingRow key={f.code} finding={f} />)}</ul>
                </div>
              )}
            </>
          )}

          <p className="text-[13px] text-muted-foreground">
            <Trans>This check only reads. Nothing in the Calibre folder was changed, and nothing was imported.</Trans>
          </p>
        </div>
      )}
    </div>
  )
}
