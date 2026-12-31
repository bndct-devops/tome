import { test, expect, type Page } from '@playwright/test'
import { seed, login, apiToken, apiGet } from './helpers'

// #374: the page of a book without a file names the library book it probably
// is and moves the reading there; with no or several likely books the reader
// picks one (components/MoveReadingDialog.tsx).

type Row = { id: number; title: string }
let ids: Record<string, number>

test.beforeEach(async ({ page, request }) => {
  seed('no-file')
  const token = await apiToken(request)
  const { body } = await apiGet<Row[]>(request, token, '/api/books?limit=50&include_no_file=true')
  ids = Object.fromEntries(body.map(b => [b.title, b.id]))
  await login(page)
})

const ENTRY = 'Harbour Lights, Volume 3: Tidewater'
const REAL = 'Harbour Lights (Serial), Volume 3: Tidewater'
const dialog = (page: Page) => page.getByRole('dialog')

test('the suggested book takes the reading, and the entry is gone', async ({ page, request }) => {
  await page.goto(`/books/${ids[ENTRY]}`)
  await expect(page.getByText(`Looks like ${REAL} in your library.`)).toBeVisible()
  await expect(page.getByRole('button', { name: 'Choose another book' })).toBeVisible()

  await page.getByRole('button', { name: 'Move my reading there' }).click()
  await expect(dialog(page)).toContainText('Sessions, progress, highlights and rating move to that book. This entry is removed.')
  await expect(dialog(page)).toContainText(REAL)

  // Escape leaves everything as it was, on this page.
  await page.keyboard.press('Escape')
  await expect(dialog(page)).toHaveCount(0)
  await expect(page).toHaveURL(new RegExp(`/books/${ids[ENTRY]}$`))

  await page.getByRole('button', { name: 'Move my reading there' }).click()
  await dialog(page).getByRole('button', { name: 'Move my reading' }).click()
  await page.waitForURL(new RegExp(`/books/${ids[REAL]}$`))
  await expect(page.getByText(`Reading moved to ${REAL}`)).toBeVisible()
  await expect(page.getByRole('heading', { name: REAL })).toBeVisible()

  const token = await apiToken(request)
  expect((await apiGet(request, token, `/api/books/${ids[ENTRY]}`)).status).toBe(404)
  const { body: status } = await apiGet<{ rating: number; status: string }>(request, token, `/api/books/${ids[REAL]}/status`)
  expect(status).toMatchObject({ rating: 4, status: 'reading' })
  const { body: stats } = await apiGet<{ own: { sessions: number } }>(request, token, `/api/books/${ids[REAL]}/reading-stats`)
  expect(stats.own.sessions).toBe(2)
})

test('several likely books are listed, and one is picked with the keyboard', async ({ page }) => {
  await page.goto(`/books/${ids['Copper Weather']}`)
  await expect(page.getByText('Tome has no file for this book.')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Move my reading there' })).toHaveCount(0)
  await page.getByRole('button', { name: 'Choose a book' }).click()

  await expect(dialog(page).getByText('Likely in your library')).toBeVisible()
  await expect(dialog(page).getByRole('button', { name: /^Copper Weather/ })).toHaveCount(2)
  await expect(dialog(page).getByLabel('Search your library')).toBeFocused()
  await page.keyboard.press('ArrowDown')
  await page.keyboard.press('ArrowDown')
  await expect(dialog(page).getByRole('button', { name: /^Copper Weather/ }).nth(1)).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(dialog(page)).toContainText('This entry is removed.')
  await dialog(page).getByRole('button', { name: 'Back' }).click()
  await expect(dialog(page).getByText('Likely in your library')).toBeVisible()
})

test('without a likely book the library is searched; a refusal keeps the dialog', async ({ page }) => {
  await page.goto(`/books/${ids['Moss Road']}`)
  await page.getByRole('button', { name: 'Choose a book' }).click()
  await dialog(page).getByLabel('Search your library').fill('no such book')
  await expect(dialog(page).getByText('No book in your library matches.')).toBeVisible()
  // A book without a file is never offered.
  await dialog(page).getByLabel('Search your library').fill('Harbour Lights')
  await expect(dialog(page).getByRole('button', { name: /^Harbour Lights/ })).toHaveCount(1)
  await dialog(page).getByLabel('Search your library').fill('Ferry')
  await dialog(page).getByRole('button', { name: /The Glass Ferry/ }).click()

  await page.route('**/move-reading', r => r.fulfill({ status: 409, json: { detail: 'Nothing was moved.' } }), { times: 1 })
  await dialog(page).getByRole('button', { name: 'Move my reading' }).click()
  await expect(page.getByText('Nothing was moved.')).toBeVisible()
  await expect(dialog(page)).toBeVisible()

  await dialog(page).getByRole('button', { name: 'Move my reading' }).click()
  await page.waitForURL(new RegExp(`/books/${ids['The Glass Ferry']}$`))
})

test('the page works at phone width', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto(`/books/${ids[ENTRY]}`)
  const move = page.getByRole('button', { name: 'Move my reading there' })
  await expect(move).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  await move.click()
  await expect(dialog(page).getByRole('button', { name: 'Move my reading' })).toBeInViewport()
})

