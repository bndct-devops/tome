import { readFileSync } from 'node:fs'
import { test, expect, type Page } from '@playwright/test'
import { seed, login } from './helpers'

// The Yearbook's "One more chapter" page: its place in the story, what it says,
// saving it as an image, and shared copies with and without its block. The
// payload is mocked (it is one self-contained object; tests/test_yearbook.py
// covers how the server builds it), every title is invented.

test.use({ timezoneId: 'Europe/Vienna', locale: 'en-GB' })

const YEAR = 2025
const book = (title: string, color: string) => ({
  title, author: 'Ida Marlow', series: null, index: null, words: 90_000, cover: null, color, finished_on: null, seconds: 7200,
})
const ONE_MORE = {
  count: 936, nights: 159, reading_nights: 317, past_seconds: 108 * 3600,
  record: { date: '2025-06-19', count: 31, until: '04:09', book: 1 },
  books: [{ book: 2, count: 65 }, { book: 1, count: 56 }],
  usual_lights_out: '00:50',
  deep: { share: 0.83, seconds: 996_000, total_seconds: 1_200_000, longest: { seconds: 11_160, date: '2025-03-02', book: 2 } },
}

/** A year with the pages around it: latest night before, days with a book after. */
function payload(oneMore: unknown) {
  return {
    year: YEAR, basis: 'reading', generated_at: '2026-01-02T10:00:00Z',
    range: { from: '2025-01-01', to: '2025-12-31', is_current: false, days: 365 },
    totals: {
      seconds: 1_300_000, pages: 21_000, sittings: 700, real_sittings: 640, days_read: 317, days_total: 365, full_days: 15,
      rest_hours: 1, share_of_year: 0.04, share_basis: 'year', words: 0, books_started: 2, counted_from: null, days_counted: 365,
    },
    daily: [], months: Array(12).fill(100_000), hours: Array(24).fill(50_000), weekdays: Array(7).fill(180_000),
    streak: null, best_day: null, finished: null, eras: null, gaps: null, binges: null,
    night: {
      start_at: '2025-06-19T21:10', end_at: '2025-06-20T04:09', seconds: 24_000, book: 1, books: [1], sittings: 700,
      after_midnight: 159, after_3: 9, after_4: 1,
    },
    ...(oneMore === undefined ? {} : { one_more: oneMore }),
    spans: null, pace: null, comeback: null, projection: null, ratings: null, one_star: null,
    top_books: [{ book: 2, seconds: 400_000 }, { book: 1, seconds: 300_000 }], top_series: null, dna: null,
    books: { 1: book('The Glass Orchard', '#7a4b2e'), 2: book('Harbour of Salt', '#2e5a7a') },
  }
}

const story = (page: Page) => page.locator('.yb-page')
const ids = async (page: Page) => {
  const seen: string[] = []
  for (;;) {
    const id = (await story(page).getAttribute('data-id'))!
    seen.push(id)
    if (id === 'card') return seen
    await page.keyboard.press('ArrowRight')
    await expect(story(page)).not.toHaveAttribute('data-id', id)
  }
}
const size = (file: string) => { const b = readFileSync(file); return [b.readUInt32BE(16), b.readUInt32BE(20)] }

