import { test, expect } from '@playwright/test'
import { seed, login } from './helpers'

// Opening Tome asks the server who is signed in. When that question gets no
// answer at all (the server is restarting, the network dropped, or the page
// was left while it was on its way, which Safari reports as an error), the
// sign-in must survive: only the server saying no ends it.

const token = (page: import('@playwright/test').Page) => page.evaluate(() => localStorage.getItem('tome_token'))

test('a question without an answer does not sign you out', async ({ page }) => {
  seed('reset')
  await login(page)
  expect(await token(page)).toBeTruthy()

  let down = true
  await page.route('**/api/auth/me', (route) => (down ? route.abort('connectionfailed') : route.continue()))
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Welcome back' })).toBeVisible()
  expect(await token(page)).toBeTruthy()

  down = false
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Home', level: 1 })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Welcome back' })).toHaveCount(0)
})

test('a sign-in the server refuses is still ended', async ({ page }) => {
  seed('reset')
  await login(page)
  await page.evaluate(() => localStorage.setItem('tome_token', 'not-a-token'))
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Welcome back' })).toBeVisible()
  expect(await token(page)).toBeNull()
})
