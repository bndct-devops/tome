// SSO as the only sign-in and the automatic redirect (issue #357).
//
// These settings are read at server start, so this file runs its own Tome
// servers (port 8198) next to a mock OpenID provider (port 8197, mock_idp.py)
// and restarts Tome once per setting combination. The suite's shared server
// on 8199 is not touched.
//
// The blocks build on each other (the first one creates the owner and links
// it to the provider's person), so run the file as a whole, not one block.
import { type ChildProcess, spawn } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { type Browser, type Page, expect, test } from '@playwright/test'

const E2E_DIR = path.dirname(fileURLToPath(import.meta.url))
const ROOT = path.resolve(E2E_DIR, '..', '..')
const PYTHON = process.env.E2E_PYTHON ?? path.join(ROOT, '.venv', 'bin', 'python')
const DATA = path.join(E2E_DIR, '.data', 'sso')

const TOME = 'http://localhost:8198'   // "localhost": the redirect URL must be a secure origin
const IDP = 'http://127.0.0.1:8197'
const SSO_LABEL = 'Sign in with Test ID'
const OWNER = { username: 'owner', email: 'owner@example.test', password: 'owner-password-1' }
const ADA = { sub: 'u-ada', preferred_username: 'ada', email: 'ada@example.test', email_verified: true, groups: [] }

let idpProc: ChildProcess | null = null
let tomeProc: ChildProcess | null = null
let tomeLog = ''

async function waitFor(url: string, ms = 60_000) {
  const end = Date.now() + ms
  while (Date.now() < end) {
    try { if ((await fetch(url)).ok) return } catch { /* not up yet */ }
    await new Promise(r => setTimeout(r, 200))
  }
  throw new Error(`not up: ${url}\n${tomeLog.slice(-2000)}`)
}

function stop(proc: ChildProcess | null): Promise<void> {
  if (!proc || proc.exitCode !== null) return Promise.resolve()
  return new Promise(resolve => {
    const hard = setTimeout(() => proc.kill('SIGKILL'), 5_000)
    proc.once('exit', () => { clearTimeout(hard); resolve() })
    proc.kill('SIGTERM')
  })
}

/** A server left behind by a killed run would answer the health check in place
 *  of the one about to start, with its own settings. Refuse to run against it. */
async function mustBeFree(url: string, what: string) {
  const taken = await fetch(url).then(() => true, () => false)
  if (taken) throw new Error(`${what} is already answering at ${url}: stop the leftover process first`)
}
function mustBeRunning(proc: ChildProcess, what: string) {
  if (proc.exitCode !== null) throw new Error(`${what} exited with ${proc.exitCode}\n${tomeLog.slice(-2000)}`)
}

/** (Re)start Tome on `dataset` with SSO configured plus `env`. */
async function startTome(dataset: string, env: Record<string, string> = {}) {
  await stop(tomeProc)
  await mustBeFree(`${TOME}/api/health`, 'A Tome server')
  const dir = path.join(DATA, dataset)
  for (const d of ['data', 'library', 'bindery']) fs.mkdirSync(path.join(dir, d), { recursive: true })
  tomeLog = ''
  tomeProc = spawn(PYTHON, ['-m', 'uvicorn', 'backend.main:app', '--port', '8198'], {
    cwd: ROOT,
    env: {
      PATH: process.env.PATH ?? '', HOME: process.env.HOME ?? '',
      TOME_SECRET_KEY: 'e2e-sso-secret', TOME_UPDATE_CHECK: 'false',
      TOME_DATA_DIR: path.join(dir, 'data'), TOME_LIBRARY_DIR: path.join(dir, 'library'),
      TOME_INCOMING_DIR: path.join(dir, 'bindery'),
      TOME_OIDC_ENABLED: 'true', TOME_OIDC_ISSUER: IDP, TOME_OIDC_CLIENT_ID: 'tome',
      TOME_OIDC_CLIENT_SECRET: 'e2e-client-secret', TOME_OIDC_BUTTON_LABEL: SSO_LABEL,
      ...env,
    },
  })
  tomeProc.stdout?.on('data', d => { tomeLog += d })
  tomeProc.stderr?.on('data', d => { tomeLog += d })
  await waitFor(`${TOME}/api/health`)
  mustBeRunning(tomeProc, 'Tome')
}

