import { test, expect, type Page } from '@playwright/test'
import { seed, login, apiGet, apiToken } from './helpers'
import { boxes, forgetStats, gate, moved } from './stats-helpers'
import { BOOK_DEPTH, NO_PAGES, daySitting, mockBook, mockCalendar, mockDepth, mockSessions, mockSittings, nightSitting } from './depth-fixtures'

// Deep reading and "One more chapter": Stats > Habits, the calendar's day card,
// Stats > Sessions and the book page. The page-turn answers are mocked; the rest
// of each page comes from the seeded server unless a test says otherwise.

test.use({ timezoneId: 'Europe/Vienna', locale: 'en-GB' })

async function twinId(page: Page) {
  const { body } = await apiGet<{ id: number; title: string }[] | { items: { id: number; title: string }[] }>(page.request, await apiToken(page.request), '/api/books?limit=50')
  const list = Array.isArray(body) ? body : body.items
  return list.find((b) => b.title === 'Twin Format Novel')!.id
}
const habits = (page: Page) => page.getByRole('tablist', { name: 'Stats pages' }).getByRole('tab', { name: 'Habits' }).click()
const section = (page: Page, box: string) => page.locator(`[data-box="${box}"]`)

test.describe('with reading in Tome', () => {
  let id = 0
  test.beforeEach(async ({ page }) => {
    seed('stats')
    await login(page)
    id = await twinId(page)
  })

  test('Habits: both sections, their figures, and a range change', async ({ page }) => {
    await mockDepth(page, id)
    await page.goto('/stats')
    await habits(page)
    const more = section(page, 'one-more'), deep = section(page, 'deep')
    await expect(more.getByRole('heading', { name: 'One more chapter' })).toBeVisible()
    await expect(more).toContainText('chapter ends you read past after your usual lights-out, 00:50.')
    await expect(more).toContainText('You stop mid-chapter 82 % of the time.')
    await expect(section(page, 'depth-record').getByRole('link', { name: 'The Glass Orchard' })).toHaveAttribute('href', `/books/${id}`)
    await expect(more.getByText('Chapters per night')).toBeVisible()
    await expect(deep).toContainText('of your reading time was in unbroken stretches of 20 minutes or more.')
    await expect(section(page, 'depth-typical')).toContainText('57m')
    await expect(section(page, 'depth-breaks')).toContainText('1.9')
    await expect(section(page, 'depth-longest')).toContainText('3h 6m')
    await expect(section(page, 'deep-chart').locator('[data-tip-i]')).toHaveCount(24)
    // Between Session length and Pace.
    const y = await boxes(page)
    expect(y['one-more'].y).toBeGreaterThan(y['lengths'].y)
    expect(y['one-more'].y).toBeLessThan(y['pace'].y)

    // Their figures and charts stay level side by side, also in narrow columns.
    for (const w of [1440, 1280, 1240]) {
      await page.setViewportSize({ width: w, height: 900 })
      const b = await boxes(page)
      expect(b['depth-nights'].y).toBe(b['depth-typical'].y)
      expect(b['one-more-chart'].y).toBe(b['deep-chart'].y)
    }

    // A year at this width is a bar a week, and says so.
    await page.getByRole('button', { name: '1y', exact: true }).or(page.getByRole('radio', { name: '1y', exact: true })).first().click()
    await expect(more.getByText('Chapters per week')).toBeVisible()
  })

  test('Habits: setting, changing and clearing the bedtime', async ({ page }) => {
    const server = await mockDepth(page, id)
    await page.goto('/stats')
    await habits(page)
    const line = section(page, 'bedtime')
    await expect(line).toContainText('No bedtime set. With one, your reader asks at chapter ends after it.')
    await line.getByRole('button', { name: 'Set bedtime' }).click()
    await expect(line.getByLabel('Bedtime')).toHaveValue('00:50') // the usual lights-out is the suggestion
    await line.getByLabel('Bedtime').fill('00:30')
    const before = server.asked
    await line.getByRole('button', { name: 'Save' }).click()
    await expect(line).toContainText('Bedtime 00:30. Your reader asks at chapter ends after it.')
    await expect(section(page, 'one-more')).toContainText('after your bedtime, 00:30.')
    // The figures are asked for again.
    await expect.poll(() => server.asked).toBeGreaterThan(before)
    await line.getByRole('button', { name: 'Clear' }).click()
    await expect(line).toContainText('No bedtime set.')
    expect(server.puts).toEqual(['00:30', null])
  })

  test('Habits: a bedtime that cannot be saved stays in the form', async ({ page }) => {
    await mockDepth(page, id)
    await page.route(/\/api\/reading\/bedtime/, (r) => r.fulfill({ status: 500, contentType: 'application/json', body: '{"detail":"no"}' }))
    await page.goto('/stats')
    await habits(page)
    await page.getByRole('button', { name: 'Set bedtime' }).click()
    await section(page, 'bedtime').getByRole('button', { name: 'Save' }).click()
    await expect(page.getByText('Could not save the bedtime')).toBeVisible()
    await expect(section(page, 'bedtime').getByLabel('Bedtime')).toBeVisible()
  })

  test('Habits: without page turns, a sentence and a link in each section', async ({ page }) => {
    await mockDepth(page, id, NO_PAGES)
    await page.goto('/stats')
    await habits(page)
    for (const box of ['one-more', 'deep']) {
      await expect(section(page, box)).toContainText("KOReader's reading history")
      await expect(section(page, box).getByRole('link', { name: 'How it works' })).toHaveAttribute('href', /\/docs\/one-more-chapter/)
    }
    await expect(section(page, 'one-more-chart')).toHaveCount(0)
    await expect(section(page, 'pace')).toBeVisible()
  })

  test('Habits: a server that fails the request leaves both sections out', async ({ page }) => {
    await page.route(/\/api\/stats\/depth\?/, (r) => r.fulfill({ status: 500, contentType: 'application/json', body: '{}' }))
    await page.goto('/stats')
    await habits(page)
    await expect(section(page, 'pace')).toBeVisible()
    await expect(section(page, 'one-more')).toHaveCount(0)
  })

  for (const first of [true, false]) {
    test(`Habits: nothing drawn moves when the answers land (${first ? 'first' : 'later'} visit)`, async ({ page }) => {
      const server = await mockDepth(page, id)
      await page.goto('/stats')
      await habits(page)
      await expect(section(page, 'bedtime')).toBeVisible()
      if (first) await forgetStats(page)
      let release = () => {}
      server.hold = new Promise<void>((r) => { release = r })
      const held = await gate(page, /\/api\/stats(\/habits)?\?/)
      await page.goto('/stats')
      await habits(page)
      await expect(page.locator('[aria-busy="true"]').first()).toBeVisible()
      await page.waitForTimeout(300)
      const skeleton = await boxes(page)
      release()
      held.release()
      await expect(section(page, 'bedtime')).toBeVisible()
      await expect(page.locator('[aria-busy="true"]')).toHaveCount(0)
      await page.waitForTimeout(900)
      expect(moved(skeleton, await boxes(page))).toEqual([])
    })
  }

  test('Book page: how it was read, and a sitting opening to its full picture', async ({ page }) => {
    await mockBook(page, BOOK_DEPTH)
    const urls = await mockSittings(page, [nightSitting('2026-11-20', id, 'Twin Format Novel'), daySitting('2026-11-19', id, 'Twin Format Novel')])
    await page.goto(`/books/${id}`)
    const block = page.locator('[data-book-depth]')
    await expect(block.getByRole('heading', { name: 'How you read it' })).toBeVisible()
    await expect(block).toContainText('Longest stretch')
    await expect(block).toContainText('until 04:09')
    await expect(block.locator('[data-sitting-picture][data-compact]')).toHaveCount(2)
    expect(urls[0]).toContain(`book_id=${id}&limit=5`)
    const row = block.locator('[data-sitting-row]').first()
    await row.getByRole('button').click()
    await expect(row.getByRole('button')).toHaveAttribute('aria-expanded', 'true')
    await expect(row.locator('[data-sitting-picture]:not([data-compact])')).toHaveCount(1)
    await expect(row.locator('[data-sitting-picture][data-compact]')).toHaveCount(0)
  })

  test('Book page: no block for a book without page turns', async ({ page }) => {
    await mockBook(page, { available: false, deep: null, one_more: null })
    const urls = await mockSittings(page, [])
    await page.goto(`/books/${id}`)
    await expect(page.getByRole('heading', { name: 'Reading', exact: true })).toBeVisible()
    await expect(page.locator('[data-book-depth]')).toHaveCount(0)
    expect(urls).toEqual([])
  })
})

