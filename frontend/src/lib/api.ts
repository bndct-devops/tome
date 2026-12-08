import { bootFetch } from "./boot"

const API_BASE = "/api"

// Wherever a request sends the legacy tz_offset (a single fixed offset), pair
// it with the IANA timezone name so the backend can bucket reading days
// DST-correctly per timestamp instead of applying today's offset to all of
// history (a January 03:39 CET read otherwise lands on the wrong day when
// queried in summer, breaking streaks).
function withTz(path: string): string {
  if (!path.includes("tz_offset=") || /[?&]tz=/.test(path)) return path
  try {
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone
    return zone ? `${path}&tz=${encodeURIComponent(zone)}` : path
  } catch {
    return path
  }
}

// The token stopped working. While impersonating, that is the one-hour
// impersonation token running out: go back to the admin's own sign-in
// (kept in sessionStorage by AuthContext) instead of the login page. If the
// admin's token is dead too, its own 401 lands on /login as usual.
function signedOut() {
  // A public page (a share link) never sends anyone to sign in: a stale token
  // left in this browser is dropped and the page carries on signed out.
  if (window.location.pathname.startsWith("/share/")) {
    localStorage.removeItem("tome_token")
    return
  }
  const adminToken = sessionStorage.getItem("tome_admin_token")
  sessionStorage.removeItem("tome_admin_token")
  sessionStorage.removeItem("tome_impersonated_username")
  if (adminToken) {
    localStorage.setItem("tome_token", adminToken)
    window.location.href = "/"
    return
  }
  localStorage.removeItem("tome_token")
  window.location.href = "/login"
}

// Told after every write that went through, so answers kept ahead (book and
// series seeds, the dashboard's group lists) never outlive the data they show.
const writeListeners = new Set<() => void>()
/** Runs `fn` after every successful write; returns the unsubscribe. */
export function onWrite(fn: () => void): () => void {
  writeListeners.add(fn)
  return () => { writeListeners.delete(fn) }
}
// Batch reads sent as POST: they change nothing, and /books/statuses follows
// every list load (it would drop the group lists it just kept).
const POST_READS = /^\/(books\/(statuses|check-hashes|bulk-fetch-candidates)|book-types\/layout-preview|bindery\/preview)(\?|$)/
/** Tells the listeners a write went through. For writes not sent through `api`. */
export function notifyWrite(method: string | undefined, path: string): void {
  if (!method || method.toUpperCase() === "GET" || POST_READS.test(path)) return
  for (const fn of writeListeners) fn()
}

/** A refusal the server tagged with a machine-readable `reason` (for example
 *  `out_of_season` from a Yearbook route). Told to the whole page as the
 *  window event `tome:refused`, so a screen can react to it whichever of its
 *  requests met it (YearbookPage turns into its closed page). */
export interface Refusal { detail?: string; reason: string; [key: string]: unknown }
export const REFUSED_EVENT = "tome:refused"
function announceRefusal(body: Refusal) {
  try { window.dispatchEvent(new CustomEvent<Refusal>(REFUSED_EVENT, { detail: body })) } catch { /* no window */ }
}

// `noRedirect`: a 401 is the caller's answer, not an expired session (the
// login form shows "wrong password" inline instead of reloading /login).
async function request<T>(path: string, options?: RequestInit, noRedirect = false): Promise<T> {
  path = withTz(path)
  const token = localStorage.getItem("tome_token")
  const headers: HeadersInit = {
    "Content-Type": "application/json",
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
    ...options?.headers,
  }
  const res = await bootFetch(path, options?.method, () => fetch(`${API_BASE}${path}`, { ...options, headers }))
  if (res.status === 401 && !noRedirect) {
    signedOut()
    throw new Error("Unauthorized")
  }
  if (!res.ok) {
    const error = await res.json().catch(() => ({ detail: res.statusText }))
    if (typeof error?.reason === "string") announceRefusal(error)
    throw Object.assign(new Error(error.detail ?? "Request failed"), { status: res.status, reason: error.reason, body: error })
  }
  notifyWrite(options?.method, path)
  if (res.status === 204 || res.headers.get("content-length") === "0") {
    return undefined as T
  }
  return res.json()
}

async function requestWithHeaders<T>(
  path: string,
  options?: RequestInit,
): Promise<{ data: T; headers: Headers }> {
  const token = localStorage.getItem("tome_token")
  const headers: HeadersInit = {
    "Content-Type": "application/json",
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
    ...options?.headers,
  }
  const res = await bootFetch(path, options?.method, () => fetch(`${API_BASE}${path}`, { ...options, headers }))
  if (res.status === 401) {
    signedOut()
    throw new Error("Unauthorized")
  }
  if (!res.ok) {
    const error = await res.json().catch(() => ({ detail: res.statusText }))
    if (typeof error?.reason === "string") announceRefusal(error)
    throw new Error(error.detail ?? "Request failed")
  }
  notifyWrite(options?.method, path)
  const data: T =
    res.status === 204 || res.headers.get("content-length") === "0"
      ? (undefined as T)
      : await res.json()
  return { data, headers: res.headers }
}

export const api = {
  get: <T>(path: string, signal?: AbortSignal) => request<T>(path, { signal }),
  getWithHeaders: <T>(path: string, signal?: AbortSignal) =>
    requestWithHeaders<T>(path, { signal }),
  post: <T>(path: string, body?: unknown, opts?: { noRedirect?: boolean }) =>
    request<T>(path, { method: "POST", body: JSON.stringify(body) }, opts?.noRedirect),
  // keepalive: the request survives the page being closed or navigated away.
  put: <T>(path: string, body?: unknown, opts?: { keepalive?: boolean }) =>
    request<T>(path, { method: "PUT", body: JSON.stringify(body), keepalive: opts?.keepalive }),
  patch: <T>(path: string, body?: unknown) =>
    request<T>(path, { method: "PATCH", body: JSON.stringify(body) }),
  delete: <T>(path: string) => request<T>(path, { method: "DELETE" }),
  /** PUT a file's bytes as the whole body (a picture, not a form). */
  putBytes: <T>(path: string, body: Blob, type: string) =>
    request<T>(path, { method: "PUT", body, headers: { "Content-Type": type } }),
  upload: <T>(path: string, form: FormData) => {
    const token = localStorage.getItem("tome_token")
    return fetch(`${API_BASE}${path}`, {
      method: "POST",
      headers: token ? { Authorization: `Bearer ${token}` } : {},
      body: form,
    }).then(async res => {
      if (!res.ok) {
        const error = await res.json().catch(() => ({ detail: res.statusText }))
        throw new Error(error.detail ?? "Upload failed")
      }
      notifyWrite("POST", path)
      return res.json() as Promise<T>
    })
  },
}
