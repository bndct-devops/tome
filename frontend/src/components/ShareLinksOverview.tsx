// Settings → Share links: every public link you've minted, in one place  - 
// what it points at, when it expires, copy and revoke.
import { useEffect, useState } from 'react'
import { Book, BookOpen, Bookmark, Check, Copy, Layers, Trash2 } from 'lucide-react'
import { api } from '@/lib/api'
import { cn, copyToClipboard } from '@/lib/utils'
import { Trans } from '@lingui/react/macro'
import { t } from '@lingui/core/macro'
import { Pill, PRESS, Swap } from '@/components/page'
import { AnimatePresence, m } from 'motion/react'
import { listItem } from '@/components/motion'
import { RowsSkeleton } from '@/components/FormMotion'

interface ShareLinkRow {
  id: number
  kind: 'shelf' | 'series' | 'book' | 'yearbook'
  title: string
  token: string
  created_at: string
  expires_at: string | null
  expired: boolean
  /** Yearbook links only: the year and when its frozen copy was taken. */
  year?: number
  snapshot_at?: string | null
}

const KIND_ICON = { shelf: Bookmark, series: Layers, book: Book, yearbook: BookOpen } as const

function rowTitle(row: ShareLinkRow): string {
  if (row.kind !== 'yearbook') return row.title
  const year = row.year ?? row.title
  return t`Yearbook ${year}`
}

function kindWord(row: ShareLinkRow): string {
  if (row.kind !== 'yearbook') return row.kind
  if (!row.snapshot_at) return t`yearbook`
  const snapshotDate = new Date(row.snapshot_at).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' })
  return t`yearbook as of ${snapshotDate}`
}

export function ShareLinksOverview() {
  const [rows, setRows] = useState<ShareLinkRow[] | null>(null)
  const [copiedId, setCopiedId] = useState<number | null>(null)

  const load = () => {
    api.get<ShareLinkRow[]>('/share-links').then(setRows).catch(() => setRows([]))
  }
  useEffect(load, [])

  async function copy(row: ShareLinkRow) {
    if (await copyToClipboard(`${window.location.origin}/share/${row.token}`)) {
      setCopiedId(row.id)
      setTimeout(() => setCopiedId(null), 1500)
    }
  }

  function fmtExpiry(row: ShareLinkRow): string {
    if (row.expired) return t`expired`
    if (!row.expires_at) return t`never expires`
    { const d = new Date(row.expires_at).toLocaleDateString(undefined, { day: 'numeric', month: 'short' }); return t`expires ${d}` }
  }

  return (
    <div>
      <p className="-mt-3 mb-5 text-[14px] text-muted-foreground max-w-[70ch]">
        <Trans>Every public link you&apos;ve shared: shelves, series, books and Yearbooks. Links show
        metadata, your ratings, highlights, and reading stats; never files. Revoking
        kills a link instantly.</Trans>
      </p>
      {rows === null ? (
        <RowsSkeleton rows={3} rowClassName="h-[63px]" />
      ) : rows.length === 0 ? (
        <p className="text-[13px] text-muted-foreground">
          <Trans>Nothing shared yet. Use the share icon on a shelf, a series page, or a book page, or Share in a Yearbook.</Trans>
        </p>
      ) : (
        <ul className="flex flex-col border-y border-border/70 divide-y divide-border/70">
          <AnimatePresence initial={false}>
          {rows.map(row => {
            const Icon = KIND_ICON[row.kind]
            return (
              <m.li key={row.id} {...listItem}>
              <div
                className={cn(
                  'flex items-center gap-2.5 py-2.5',
                  row.expired && 'opacity-60',
                )}
              >
                <Icon className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-[15px] text-foreground">{rowTitle(row)}</span>
                  <span className="block text-[13px] text-muted-foreground">
                    {kindWord(row)} · {fmtExpiry(row)}
                  </span>
                </span>
                {!row.expired && (
                  <a
                    href={`/share/${row.token}`}
                    target="_blank"
                    rel="noopener noreferrer"
                    className={`shrink-0 inline-flex h-9 items-center rounded-full px-3 text-[14px] font-medium text-muted-foreground transition-colors hover:bg-secondary hover:text-foreground touch-feedback ${PRESS}`}
                  >
                    <Trans>Open</Trans>
                  </a>
                )}
                <Pill
                  icon
                  variant="quiet"
                  onClick={() => copy(row)}
                  title={t`Copy link`}
                  aria-label={t`Copy link`}
                  className="shrink-0"
                >
                  <Swap id={copiedId === row.id ? 'copied' : 'copy'} className="inline-flex">
                    {copiedId === row.id ? <Check className="h-4 w-4 text-success" /> : <Copy className="h-4 w-4" />}
                  </Swap>
                </Pill>
                <Pill
                  icon
                  variant="destructive"
                  onClick={() => api.delete(`/share-links/${row.id}`).then(load)}
                  title={t`Revoke link`}
                  aria-label={t`Revoke link`}
                  className="shrink-0"
                >
                  <Trash2 className="h-4 w-4" />
                </Pill>
              </div>
              </m.li>
            )
          })}
          </AnimatePresence>
        </ul>
      )}
    </div>
  )
}
