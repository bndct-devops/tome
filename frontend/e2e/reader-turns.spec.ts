import { execFileSync } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { test, expect, type APIRequestContext, type Page } from '@playwright/test'
import { seed, login, apiToken, apiGet } from './helpers'

// The web reader's page turns (POST /api/reading/turns) and its card at a
// chapter end after bedtime, against a real server and real files.

const E2E_DIR = path.dirname(fileURLToPath(import.meta.url))
const PYTHON = process.env.E2E_PYTHON ?? path.resolve(E2E_DIR, '..', '..', '.venv', 'bin', 'python')
const DB = path.join(E2E_DIR, '.data', 'data', 'tome.db')

function python(code: string, ...args: string[]): string {
  return execFileSync(PYTHON, ['-c', code, ...args], { encoding: 'utf8' })
}
function rows<T>(sql: string, id: number): T[] {
  return JSON.parse(python(`
import json, sqlite3, sys
c = sqlite3.connect(sys.argv[1]); c.row_factory = sqlite3.Row
print(json.dumps([dict(r) for r in c.execute(sys.argv[2], (int(sys.argv[3]),))]))`, DB, sql, String(id)))
}
interface Turn { at: number; seconds: number; fraction: number; screen: number; source: string }
const turnsOf = (book: number) => rows<Turn>('SELECT * FROM reader_turns WHERE book_id = ? ORDER BY at', book)
interface Stop { choice: string; chapter: string | null; fraction: number; device: string; at: number }
const stopsOf = (book: number) => rows<Stop>('SELECT * FROM chapter_stops WHERE book_id = ? ORDER BY id', book)

/** Eight chapters of a few pages each, with a short title page in front. */
const EPUB = `
import sys
from ebooklib import epub
b = epub.EpubBook()
b.set_identifier("glass-orchard"); b.set_title("The Glass Orchard"); b.set_language("en"); b.add_author("Mira Holloway")
def doc(name, title, body):
    c = epub.EpubHtml(title=title, file_name=name, lang="en")
    c.content = f"<html><body><h1>{title}</h1>{body}</body></html>"
    b.add_item(c); return c
line = "The lamps along the harbour went out one after another, and nobody on the quay seemed to mind the dark. "
items = [doc("title.xhtml", "Title page", "")]
names = ["The Harbour", "Lamplight", "A Letter from the North", "The Orchard Wall", "Low Tide", "The Second Key", "Snow on the Quay", "Morning"]
for i, n in enumerate(names):
    items.append(doc(f"c{i}.xhtml", n, "".join(f"<p>{line * 6}</p>" for _ in range(22))))
b.toc = tuple(items); b.add_item(epub.EpubNcx()); b.add_item(epub.EpubNav()); b.spine = items
epub.write_epub(sys.argv[1], b)`

const PICTURES = `
import io, sys, zipfile
from PIL import Image
pages = [Image.new("RGB", (600, 900), (230 - 8 * i, 220, 190 + 4 * i)) for i in range(12)]
if sys.argv[1].endswith(".pdf"):
    pages[0].save(sys.argv[1], save_all=True, append_images=pages[1:])
else:
    with zipfile.ZipFile(sys.argv[1], "w") as z:
        for i, p in enumerate(pages):
            f = io.BytesIO(); p.save(f, "JPEG"); z.writestr(f"{i:03d}.jpg", f.getvalue())`

async function addBook(request: APIRequestContext, token: string, code: string, name: string): Promise<number> {
  const file = path.join(tmpdir(), `tome-e2e-${process.pid}-${name}`)
  python(code, file)
  const r = await request.post('/api/books/upload', {
    headers: { Authorization: `Bearer ${token}` },
    multipart: { file: { name, mimeType: 'application/octet-stream', buffer: readFileSync(file) } },
  })
  expect(r.ok(), await r.text()).toBeTruthy()
  return (await r.json()).id
}
async function setBedtime(request: APIRequestContext, token: string, bedtime: string | null) {
  const r = await request.put('/api/reading/bedtime', { headers: { Authorization: `Bearer ${token}` }, data: { bedtime } })
  expect(r.ok()).toBeTruthy()
}
/** Last night at this time: the server refuses times from the future. */
function lastNight(h: number, m: number): Date {
  const d = new Date()
  return new Date(d.getFullYear(), d.getMonth(), d.getDate() - 1, h, m)
}
/** Shifts the page's calendar clock only: Playwright's own clock also fakes the
 *  timers, and a dialog's closing animation then never ends. */
