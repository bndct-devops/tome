export interface BookTag {
  id: number
  tag: string
  source: string | null
}

export interface BookFile {
  id: number
  format: string
  filename: string | null
  file_size: number | null
  added_at: string
  /** The file lives in the Calibre folder (imported to use in place); Tome only reads it. */
  external?: boolean
}

export interface Book {
  id: number
  title: string
  subtitle: string | null
  author: string | null
  series: string | null
  series_index: number | null
  year: number | null
  language: string | null
  word_count: number | null
  status: string
  content_type: string
  cover_path: string | null
  /** "#rrggbb" placeholder while the cover loads. */
  cover_color?: string | null
  updated_at?: string | null
  added_at: string
  files: BookFile[]
  tags: BookTag[]
  library_ids: number[]
  book_type_id: number | null
  // Only set by GET /books?group_by_series=true - matching volumes in this
  // series, and IDs of the next covered volumes for the stack fan effect
  series_count?: number | null
  stack_cover_ids?: number[] | null
}

/** What a picker row needs to show a book. */
export type BookBrief = Pick<Book, 'id' | 'title' | 'author' | 'series' | 'series_index' | 'cover_path' | 'cover_color' | 'updated_at'>

/** `volume_in_title`: the title says itself which volume it is ("Vol. 3"). */
export type LikelyBook = BookBrief & { volume_in_title: boolean }

/** Which library book an entry without a file probably is
 *  (GET /books/{id}/library-match): one likely book is suggested, several are only listed. */
export interface LibraryMatch {
  suggestion: LikelyBook | null
  candidates: LikelyBook[]
  /** More books are likely than `candidates` lists. */
  more: boolean
}

export interface BookDetail extends Book {
  isbn: string | null
  publisher: string | null
  description: string | null
  content_hash: string | null
  added_by: number | null
  updated_at: string
  // Matched Hardcover edition's page count - font-size-agnostic "page X of Y"
  hardcover_pages?: number | null
  // Matched Hardcover record's slug - Details grid links to it
  hardcover_slug?: string | null
}

export interface MetadataCandidate {
  source: string
  source_id: string
  title: string
  author: string | null
  description: string | null
  cover_url: string | null
  publisher: string | null
  year: number | null
  page_count: number | null
  isbn: string | null
  language: string | null
  tags: string[]
  series: string | null
  series_index: number | null
}

export interface ScanResult {
  found: number
  added: number
  skipped: number
  duplicates: number
  errors: number
  error_details: string[]
}

export function formatBytes(bytes: number | null): string {
  if (!bytes) return ''
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`
}

export interface BookType {
  id: number
  slug: string
  label: string
  icon: string | null
  color: string | null
  sort_order: number
  folder?: string
  layout_preset?: string
  layout_template?: string
  library_id: number | null
}

export interface Library {
  id: number
  name: string
  icon: string | null
  sort_order: number
  book_count: number
  is_public: boolean
  assigned_user_ids: number[]
  can_edit: boolean
}

export interface SavedFilter {
  id: number
  name: string
  icon: string | null
  params: Record<string, string | null>
  sort_order: number
}

export type ReadingStatus = 'unread' | 'reading' | 'read' | 'shelved' | 'want_to_read'

export interface Arc {
  id: number
  series_name: string
  name: string
  start_index: number
  end_index: number
  description: string | null
  created_at: string
  updated_at: string
}

export type SeriesStatus = 'ongoing' | 'finished' | 'hiatus' | 'unknown'

export interface SeriesMeta {
  series_name: string
  status: SeriesStatus
}

export interface BookStatus {
  book_id: number
  status: ReadingStatus
  progress_pct: number | null
  cfi?: string | null
  rating?: number | null
  review?: string | null
  updated_at: string | null
}
