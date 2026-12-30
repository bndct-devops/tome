import { test, expect, type Locator, type Page } from '@playwright/test'
import { seed, login, apiGet, apiToken } from './helpers'
import { mockBookReading, type BookReading } from './depth-fixtures'

// The book page's tabs (Book, Your reading, Highlights): which a book has, what
// each shows, the three figures of the reading, the session rows and their trim,
// and turning the tabs by keyboard and by swipe. The reading itself is mocked.

test.use({ timezoneId: 'Europe/Vienna', locale: 'en-GB' })

const tab = (page: Page, name: string) => page.getByRole('tab', { name })
const pane = (page: Page) => page.locator('[data-pane]')
const facts = (page: Page) => page.locator('[data-reading-facts]')
const unit = (page: Page, id: string) => page.locator(`[data-unit="${id}"]`)
const bars = (page: Page, id: string) => unit(page, id).locator('[data-tip-i]')
const rows = (page: Page) => page.locator('[data-session-row]')
const panels = (row: Locator) => row.locator('[data-sitting-picture]:not([data-compact])')
const tip = (page: Page) => page.getByRole('tooltip').filter({ visible: true })

async function idOf(page: Page, title: string) {
  const { body } = await apiGet<{ id: number; title: string }[]>(page.request, await apiToken(page.request), '/api/books?limit=50')
  return body.find((b) => b.title === title)!.id
}
/** Opens a volume of a series of three with the mocked reading. */
async function open(page: Page, over: Partial<BookReading> = {}, title = 'Long Road 2') {
  const id = await idOf(page, title)
  const state = await mockBookReading(page, id, over)
  await page.goto(`/books/${id}`)
  await expect(page.getByRole('heading', { name: 'Description' })).toBeVisible()
  return { id, state }
}
async function openReading(page: Page, over: Partial<BookReading> = {}) {
  const r = await open(page, over)
  await tab(page, 'Your reading').click()
  await expect(pane(page)).toHaveAttribute('data-pane', 'reading')
  return r
}

test.beforeEach(async ({ page }) => {
  seed('goal-entry')
  await login(page)
})

test.describe('which tabs', () => {
  test('a book nobody read has no tab row; its Reading block stands on the page', async ({ page }) => {
    await open(page, { reading: false })
    await expect(page.getByRole('heading', { name: 'In this series' })).toBeVisible()
    await expect(page.getByRole('tablist', { name: 'About this book' })).toHaveCount(0)
    await expect(page.getByRole('heading', { name: 'Reading', exact: true })).toBeVisible()
    await expect(page.getByText('No reading logged yet.')).toBeVisible()
    await page.getByRole('button', { name: 'Log session' }).click()
    await expect(page.getByLabel('Minutes')).toBeVisible()
    await expect(page.getByRole('button', { name: 'Position history' })).toBeVisible()
    // Someone else has read it.
    await expect(page.getByText('All readers: 4h 0m · 5 reading days · 1 reader')).toBeVisible()
  })

  test('with reading there are two, with highlights three; each shows its own and the rail follows', async ({ page }) => {
    const { id } = await open(page)
    await expect(page.getByRole('tab')).toHaveText(['Book', 'Your reading'])
    await expect(page.getByRole('heading', { name: 'Reading', exact: true })).toHaveCount(0)
    await expect(page.getByText('Details', { exact: true })).toBeVisible()
    await expect(facts(page)).toHaveCount(0)

    await tab(page, 'Your reading').click()
    await expect(unit(page, 'time')).toBeVisible()
    await expect(page.getByRole('heading', { name: 'Description' })).toHaveCount(0)
    await expect(page.getByText('Details', { exact: true })).toHaveCount(0)
    for (const label of ['First read', 'Last read', 'Reading days', 'Sittings', 'Pace', 'A sitting', 'Longest', 'Deep reading', 'Est. remaining', 'Est. finish', 'One more chapter']) {
      await expect(facts(page).getByText(label, { exact: true })).toBeVisible()
    }
    await expect(facts(page).getByText('Read on', { exact: true })).toHaveCount(0) // one device

    await page.unrouteAll()
    await mockBookReading(page, id, { highlights: 2, sources: 2, readers: 2 })
    await page.reload()
    await expect(page.getByRole('tab')).toHaveText(['Book', 'Your reading', /^Highlights 2$/])
    await tab(page, 'Highlights').click()
    await expect(page.getByText('The lamps went out one by one, 2.')).toBeVisible()
    await expect(page.getByText('Details', { exact: true })).toBeVisible()
    await tab(page, 'Your reading').click()
    await expect(facts(page)).toContainText('Read on')
    await expect(facts(page)).toContainText('Kobo Clara2h 30m')
    await expect(facts(page)).toContainText('Web reader30m')
    await expect(pane(page).getByText('All readers: 4h 0m · 5 reading days · 2 readers')).toBeVisible()
  })

  test('the chosen tab holds on the way to the next volume and back', async ({ page }) => {
    await openReading(page)
    await mockBookReading(page, await idOf(page, 'Long Road 3'), { reading: false })
    await page.getByRole('link', { name: 'Next volume' }).click()
    await expect(page.getByRole('heading', { level: 1, name: 'Long Road 3' })).toBeVisible()
    await expect(page.getByRole('heading', { name: 'Description' })).toBeVisible() // it has no reading
    await page.getByRole('link', { name: 'Previous volume' }).click()
    await expect(page.getByRole('heading', { level: 1, name: 'Long Road 2' })).toBeVisible()
    await expect(tab(page, 'Your reading')).toHaveAttribute('aria-selected', 'true')
    await expect(unit(page, 'time')).toBeVisible()
  })

  test('answers that come late move nothing that is already there', async ({ page }) => {
    const id = await idOf(page, 'Long Road 2')
    await mockBookReading(page, id, { highlights: 1 })
    let release = () => {}
    const held = new Promise<void>((r) => { release = r })
    await page.route(new RegExp(`/api/books/${id}/(reading-stats|annotations)\\?`), async (route) => { await held; await route.fallback() })
    await page.goto(`/books/${id}`)
    const heading = page.getByRole('heading', { name: 'Description' })
    await expect(heading).toBeVisible() // the page does not wait for them for ever
    await page.waitForTimeout(400)
    const before = await heading.boundingBox()
    release()
    await expect(page.getByRole('tab')).toHaveText(['Book', 'Your reading', /^Highlights 1$/])
    await page.waitForTimeout(400)
    expect(await heading.boundingBox()).toEqual(before)
  })

  test('Edit goes to the book, where its fields are', async ({ page }) => {
    await openReading(page)
    await page.keyboard.press('e')
    await expect(page.getByRole('textbox', { name: 'Description' })).toBeVisible()
    await expect(page.getByLabel('Publisher')).toBeVisible()
    await expect(tab(page, 'Book')).toHaveAttribute('aria-selected', 'true')
  })
})

