// Logging reading by hand and exporting the log.
import { useState, type ReactNode } from 'react'
import { Trans, useLingui } from '@lingui/react/macro'
import { Download, Plus } from 'lucide-react'
import { useToast } from '@/contexts/ToastContext'
import { FormLabel, Input, Pill } from '@/components/page'
import { Unfold } from '@/components/motion'
import { api } from '@/lib/api'
import { cn } from '@/lib/utils'

// Manual reading-log entry point: log a session by hand (paper / un-synced
// device) and export the log. Used both among the tools under the sessions and on
// books with no reading history yet, so manual trackers always have a way in.
export function ManualLogControls({ bookId, onChange, exportRows, children }: {
  bookId: number
  onChange: () => void
  exportRows?: { date: string; seconds: number; pages: number; progress_pct: number | null }[]
  /** More actions in the same row. */
  children?: ReactNode
}) {
  const { t } = useLingui()
  const { toast } = useToast()
  const [logging, setLogging] = useState(false)
  const [minutes, setMinutes] = useState('')
  const [pct, setPct] = useState('')
  const [saving, setSaving] = useState(false)

  const submitLog = async (e: React.FormEvent) => {
    e.preventDefault()
    const mins = parseFloat(minutes)
    if (!mins || mins <= 0) return
    setSaving(true)
    try {
      const body: { duration_minutes: number; end_progress?: number } = { duration_minutes: mins }
      if (pct.trim() !== '') {
        const p = parseFloat(pct)
        if (!Number.isNaN(p)) body.end_progress = Math.min(Math.max(p / 100, 0), 1)
      }
      await api.post(`/books/${bookId}/sessions?tz_offset=${new Date().getTimezoneOffset()}`, body)
      setMinutes(''); setPct(''); setLogging(false)
      onChange()
    } catch (e) {
      toast.error((e as Error).message ?? t`Failed to log session`)
    } finally {
      setSaving(false)
    }
  }

  const exportSessions = (fmt: 'csv' | 'json') => {
    const rows = exportRows ?? []
    let content: string
    let mime: string
    if (fmt === 'csv') {
      content = 'date,minutes,pages,progress_pct\n' +
        rows.map(r => `${r.date},${Math.round(r.seconds / 60)},${r.pages},${r.progress_pct ?? ''}`).join('\n')
      mime = 'text/csv'
    } else {
      content = JSON.stringify(rows, null, 2)
      mime = 'application/json'
    }
    const blob = new Blob([content], { type: mime })
    const a = document.createElement('a')
    a.href = URL.createObjectURL(blob)
    a.download = `reading-log-${bookId}.${fmt}`
    a.click()
    URL.revokeObjectURL(a.href)
  }

  const canExport = exportRows != null && exportRows.length > 0

  return (
    <div>
      <div className="-ml-3 flex flex-wrap items-center gap-1">
        <Pill variant="quiet" onClick={() => setLogging(o => !o)} aria-expanded={logging}
          className={cn(logging && 'bg-secondary text-foreground')}>
          <Plus className="h-4 w-4" /> <Trans>Log session</Trans>
        </Pill>
        {canExport && (
          <>
            <Pill variant="quiet" onClick={() => exportSessions('csv')} title={t`Export the reading log as CSV`}><Download className="h-4 w-4" />CSV</Pill>
            <Pill variant="quiet" onClick={() => exportSessions('json')} title={t`Export the reading log as JSON`}><Download className="h-4 w-4" />JSON</Pill>
          </>
        )}
        {children}
      </div>
      <Unfold open={logging}>
        <form onSubmit={submitLog} className="flex flex-wrap items-end gap-3 pt-3">
          <div>
            <FormLabel htmlFor={`log-minutes-${bookId}`}><Trans>Minutes</Trans></FormLabel>
            <Input
              id={`log-minutes-${bookId}`}
              type="number" min="1" step="1" required autoFocus
              value={minutes} onChange={e => setMinutes(e.target.value)}
              className="w-24 tabular-nums"
            />
          </div>
          <div>
            <FormLabel htmlFor={`log-pct-${bookId}`} hint={t`optional`}><Trans>Progress %</Trans></FormLabel>
            <Input
              id={`log-pct-${bookId}`}
              type="number" min="0" max="100" step="1"
              value={pct} onChange={e => setPct(e.target.value)}
              className="w-28 tabular-nums"
            />
          </div>
          <div className="flex items-center gap-1.5">
            <Pill variant="quiet" onClick={() => { setLogging(false); setMinutes(''); setPct('') }}>
              <Trans>Cancel</Trans>
            </Pill>
            <Pill type="submit" variant="primary" disabled={saving || !minutes}>
              {saving ? t`Saving…` : t`Add session`}
            </Pill>
          </div>
        </form>
      </Unfold>
    </div>
  )
}
