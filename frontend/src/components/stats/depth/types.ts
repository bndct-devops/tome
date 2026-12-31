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
/** A reading day's sums; `until` is the local wall clock ("HH:MM") its reading ended at. */
export interface DayDepth { one_more: number; until: string | null; deep_seconds: number; seconds: number }
/** `day` comes with a question for one day. */
export interface SittingsAnswer { sittings: Sitting[]; day?: DayDepth | null }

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
export interface RecentNight { date: string; until: string }
export interface OneMoreNight { date: string; count: number; until: string }
export interface OneMoreBlock {
  count: number
  nights: number
  reading_nights: number
  usual_lights_out: string | null
  bedtime: string | null
  /** What the nights of the range were measured against; a bedtime counts from the day it was set. */
  measured?: 'bedtime' | 'usual' | 'mixed' | null
  /** The newest nights and where their reading ended, oldest first, whatever the range. */
  recent_nights?: RecentNight[]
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
