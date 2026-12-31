/** Sends page turns to Tome in batches, away from the page turn itself. What
 *  Tome has not confirmed stays in memory and in this tab's storage and goes
 *  with the next batch; Tome drops repeats, so sending twice is harmless. */
import type { Turn } from './readerTurns.ts'

export const BATCH_TURNS = 10
export const BATCH_MS = 60_000
/** One request: well inside the 64 KB a closing page may still send. */
export const REQUEST_TURNS = 300
const QUEUE_MAX = 2000

/** `refused`: Tome will never take this batch (book gone, no such route). */
export type PostResult = 'ok' | 'refused' | 'failed'
export interface SenderDeps {
  post: (bookId: number, turns: Turn[], keepalive: boolean) => Promise<PostResult>
  storage: Pick<Storage, 'getItem' | 'setItem' | 'removeItem'> | null
  /** One key per account: turns never go out under another sign-in. */
  storageKey: string
}
interface Queued { book: number; turn: Turn }

export class TurnSender {
  private readonly deps: SenderDeps
  private queue: Queued[]
  private fresh = 0
  private busy = false
  private timer: ReturnType<typeof setTimeout> | null = null

  constructor(deps: SenderDeps) {
    this.deps = deps
    this.queue = this.load()
    if (this.queue.length) this.arm()
  }

  get waiting(): number { return this.queue.length }

  add(book: number, turn: Turn): void {
    this.queue.push({ book, turn })
    if (this.queue.length > QUEUE_MAX) this.queue.splice(0, this.queue.length - QUEUE_MAX)
    this.save()
    this.arm()
    if (++this.fresh >= BATCH_TURNS) void this.flush()
  }

  /** `closing`: the page may be gone in a moment, so everything goes out at
   *  once, also what a running request already carries. */
  async flush(closing = false): Promise<void> {
    if (!this.queue.length || (this.busy && !closing)) return
    this.fresh = 0
    if (closing) {
      await Promise.all(this.batches().map(b => this.send(b, true)))
      return
    }
    this.busy = true
    try {
      for (const batch of this.batches()) if (!(await this.send(batch, false))) break
    } finally {
      this.busy = false
      if (this.queue.length) this.arm()
    }
  }

  stop(): void {
    if (this.timer) clearTimeout(this.timer)
    this.timer = null
  }

  private async send(batch: Queued[], keepalive: boolean): Promise<boolean> {
    let result: PostResult = 'failed'
    try { result = await this.deps.post(batch[0].book, batch.map(q => q.turn), keepalive) } catch { /* kept */ }
    if (result === 'failed') return false
    const done = new Set(batch)
    this.queue = this.queue.filter(q => !done.has(q))
    this.save()
    return true
  }

  private batches(): Queued[][] {
    const byBook = new Map<number, Queued[]>()
    for (const q of this.queue) {
      const list = byBook.get(q.book)
      if (list) list.push(q)
      else byBook.set(q.book, [q])
    }
    const out: Queued[][] = []
    for (const list of byBook.values()) {
      for (let i = 0; i < list.length; i += REQUEST_TURNS) out.push(list.slice(i, i + REQUEST_TURNS))
    }
    return out
  }

  private arm(): void {
    if (this.timer) return
    this.timer = setTimeout(() => { this.timer = null; void this.flush() }, BATCH_MS)
  }

  private load(): Queued[] {
    try {
      const list: unknown = JSON.parse(this.deps.storage?.getItem(this.deps.storageKey) ?? '[]')
      return Array.isArray(list) ? list.filter((q): q is Queued => typeof q?.book === 'number' && typeof q?.turn?.at === 'number') : []
    } catch { return [] }
  }

  private save(): void {
    try {
      if (this.queue.length) this.deps.storage?.setItem(this.deps.storageKey, JSON.stringify(this.queue))
      else this.deps.storage?.removeItem(this.deps.storageKey)
    } catch { /* storage full or off: memory still has them */ }
  }
}