async function clockAt(page: Page, start: Date) {
  await page.addInitScript(shift => {
    const Real = Date
    const w = window as unknown as { forward: (ms: number) => void; Date: unknown }
    let by = shift
    w.forward = ms => { by += ms }
    w.Date = class extends Real {
      constructor(...a: unknown[]) { super(...((a.length ? a : [Real.now() + by]) as [number])) }
      static now() { return Real.now() + by }
    }
  }, start.getTime() - Date.now())
}
const forward = (page: Page, minutes: number) =>
  page.evaluate(ms => (window as unknown as { forward: (ms: number) => void }).forward(ms), minutes * 60_000)
async function openReader(page: Page, id: number) {
  await page.goto(`/reader/${id}`)
  await expect(page.getByRole('button', { name: 'Next page' })).toBeVisible()
  await expect(page.locator('foliate-view')).toBeAttached()
  await expect.poll(() => fraction(page)).not.toBeNull()
  await page.waitForTimeout(500)
}
const fraction = (page: Page) => page.evaluate(() => {
  const v = document.querySelector('foliate-view') as (HTMLElement & { lastLocation?: { fraction?: number } }) | null
  return v?.lastLocation?.fraction ?? null
})
const chapter = (page: Page) => page.evaluate(() => {
  const v = document.querySelector('foliate-view') as (HTMLElement & { lastLocation?: { tocItem?: { label?: string } } }) | null
  return v?.lastLocation?.tocItem?.label ?? null
})
async function next(page: Page) {
  const before = await fraction(page)
  await page.keyboard.press('ArrowRight')
  await expect.poll(() => fraction(page)).not.toBe(before)
  await page.waitForTimeout(250)
}
/** Turns pages until the chapter changes (or a card is up). */
async function toNextChapter(page: Page) {
  const from = await chapter(page)
  for (let i = 0; i < 40 && (await chapter(page)) === from; i++) await next(page)
  expect(await chapter(page)).not.toBe(from)
}

