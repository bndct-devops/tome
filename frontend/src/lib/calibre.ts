// Shared by the Calibre check and the Calibre import (Admin > Calibre import).

/** A size for people: KB, MB or GB. */
export function formatBytes(n: number): string {
  if (n >= 1024 ** 4) return `${(n / 1024 ** 4).toFixed(1)} TB`
  if (n >= 1024 ** 3) return `${(n / 1024 ** 3).toFixed(1)} GB`
  if (n >= 1024 ** 2) return `${Math.round(n / 1024 ** 2)} MB`
  return `${Math.max(1, Math.round(n / 1024))} KB`
}

/** Saves `data` as a pretty-printed JSON file. */
export function downloadJson(data: unknown, filename: string): void {
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.click()
  URL.revokeObjectURL(url)
}

export type ImportStatus = 'idle' | 'running' | 'stopping' | 'done' | 'cancelled' | 'error'

export interface ImportBook {
  book_id: number
  title?: string | null
  author?: string | null
  formats?: string[]
  detail?: string | null
  error?: string | null
}

export interface ImportSkipped {
  code: string
  count: number
  items: ImportBook[]
  truncated: boolean
}

export interface ImportResult {
  imported: { books: number; files: number; bytes: number }
  added_formats: number
  skipped: ImportSkipped[]
  failed: { count: number; items: ImportBook[]; truncated: boolean }
  book_ids: number[]
}

export interface ImportOptions {
  library_id: number | null
  book_type_id: number | null
  reviewed: boolean
}

export interface ImportState {
  status: ImportStatus
  path: string | null
  options: ImportOptions | null
  started_at: string | null
  finished_at: string | null
  progress: {
    books_done: number
    books_total: number
    bytes_done: number
    bytes_total: number
    current: string | null
  }
  result: ImportResult | null
  error: string | null
  library_writable: boolean
  free_bytes: number
}

/** What a finished check says an import would copy. */
export interface ImportPlan {
  books: number
  files: number
  bytes: number
  /** Importable books an earlier import already brought over. */
  imported_before?: number
}