// A series whose volumes all carry its name as their title: only the number tells them apart.
test('volumes of one title are told apart by their number', async ({ page }) => {
  await page.goto(`/books/${ids['Lantern Row, Volume Ten']}`)
  await expect(page.getByText('Looks like Lantern Row, Vol. 10 in your library.')).toBeVisible()
  await page.getByRole('button', { name: 'Move my reading there' }).click()
  await expect(dialog(page)).toHaveAccessibleName('Move your reading to this book?')
  await expect(dialog(page)).toContainText('Lantern Row · Vol. 10')
  await dialog(page).getByRole('button', { name: 'Cancel' }).click()

  await page.goto(`/books/${ids['Lantern Row (Web)']}`)
  await expect(page.getByRole('button', { name: 'Move my reading there' })).toHaveCount(0)
  await page.getByRole('button', { name: 'Choose a book' }).click()
  await expect(dialog(page)).toHaveAccessibleName('Which book in your library is it?')
  const rows = dialog(page).getByRole('button', { name: /^Lantern Row/ })
  await expect(rows).toHaveCount(10)
  for (let n = 1; n <= 10; n++) await expect(rows.nth(n - 1)).toContainText(new RegExp(`Vol\\. ${n}$`))
  await expect(dialog(page).getByText('More match. Search to find the right one.')).toBeVisible()
  await dialog(page).getByLabel('Search your library').fill('Lantern')
  await expect(rows).toHaveCount(12)
  await expect(dialog(page).getByText('More match. Search to find the right one.')).toHaveCount(0)
})

async function pickFerry(page: Page) {
  await page.goto(`/books/${ids['Moss Road']}`)
  await page.getByRole('button', { name: 'Choose a book' }).click()
  await dialog(page).getByLabel('Search your library').fill('Ferry')
  await dialog(page).getByRole('button', { name: /The Glass Ferry/ }).click()
}

test('a book that has a rating says it keeps it, and moving does not wait for that', async ({ page }) => {
  const keeps = dialog(page).getByText('That book keeps the rating you gave it.')
  await page.goto(`/books/${ids[ENTRY]}`)
  const asked = page.waitForResponse(r => r.url().endsWith(`/books/${ids[REAL]}/status`))
  await page.getByRole('button', { name: 'Move my reading there' }).click()
  await asked
  await expect(dialog(page)).toContainText('This entry is removed.')
  await expect(keeps).toHaveCount(0)      // that one has none

  await pickFerry(page)
  await expect(keeps).toBeVisible()

  await page.route(`**/books/${ids['The Glass Ferry']}/status`, () => { /* never answered */ })
  await pickFerry(page)
  await expect(keeps).toHaveCount(0)
  await dialog(page).getByRole('button', { name: 'Move my reading' }).click()
  await page.waitForURL(new RegExp(`/books/${ids['The Glass Ferry']}$`))
})

test('a failed search is asked again', async ({ page }) => {
  await page.goto(`/books/${ids['Moss Road']}`)
  await page.getByRole('button', { name: 'Choose a book' }).click()
  await page.route('**/api/books?q=*', r => r.fulfill({ status: 500, json: { detail: 'no' } }), { times: 1 })
  await dialog(page).getByLabel('Search your library').fill('Ferry')
  await expect(dialog(page).getByText('The search did not work.')).toBeVisible()
  await dialog(page).getByRole('button', { name: 'Try again' }).click()
  await expect(dialog(page).getByRole('button', { name: /The Glass Ferry/ })).toBeVisible()
  await expect(dialog(page).getByText('The search did not work.')).toHaveCount(0)
  await expect(dialog(page).getByLabel('Search your library')).toBeFocused()
})

test('whoever left the page while the reading moved is not pulled away', async ({ page }) => {
  await page.goto('/calendar')
  await page.goto(`/books/${ids[ENTRY]}`)
  let answer = () => {}
  const held = new Promise<void>(done => { answer = done })
  await page.route('**/move-reading', async r => { await held; await r.continue() })
  await page.getByRole('button', { name: 'Move my reading there' }).click()
  await dialog(page).getByRole('button', { name: 'Move my reading' }).click()
  // Another page of the app, without a reload: the request lives on.
  await page.evaluate(() => { history.pushState({}, '', '/highlights'); dispatchEvent(new PopStateEvent('popstate')) })
  await expect(page.getByRole('heading', { name: 'Highlights' })).toBeVisible()
  const moved = page.waitForResponse('**/move-reading')
  answer()
  expect((await moved).status()).toBe(200)
  await page.waitForTimeout(500)
  await expect(page).toHaveURL(/\/highlights$/)
  await expect(page.getByText(/Reading moved to/)).toHaveCount(0)
})