async function idp(body: Record<string, unknown>) {
  const r = await fetch(`${IDP}/_control`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  })
  return r.json() as Promise<{ authorize_hits: number }>
}
const trips = async () => (await (await fetch(`${IDP}/_control`)).json() as { authorize_hits: number }).authorize_hits

async function api(p: string, init: RequestInit & { token?: string } = {}) {
  const r = await fetch(`${TOME}/api${p}`, {
    ...init,
    headers: { 'Content-Type': 'application/json', ...(init.token ? { Authorization: `Bearer ${init.token}` } : {}) },
  })
  return { status: r.status, body: await r.json().catch(() => null) }
}
const passwordLogin = (username: string, password: string) =>
  api('/auth/login', { method: 'POST', body: JSON.stringify({ username, password }) })

/** A fresh browser profile: nothing stored, nobody signed in. */
async function freshPage(browser: Browser) {
  const context = await browser.newContext({ baseURL: TOME })
  return { context, page: await context.newPage() }
}
const ssoButton = (page: Page) => page.getByRole('button', { name: SSO_LABEL })
const passwordField = (page: Page) => page.locator('input[type="password"]')
async function whoAmI(page: Page) {
  const token = await page.evaluate(() => localStorage.getItem('tome_token'))
  return token ? (await api('/auth/me', { token })).body : null
}
/** Wait until this tab holds a sign-in and shows Home. The address alone says
 *  nothing: with the automatic redirect, "/" is also where the trip starts. */
async function home(page: Page) {
  await page.waitForFunction(
    () => !!localStorage.getItem('tome_token') && location.pathname === '/',
    undefined, { timeout: 20_000 },
  )
}
/** The sign-in page has settled where it is: it neither left nor is about to. */
async function settled(page: Page) {
  await page.waitForLoadState('networkidle')
  await page.waitForTimeout(700)
}
async function logOut(page: Page) {
  await page.locator('button:has(svg.lucide-chevrons-up-down)').first().click()
  await page.getByRole('button', { name: 'Log out' }).click()
  await page.waitForURL('**/login')
}

test.describe.configure({ mode: 'serial' })

test.beforeAll(async () => {
  fs.rmSync(DATA, { recursive: true, force: true })
  await mustBeFree(`${IDP}/_control`, 'A mock provider')
  idpProc = spawn(PYTHON, [path.join(E2E_DIR, 'mock_idp.py'), '8197'], { stdio: 'inherit' })
  await waitFor(`${IDP}/.well-known/openid-configuration`)
  mustBeRunning(idpProc, 'The mock provider')
})
test.afterAll(async () => {
  await stop(tomeProc)
  await stop(idpProc)
})
test.beforeEach(async () => { await idp({ reset: true }) })

// ── SSO on, neither setting: today's behaviour ──────────────────────────────

test.describe('SSO without the new settings', () => {
  test.beforeAll(async () => { await startTome('main') })

  test('the sign-in page is unchanged and an account can be linked', async ({ browser }) => {
    expect((await api('/auth/setup-needed')).body.setup_needed).toBe(true)
    await api('/auth/setup', { method: 'POST', body: JSON.stringify(OWNER) })

    const { context, page } = await freshPage(browser)
    await page.goto('/login')
    await settled(page)
    await expect(passwordField(page)).toBeVisible()
    await expect(ssoButton(page)).toBeVisible()
    expect(await trips()).toBe(0)

    // Sign in with the password and link the provider's person in Settings:
    // the later blocks sign in to this account through SSO.
    await page.fill('input[type="text"]', OWNER.username)
    await passwordField(page).fill(OWNER.password)
    await page.click('button[type="submit"]')
    await home(page)
    await page.goto('/settings/account')
    await page.getByRole('button', { name: 'Link SSO' }).click()
    await expect(page.getByText('Your account is linked to SSO')).toBeVisible()
    await context.close()
  })
})

// ── TOME_OIDC_ONLY ──────────────────────────────────────────────────────────

