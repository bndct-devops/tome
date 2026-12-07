// What the server says about single sign-on, fetched once per page load and
// shared by the sign-in page, Settings and the app shell.

import { useEffect, useState } from 'react'

export interface SsoConfig {
  enabled: boolean
  button_label: string
  /** TOME_OIDC_ONLY: password sign-in is off, SSO is the only way in. */
  only: boolean
  /** TOME_OIDC_AUTO_CONNECT: the sign-in page goes straight to the provider. */
  auto_connect: boolean
}

export const SSO_OFF: SsoConfig = { enabled: false, button_label: 'Sign in with SSO', only: false, auto_connect: false }

export const SSO_LOGIN_URL = '/api/auth/oidc/login'

let loaded: SsoConfig | null = null
let pending: Promise<SsoConfig> | null = null

/** Never rejects: a server that cannot answer counts as "no SSO". */
export function loadSsoConfig(): Promise<SsoConfig> {
  if (loaded) return Promise.resolve(loaded)
  pending ??= fetch('/api/auth/oidc/config')
    .then(r => (r.ok ? r.json() : Promise.reject(new Error(r.statusText))))
    .then((c: Partial<SsoConfig>) => {
      // An older server sends only the first two fields.
      loaded = { ...SSO_OFF, ...c, only: c.only === true, auto_connect: c.auto_connect === true }
      return loaded
    })
    .catch(() => { pending = null; return SSO_OFF })
  return pending
}

/** The config, or null until the first answer is in. */
export function useSsoConfig(): SsoConfig | null {
  const [config, setConfig] = useState<SsoConfig | null>(loaded)
  useEffect(() => {
    let alive = true
    loadSsoConfig().then(c => { if (alive) setConfig(c) })
    return () => { alive = false }
  }, [])
  return config
}

// ── When the automatic redirect must hold back ───────────────────────────────

const SIGNED_OUT = 'tome_signed_out'
const AUTO_AT = 'tome_sso_auto_at'
/** An automatic redirect that lands back on the sign-in page this soon did not
 *  sign anyone in; sending them again would only spin. */
const LOOP_WINDOW_MS = 30_000

type Store = 'local' | 'session'
function read(store: Store, key: string): string | null {
  try { return (store === 'local' ? localStorage : sessionStorage).getItem(key) } catch { return null }
}
function write(store: Store, key: string, value: string | null): void {
  try {
    const s = store === 'local' ? localStorage : sessionStorage
    if (value === null) s.removeItem(key)
    else s.setItem(key, value)
  } catch { /* private window: the redirect simply is not held back */ }
}

/** The person chose "Log out": the sign-in page must not sign them back in.
 *  Kept in localStorage, next to the token it replaces, so it holds for every
 *  tab of this browser and until somebody signs in here again. */
export function markSignedOut(): void { write('local', SIGNED_OUT, '1') }
export function wasSignedOut(): boolean { return read('local', SIGNED_OUT) === '1' }
/** Call on every completed sign-in. */
export function clearSignedOut(): void { write('local', SIGNED_OUT, null); write('session', AUTO_AT, null) }

/** The loop guard is per tab: it is about one trip that just came back. */
export function noteAutoRedirect(): void { write('session', AUTO_AT, String(Date.now())) }
export function autoRedirectedJustNow(): boolean {
  const at = Number(read('session', AUTO_AT))
  return Number.isFinite(at) && at > 0 && Date.now() - at < LOOP_WINDOW_MS
}

/** Whether the sign-in page should leave for the provider without a click. */
export function shouldAutoConnect(config: SsoConfig, search: string): boolean {
  if (!config.enabled || !config.auto_connect) return false
  const params = new URLSearchParams(search)
  // An error to read, or an explicit "show me the page" (/login?local=1).
  if (params.has('sso_error') || params.has('local')) return false
  return !wasSignedOut() && !autoRedirectedJustNow()
}
