// The Yearbook payload, as `GET /api/stats/yearbook` returns it
// (backend/services/yearbook.py, module docstring). The story renders from this
// object alone, so the same types serve a stored (shared) payload.

export type BookId = number

export interface YbBook {
  title: string
  author: string | null
  series: string | null
  index: number | null
  words: number | null
  cover: string | null
  color: string | null
  /** The reading day it was read to the end in the year, else null (absent in links made before it existed). */
  finished_on?: string | null
  /** Its reading time in the year, null when none was recorded (absent in older links). */
  seconds?: number | null
}

/** A book rated one star or lower in the year. `seconds` is all its reading time;
 *  `finished`: the reading reached the end; `marked`: marked read. */
export interface YbOneStar { book: BookId; rating: number; seconds: number; finished: boolean; marked: boolean }

export interface YbBookSeconds { book: BookId; seconds: number }

export interface YbFinishedRow {
  book: BookId | null
  other?: boolean
  from: string | null
  to: string
  marked?: boolean
  seconds?: number
  words?: number | null
}

export interface YbEra {
  name: string | null
  series: string | null
  book: BookId | null
  from: string
  to: string
  weeks: number
  seconds: number
  other: boolean
}

export interface YbGap {
  series: string | null
  from_index: number | null
  to_index: number | null
  from_book: BookId | null
  to_book: BookId | null
  at: string
  seconds: number
  then_seconds: number
}

export interface YbBinge {
  series: string
  volumes: number
  from: string
  to: string
  days: number
  days_per_volume: number
  seconds: number
  books: BookId[]
}

export interface YbSpan {
  book: BookId
  days: number
  from: string
  to: string
  words: number | null
  seconds: number
  total_days: number
  read_days: number[]
}

export interface YbPace {
  wpm: number
  seconds: number
  dark_wpm: number | null
  dark_seconds: number
  light_wpm: number | null
  light_seconds: number
  hours: { hour: number; wpm: number; seconds: number }[]
  series: { name: string; wpm: number; seconds: number }[]
  within: { name: string; dark_wpm: number; light_wpm: number; dark_seconds: number; light_seconds: number }[]
}

export interface YearbookData {
  year: number
  basis: 'reading' | 'status' | 'none'
  generated_at: string
  range: { from: string; to: string | null; is_current: boolean; days: number }
  totals: {
    seconds: number
    pages: number
    sittings: number
    real_sittings: number
    days_read: number
    days_total: number
    full_days: number
    rest_hours: number
    share_of_year: number
    share_basis: 'so_far' | 'year'
    words: number
    /** Visible books with their first real sitting in the year (absent in links made before it existed). */
    books_started?: number
    /** The reader's first recorded reading day when it falls inside the year after 1 January, else null. */
    counted_from?: string | null
    /** Days of the range from `counted_from` on (= days_total without it). */
    days_counted?: number
  }
  daily: [string, number][]
  months: number[]
  hours: number[]
  weekdays: number[]
  streak: {
    running_days: number
    running_start: string | null
    longest_days: number
    longest_start: string | null
    longest_end: string | null
  } | null
  best_day: { date: string; seconds: number; books: YbBookSeconds[] } | null
  finished: {
    count: number
    never_marked: number
    marked_no_reading: number
    marked_not_counted: number
    by_month: number[]
    books: YbFinishedRow[]
  } | null
  eras: { mean_share: number; weeks: number; list: YbEra[] } | null
  gaps: {
    count: number
    under_5_min: number
    median_seconds: number
    longest_seconds: number
    longest: YbGap | null
    quickest: YbGap | null
    list: YbGap[]
  } | null
  binges: YbBinge[] | null
  night: {
    start_at: string
    end_at: string
    seconds: number
    book: BookId | null
    books: BookId[]
    sittings: number
    after_midnight: number
    after_3: number
    after_4: number
  } | null
  /** Chapter ends read past after lights-out, and deep reading (absent in links made before the page existed). */
  one_more?: {
    count: number
    nights: number
    reading_nights: number
    past_seconds: number
    /** `until`: the clock time the night's reading ended ("HH:MM"). Null when no visible book has one. */
    record: { date: string; count: number; until: string; book: BookId } | null
    books: { book: BookId; count: number }[]
    usual_lights_out: string | null
    deep: {
      share: number | null
      seconds: number
      total_seconds: number
      longest: { seconds: number; date: string; book: BookId } | null
    }
  } | null
  spans: { fastest: YbSpan | null; longest: YbSpan | null; books: number } | null
  pace: YbPace | null
  comeback: { days: number; from: string; to: string; book: BookId | null; seconds_since: number } | null
  projection: { rate_seconds_per_day: number; days_left: number; last_day: string; total_seconds: number } | null
  ratings: { count: number; average: number; five_star_count: number; five_star: BookId[]; top: { book: BookId; rating: number }[] } | null
  /** Absent in links made before the one-star page existed. */
  one_star?: { count: number; books: YbOneStar[] } | null
  top_books: YbBookSeconds[] | null
  top_series: { name: string; seconds: number; volumes: number; finished: number; books: BookId[] }[] | null
  dna: { archetype: string; summary: string } | null
  books: Record<string, YbBook>
}

export type PageId =
  | 'open' | 'books' | 'eras' | 'gantt' | 'gaps' | 'binge' | 'comeback'
  | 'night' | 'onemore' | 'pace' | 'fast' | 'days' | 'proj' | 'favs' | 'onestar' | 'card'