test.describe('page turns of the web reader', () => {
  let token: string
  test.beforeEach(async ({ request, page }) => {
    seed('reset')
    token = await apiToken(request)
    await setBedtime(request, token, null)
    await login(page)
  })

  test('an EPUB sends one turn a page, and the rest when it is left', async ({ page, request }) => {
    const id = await addBook(request, token, EPUB, 'glass-orchard.epub')
    await openReader(page, id)
    await toNextChapter(page) // past the title page
    for (let i = 0; i < 9; i++) { await page.waitForTimeout(2300); await next(page) }
    expect(turnsOf(id)).toHaveLength(0) // not one request a page
    await page.waitForTimeout(2300)
    await next(page) // the tenth
    await expect.poll(() => turnsOf(id).length).toBeGreaterThanOrEqual(10)
    await page.waitForTimeout(2300)
    await page.goto('about:blank')
    await expect.poll(() => turnsOf(id).length).toBeGreaterThanOrEqual(11)

    const turns = turnsOf(id)
    for (const [i, t] of turns.entries()) {
      expect(t.source).toBe('web')
      expect(t.seconds).toBeGreaterThanOrEqual(2)
      expect(t.seconds).toBeLessThanOrEqual(8)
      expect(t.screen).toBeGreaterThan(0.005)
      expect(t.screen).toBeLessThan(0.15)
      if (!i) continue
      const p = turns[i - 1]
      expect(t.at).toBeGreaterThanOrEqual(p.at + p.seconds)
      // A page begins where the one before it ended.
      expect(Math.abs(t.fraction - (p.fraction + p.screen))).toBeLessThan(0.002)
    }
    expect(Math.abs(turns[turns.length - 1].at - Date.now() / 1000)).toBeLessThan(60)
  })

  test('a server that does not answer costs nothing, the turns come later', async ({ page, request }) => {
    const id = await addBook(request, token, EPUB, 'glass-orchard.epub')
    await page.route('**/api/reading/turns', r => r.abort())
    await openReader(page, id)
    await toNextChapter(page)
    for (let i = 0; i < 2; i++) { await page.waitForTimeout(2300); await next(page) }
    // Another tab in front: the reader sends what it has, and gets no answer.
    const shown = (state: string) => page.evaluate(v => {
      Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => v })
      document.dispatchEvent(new Event('visibilitychange'))
    }, state)
    await shown('hidden')
    await page.waitForTimeout(500)
    expect(turnsOf(id)).toHaveLength(0)
    await shown('visible')
    await page.unroute('**/api/reading/turns')
    await page.getByRole('button', { name: 'Back' }).click()
    await expect.poll(() => turnsOf(id).length).toBeGreaterThanOrEqual(2)
  })

  test('preview sends no turns and shows no card', async ({ page, request }) => {
    const id = await addBook(request, token, EPUB, 'glass-orchard.epub')
    await setBedtime(request, token, '22:00')
    await clockAt(page, lastNight(23, 42))
    await openReader(page, id)
    await page.goto(`/reader/${id}?preview=1`)
    await expect(page.locator('foliate-view')).toBeAttached()
    await page.waitForTimeout(2500)
    await toNextChapter(page)
    await toNextChapter(page)
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await page.goto('about:blank')
    await page.waitForTimeout(500)
    expect(turnsOf(id).every(t => t.fraction === 0)).toBeTruthy() // the normal open only
  })

  test('a comic: pages in page mode, screens in webtoon mode', async ({ page, request }) => {
    const id = await addBook(request, token, PICTURES, 'paper-harbour.cbz')
    await page.addInitScript(() => localStorage.setItem('reader_comic_spread', '0'))
    await page.goto(`/reader/${id}`)
    await expect(page.getByAltText('Page 1', { exact: true })).toBeVisible()
    for (let i = 0; i < 3; i++) { await page.waitForTimeout(2300); await page.keyboard.press('ArrowRight') }
    await page.goto('about:blank')
    await expect.poll(() => turnsOf(id).length).toBeGreaterThanOrEqual(3)
    expect(turnsOf(id).slice(0, 3).map(t => Math.round(t.fraction * 12))).toEqual([0, 1, 2])
    expect(turnsOf(id)[0].screen).toBeCloseTo(1 / 12, 5)
    const paged = turnsOf(id).length

    await page.addInitScript(() => localStorage.setItem('reader_comic_mode', 'webtoon'))
    await page.goto(`/reader/${id}`)
    await expect(page.getByAltText('Page 12', { exact: true })).toBeAttached()
    await page.waitForTimeout(800)
    // Nudged along, a tenth of a screen at a time, two and a half screens in all.
    await page.mouse.move(600, 400)
    for (let i = 0; i < 25; i++) { await page.mouse.wheel(0, 67); await page.waitForTimeout(260) }
    await page.goto('about:blank')
    await expect.poll(() => turnsOf(id).length).toBeGreaterThanOrEqual(paged + 2)
    const scrolled = turnsOf(id).slice(paged)
    expect(scrolled.length).toBeLessThanOrEqual(3)
    expect(scrolled[0].fraction).toBe(0)
    expect(scrolled[1].fraction).toBeGreaterThanOrEqual(scrolled[0].screen * 0.99)
    expect(scrolled[1].fraction).toBeLessThan(scrolled[0].screen * 1.4)
  })

  test('a PDF counts screens too', async ({ page, request }) => {
    const id = await addBook(request, token, PICTURES, 'copper-weather.pdf')
    await page.goto(`/reader/${id}`)
    await expect(page.getByText('1 / 12')).toBeVisible()
    await page.waitForTimeout(2500)
    await page.mouse.move(600, 400)
    for (let i = 0; i < 3; i++) { await page.mouse.wheel(0, 680); await page.waitForTimeout(2300) }
    await page.goto('about:blank')
    await expect.poll(() => turnsOf(id).length).toBeGreaterThanOrEqual(3)
    const t = turnsOf(id)
    expect(t[0].fraction).toBe(0)
    expect(t[1].fraction).toBeGreaterThan(0.01)
    expect(t[2].fraction).toBeGreaterThan(t[1].fraction)
  })
})