test.describe('signed in', () => {
  let data: ReturnType<typeof payload>
  test.beforeEach(async ({ page }) => {
    seed('reset')
    data = payload(ONE_MORE)
    await page.route(/\/api\/stats\/yearbook\?/, r => r.fulfill({ json: data }))
    await login(page)
  })

  test('sits after the latest night and tells the year', async ({ page }) => {
    await page.goto(`/yearbook/${YEAR}`)
    await expect(story(page)).toHaveAttribute('data-id', 'open')
    expect(await ids(page)).toEqual(['open', 'night', 'onemore', 'days', 'card'])

    await page.goto(`/yearbook/${YEAR}?p=3`)
    await expect(story(page)).toHaveAttribute('data-id', 'onemore')
    await expect(story(page).locator('.kicker')).toHaveText('One more chapter')
    await expect(story(page).locator('.big')).toHaveText('936')
    await expect(story(page)).toContainText('times you reached the end of a chapter after lights-out and kept reading.')
    await expect(story(page)).toContainText('June 19, until 04:09, The Glass Orchard')
    await expect(story(page)).toContainText('108 hours')
    await expect(story(page)).toContainText('on 159 nights')
    await expect(story(page)).toContainText('83% of your reading this year was in unbroken stretches of 20 minutes or more; the longest ran 3 h 6 min.')
    await story(page).locator('.cv').hover()
    await expect(page.locator('.yb-tip.on')).toContainText('The Glass Orchard')
    await page.keyboard.press('ArrowLeft')
    await expect(story(page)).toHaveAttribute('data-id', 'night')
  })

  test('without the block there is no page; without a visible book only the figures', async ({ page }) => {
    data = payload(null)
    await page.goto(`/yearbook/${YEAR}`)
    await expect(story(page)).toHaveAttribute('data-id', 'open')
    expect(await ids(page)).toEqual(['open', 'night', 'days', 'card'])

    data = payload({ ...ONE_MORE, record: null, books: [], deep: { ...ONE_MORE.deep, longest: null } })
    await page.goto(`/yearbook/${YEAR}?p=3`)
    await expect(story(page)).toHaveAttribute('data-id', 'onemore')
    await expect(story(page).locator('.big')).toHaveText('936')
    await expect(story(page).locator('.cv')).toHaveCount(0)
    await expect(story(page).locator('.fact')).toHaveCount(1)
    await expect(story(page)).toContainText('20 minutes or more.')
  })

  test('saves as an image in both shapes and with all pages', async ({ page }) => {
    await page.goto(`/yearbook/${YEAR}?p=3`)
    await expect(story(page)).toHaveAttribute('data-id', 'onemore')
    for (const [shape, w, h] of [['wide', 1920, 1080], ['tall', 1080, 1920]] as const) {
      await page.evaluate(s => localStorage.setItem('tome_yearbook_save', JSON.stringify({ what: 'this', shape: s })), shape)
      await page.reload()
      await expect(story(page)).toHaveAttribute('data-id', 'onemore')
      const [file] = await Promise.all([page.waitForEvent('download'), page.getByRole('button', { name: 'Save image' }).click()])
      expect(file.suggestedFilename()).toBe(`tome-yearbook-${YEAR}-03-onemore-${shape}.png`)
      expect(size(await file.path())).toEqual([w, h])
    }
    await page.evaluate(() => localStorage.setItem('tome_yearbook_save', JSON.stringify({ what: 'all', shape: 'wide' })))
    await page.reload()
    const [zip] = await Promise.all([page.waitForEvent('download'), page.getByRole('button', { name: 'Save all pages' }).click()])
    expect(zip.suggestedFilename()).toBe(`tome-yearbook-${YEAR}-wide.zip`)
    expect(readFileSync(await zip.path()).includes(`tome-yearbook-${YEAR}-03-onemore-wide.png`)).toBe(true)
  })
})

test('a shared copy shows the page, one made before it existed does not', async ({ page }) => {
  let data = payload(ONE_MORE)
  await page.route(/\/api\/share\/yearbooktoken/, r => r.fulfill({
    json: { kind: 'yearbook', year: YEAR, snapshot_at: '2026-01-02T10:00:00Z', expires_at: null, yearbook: data },
  }))
  await page.goto('/share/yearbooktoken')
  await expect(story(page)).toHaveAttribute('data-id', 'open')
  expect(await ids(page)).toEqual(['open', 'night', 'onemore', 'days', 'card'])

  data = payload(undefined)
  await page.goto('/share/yearbooktoken')
  await expect(story(page)).toHaveAttribute('data-id', 'open')
  expect(await ids(page)).toEqual(['open', 'night', 'days', 'card'])
})
