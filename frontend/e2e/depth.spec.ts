import { test, expect, type Locator, type Page } from '@playwright/test'
import { seed, login, apiGet, apiToken } from './helpers'
import { boxes, forgetStats, gate, moved } from './stats-helpers'
import { BOOK_DEPTH, EMPTY_RANGE, NO_PAGES, depthAnswer, mockBook, mockCalendar, mockDepth, mockSessions } from './depth-fixtures'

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

  test('Habits: one row of two sections, their figures, and a range change', async ({ page }) => {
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
    await expect(section(page, 'deep-lead')).toHaveText(/\d+ %\s*of your reading\s*in unbroken stretches of 20 minutes or more: \d+h of \d+h$/)
    await expect(section(page, 'deep-typical')).toContainText('57m')
    await expect(section(page, 'deep-breaks')).toContainText('1.9')

    // One row between Session length and Pace, on the page's two columns, level at both ends.
    const b = await boxes(page)
    expect(b['row-depth'].y).toBeGreaterThan(b['lengths'].y)
    expect(b['pace'].y).toBeGreaterThan(b['row-depth'].y)
    expect(b['one-more'].x).toBe(b['days'].x)
    expect(b['deep'].x).toBe(b['sessions'].x)
    expect(b['deep'].y).toBe(b['one-more'].y)
    const bottom = async (l: Locator) => { const r = (await l.boundingBox())!; return r.y + r.height }
    expect(Math.abs(await bottom(more) - await bottom(deep))).toBeLessThanOrEqual(24)
    // The figures side by side under the chart.
    expect(b['one-more-record'].y).toBeGreaterThan(b['one-more-chart'].y)
    expect(b['one-more-past'].y).toBe(b['one-more-record'].y)
    expect(b['one-more-mid'].y).toBe(b['one-more-record'].y)

    // On a phone the sections stack.
    await page.setViewportSize({ width: 390, height: 844 })
    await expect(section(page, 'row-depth')).toHaveCount(0)
    const ph = await boxes(page)
    expect(ph['deep'].x).toBe(ph['one-more'].x)
    expect(ph['deep'].y).toBeGreaterThan(ph['one-more-mid'].y)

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
    // Four figures still fit their strip.
    const over = await section(page, 'one-more-figs').locator('[data-box]').evaluateAll((els) => els.filter((el) => el.scrollWidth > el.clientWidth).map((el) => el.getAttribute('data-box')))
    expect(over).toEqual([])
  })

  test('Habits: page turns, but none in this range', async ({ page }) => {
    await mockDepth(page, id, EMPTY_RANGE)
    await page.goto('/stats')
    await habits(page)
    await expect(section(page, 'deep-lead')).toHaveText('No reading with page turns in this range.')
    await expect(section(page, 'one-more-lead')).toBeVisible()
  })

  test('Habits: the bedtime is set on its track, changed and switched off', async ({ page }) => {
    const server = await mockDepth(page, id)
    await page.goto('/stats')
    await habits(page)
    const line = section(page, 'bedtime'), toggle = line.getByRole('switch', { name: 'Bedtime' }), track = line.getByRole('slider', { name: 'Bedtime' })
    await expect(toggle).toHaveAttribute('aria-checked', 'false')
    await expect(section(page, 'bedtime-hint')).toHaveText('With a bedtime, your reader asks at chapter ends after it.')
    await expect(section(page, 'bedtime-value')).toContainText('Off')
    // Twelve newest nights are marked on the track.
    await expect(section(page, 'bedtime-track').locator('[data-tip]')).toHaveCount(12)
    // A mark says which night it is. In view first: a scroll puts a tip away.
    await section(page, 'bedtime-track').evaluate((el) => el.scrollIntoView({ block: 'center' }))
    await page.waitForTimeout(200)
    await section(page, 'bedtime-track').locator('[data-tip]').last().hover({ force: true })
    await expect(page.getByRole('tooltip')).toContainText('Read until 01:40')
    await expect(page.getByRole('tooltip')).toContainText('12 May 2026')
    await page.mouse.move(0, 0)
    const width = (await section(page, 'bedtime-track').boundingBox())!.width

    // Switching it on starts at the usual lights-out, on the quarter hour.
    const before = server.asked
    await toggle.click()
    await expect(toggle).toHaveAttribute('aria-checked', 'true')
    await expect(section(page, 'bedtime-value')).toContainText('00:45')
    await expect(section(page, 'bedtime-hint')).toHaveText('2 of your last 12 nights ran later')
    await expect.poll(() => server.puts).toEqual(['00:45'])
    // The figures are asked for again, and the track did not change its width.
    await expect.poll(() => server.asked).toBeGreaterThan(before)
    expect((await section(page, 'bedtime-track').boundingBox())!.width).toBe(width)
    // A bedtime counts from today: the nights on the page were measured against the usual lights-out.
    await expect(section(page, 'one-more-lead')).toContainText('after your usual lights-out (00:50)')

    // The track sets the time; with the keyboard a quarter hour a step.
    await track.fill('210')
    await expect(section(page, 'bedtime-value')).toContainText('23:30')
    await expect(section(page, 'bedtime-hint')).toHaveText('5 of your last 12 nights ran later')
    await expect.poll(() => server.puts).toEqual(['00:45', '23:30'])
    await track.press('ArrowLeft')
    await expect(section(page, 'bedtime-value')).toContainText('23:15')
    await expect.poll(() => server.puts).toEqual(['00:45', '23:30', '23:15'])

    await toggle.click()
    await expect(toggle).toHaveAttribute('aria-checked', 'false')
    await expect(section(page, 'bedtime-value')).toContainText('Off')
    await expect(section(page, 'bedtime-hint')).toHaveText('With a bedtime, your reader asks at chapter ends after it.')
    await expect.poll(() => server.puts).toEqual(['00:45', '23:30', '23:15', null])
  })

  test('Habits: the sentence names the time the nights were measured against', async ({ page }) => {
    const lead = section(page, 'one-more-lead')
    // Every night after the bedtime was set.
    await mockDepth(page, id, depthAnswer(30, id, '23:30', 'bedtime'))
    await page.goto('/stats')
    await habits(page)
    await expect(lead).toHaveText(/^\d+ chapter ends read past after your bedtime \(23:30\), on \d+ of 27 nights\.$/)
    // Nights from before the bedtime and after it: neither time is named.
    await page.unroute(/\/api\/stats\/depth\?/)
    await mockDepth(page, id, depthAnswer(30, id, '23:30', 'mixed'))
    await page.reload()
    await habits(page)
    await expect(lead).toHaveText(/^\d+ chapter ends read past after lights-out, on \d+ of 27 nights\.$/)
    await expect(section(page, 'bedtime-value')).toContainText('23:30')
  })

  test('Habits: a bedtime that cannot be saved goes back to what it was', async ({ page }) => {
    await mockDepth(page, id)
    await page.route(/\/api\/reading\/bedtime/, (r) => r.fulfill({ status: 500, contentType: 'application/json', body: '{"detail":"no"}' }))
    await page.goto('/stats')
    await habits(page)
    const toggle = section(page, 'bedtime').getByRole('switch', { name: 'Bedtime' })
    await toggle.click()
    await expect(page.getByText('Could not save the bedtime')).toBeVisible()
    await expect(toggle).toHaveAttribute('aria-checked', 'false')
    await expect(section(page, 'bedtime-value')).toContainText('Off')
  })

  test('Habits: without page turns, one sentence and a link in place of both sections', async ({ page }) => {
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

  for (const [visit, first, asked] of [['first visit', true, false], ['later visit', false, false], ['later visit, four figures', false, true]] as const) {
    test(`Habits: nothing drawn moves when the answers land (${visit})`, async ({ page }) => {
      const answer = depthAnswer(30, id)
      if (asked) answer.one_more!.taps = { more: 7, night: 12, stop: 1 }
      const server = await mockDepth(page, id, answer)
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
    await page.getByRole('tab', { name: 'Your reading' }).click()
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
    await page.getByRole('tab', { name: 'Your reading' }).click()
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

test('Calendar: the selection outline follows the rounded frame in a corner cell', async ({ page }) => {
  seed('reset')
  await login(page)
  await mockCalendar(page, 5)
  // What the outline's corners are, and which corner of the grid its cell is in.
  const sel = page.locator('button[aria-pressed="true"] > [data-glide]')
  // Radii in whole pixels: while the outline glides the browser reports them as
  // percentages of the cell ("17.6% 13.5%" for 13px), afterwards in pixels.
  const outline = () => sel.evaluate((el) => {
    const cell = el.closest('button')!, cells = [...cell.parentElement!.children], at = cells.indexOf(cell), cs = getComputedStyle(el)
    const px = (v: string) => { const x = v.split(' ')[0]; return Math.round(x.endsWith('%') ? (parseFloat(x) / 100) * (el as HTMLElement).offsetWidth : parseFloat(x)) }
    // The radius the frame clips its cells at: its own radius less its border.
    const frame = getComputedStyle(cell.parentElement!), inner = Math.round(parseFloat(frame.borderTopLeftRadius) - parseFloat(frame.borderTopWidth))
    return { at, n: cells.length, inner, radii: [cs.borderTopLeftRadius, cs.borderTopRightRadius, cs.borderBottomRightRadius, cs.borderBottomLeftRadius].map(px) }
  })
  // The first week of November 2026 ends on the 1st or starts with it, whatever the week start: a top corner.
  await page.goto('/calendar?month=2026-11&day=2026-11-01')
  await expect(page.getByRole('button', { name: /^1 Nov/ })).toHaveAttribute('aria-pressed', 'true')
  const corner = await outline()
  expect([0, 6]).toContain(corner.at)
  expect(corner.inner).toBeGreaterThan(4)
  expect(corner.radii).toEqual(corner.at === 0 ? [corner.inner, 0, 0, 0] : [0, corner.inner, 0, 0])
  // A day in the middle keeps square corners.
  await page.getByRole('button', { name: /^11 Nov/ }).click()
  await expect(page.getByRole('button', { name: /^11 Nov/ })).toHaveAttribute('aria-pressed', 'true')
  await expect.poll(async () => (await outline()).radii).toEqual([0, 0, 0, 0])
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