test.describe('the card at a chapter end after bedtime', () => {
  let token: string, id: number
  test.beforeEach(async ({ request, page }) => {
    seed('reset')
    token = await apiToken(request)
    await login(page)
    id = await addBook(request, token, EPUB, 'glass-orchard.epub')
  })

  test('asks at each chapter end; both answers reach Tome', async ({ page, request }) => {
    await setBedtime(request, token, '22:30')
    await page.goto(`/books/${id}`)
    await clockAt(page, lastNight(23, 42))
    await openReader(page, id)
    await toNextChapter(page) // the title page is no chapter
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await forward(page, 5)

    await toNextChapter(page)
    const card = page.getByRole('dialog')
    await expect(card).toBeVisible()
    await expect(card).toContainText('Chapter done: The Harbour')
    await expect(card).toContainText('5 min this sitting')
    await expect(card).toContainText(/47/)
    await expect(card).not.toContainText('so far tonight')

    // The page behind keeps still.
    const here = await fraction(page)
    await page.keyboard.press('ArrowRight')
    await page.keyboard.press('Space')
    await page.waitForTimeout(600)
    expect(await fraction(page)).toBe(here)
    await expect(card).toBeVisible()
    await card.getByRole('button', { name: 'One more chapter' }).click()
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await expect.poll(() => stopsOf(id).length).toBe(1)

    // Not twice for one chapter end, and not on a jump.
    await page.keyboard.press('ArrowLeft')
    await expect.poll(() => chapter(page)).toBe('The Harbour')
    await page.waitForTimeout(300)
    await toNextChapter(page)
    await page.getByRole('button', { name: 'Table of contents' }).click()
    await page.getByRole('button', { name: 'A Letter from the North' }).click()
    await expect.poll(() => chapter(page)).toBe('A Letter from the North')
    await page.waitForTimeout(400)
    await expect(page.getByRole('dialog')).toHaveCount(0)

    // Escape reads on.
    await toNextChapter(page)
    await expect(card).toContainText('One more chapter: 1 so far tonight')
    await page.waitForTimeout(500)
    await page.keyboard.press('Escape')
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await expect.poll(() => stopsOf(id).length).toBe(2)

    // Enter is good night: position saved, back to the book.
    await toNextChapter(page)
    await expect(card).toContainText('One more chapter: 2 so far tonight')
    const stoppedAt = await fraction(page)
    await page.waitForTimeout(500)
    await page.keyboard.press('Enter')
    await expect(page).toHaveURL(new RegExp(`/books/${id}$`))
    await expect.poll(() => stopsOf(id).length).toBe(3)

    const stops = stopsOf(id)
    expect(stops.map(x => [x.choice, x.chapter, x.device])).toEqual([
      ['more', 'The Harbour', 'web'],
      ['more', 'A Letter from the North', 'web'],
      ['night', 'The Orchard Wall', 'web'],
    ])
    expect(stops[0].fraction).toBeGreaterThan(0.08)
    expect(stops[0].fraction).toBeLessThan(0.18)
    expect(stops[2].fraction).toBeGreaterThan(stops[1].fraction)
    await expect.poll(async () => (await apiGet<{ progress_pct: number }>(request, token, `/api/books/${id}/status`)).body.progress_pct)
      .toBeCloseTo(stoppedAt!, 5)
  })

  test('no card without a bedtime, nor before it', async ({ page, request }) => {
    await setBedtime(request, token, null)
    await clockAt(page, lastNight(23, 42))
    await openReader(page, id)
    for (let i = 0; i < 3; i++) await toNextChapter(page)
    await expect(page.getByRole('dialog')).toHaveCount(0)

    await setBedtime(request, token, '23:55')
    await openReader(page, id)
    await toNextChapter(page)
    await toNextChapter(page)
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await forward(page, 15)
    await toNextChapter(page)
    await expect(page.getByRole('dialog')).toBeVisible()
    expect(stopsOf(id)).toHaveLength(0)
  })
})
