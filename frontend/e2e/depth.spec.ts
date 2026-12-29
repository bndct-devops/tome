import { test, expect, type Page } from '@playwright/test'
import { seed, login, apiGet, apiToken } from './helpers'
import { boxes, forgetStats, gate, moved } from './stats-helpers'
import { BOOK_DEPTH, NO_PAGES, depthAnswer, mockBook, mockCalendar, mockDepth, mockSessions } from './depth-fixtures'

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

  test('Habits: two rows like the others, their figures, and a range change', async ({ page }) => {
    await mockDepth(page, id)
    await page.goto('/stats')
    await habits(page)
    const more = section(page, 'one-more'), deep = section(page, 'deep')
    await expect(more.getByRole('heading', { name: 'One more chapter' })).toBeVisible()
    await expect(section(page, 'one-more-lead')).toHaveText(/^\d+ chapter ends read past after your usual lights-out \(00:50\), on \d+ of 27 nights\.$/)
    await expect(section(page, 'one-more-record').getByRole('link', { name: 'The Glass Orchard' })).toHaveAttribute('href', `/books/${id}`)
    await expect(section(page, 'one-more-past')).toContainText('past the first chapter end of a night')
    await expect(section(page, 'one-more-mid')).toContainText('82 %')
    await expect(section(page, 'one-more-asked')).toHaveCount(0) // the reader never asked
    await expect(more.getByText('Chapters per night')).toBeVisible()
    await expect(section(page, 'deep-lead')).toHaveText(/^\d+ % of your reading was in unbroken stretches of 20 minutes or more: \d+h of \d+h\.$/)
    await expect(section(page, 'deep-typical')).toContainText('57m')
    await expect(section(page, 'deep-breaks')).toContainText('1.9')
    await expect(section(page, 'deep-longest')).toContainText('3h 6m')
    await expect(section(page, 'deep-longest').getByRole('link', { name: 'The Glass Orchard' })).toHaveAttribute('href', `/books/${id}`)
    await expect(section(page, 'deep-chart').locator('[data-tip-i]')).toHaveCount(24)

    // Between Session length and Pace, on the page's two columns.
    const b = await boxes(page)
    expect(b['one-more'].y).toBeGreaterThan(b['lengths'].y)
    expect(b['deep'].y).toBeGreaterThan(b['one-more'].y)
    expect(b['pace'].y).toBeGreaterThan(b['deep'].y)
    for (const row of ['one-more', 'deep']) {
      expect(b[row].x).toBe(b['days'].x)
      expect(b[`${row}-figs`].x).toBe(b['sessions'].x)
    }

    // The hours sit where Last 14 days has them.
    for (const size of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
      await page.setViewportSize(size)
      await page.waitForTimeout(300)
      const ticks = (box: string) => section(page, box).locator('svg > text').evaluateAll((els) =>
        els.filter((el) => /^\d+$/.test(el.textContent ?? '')).map((el) => `${el.textContent}@${Math.round(el.getBoundingClientRect().x)}`))
      const hours = await ticks('deep-chart')
      expect(hours).toHaveLength(5)
      expect(hours).toEqual(await ticks('days-chart'))
    }

    // A year at this width is a bar a week, and says so.
    await page.setViewportSize({ width: 1440, height: 900 })
    await page.getByRole('button', { name: '1y', exact: true }).or(page.getByRole('radio', { name: '1y', exact: true })).first().click()
    await expect(more.getByText('Chapters per week')).toBeVisible()
  })

  test('Habits: what the reader asked, once it has asked', async ({ page }) => {
    const answer = depthAnswer(30, id, '00:30')
    answer.one_more!.taps = { more: 7, night: 12, stop: 1 }
    await mockDepth(page, id, answer)
    await page.goto('/stats')
    await habits(page)
    await expect(section(page, 'one-more-asked')).toContainText('Asked by your reader')
    await expect(section(page, 'one-more-asked')).toContainText('20')
    await expect(section(page, 'one-more-asked')).toContainText('Good night 12, One more chapter 7')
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
    await expect(section(page, 'one-more')).toContainText('after your bedtime (00:30)')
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

  test('Habits: without page turns, one sentence and a link in place of both rows', async ({ page }) => {
    await mockDepth(page, id, NO_PAGES)
    await page.goto('/stats')
    await habits(page)
    const line = section(page, 'no-page-turns')
    await expect(line).toContainText("KOReader's reading history")
    await expect(line.getByRole('link', { name: 'How it works' })).toHaveAttribute('href', /\/docs\/one-more-chapter/)
    await expect(section(page, 'one-more')).toHaveCount(0)
    await expect(section(page, 'deep')).toHaveCount(0)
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

  test('Book page: two more facts, and pictures only in the opened sessions', async ({ page }) => {
    await mockBook(page, BOOK_DEPTH)
    const urls = await mockSessions(page, id)
    await page.goto(`/books/${id}`)
    const fact = (label: string) => page.getByText(label, { exact: true }).locator('xpath=ancestor::div[2]')
    await expect(fact('Deep reading')).toContainText('81 %')
    await expect(fact('One more chapter')).toContainText('56')
    await expect(page.getByRole('heading', { name: 'How you read it' })).toHaveCount(0)
    await expect(page.locator('[data-sitting-picture]')).toHaveCount(0)
    expect(urls).toEqual([])

    await page.getByRole('button', { name: /^Sessions/ }).click()
    const rows = page.locator('[data-session-row]')
    await expect(rows).toHaveCount(3)
    await expect(rows.nth(0).locator('[data-sitting-picture][data-compact]').filter({ visible: true })).toHaveCount(1)
    await expect(rows.nth(1).locator('[data-sitting-picture]')).toHaveCount(0) // the web reader's session
    expect(urls).toHaveLength(1)
    await rows.nth(0).getByRole('button', { name: /^Show how this sitting went/ }).filter({ visible: true }).click()
    await expect(rows.nth(0).locator('[data-sitting-picture]:not([data-compact])')).toHaveCount(1)
    await expect(rows.nth(0).locator('[data-sitting-picture][data-compact]')).toHaveCount(0)
    // Anywhere on the row closes it again.
    await rows.nth(0).getByText('Imported').filter({ visible: true }).click()
    await expect(rows.nth(0).locator('[data-sitting-picture]:not([data-compact])')).toHaveCount(0)
  })

  test('Book page: nothing of it for a book without page turns', async ({ page }) => {
    await mockBook(page, { available: false, deep: null, one_more: null })
    const urls = await mockSessions(page, id)
    await page.goto(`/books/${id}`)
    await expect(page.getByText('Reading days', { exact: true })).toBeVisible()
    await expect(page.getByText('Deep reading', { exact: true })).toHaveCount(0)
    await page.getByRole('button', { name: /^Sessions/ }).click()
    await expect(page.locator('[data-session-row]')).toHaveCount(3)
    await expect(page.locator('[data-sitting-picture]')).toHaveCount(0)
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
  // Said at the top of the card, in view without opening or scrolling anything.
  await expect(page.getByText('5 more chapters, until 00:58')).toBeInViewport()
  await rows.nth(1).getByRole('button').click()
  await expect(rows.nth(1).locator('[data-sitting-picture]:not([data-compact])')).toHaveCount(1)
  await expect(page.getByRole('dialog')).toHaveCount(0)
  // Another day draws none of it.
  await page.keyboard.press('ArrowRight')
  await expect(page.getByText('No reading this day.')).toBeVisible()
  await expect(rows).toHaveCount(0)
})

test('Calendar: a cover that does not load shows the placeholder', async ({ page }) => {
  seed('reset')
  await login(page)
  await mockCalendar(page, 5, true)
  await page.route(/\/api\/books\/5\/cover/, (r) => r.fulfill({ status: 404, body: '' }))
  await page.goto('/calendar?month=2026-11&day=2026-11-20')
  const cover = page.locator('[data-cover-id="5"]').filter({ visible: true }).last()
  await expect(cover.locator('svg')).toBeVisible()
  await expect(cover.locator('img')).toHaveCount(0)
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