test.describe('TOME_OIDC_ONLY', () => {
  test.beforeAll(async () => { await startTome('main', { TOME_OIDC_ONLY: 'true' }) })

  test('the server refuses the password, right or wrong', async () => {
    const right = await passwordLogin(OWNER.username, OWNER.password)
    const wrong = await passwordLogin(OWNER.username, 'nope')
    expect(right.status).toBe(403)
    expect(wrong).toEqual(right)
  })

  test('the sign-in page has no password form and the SSO button signs in', async ({ browser }) => {
    const { context, page } = await freshPage(browser)
    await page.goto('/login')
    await settled(page)
    await expect(passwordField(page)).toHaveCount(0)
    await expect(page.getByRole('button', { name: 'Quick connect' })).toBeVisible()
    expect(await trips()).toBe(0)   // no automatic redirect without the other setting

    await ssoButton(page).click()
    await home(page)
    expect(await whoAmI(page)).toMatchObject({ username: OWNER.username, role: 'admin' })

    await page.goto('/settings/account')
    await expect(page.getByText('Password sign-in is turned off on this server. You sign in')).toBeVisible()
    await expect(passwordField(page)).toHaveCount(0)
    await context.close()
  })

  test('/setup leads to the sign-in page, and an SSO error is shown there', async ({ browser }) => {
    const { context, page } = await freshPage(browser)
    await page.goto('/setup')
    await page.waitForURL('**/login')
    await page.goto('/login?sso_error=not_allowed')
    await expect(page.getByText('not permitted to sign in')).toBeVisible()
    await expect(ssoButton(page)).toBeVisible()
    await context.close()
  })

  test('Quick Connect signs a new browser in', async ({ browser }) => {
    // Somebody already signed in (through SSO) approves the code.
    const signedIn = await freshPage(browser)
    await signedIn.page.goto('/login')
    await ssoButton(signedIn.page).click()
    await home(signedIn.page)
    const token = await signedIn.page.evaluate(() => localStorage.getItem('tome_token'))

    const { context, page } = await freshPage(browser)
    await page.goto('/login')
    await page.getByRole('button', { name: 'Quick connect' }).click()
    const code = (await page.locator('.font-mono').first().innerText()).trim()
    expect(code).toMatch(/^[A-Z0-9]{6}$/)
    const ok = await api('/auth/quick-connect/authorize', { method: 'POST', token: token!, body: JSON.stringify({ code }) })
    expect(ok.status).toBe(200)
    await home(page)   // the page polls every 2 s
    expect(await whoAmI(page)).toMatchObject({ username: OWNER.username })
    await context.close()
    await signedIn.context.close()
  })
})

// ── Both settings ───────────────────────────────────────────────────────────