test('an entry that is gone already leads to All books', async ({ page, request }) => {
  await page.goto(`/books/${ids[ENTRY]}`)
  await page.getByRole('button', { name: 'Move my reading there' }).click()
  // The first request went through and its answer was lost.
  const token = await apiToken(request)
  const first = await request.post(`/api/books/${ids[ENTRY]}/move-reading`, {
    headers: { Authorization: `Bearer ${token}` }, data: { target_book_id: ids[REAL] },
  })
  expect(first.status()).toBe(200)
  await dialog(page).getByRole('button', { name: 'Move my reading' }).click()
  await expect(page.getByText('This entry is gone. Its reading may already have been moved.')).toBeVisible()
  await expect(page).toHaveURL(/\/\?tab=books$/)
  await expect(dialog(page)).toHaveCount(0)
})

test('a library book that is gone leaves the entry and the dialog', async ({ page, request }) => {
  await pickFerry(page)
  const token = await apiToken(request)
  await request.delete(`/api/books/${ids['The Glass Ferry']}`, { headers: { Authorization: `Bearer ${token}` } })
  await dialog(page).getByRole('button', { name: 'Move my reading' }).click()
  await expect(page.getByText('That book is not in your library')).toBeVisible()
  await expect(dialog(page)).toBeVisible()
  await expect(page).toHaveURL(new RegExp(`/books/${ids['Moss Road']}$`))
})

test('an edited entry is matched again', async ({ page }) => {
  await page.goto(`/books/${ids['Lantern Row, Volume Ten']}`)
  await expect(page.getByText('Looks like Lantern Row, Vol. 10 in your library.')).toBeVisible()
  await page.getByRole('button', { name: 'Edit', exact: true }).click()
  await page.getByLabel('Title', { exact: true }).fill('Lantern Row, Volume Four')
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByText('Looks like Lantern Row, Vol. 4 in your library.')).toBeVisible()
  await page.getByRole('button', { name: 'Move my reading there' }).click()
  await expect(dialog(page)).toContainText('Lantern Row · Vol. 4')
})

test('a number in the title is not taken for the volume', async ({ page }) => {
  await page.goto(`/books/${ids['Unit No. 8, Vol. 8']}`)
  await expect(page.getByText('Looks like Unit No. 8, Vol. 8 in your library.')).toBeVisible()
})

async function retitle(page: Page, title: string) {
  await page.getByRole('button', { name: 'Edit', exact: true }).click()
  await page.getByLabel('Title', { exact: true }).fill(title)
  await page.getByRole('button', { name: 'Save', exact: true }).click()
}

test('an edit is saved without waiting for the new match', async ({ page }) => {
  await page.goto(`/books/${ids['Lantern Row, Volume Ten']}`)
  await expect(page.getByText('Looks like Lantern Row, Vol. 10 in your library.')).toBeVisible()
  let answer = () => {}
  const held = new Promise<void>(done => { answer = done })
  await page.route('**/library-match', async r => { await held; await r.continue() })
  await retitle(page, 'Lantern Row, Volume Four')
  await expect(page.getByText('Metadata saved')).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Lantern Row, Volume Four' })).toBeVisible()
  await expect(page.getByText('Looks like Lantern Row, Vol. 10 in your library.')).toBeVisible()
  answer()
  await expect(page.getByText('Looks like Lantern Row, Vol. 4 in your library.')).toBeVisible()
})

test('a match that cannot be asked again leaves the one on the page', async ({ page }) => {
  await page.goto(`/books/${ids[ENTRY]}`)
  await expect(page.getByText(`Looks like ${REAL} in your library.`)).toBeVisible()
  await page.route('**/library-match', r => r.fulfill({ status: 500, json: { detail: 'no' } }))
  const failed = page.waitForResponse('**/library-match')
  await retitle(page, 'Harbour Lights, Vol. 3: Tidewater')
  expect((await failed).status()).toBe(500)
  await expect(page.getByRole('heading', { name: 'Harbour Lights, Vol. 3: Tidewater' })).toBeVisible()
  await expect(page.getByText(`Looks like ${REAL} in your library.`)).toBeVisible()
  await expect(page.getByRole('button', { name: 'Move my reading there' })).toBeVisible()
})
