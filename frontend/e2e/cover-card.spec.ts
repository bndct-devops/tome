import { test, expect, type Page } from '@playwright/test'
import { seed, login, apiToken, apiGet } from './helpers'

// The large cover on the book page (components/CoverCard.tsx): a click on the
// cover opens it, "Turn over" shows the back, a click on the back turns to
// the cover again (not from its chart, where a tap reads a bar), and Esc closes.
// Which back a card has: the reader's own reading, else the blurb, else none.

async function bookId(request: Parameters<typeof apiToken>[0], title: string): Promise<number> {
  const token = await apiToken(request)
  const { body } = await apiGet<{ id: number; title: string }[]>(request, token, '/api/books?limit=20')
  const b = body.find(x => x.title === title)
  expect(b, title).toBeTruthy()
  return b!.id
}

async function openCard(page: Page, id: number) {
  await page.goto(`/books/${id}`)
  const cover = page.getByRole('button', { name: 'Show the cover large' })
  await expect(cover).toBeVisible()
  await cover.click()
  await expect(page.getByRole('dialog')).toBeVisible()
}

const side = (page: Page) => page.locator('.cc-card')

test.describe('cover card', () => {
  test('opens from the cover, turns over to the reading, holds still, turns back, Esc closes', async ({ page, request }) => {
    seed('cover-card')
    await login(page)
    const id = await bookId(request, 'Lanterns Under Harrow')
    await openCard(page, id)

    await expect(side(page)).toHaveAttribute('data-side', 'front')
    await expect(side(page).getByText('Your reading')).toBeHidden()
    await page.getByRole('button', { name: 'Turn over' }).click()
    await expect(side(page)).toHaveAttribute('data-side', 'back')
    await expect(side(page)).toHaveAttribute('data-settled', '')
    await expect(side(page).getByText('Your reading')).toBeVisible()
    await expect(page.locator('.cc-quote')).toContainText('Nobody on the Harrow road carried a light for themselves.')
    await expect(page.locator('.cc-tile')).toHaveCount(4)

    // A click on the back's chart keeps the back.
    const bars = page.locator('.cc-col')
    await expect(bars.first()).toBeVisible()
    await bars.last().click()
    await page.waitForTimeout(800)
    await expect(side(page)).toHaveAttribute('data-side', 'back')

    await page.getByRole('button', { name: 'Back to the cover' }).click()
    await expect(side(page)).toHaveAttribute('data-side', 'front')
    // One turn at a time: the next one is taken once this one has landed.
    await expect(side(page)).toHaveAttribute('data-settled', '')

    // F turns it too.
    await page.keyboard.press('f')
    await expect(side(page)).toHaveAttribute('data-side', 'back')
    await expect(side(page)).toHaveAttribute('data-settled', '')

    // A click anywhere else on the back turns to the cover, as a click on the cover turns to the back.
    await page.locator('.cc-hero').click()
    await expect(side(page)).toHaveAttribute('data-side', 'front')
    await expect(side(page)).toHaveAttribute('data-settled', '')
    await page.locator('.cc-front').click()
    await expect(side(page)).toHaveAttribute('data-side', 'back')

    await page.keyboard.press('Escape')
    await expect(page.getByRole('dialog')).toHaveCount(0)
    // Esc closed the card, it did not also leave the page.
    await expect(page).toHaveURL(new RegExp(`/books/${id}$`))
    await expect(page.getByRole('button', { name: 'Show the cover large' })).toBeFocused()
  })

  test('a book with nothing of the reader own shows its blurb on the back', async ({ page, request }) => {
    seed('cover-card')
    await login(page)
    const id = await bookId(request, 'The Salt Orchard')
    await openCard(page, id)
    await page.getByRole('button', { name: 'Turn over' }).click()
    await expect(side(page)).toHaveAttribute('data-side', 'back')
    // The description's first sentence is set as the hook (here it is the whole description).
    await expect(page.locator('.cc-hook')).toContainText('Every spring the sea comes')
    await expect(page.locator('.cc-foot')).toContainText('Lowtide Press')
    await expect(side(page).getByText('Your reading')).toHaveCount(0)
    await expect(page.getByRole('button', { name: 'Save as picture' })).toBeVisible()
  })

  test('a book with neither has no back', async ({ page, request }) => {
    seed('cover-card')
    await login(page)
    const id = await bookId(request, 'Notes on Small Rooms')
    await openCard(page, id)
    await expect(page.getByRole('button', { name: 'Turn over' })).toHaveCount(0)
    await expect(page.getByRole('button', { name: 'Save as picture' })).toHaveCount(0)
    await page.locator('.cc-front').click()
    await page.waitForTimeout(400)
    await expect(side(page)).toHaveAttribute('data-side', 'front')
  })
})
