// Calibre import shots (website/src/pages/docs/calibre.astro): the check report, its
// findings, an import result, the Use in place choice, a book used in place, and the tab
// on a phone.
//
// Not the showcase: these need a Tome with a Calibre library to read. Every scene starts
// from an empty Tome library and no stored check or import, via a reset script the instance
// provides (SHOT_CALIBRE_RESET, run with sh). The library path is the tab's own default
// (TOME_CALIBRE_DIR on that server) unless SHOT_CALIBRE_DIR says otherwise.
//
//   SHOT_CALIBRE_RESET=/path/to/reset.sh BASE=http://localhost:8097 API=http://localhost:8097 \
//     SHOT_USER=admin SHOT_PASS=... node scripts/website-shots.mjs --only calibre-check
//
// The folder field shows the server's real path. A docs shot shows the path the guide
// mounts instead: once the check has finished, the field's displayed value is set to
// /calibre (display only, nothing is submitted with it).
import { execFileSync } from 'node:child_process'
import { cropBox } from './settings.mjs'

const FOLDER = 'Folder of the Calibre library on the server'
const SHOWN_PATH = '/calibre'

function reset() {
  const script = process.env.SHOT_CALIBRE_RESET
  if (!script) throw new Error('SHOT_CALIBRE_RESET is not set (the script that empties the instance)')
  execFileSync('sh', [script], { stdio: ['ignore', 'ignore', 'inherit'] })
}

async function libraryPath(api) {
  if (process.env.SHOT_CALIBRE_DIR) return process.env.SHOT_CALIBRE_DIR
  const state = await api('/admin/calibre/check')
  if (!state?.default_path) throw new Error('no Calibre folder: set SHOT_CALIBRE_DIR')
  return state.default_path
}

async function poll(api, p, done, timeout = 60000) {
  const until = Date.now() + timeout
  for (;;) {
    const s = await api(p)
    if (done(s)) return s
    if (Date.now() > until) throw new Error(`${p} did not finish: ${JSON.stringify(s).slice(0, 200)}`)
    await new Promise(r => setTimeout(r, 400))
  }
}

// A finished check, through the API.
async function checkViaApi(api) {
  const at = await libraryPath(api)
  await api('/admin/calibre/check', { method: 'POST', body: JSON.stringify({ path: at }) })
  await poll(api, '/admin/calibre/check', s => ['done', 'error', 'cancelled'].includes(s?.status))
  return at
}

// A finished import of everything the check can take, through the API.
async function importViaApi(api, mode) {
  const at = await checkViaApi(api)
  const r = await api('/admin/calibre/import', { method: 'POST', body: JSON.stringify({
    path: at, library_id: null, book_type_id: null, reviewed: true, confirm_untested_schema: false, mode,
  }) })
  const s = await poll(api, '/admin/calibre/import', s => ['done', 'error', 'cancelled'].includes(s?.status))
  if (s.status !== 'done') throw new Error(`import ${s.status}: ${s.error ?? JSON.stringify(r).slice(0, 200)}`)
  return s
}

// Show /calibre in the folder field instead of the server's path (display only).
async function showDocsPath(page) {
  await page.getByLabel(FOLDER).evaluate((el, v) => { el.value = v }, SHOWN_PATH)
}

// Drive the tab: Check library, wait for the report, put the docs path in the field.
async function runCheck({ page }) {
  await page.getByRole('button', { name: 'Check library' }).click()
  await page.getByRole('heading', { name: 'Problems' }).waitFor({ timeout: 30000 })
  await page.getByText(/^Import \d+ books?$/).waitFor()
  await page.waitForTimeout(900) // the report unfolds
  await showDocsPath(page)
}

// The tab's content column (form, report, import block).
const column = (page) => page.getByLabel(FOLDER).locator('xpath=ancestor::form/..')

// Box of `bottom` within the column, from the top of `top`.
async function span(page, top, bottom, above = 24, below = 24) {
  const col = await column(page).boundingBox()
  const t = await top.boundingBox(), b = await bottom.boundingBox()
  return cropBox(col, t.y, b.y + b.height, above, below)
}

// Open a report row by its title and let it unfold.
async function openRow(page, title) {
  await page.getByRole('button', { name: title }).click()
  await page.waitForTimeout(700)
}

const beforeReset = async () => { reset() }

