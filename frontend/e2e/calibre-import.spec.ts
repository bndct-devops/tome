import fs from 'node:fs'
import path from 'node:path'
import { test, expect, type APIRequestContext, type Page } from '@playwright/test'
import { seed, login, apiToken, apiGet, CALIBRE_DIR } from './helpers'

// Admin > Calibre import: check a Calibre library, import it by copy, put the
// result away. The `calibre` scenario builds the library in e2e/.data/calibre:
// five importable books (one with an EPUB and a PDF, so 6 files), one that is
// AZW3 only (needs conversion) and one whose only file is gone (skipped).

/** The value under a Stat's label ("Can be imported" -> "5"). */
function stat(page: Page, label: string) {
  return page.getByText(label, { exact: true }).locator('xpath=following-sibling::div[1]')
}

/** Every file and folder of the Calibre library: relative path, size, mtime. */
function listing(root: string): string[] {
  const out: string[] = []
  const walk = (dir: string) => {
    for (const name of fs.readdirSync(dir).sort()) {
      const full = path.join(dir, name)
      const st = fs.lstatSync(full)
      out.push(`${path.relative(root, full)} ${st.isDirectory() ? 'dir' : st.size} ${st.mtimeMs}`)
      if (st.isDirectory()) walk(full)
    }
  }
  const st = fs.lstatSync(root)
  out.push(`. dir ${st.mtimeMs}`)
  walk(root)
  return out
}

/** The check and import jobs live in the server's memory: clear what an earlier test left. */
async function clearJobs(request: APIRequestContext, token: string) {
  const headers = { Authorization: `Bearer ${token}` }
  expect((await request.delete('/api/admin/calibre/import', { headers })).ok()).toBeTruthy()
  expect((await request.delete('/api/admin/calibre/check', { headers })).ok()).toBeTruthy()
}

async function checkLibrary(page: Page) {
  await page.goto('/admin/calibre')
  await page.getByLabel('Folder of the Calibre library on the server').fill(CALIBRE_DIR)
  await page.getByRole('button', { name: 'Check library' }).click()
}

test.describe('calibre import', () => {
  let token: string

  test.beforeEach(async ({ page, request }) => {
    seed('calibre')
    token = await apiToken(request)
    await clearJobs(request, token)
    await login(page)
  })

  test('check, import, done: the books land in Tome and the Calibre folder is untouched', async ({ page, request }) => {
    const before = listing(CALIBRE_DIR)

    // 1. Check: the three numbers, and the import block right under them.
    await checkLibrary(page)
    await expect(stat(page, 'Can be imported')).toHaveText('5')
    await expect(stat(page, 'Need conversion')).toHaveText('1')
    await expect(stat(page, 'Would be skipped')).toHaveText('1')
    const importBlock = page.getByText('Import 5 books', { exact: true })
    const problems = page.getByRole('heading', { name: 'Problems' })
    await expect(importBlock).toBeVisible()
    await expect(problems).toBeVisible()
    await expect(page.getByText('6 files', { exact: false })).toBeVisible()
    // Order on the page once the unfolds have settled: numbers, import block, problems.
    await expect.poll(async () => {
      const s = await stat(page, 'Would be skipped').boundingBox()
      const i = await importBlock.boundingBox()
      const p = await problems.boundingBox()
      return !!s && !!i && !!p && s.y + s.height <= i.y && i.y + i.height <= p.y
    }).toBe(true)

    // 2. Import: the result stands in for the check report.
    await page.getByRole('button', { name: 'Start import' }).click()
    await expect(page.getByRole('heading', { name: 'Import finished' })).toBeVisible()
    await expect(page.getByText('Can be imported', { exact: true })).toBeHidden()
    await expect(problems).toBeHidden()
    await expect(stat(page, 'Books imported')).toHaveText('5')
    await expect(stat(page, 'Files copied')).toHaveText('6')
    await expect(stat(page, 'Not imported')).toHaveText('2')
    await expect(page.getByRole('heading', { name: 'Details' })).toBeVisible()
    const conversion = page.getByRole('button', { name: /1 book needs conversion/ })
    const broken = page.getByRole('button', { name: /1 book cannot be imported/ })
    await expect(conversion).toBeVisible()
    await expect(broken).toBeVisible()
    await conversion.click()
    await expect(conversion).toHaveAttribute('aria-expanded', 'true')
    await expect(page.getByText('The Glass Ferry · Bram Okonedo (AZW3)')).toBeVisible()
    await broken.click()
    await expect(page.getByText(/^A Missing Page · Lys Farrow/)).toBeVisible()
    await expect(page.getByText('file is missing')).toBeVisible()

    // 3. Done: the page checks the library again by itself.
    await page.getByRole('button', { name: 'Done', exact: true }).click()
    await expect(page.getByRole('heading', { name: 'Import finished' })).toBeHidden()
    await expect(stat(page, 'Can be imported')).toHaveText('0')
    await expect(page.getByText(/^Everything in this library that can be imported is in Tome already/)).toBeVisible()
    await expect(page.getByRole('button', { name: 'Start import' })).toHaveCount(0)

    // 4. End state via API: the five books are in Tome, the Calibre folder is as it was.
    const { body: books } = await apiGet<{ id: number; title: string }[]>(request, token, '/api/books?limit=100')
    expect(books.map(b => b.title).sort()).toEqual([
      'Copper Weather',
      'Moss Road',
      'Paper Harbour',
      'Salt and Ember',
      'The Lantern Keeper',
    ])
    const twin = books.find(b => b.title === 'Salt and Ember')!
    const { body: detail } = await apiGet<{ files: { format: string }[] }>(request, token, `/api/books/${twin.id}`)
    expect(detail.files.map(f => f.format).sort()).toEqual(['epub', 'pdf'])
    expect(listing(CALIBRE_DIR)).toEqual(before)
  })

  test('phone: the check and the import block fit the screen and the import starts', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 })
    const noOverflow = () => page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)

    await checkLibrary(page)
    await expect(stat(page, 'Can be imported')).toHaveText('5')
    await expect(page.getByText('Import 5 books', { exact: true })).toBeVisible()
    expect(await noOverflow()).toBe(true)

    await page.getByRole('button', { name: 'Start import' }).click()
    await expect(page.getByRole('heading', { name: 'Import finished' })).toBeVisible()
    await expect(stat(page, 'Books imported')).toHaveText('5')
    expect(await noOverflow()).toBe(true)
  })

  test('a second import of the same library is refused: nothing to import', async ({ request }) => {
    const headers = { Authorization: `Bearer ${token}` }
    const first = await request.post('/api/admin/calibre/import', { headers, data: { path: CALIBRE_DIR } })
    expect(first.status()).toBe(202)
    await expect.poll(async () => {
      const { body } = await apiGet<{ status: string }>(request, token, '/api/admin/calibre/import')
      return body.status
    }).toBe('done')
    await clearJobs(request, token)

    const second = await request.post('/api/admin/calibre/import', { headers, data: { path: CALIBRE_DIR } })
    expect(second.status()).toBe(409)
    expect((await second.json()).reason).toBe('nothing_to_import')
  })
})
