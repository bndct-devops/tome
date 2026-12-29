// Shapes of the /api/stats/depth* answers (deep reading and "One more chapter").

export type DepthState = 'settling' | 'reading' | 'deep' | 'flipping' | 'break'

export interface DepthSegment { state: DepthState; start: string; seconds: number }
export interface ChapterEnd { at: string; title: string | null; one_more: boolean }
export interface CardTap { at: string; choice: 'more' | 'night' | 'stop' }
export interface NightThreshold { at: string; clock: string; kind: 'usual' | 'bedtime' }

export interface Sitting {
  book_id: number | null
  title: string | null
  date: string
  started_at: string
  ended_at: string
  seconds: number
  deep_seconds: number
  threshold: NightThreshold | null
  segments: DepthSegment[]
  chapter_ends: ChapterEnd[]
  taps: CardTap[]
}
export interface SittingsAnswer { sittings: Sitting[] }

export interface DepthHour { hour: number; seconds: number; deep_seconds: number }
export interface DeepBlock {
  seconds: number
  total_seconds: number
  share: number | null
  stretches: number
  deep_stretches: number
  typical_stretch_seconds: number | null
  breaks_per_hour: number | null
  longest: { seconds: number; started_at: string; book_id: number | null; title: string | null } | null
  by_hour: DepthHour[]
}
export interface OneMoreNight { date: string; count: number; until: string }
export interface OneMoreBlock {
  count: number
  nights: number
  reading_nights: number
  usual_lights_out: string | null
  bedtime: string | null
  past_seconds: number
  record: (OneMoreNight & { book_id: number | null; title: string | null }) | null
  by_night: OneMoreNight[]
  top_books: { book_id: number | null; title: string | null; count: number }[]
  stops_at_chapter_end_share: number | null
  taps: { more: number; night: number; stop: number }
}
export interface DepthAnswer { available: boolean; deep: DeepBlock | null; one_more: OneMoreBlock | null }

export interface BookDepthAnswer {
  available: boolean
  deep: { seconds: number; total_seconds: number; share: number | null; breaks_per_hour: number | null; longest: { seconds: number; started_at: string } | null } | null
  one_more: { count: number; nights: number; record: OneMoreNight | null } | null
}
/** A book page's one answer: the book's figures and its newest sittings. */
export interface BookDepthSeed { depth: BookDepthAnswer; sittings: Sitting[] }