test.describe('TOME_OIDC_ONLY with TOME_OIDC_AUTO_CONNECT', () => {
  test.beforeAll(async () => { await startTome('main', { TOME_OIDC_ONLY: 'true', TOME_OIDC_AUTO_CONNECT: 'true' }) })

  test('opening Tome signs in without a click; Log out stays out, in every tab', async ({ browser }) => {
    const { context, page } = await freshPage(browser)
    await page.goto('/')
    await home(page)
    expect(await whoAmI(page)).toMatchObject({ username: OWNER.username })
    expect(await trips()).toBe(1)

    await logOut(page)
    await settled(page)
    await expect(page.getByText("You're signed out")).toBeVisible()
    await page.reload()
    await settled(page)
    await expect(page.getByText("You're signed out")).toBeVisible()

    // A second tab of the same browser must not sign back in either.
    const other = await context.newPage()
    await other.goto('/')
    await other.waitForURL('**/login')
    await settled(other)
    await expect(other.getByText("You're signed out")).toBeVisible()
    expect(await trips()).toBe(1)

    // The button does, and that ends the signed-out state for the browser.
    await ssoButton(other).click()
    await home(other)
    expect(await trips()).toBe(2)
    await page.goto('/')
    await home(page)
    expect(await whoAmI(page)).toMatchObject({ username: OWNER.username })
    await context.close()
  })

  test('a tab left open is not signed back in after a log out elsewhere', async ({ browser }) => {
    const { context, page } = await freshPage(browser)
    await page.goto('/')
    await home(page)
    const other = await context.newPage()
    await other.goto('/')
    await home(other)
    const before = await trips()

    await logOut(page)
    await other.reload()
    await other.waitForURL('**/login')
    await settled(other)
    await expect(other.getByText("You're signed out")).toBeVisible()
    expect(await trips()).toBe(before)
    await context.close()
  })

  test('the page shown while leaving has no form; ?local=1 does not leave', async ({ browser }) => {
    const { context, page } = await freshPage(browser)
    // Answered with 204, the trip to the provider leaves the page in place.
    let asked = 0
    await page.route('**/api/auth/oidc/login', route => { asked++; return route.fulfill({ status: 204 }) })
    await page.goto('/login')
    await expect(page.getByText('Taking you to sign-in')).toBeVisible()
    await expect(passwordField(page)).toHaveCount(0)
    await expect(ssoButton(page)).toHaveCount(0)
    expect(asked).toBe(1)

    const second = await freshPage(browser)
    await second.page.goto('/login?local=1')
    await settled(second.page)
    await expect(ssoButton(second.page)).toBeVisible()
    await expect(passwordField(second.page)).toHaveCount(0)
    expect(await trips()).toBe(0)
    await second.context.close()
    await context.close()
  })

  test('a provider that refuses gives one trip and an error, never a loop', async ({ browser }) => {
    await idp({ deny: true })
    const { context, page } = await freshPage(browser)
    await page.goto('/')
    await page.waitForURL('**/login**')
    await expect(page.getByText('SSO sign-in could not be completed')).toBeVisible()
    await page.reload()
    await settled(page)
    await expect(ssoButton(page)).toBeVisible()
    expect(await trips()).toBe(1)
    await context.close()
  })

  test('someone already signed in is not sent to the provider by /login', async ({ browser }) => {
    const { context, page } = await freshPage(browser)
    await page.goto('/')
    await home(page)
    const before = await trips()
    await page.goto('/login')
    await home(page)
    await settled(page)
    expect(await trips()).toBe(before)
    await context.close()
  })

  test('an installed app (active service worker) still reaches the provider', async ({ browser }) => {
    // The service worker answers page loads with the cached app. It once did
    // that for the SSO address too (#23); the automatic redirect uses the
    // same address and must get through to the server.
    const { context, page } = await freshPage(browser)
    await page.goto('/')
    await home(page)
    await page.evaluate(() => navigator.serviceWorker.ready)
    await page.reload()
    await page.waitForFunction(() => navigator.serviceWorker.controller !== null)
    const before = await trips()

    // The sign-in ends without a log out (expired or revoked).
    await page.evaluate(() => localStorage.removeItem('tome_token'))
    await page.goto('/')
    await home(page)
    expect(await page.evaluate(() => navigator.serviceWorker.controller !== null)).toBe(true)
    expect(await trips()).toBe(before + 1)
    expect(await whoAmI(page)).toMatchObject({ username: OWNER.username })
    await context.close()
  })

  test('a reader link survives the trip to the provider', async ({ browser }) => {
    const { context, page } = await freshPage(browser)
    await page.goto('/link-reader?code=ABC123')
    await page.getByRole('button', { name: 'Sign in', exact: true }).click()
    await page.waitForURL('**/link-reader?code=ABC123')
    expect(await whoAmI(page)).toMatchObject({ username: OWNER.username })
    await context.close()
  })

  test('an unknown person gets an account with the mapped role, not admin', async ({ browser }) => {
    await idp({ person: { ...ADA, sub: 'u-cleo', preferred_username: 'cleo', email: 'cleo@example.test' } })
    const { context, page } = await freshPage(browser)
    await page.goto('/')
    await home(page)
    expect(await whoAmI(page)).toMatchObject({ username: 'cleo', role: 'guest', is_admin: false })
    await context.close()
  })

  // Runs after the test above: it needs cleo's account.
  test('leaving an impersonation returns to the admin without a trip to the provider', async ({ browser }) => {
    const { context, page } = await freshPage(browser)
    await page.goto('/')
    await home(page)
    const adminToken = (await page.evaluate(() => localStorage.getItem('tome_token')))!
    const users = (await api('/users', { token: adminToken })).body as { id: number; username: string }[]
    const cleo = users.find(u => u.username === 'cleo')!
    const imp = await api(`/users/${cleo.id}/impersonate`, { method: 'POST', token: adminToken, body: '{}' })
    expect(imp.status).toBe(200)
    // What AuthContext.impersonate() stores.
    await page.evaluate(([admin, token]) => {
      sessionStorage.setItem('tome_admin_token', admin)
      sessionStorage.setItem('tome_impersonated_username', 'cleo')
      localStorage.setItem('tome_token', token)
    }, [adminToken, imp.body.access_token as string])
    await page.reload()
    const before = await trips()

    await page.getByRole('button', { name: 'Exit impersonation' }).click()
    await expect(page.getByRole('button', { name: 'Exit impersonation' })).toHaveCount(0)
    await expect.poll(async () => (await whoAmI(page))?.username).toBe(OWNER.username)
    await settled(page)
    expect(new URL(page.url()).pathname).not.toBe('/login')
    expect(await trips()).toBe(before)
    await context.close()
  })
})

