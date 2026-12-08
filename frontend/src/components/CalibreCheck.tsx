import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Trans, useLingui } from '@lingui/react/macro'
import { plural } from '@lingui/core/macro'
import { AlertCircle, Check, Download, Loader2 } from 'lucide-react'
import { api } from '@/lib/api'
import { downloadJson, formatBytes, type ImportPlan } from '@/lib/calibre'
import { Input, Pill, Stat } from '@/components/page'
import { ListRow, type Severity } from '@/components/CalibreList'
import { Unfold } from '@/components/motion'
import { CalibreImport } from '@/components/CalibreImport'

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
  /** What an import would copy. */
  plan?: ImportPlan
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
      case 'reference_moved': return { title: plural(n, { one: '# file used in place has moved inside Calibre', other: '# files used in place have moved inside Calibre' }), advice: t`Usually after a title or author edit in Calibre. The next import finds them again.` }
      case 'reference_gone': return { title: plural(n, { one: '# book used in place is no longer in Calibre', other: '# books used in place are no longer in Calibre' }), advice: t`The book is still listed in Tome, but its file is missing. Remove it in Admin > Library health, or put it back in Calibre.` }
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
  const text = useFindingText()(finding)
  return (
    <ListRow
      severity={finding.severity}
      title={text.title}
      advice={text.advice}
      lines={finding.items.map(itemLine)}
      hidden={finding.count - finding.items.length}
    />
  )
}

export function CalibreCheck() {
  const { t } = useLingui()
  const [state, setState] = useState<CheckState | null>(null)
  const [path, setPath] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [importing, setImporting] = useState(false)
  // The import's progress or result stands in for the check report.
  const [covered, setCovered] = useState(false)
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

  async function start(at: string = path) {
    setError(null)
    setBusy(true)
    try {
      apply(await api.post<CheckState>('/admin/calibre/check', { path: at }))
    } catch (e) {
      setError(e instanceof Error ? e.message : t`The check could not start`)
    } finally {
      setBusy(false)
    }
  }

  async function stop() {
    try { apply(await api.post<CheckState>('/admin/calibre/check/cancel', {})) } catch { /* the poll shows the state */ }
  }

  const report = state?.status === 'done' ? state.report : undefined
  // The report stays on screen while it folds away for a new check.
  const [last, setLast] = useState(report)
  if (report && report !== last) setLast(report)
  const forImport = useMemo(() => last && {
    path: last.library.path,
    plan: last.plan,
    untestedSchema: last.findings.some(f => f.code === 'schema_newer' || f.code === 'schema_older'),
  }, [last])
  const done = state?.done ?? 0
  const total = state?.total ?? 0
  // What an import would still bring over: books an earlier import took are not counted again.
  const left = last?.plan ? last.plan.books : last?.outcome.importable ?? 0
  const problems = last?.findings.filter(f => f.severity !== 'info') ?? []
  const notes = last?.findings.filter(f => f.severity === 'info') ?? []

  return (
    <div className="flex flex-col gap-8">
      <form
        className="flex flex-wrap items-end gap-3"
        onSubmit={e => { e.preventDefault(); if (!running && !importing && path.trim()) void start() }}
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
            disabled={running || importing}
            className="w-full font-mono"
          />
        </label>
        {running ? (
          <Pill type="button" variant="secondary" onClick={() => void stop()}><Trans>Stop</Trans></Pill>
        ) : (
          <Pill type="submit" variant="primary" disabled={busy || importing || !path.trim()}>
            {report ? <Trans>Check again</Trans> : <Trans>Check library</Trans>}
          </Pill>
        )}
      </form>

      {error && (
        <p className="flex items-center gap-2 text-[14px] text-destructive">
          <AlertCircle className="h-3.5 w-3.5 shrink-0" />{error}
        </p>
      )}

      <Unfold open={running} gap={32}>
        <p className="flex items-center gap-2 text-[14px] text-muted-foreground" role="status">
          <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin" />
          {total > 0 ? <Trans>Checking: {done} of {total} books</Trans> : <Trans>Opening the library</Trans>}
        </p>
      </Unfold>

      {state?.status === 'error' && (
        <p className="flex items-start gap-2 text-[14px] text-destructive">
          <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          <span>{state.error}</span>
        </p>
      )}

      {state?.status === 'cancelled' && (
        <p className="text-[14px] text-muted-foreground"><Trans>The check was stopped.</Trans></p>
      )}

      <Unfold open={!!report && !covered} gap={32} className="space-y-8">
        {last && (<>
          <div className="grid grid-cols-3 gap-4 sm:gap-6">
            <Stat label={<Trans>Can be imported</Trans>} value={left} tone={left > 0 ? 'success' : 'foreground'} size={30} />
            <Stat label={<Trans>Need conversion</Trans>} value={last.outcome.needs_conversion} size={30} />
            <Stat label={<Trans>Would be skipped</Trans>} value={last.outcome.skipped} tone={last.outcome.skipped > 0 ? 'warning' : 'foreground'} size={30} />
          </div>

          <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 text-[14px] text-muted-foreground">
            <p className="min-w-0">
              {plural(last.library.books, { one: '# book', other: '# books' })}
              {' · '}{formatBytes(last.library.size_bytes)}
              {Object.keys(last.library.formats).length > 0 && (
                <>{' · '}{Object.entries(last.library.formats).map(([f, n]) => `${f} ${n}`).join(', ')}</>
              )}
            </p>
            <Pill variant="quiet" onClick={() => downloadJson(last, 'tome-calibre-check.json')}>
              <Download className="h-3.5 w-3.5" /><Trans>Download report</Trans>
            </Pill>
          </div>
        </>)}
      </Unfold>

      <CalibreImport report={forImport} checkRunning={running} hasReport={!!report} onActiveChange={setImporting} onCoversChange={setCovered} onDone={imported => { const again = imported ?? path; if (again.trim()) { setPath(again); void start(again) } }} />

      <Unfold open={!!report && !covered} gap={32} className="space-y-8">
        {last && (<>
          {last.findings.length === 0 ? (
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
            <Trans>The check only reads. Nothing in the Calibre folder was changed.</Trans>
          </p>
        </>)}
      </Unfold>
    </div>
  )
}