export const scenes = [
  {
    // Folder field, the three numbers, the import block and the first rows of Problems.
    name: 'calibre-check', route: '/admin/calibre', viewport: { width: 1600, height: 1900 },
    before: beforeReset,
    setup: runCheck,
    clip: async ({ page }) => {
      // from the page title (the intro says what the tab is for) to the third Problems row
      const problems = page.locator('h3:text-is("Problems") + ul > li')
      return span(page, page.locator('main h1').first(), problems.nth(2), 40, 8)
    },
  },
  {
    // Problems and Good to know, with the books that need conversion opened.
    name: 'calibre-check-problems', route: '/admin/calibre', viewport: { width: 1600, height: 2600 },
    before: beforeReset,
    setup: async (ctx) => {
      await runCheck(ctx)
      await openRow(ctx.page, /books need conversion/)
    },
    clip: async ({ page }) => span(page, page.locator('h3:text-is("Problems")'), page.locator('h3:text-is("Good to know") + ul'), 24, 24),
  },
  {
    // After an import with Copy into Tome; the books that were not imported opened.
    name: 'calibre-import-result', route: '/admin/calibre', viewport: { width: 1600, height: 1600 },
    before: async ({ api }) => { reset(); await importViaApi(api, 'copy') },
    setup: async ({ page }) => {
      await page.getByRole('heading', { name: 'Import finished' }).waitFor()
      await page.waitForTimeout(600)
      await openRow(page, /books? cannot be imported/)
    },
    clip: async ({ page }) => {
      const section = page.locator('section:has(> h3:text-is("Import finished"))')
      const col = await column(page).boundingBox()
      const s = await section.boundingBox()
      return cropBox(col, s.y, s.y + s.height, 24, 24)
    },
  },
  {
    // The import block with Use in place chosen, before the start.
    name: 'calibre-in-place', route: '/admin/calibre', viewport: { width: 1600, height: 1900 },
    before: beforeReset,
    setup: async (ctx) => {
      await runCheck(ctx)
      await ctx.page.getByRole('radio', { name: 'Use in place' }).or(ctx.page.getByRole('button', { name: 'Use in place' })).first().click()
      await ctx.page.waitForTimeout(700)
    },
    clip: async ({ page }) => {
      // the innermost section holding Start import (the admin panel is a section too)
      const block = page.locator('section:has(button:text-is("Start import"))').last()
      const col = await column(page).boundingBox()
      const s = await block.boundingBox()
      return cropBox(col, s.y, s.y + s.height, 24, 24)
    },
  },
  {
    // A book page after an import with Use in place: cover, title and the file line.
    name: 'calibre-in-place-book', route: '/', settle: 400,
    before: async ({ api }) => { reset(); await importViaApi(api, 'reference') },
    setup: async ({ page, api, BASE }) => {
      const res = await api('/books?search=' + encodeURIComponent('A Quiet Harbour'))
      const list = Array.isArray(res) ? res : res.items ?? res.books ?? []
      const book = list.find(b => b.title === 'A Quiet Harbour')
      if (!book) throw new Error('A Quiet Harbour is not in Tome after the import')
      await page.goto(`${BASE}/books/${book.id}`)
      await page.waitForLoadState('networkidle').catch(() => {})
      await page.locator('[data-file-external]').first().waitFor()
      await page.waitForTimeout(1200)
    },
    // From the breadcrumb row (its width is the page's) down to the file line under the cover.
    clip: async ({ page }) => {
      const { row, file, next } = await page.evaluate(() => {
        let el = [...document.querySelectorAll('main a')].find(a => a.textContent.trim() === 'All books')
        while (el && el.getBoundingClientRect().width < 900) el = el.parentElement
        const line = document.querySelector('[data-file-external]').parentElement.parentElement
        // the next section heading in the right column (Reading) must stay out of the picture
        const next = [...document.querySelectorAll('main h2, main h3')].find(h => h.getBoundingClientRect().top > line.getBoundingClientRect().bottom - 40)
        return { row: el.getBoundingClientRect().toJSON(), file: line.getBoundingClientRect().toJSON(), next: next?.getBoundingClientRect().top ?? 1e9 }
      })
      // 48 above the breadcrumbs would reach the top bar; the bottom stops short of the next heading
      return cropBox(row, row.y, file.bottom, 24, Math.min(28, next - file.bottom - 10))
    },
  },
]