// ── The automatic redirect alone ────────────────────────────────────────────

test.describe('TOME_OIDC_AUTO_CONNECT alone', () => {
  test.beforeAll(async () => { await startTome('main', { TOME_OIDC_AUTO_CONNECT: 'true' }) })

  test('signs in without a click, and the password still works through ?local=1', async ({ browser }) => {
    const auto = await freshPage(browser)
    await auto.page.goto('/')
    await home(auto.page)
    expect(await whoAmI(auto.page)).toMatchObject({ username: OWNER.username })
    await auto.context.close()
    await idp({ reset: true })

    const { context, page } = await freshPage(browser)
    await page.goto('/login?local=1')
    await settled(page)
    await expect(passwordField(page)).toBeVisible()
    expect(await trips()).toBe(0)
    await page.fill('input[type="text"]', OWNER.username)
    await passwordField(page).fill(OWNER.password)
    await page.click('button[type="submit"]')
    await home(page)

    await logOut(page)
    await settled(page)
    await expect(page.getByText("You're signed out")).toBeVisible()
    await expect(passwordField(page)).toBeVisible()
    expect(await trips()).toBe(0)
    await context.close()
  })
})

// ── A server without accounts ───────────────────────────────────────────────

test.describe('an empty server with both settings', () => {
  test.beforeAll(async () => { await startTome('fresh', { TOME_OIDC_ONLY: 'true', TOME_OIDC_AUTO_CONNECT: 'true' }) })

  test('has no setup page; the first person through SSO is the admin and stays it', async ({ browser }) => {
    expect((await api('/auth/setup-needed')).body.setup_needed).toBe(false)
    for (const visit of [1, 2]) {
      const { context, page } = await freshPage(browser)
      await page.goto('/')
      await home(page)
      expect(await whoAmI(page), `visit ${visit}`).toMatchObject({ username: 'ada', role: 'admin', is_admin: true })
      await context.close()
    }
    await idp({ person: { ...ADA, sub: 'u-second', preferred_username: 'eli', email: 'eli@example.test' } })
    const { context, page } = await freshPage(browser)
    await page.goto('/')
    await home(page)
    expect(await whoAmI(page)).toMatchObject({ username: 'eli', role: 'guest' })
    await context.close()
  })
})

// ── The provider is down ────────────────────────────────────────────────────

test.describe('both settings with an identity provider that is down', () => {
  test.beforeAll(async () => {
    // Nothing listens on 8196.
    await startTome('main', { TOME_OIDC_ONLY: 'true', TOME_OIDC_AUTO_CONNECT: 'true', TOME_OIDC_ISSUER: 'http://127.0.0.1:8196' })
  })

  test('opening Tome ends on the sign-in page with an error, and Quick Connect is there', async ({ browser }) => {
    const { context, page } = await freshPage(browser)
    const answers: number[] = []
    page.on('response', r => { if (r.url().includes('/api/auth/oidc/login')) answers.push(r.status()) })
    await page.goto('/')
    await page.waitForURL('**/login**')
    await expect(page.getByText('The sign-in service could not be reached')).toBeVisible()
    await expect(page.getByRole('button', { name: 'Quick connect' })).toBeVisible()
    await page.reload()
    await settled(page)
    await expect(ssoButton(page)).toBeVisible()
    expect(answers).toEqual([302])   // one attempt, answered with a redirect, never a 500
    await context.close()
  })
})

// ── Settings on, SSO not working ────────────────────────────────────────────

test.describe('both settings without a client secret', () => {
  test.beforeAll(async () => {
    await startTome('main', { TOME_OIDC_ONLY: 'true', TOME_OIDC_AUTO_CONNECT: 'true', TOME_OIDC_CLIENT_SECRET: '' })
  })

  test('are ignored: the password form is there and works', async ({ browser }) => {
    expect((await passwordLogin(OWNER.username, OWNER.password)).status).toBe(200)
    expect(tomeLog).toContain('ignored and password sign-in stays on')
    const { context, page } = await freshPage(browser)
    await page.goto('/login')
    await settled(page)
    await expect(passwordField(page)).toBeVisible()
    await expect(ssoButton(page)).toHaveCount(0)
    expect(await trips()).toBe(0)
    await context.close()
  })
})