test("Calendar: a day's sittings, the more chapters line, and the full picture in the card", async ({ page }) => {
  seed('reset')
  await login(page)
  await mockCalendar(page, 5)
  await page.goto('/calendar?month=2026-11&day=2026-11-20')
  const rows = page.locator('[data-sitting-row]')
  await expect(rows).toHaveCount(2)
  await expect(rows.nth(1)).toContainText('23:10 to 00:58')
  await expect(page.getByText('5 more chapters, until 00:58')).toBeVisible()
  await rows.nth(1).getByRole('button').click()
  await expect(rows.nth(1).locator('[data-sitting-picture]:not([data-compact])')).toHaveCount(1)
  await expect(page.getByRole('dialog')).toHaveCount(0)
  // Another day draws none of it.
  await page.keyboard.press('ArrowRight')
  await expect(page.getByText('No reading this day.')).toBeVisible()
  await expect(rows).toHaveCount(0)
})

test('Calendar: the day still draws when its pictures fail', async ({ page }) => {
  seed('reset')
  await login(page)
  await mockCalendar(page, 5)
  await page.route(/\/api\/stats\/depth\/sittings/, (r) => r.fulfill({ status: 500, contentType: 'application/json', body: '{}' }))
  await page.goto('/calendar?month=2026-11&day=2026-11-20')
  await expect(page.getByText('What you read')).toBeVisible()
  await expect(page.locator('[data-sitting-row]')).toHaveCount(0)
})

test('Sessions: a row with page turns opens to its picture, others stay as they are', async ({ page }) => {
  seed('reset')
  await login(page)
  const urls = await mockSessions(page, 5)
  await page.goto('/stats')
  await page.getByRole('tablist', { name: 'Stats pages' }).getByRole('tab', { name: 'Sessions' }).click()
  const opener = page.getByRole('button', { name: /^Show how this sitting went/ })
  await expect(opener).toHaveCount(2)
  await expect(section(page, 'srow-1').getByRole('button', { name: /sitting went/ })).toHaveCount(0)
  expect(urls).toHaveLength(1)
  await opener.first().click()
  await expect(page.locator('[data-sitting-picture]')).toHaveCount(1)
  // Anywhere on the row that is no link or button closes it again.
  await section(page, 'srow-0').getByText('Imported').click()
  await expect(page.locator('[data-sitting-picture]')).toHaveCount(0)
})