test.describe('the reading', () => {
  test('three figures of one form, with their bars and tips', async ({ page }) => {
    await openReading(page)
    await expect(unit(page, 'time')).toContainText('Time reading3h 0m')
    await expect(bars(page, 'time')).toHaveCount(4) // the day between counts as one
    await expect(unit(page, 'time').locator('[data-peak]')).toHaveText('2h 20m')
    await expect(unit(page, 'time')).toContainText('17 Nov')
    await expect(unit(page, 'time')).toContainText('Most on 20 Nov · +20% vs last week')

    await expect(unit(page, 'pages')).toContainText('Pages read240')
    await expect(bars(page, 'pages')).toHaveCount(30)
    await expect(unit(page, 'pages')).toContainText('of 400, 2 stretches read twice')

    // Four hours that hold the most; of the windows that hold it all but the afternoon, the first with reading in it.
    await expect(unit(page, 'hours')).toContainText('Between 22:00 and 02:00')
    await expect(unit(page, 'hours')).toContainText('2h 30m')
    await expect(bars(page, 'hours')).toHaveCount(24)
    await expect(unit(page, 'hours')).toContainText('83 % of the reading time')

    // Tips: the pointer, then the arrow keys.
    // In view first: a scroll puts a tip away.
    await unit(page, 'hours').evaluate((el) => el.scrollIntoView({ block: 'center' }))
    await page.waitForTimeout(200)
    await bars(page, 'time').nth(1).hover()
    await expect(tip(page)).toContainText('Wed')
    await expect(tip(page)).toContainText('no reading')
    await bars(page, 'hours').nth(11).hover()
    await expect(tip(page)).toContainText('23:00 to 00:00')
    await expect(tip(page)).toContainText('1h 0m')
    await page.mouse.move(0, 0)
    await expect(tip(page)).toHaveCount(0)
    await tab(page, 'Your reading').focus()
    await page.keyboard.press('Tab')
    await expect(tip(page)).toContainText('14m')
    await page.keyboard.press('End')
    await expect(tip(page)).toContainText('2h 20m')
    // Escape puts the tip away and stays on the page.
    await page.keyboard.press('Escape')
    await expect(tip(page)).toHaveCount(0)
    await expect(unit(page, 'time')).toBeVisible()
  })

  test('a book without page data shows its progress by day; one per cent is one per cent', async ({ page }) => {
    await openReading(page, { pages: false })
    await expect(unit(page, 'pages')).toHaveCount(0)
    await expect(unit(page, 'progress')).toContainText('Progress60%')
    await expect(bars(page, 'progress')).toHaveCount(3)
    await expect(unit(page, 'progress')).toContainText('where each reading day ended')
    const heights = await unit(page, 'progress').locator('[data-bar]').evaluateAll((els) => els.map((e) => (e as HTMLElement).style.height))
    expect(heights).toEqual(['4%', `${(22 / 60) * 100}%`, '100%'].map((h) => expect.stringMatching(new RegExp(`^${h.slice(0, 4).replace('%', '')}`))))
    await expect(facts(page).getByText('Deep reading', { exact: true })).toHaveCount(0)
    await expect(page.getByRole('button', { name: /^Chapters/ })).toHaveCount(0)
  })

  test("a day's bar opens that day's sessions, and there is a way back to all", async ({ page }) => {
    const { state } = await openReading(page)
    await expect(rows(page)).toHaveCount(0)
    await bars(page, 'time').nth(3).click()
    await expect(page.getByRole('button', { name: /^Sessions/ })).toHaveAttribute('aria-expanded', 'true')
    await expect(rows(page)).toHaveCount(2)
    await expect(pane(page).getByText('Fri 20 Nov', { exact: true })).toBeVisible()
    expect(state.asked).toEqual(['2026-11-20'])
    // A day without reading opens nothing else.
    await bars(page, 'time').nth(1).click()
    await expect(rows(page)).toHaveCount(2)
    await page.getByRole('button', { name: 'Show all sessions' }).click()
    await expect(rows(page)).toHaveCount(4)
    await expect(page.getByRole('button', { name: 'Show all sessions' })).toHaveCount(0)
    // By keyboard: the bar reached with the arrows opens with Enter.
    await unit(page, 'time').getByRole('img').focus()
    await page.keyboard.press('Home')
    await page.keyboard.press('Enter')
    await expect(rows(page)).toHaveCount(1)
    await expect(rows(page)).toContainText('Web reader')
  })

  test('Chapters opens the time per chapter, one fold at a time', async ({ page }) => {
    await openReading(page)
    await page.getByRole('button', { name: /^Sessions/ }).click()
    await expect(rows(page)).toHaveCount(4)
    await page.getByRole('button', { name: 'Chapters (3)' }).click()
    await expect(page.getByText('2h 0m across 3 chapters')).toBeVisible()
    await expect(rows(page)).toHaveCount(0)
    await page.getByRole('button', { name: 'Show details' }).click()
    await expect(page.getByText('Chapter 31', { exact: true })).toBeVisible()
  })

  test('a row with chapter ends opens to its panel, one without has no opener', async ({ page }) => {
    await openReading(page)
    await page.getByRole('button', { name: /^Sessions/ }).click()
    const night = rows(page).nth(0), quiet = rows(page).nth(2), web = rows(page).nth(3)
    const opener = night.getByRole('button', { name: /^Show how this sitting went/ }).filter({ visible: true })
    await expect(opener).toHaveAttribute('aria-expanded', 'false')
    for (const row of [quiet, web]) {
      await expect(row.getByRole('button', { name: /sitting went/ })).toHaveCount(0)
      await expect(row.locator('[data-sitting-picture]')).toHaveCount(0)
    }
    await opener.click()
    const panel = panels(night)
    await expect(panel).toContainText('Before')
    await expect(panel).toContainText('After bedtime 00:30')
    await expect(panel).toContainText('One more chapter5')
    await expect(panel).toContainText('Deep reading1h 40m of 1h 40m')
    await expect(panel).toContainText('Breaks2')
    await expect(panel.locator('.sp-dot')).toHaveCount(12)
  })

  test('the trim takes the place of the opened row, starts at whole minutes and only shortens', async ({ page }) => {
    const { state } = await openReading(page)
    await page.getByRole('button', { name: /^Sessions/ }).click()
    const night = rows(page).nth(0), web = rows(page).nth(3)
    await night.getByRole('button', { name: /^Show how this sitting went/ }).filter({ visible: true }).click()
    await expect(panels(night)).toHaveCount(1)
    await night.getByRole('button', { name: 'Trim session' }).click()
    await expect(night.locator('[data-trim]')).toBeVisible()
    await expect(panels(night)).toHaveCount(0)
    // Cancelled, the picture is back; opened over it, the trim is away.
    await night.getByRole('button', { name: 'Cancel' }).click()
    await expect(night.locator('[data-trim]')).toHaveCount(0)
    await expect(panels(night)).toHaveCount(1)
    await night.getByRole('button', { name: 'Trim session' }).click()
    await expect(panels(night)).toHaveCount(0)
    await night.getByRole('button', { name: /^Show how this sitting went/ }).filter({ visible: true }).click()
    await expect(night.locator('[data-trim]')).toHaveCount(0)
    await expect(panels(night)).toHaveCount(1)

    // 14m 40s starts at 14, not 15, and cannot grow.
    await web.getByRole('button', { name: 'Trim session' }).click()
    const minutes = web.getByRole('textbox', { name: 'New duration in minutes' })
    await expect(minutes).toHaveValue('14')
    await expect(web.getByRole('button', { name: 'One minute more' })).toBeDisabled()
    await minutes.fill('15')
    await expect(web.getByRole('button', { name: 'Trim', exact: true })).toBeDisabled()
    await minutes.fill('14')
    await web.getByRole('button', { name: 'One minute less' }).click()
    await web.getByRole('button', { name: 'One minute less' }).click()
    await expect(minutes).toHaveValue('12')
    await web.getByRole('button', { name: 'One minute more' }).click()
    await web.getByRole('button', { name: 'Trim', exact: true }).click()
    await expect(web.locator('[data-trim]')).toHaveCount(0)
    await expect(web).toContainText('13m')
    expect(state.trims).toEqual([780])
  })

  test('the imported history can be cleared, after a question', async ({ page }) => {
    const { state } = await openReading(page)
    await page.getByRole('button', { name: /^Sessions/ }).click()
    await page.getByRole('button', { name: 'Clear imported history' }).click()
    await expect(page.getByText(/^Remove all of this book's imported KOReader history\?/)).toBeVisible()
    await pane(page).getByRole('button', { name: 'Cancel' }).click()
    await expect(page.getByText(/^Remove all of this book's/)).toHaveCount(0)
    expect(state.cleared).toBe(0)
    await page.getByRole('button', { name: 'Clear imported history' }).click()
    await page.getByRole('button', { name: 'Clear', exact: true }).click()
    // Nothing of the reading is left here, so the page is the book again.
    await expect(page.getByText('No reading logged yet.')).toBeVisible()
    await expect(page.getByRole('heading', { name: 'Description' })).toBeVisible()
    expect(state.cleared).toBe(1)
  })
})

test.describe('turning the tabs', () => {
  test('by keyboard: one stop, arrows, Home and End', async ({ page }) => {
    await open(page, { highlights: 1 })
    const [book, reading, highlights] = [tab(page, 'Book'), tab(page, 'Your reading'), tab(page, 'Highlights')]
    await expect(book).toHaveAttribute('tabindex', '0')
    await expect(reading).toHaveAttribute('tabindex', '-1')
    const panel = page.getByRole('tabpanel')
    await expect(panel).toHaveAccessibleName('Book')
    expect(await book.getAttribute('aria-controls')).toBe(await panel.getAttribute('id'))
    await book.focus()
    await page.keyboard.press('ArrowRight')
    await expect(reading).toBeFocused()
    await expect(reading).toHaveAttribute('aria-selected', 'true')
    await expect(page.getByRole('tabpanel')).toHaveAccessibleName('Your reading')
    await page.keyboard.press('End')
    await expect(highlights).toBeFocused()
    await expect(pane(page)).toHaveAttribute('data-pane', 'highlights')
    await page.keyboard.press('ArrowRight') // round to the first
    await expect(book).toBeFocused()
    await page.keyboard.press('ArrowLeft')
    await expect(highlights).toBeFocused()
    await page.keyboard.press('Home')
    await expect(book).toBeFocused()
    await expect(pane(page)).toHaveAttribute('data-pane', 'book')
  })

  test('with reduced motion nothing slides, rises or counts', async ({ page }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await open(page)
    // What the reading looks like in the first frame it is there.
    await page.evaluate(() => {
      const w = window as unknown as { first?: object }
      new MutationObserver((_, o) => {
        const p = document.querySelector('[data-pane="reading"]')
        if (!p) return
        o.disconnect()
        w.first = {
          pane: getComputedStyle(p).transform,
          bars: [...p.querySelectorAll('[data-bar]')].every((b) => getComputedStyle(b).transform === 'none'),
          text: p.querySelector('[data-unit="time"]')!.textContent,
        }
      }).observe(document.body, { childList: true, subtree: true })
    })
    await tab(page, 'Your reading').click()
    await expect(unit(page, 'time')).toBeVisible()
    const first = await page.evaluate(() => (window as unknown as { first: { pane: string; bars: boolean; text: string } }).first)
    expect(first.pane).toBe('none')
    expect(first.bars).toBe(true)
    expect(first.text).toContain('3h 0m')
  })
})

test.describe('on a phone', () => {
  test.use({ viewport: { width: 360, height: 780 }, hasTouch: true, isMobile: true })

  /** One finger from a point over (dx, dy), as the browser delivers it. */
  async function drag(page: Page, from: { x: number; y: number }, dx: number, dy: number) {
    const cdp = await page.context().newCDPSession(page)
    const touch = (type: 'touchStart' | 'touchMove' | 'touchEnd', k: number) =>
      cdp.send('Input.dispatchTouchEvent', { type, touchPoints: type === 'touchEnd' ? [] : [{ x: from.x + dx * k, y: from.y + dy * k }] })
    await touch('touchStart', 0)
    for (let i = 1; i <= 8; i++) await touch('touchMove', i / 8)
    await touch('touchEnd', 1)
    await cdp.detach()
  }
  /** The middle of something, scrolled to the middle of the window. */
  async function at(target: Locator) {
    await target.evaluate((el) => el.scrollIntoView({ block: 'center' }))
    const b = (await target.boundingBox())!
    return { x: b.x + b.width / 2, y: b.y + b.height / 2 }
  }
  const shows = (page: Page, name: string) => expect(pane(page)).toHaveAttribute('data-pane', name)
  const stays = async (page: Page, name: string) => { await page.waitForTimeout(250); await shows(page, name) }

  test('a sideways swipe turns the tab and stops at the ends', async ({ page }) => {
    await open(page, { highlights: 1 })
    const heading = page.getByRole('heading', { name: 'Description' })
    await drag(page, await at(heading), 130, 0)
    await stays(page, 'book')
    await drag(page, { ...(await at(heading)), x: 250 }, -160, 10)
    await shows(page, 'reading')
    await drag(page, { ...(await at(unit(page, 'time').locator('[data-peak]'))), x: 280 }, -160, 0)
    await shows(page, 'highlights')
    const text = page.getByText('The lamps went out one by one, 1.')
    await drag(page, { ...(await at(text)), x: 280 }, -160, 0)
    await stays(page, 'highlights')
    await drag(page, { ...(await at(text)), x: 60 }, 160, 0)
    await shows(page, 'reading')
  })

  test('not from the series strip, and not on a mostly vertical drag', async ({ page }) => {
    await open(page)
    const strip = page.getByRole('button', { name: 'Long Road 1' })
    expect(await strip.evaluate((el) => { const s = el.closest('.overflow-x-auto')!; return s.scrollWidth > s.clientWidth + 4 })).toBe(true)
    await drag(page, { ...(await at(strip)), x: 280 }, -160, 0)
    await stays(page, 'book')
    await drag(page, { ...(await at(page.getByRole('heading', { name: 'Description' }))), x: 200 }, -90, -200)
    await stays(page, 'book')
  })

  test('a tap on a bar shows its tip, the next one opens its day; the units stack and nothing is wider than the window', async ({ page }) => {
    await openReading(page)
    const boxes = await Promise.all(['time', 'pages', 'hours'].map(async (u) => (await unit(page, u).boundingBox())!))
    expect(boxes[1].y).toBeGreaterThan(boxes[0].y + boxes[0].height)
    expect(boxes[2].y).toBeGreaterThan(boxes[1].y + boxes[1].height)
    expect((await facts(page).boundingBox())!.y).toBeGreaterThan((await page.getByRole('button', { name: /^Sessions/ }).boundingBox())!.y)
    const wide = () => page.evaluate(() => { const m = document.querySelector('main')!; return m.scrollWidth - m.clientWidth })
    expect(await wide()).toBeLessThanOrEqual(0)

    const bar = bars(page, 'time').nth(3)
    await at(bar)
    await bar.tap()
    await expect(tip(page)).toContainText('2h 20m')
    await expect(rows(page)).toHaveCount(0)
    await bar.tap()
    await expect(rows(page)).toHaveCount(2)
    await rows(page).nth(0).getByRole('button', { name: 'Trim session' }).tap()
    await expect(rows(page).nth(0).locator('[data-trim]')).toBeVisible()
    expect(await wide()).toBeLessThanOrEqual(0)
  })
})
