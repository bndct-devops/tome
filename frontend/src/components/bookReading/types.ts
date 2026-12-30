// What GET /api/books/{id}/reading-stats answers, as the book page shows it.

export interface BookReadingStats {
  total_seconds: number
  // Reconciled sitting count: recorded web/manual sessions plus gap-clustered
  // imported KOReader history - exactly the rows the session log lists.
  sessions: number
  pages_turned: number
  avg_session_seconds: number
  pace_pages_per_min: number | null
  first_read: string | null
  last_read: string | null
  finished_at: string | null
  progress: number | null
  status: string
  session_timeline: { date: string; seconds: number; pages: number; progress_pct: number | null }[]
  by_source: { device: string; seconds: number; sessions: number }[]
  momentum: { recent_seconds: number; prior_seconds: number; delta_pct: number | null; direction: string } | null
  estimated_finish_seconds: number | null
  estimated_finish_date: string | null
  // Reading seconds per local hour of day (24 values) and the longest sitting: the cover card's back.
  hour_seconds: number[]
  longest_session_seconds: number | null
}

export interface BookIntensity {
  bins: number
  curve: number[]
  total_seconds: number
  total_pages: number
  pages_read: number
  pct_read: number
  reread_bins: number
}

interface ChapterSitting {
  start_ts: number
  end_ts: number
}

export interface ChapterTime {
  idx: number
  title: string
  start_fraction: number
  end_fraction: number
  seconds: number
  sittings: ChapterSitting[]
}

export interface ReadingStatsResponse {
  own: BookReadingStats
  aggregate: {
    total_seconds: number
    total_sessions: number
    distinct_readers: number
  } | null
  intensity: BookIntensity | null
  chapters: ChapterTime[] | null
}
