import { test, expect, type Page } from '@playwright/test'
import { seed, login, MEMBER } from './helpers'

// #365: a StoryGraph export has one row per edition, so a book logged as
// hardcover and again as ebook is two rows for what is one book in Tome.
// Applying such an import ended in a server error, and the page said nothing.
// The header is StoryGraph's real one; the books are invented.

const HEADER =
  'Title,Authors,Contributors,ISBN/UID,Format,Read Status,Date Added,Last Date Read,' +
  'Dates Read,Read Count,Moods,Pace,Character- or Plot-Driven?,' +
  'Strong Character Development?,Loveable Characters?,Diverse Characters?,' +
  'Flawed Characters?,Star Rating,Review,Content Warnings,' +
  'Content Warning Description,Tags,Owned?'

function row(title: string, uid: string, status: string, last = '', rating = '') {
  return `${title},Ada Quill,"",${uid},digital,${status},2024/01/01,${last},${last},1,"",,,,,,,${rating},,"",,"",No`
}

const EXPORT = [
  HEADER,
  row('The Hollow Lantern', '9781111111116', 'read'),
  row('Ember Road 1', 'B0BSMDGBYJ', 'read', '2024/03/01'),
  // Volume 2 is not in the library and must not be filed on volume 1.
  row('Ember Road 2', 'B0BVNHVYPJ', 'read', '2024/04/01'),
  row('The Hollow Lantern', '9782222222223', 'read', '2025/02/01', '4.5'),
  row('Left on the Shelf', '', 'to-read'),
  row('Put Down Early', '', 'did-not-finish'),
].join('\n') + '\n'

async function upload(page: Page) {
  await page.goto('/settings/import')
  await page.setInputFiles('input[type="file"][accept*="csv"]', {
    name: 'storygraph.csv', mimeType: 'text/csv', buffer: Buffer.from(EXPORT),
  })
  await expect(page.getByText(/Recognized a/)).toBeVisible()
}

test('an export with two editions of one book shows one line and applies', async ({ page }) => {
  seed('reading-import')
  await login(page, MEMBER)
  await upload(page)

  await expect(page.getByText(
    '2 matched, 1 not in your library, 2 rows skipped (not read or currently reading).',
  )).toBeVisible()
  // One line for the book, carrying both editions' data.
  await expect(page.getByText('The Hollow Lantern', { exact: true })).toHaveCount(1)
  await expect(page.getByText(/4\.5 stars · finished 2025-02-01 .* 2 entries in the export/)).toBeVisible()
  await expect(page.getByText('Ember Road 1', { exact: true })).toHaveCount(1)
  await page.getByText('Not in your library (1)').click()
  await expect(page.getByText('Ember Road 2, Ada Quill')).toBeVisible()

  const applied = page.waitForResponse(r => r.url().endsWith('/api/import/reading-csv/apply'))
  await page.getByRole('button', { name: 'Apply 2 selected' }).click()
  expect((await applied).status()).toBe(200)
  await expect(page.getByText('Applied: 2 statuses, 1 ratings, 2 finish dates, 0 reviews.')).toBeVisible()

  // The same file again: everything is tracked now, nothing left to fill.
  await upload(page)
  await expect(page.getByText(/nothing to fill \(already tracked\)/)).toHaveCount(2)
})

test('a failed apply says so while the preview is open', async ({ page }) => {
  seed('reading-import')
  await login(page, MEMBER)
  await upload(page)
  await page.route('**/api/import/reading-csv/apply', route =>
    route.fulfill({ status: 500, contentType: 'application/json', body: '{"detail":"boom"}' }))
  await page.getByRole('button', { name: 'Apply 2 selected' }).click()
  await expect(page.getByRole('alert').filter({ hasText: 'Applying failed. Nothing was changed.' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Apply 2 selected' })).toBeEnabled()
})
