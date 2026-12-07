import { TelemetrySettings } from '@/components/TelemetryConsentCard'
import { useState, useEffect, useMemo, useRef } from 'react'
import { Link, Navigate, useLocation, useParams } from 'react-router-dom'
import {
  ArrowUpCircle, Eye, EyeOff, Download, Check, RefreshCw, Loader2,
  Copy, Trash2, Plus, Key, Smartphone, Monitor, CheckCircle, Info, X, ChevronDown, ChevronRight,
  AlertTriangle, ExternalLink, Send, QrCode, ScanLine,
} from 'lucide-react'
import { ConnectPhoneModal } from '@/components/ConnectPhoneModal'
import { ScanSyncCodeModal } from '@/components/ScanSyncCodeModal'
import { DeviceInventoryList } from '@/components/DeviceInventoryList'
import { listDevices, revokeDevice, type ClientDevice } from '@/lib/devices'
import { DOCS, docsLink } from '@/lib/docs'
import { NotificationChannels } from '@/components/NotificationChannels'
import { ReadingImport } from '@/components/ReadingImport'
import { CrossPointImport } from '@/components/CrossPointImport'
import { ShareLinksOverview } from '@/components/ShareLinksOverview'
import { HardcoverSync } from '@/components/HardcoverSync'
import { SectionLayout, SectionNav, SectionSidebar, PanelSection } from '@/components/SectionNav'
import { AppShell } from '@/components/AppShell'
import { Pill, PillGroup, Input, Select, Checkbox, FormLabel, Textarea, Glide, GlideGroup, PRESS, Swap } from '@/components/page'
import { saveWeekStart, type WeekStart } from '@/lib/goals'
import { ModalShell } from '@/components/ModalShell'
import { api } from '@/lib/api'
import { useSsoConfig } from '@/lib/sso'
import { SUPPORTERS } from '@/lib/supporters'
import { cn, formatLongDate } from '@/lib/utils'
import {
  listTokens, createToken, revokeToken,
  type ApiTokenListItem,
} from '@/lib/tokens'
import {
  switchTheme, getStoredTheme, THEMES, type ThemeId,
  type CustomTheme, loadCustomThemes, saveCustomTheme, deleteCustomTheme, parseThemeColors,
} from '@/lib/theme'
import { isMember, useAuth } from '@/contexts/AuthContext'
import { Trans, Plural, useLingui } from '@lingui/react/macro'
import { t, msg } from '@lingui/core/macro'
import type { MessageDescriptor } from '@lingui/core'
import { LOCALES, getActiveLocale, setLocale } from '@/lib/i18n'
import { boardsTabVisible, customBoardIds, readShowBoards, withShowBoards } from '@/lib/statsBoards'
import { AnimatePresence, m } from 'motion/react'
import { listItem, Unfold } from '@/components/motion'
import { Note, RowsSkeleton, SameWidth } from '@/components/FormMotion'
import { loadBoardsFlag, loadLocalDashboard, saveBoardsFlag } from '@/components/stats/boards/types'

interface ApiKey {
  id: number
  label: string
  key_preview: string
  created_at: string
  last_used_at: string | null
}

interface ConfirmAsk {
  title: string
  body: string
  action: string
  run: () => void | Promise<void>
}

interface OpdsPin {
  id: number
  label: string
  pin_preview: string
  created_at: string
  last_used_at: string | null
}

type Ask = (a: ConfirmAsk) => void

/** Server feature flags the account and devices sections need. */
function useFeatures() {
  const [nativeApp, setNativeApp] = useState(false)
  const [webIdleDays, setWebIdleDays] = useState(0)
  useEffect(() => {
    let alive = true
    api.get<{ native_app: boolean; web_session_idle_days?: number }>('/meta/features')
      .then(f => { if (alive) { setNativeApp(f.native_app); setWebIdleDays(f.web_session_idle_days ?? 0) } })
      .catch(() => {})
    return () => { alive = false }
  }, [])
  return { nativeApp, webIdleDays }
}

// Each section has its own address (/settings/appearance) and loads its own
// data when it is shown. The order here is the order of the navigation.
const SECTION_IDS = [
  'account', 'access', 'appearance', 'language', 'koreader', 'xteink', 'send-to-device', 'hardcover',
  'notifications', 'share-links', 'import', 'export', 'backup', 'about',
] as const
type SectionId = typeof SECTION_IDS[number]
const isSection = (s: string | undefined | null): s is SectionId => !!s && (SECTION_IDS as readonly string[]).includes(s)

/** Old in-page anchors (/settings#x) that now live in another section. */
const MOVED_ANCHORS: Record<string, SectionId> = {
  devices: 'access',
  'api-tokens': 'access',
}

export function SettingsPage() {
  const { t } = useLingui()
  const location = useLocation()
  const { section } = useParams<{ section?: string }>()
  // One small confirm dialog for every destructive action on these pages.
  const [confirmAsk, setConfirmAsk] = useState<ConfirmAsk | null>(null)

  // /settings, an old /settings#anchor link or an unknown section land on a
  // real section address. The query string is kept (the SSO link callback
  // reports through it).
  if (!isSection(section)) {
    const anchor = location.hash.slice(1)
    const target = isSection(anchor) ? anchor : (MOVED_ANCHORS[anchor] ?? SECTION_IDS[0])
    return <Navigate to={{ pathname: `/settings/${target}`, search: location.search }} replace />
  }

  const labels: Record<SectionId, string> = {
    account: t`Account and security`,
    access: t`Access`,
    appearance: t`Appearance`,
    // The language also sets how dates and numbers are written, and the week start lives here.
    language: t`Language and region`,
    // eslint-disable-next-line lingui/no-unlocalized-strings -- product name
    koreader: 'KOReader',
    xteink: t`Xteink readers`,
    'send-to-device': t`Send to device`,
    // eslint-disable-next-line lingui/no-unlocalized-strings -- product name
    hardcover: 'Hardcover',
    notifications: t`Notifications`,
    'share-links': t`Share links`,
    import: t`Import reading history`,
    export: t`Export catalogue`,
    backup: t`Download my data`,
    about: t`About`,
  }
  const navItems = SECTION_IDS.map(id => ({ id, label: labels[id] }))

  return (
    <AppShell sidebar={<SectionSidebar title={<Trans>Settings</Trans>} />}>
      <SectionLayout
        sidebar
        title={labels[section]}
        eyebrow={<Trans>Settings</Trans>}
        nav={
          <SectionNav
            items={navItems}
            active={section}
            hrefFor={id => `/settings/${id}`}
            label={t`Settings sections`}
            placement="sidebar"
          />
        }
      >
        <div className="flex flex-col gap-12">
          {section === 'account' && <AccountSection />}
          {section === 'access' && <AccessSection ask={setConfirmAsk} />}
          {section === 'appearance' && <AppearanceSection />}
          {section === 'language' && <LanguageSection />}
          {section === 'koreader' && <KOReaderSection />}
          {section === 'xteink' && <XteinkSection />}
          {section === 'send-to-device' && <SendToDeviceSection ask={setConfirmAsk} />}
          {section === 'hardcover' && <HardcoverSection />}
          {section === 'notifications' && <PanelSection><NotificationChannels /></PanelSection>}
          {section === 'share-links' && <PanelSection><ShareLinksOverview /></PanelSection>}
          {section === 'import' && <ImportSection />}
          {section === 'export' && <ExportSection />}
          {section === 'backup' && <BackupSection />}
          {section === 'about' && <AboutSection />}
        </div>
      </SectionLayout>
      <ConfirmDialog ask={confirmAsk} onClose={() => setConfirmAsk(null)} />
    </AppShell>
  )
}

// ── Account and security ─────────────────────────────────────────────────

function AccountSection() {
  const { user, refreshUser } = useAuth()
  const { t } = useLingui()

  // ── SSO linking ────────────────────────────────────────────────────────────
  const sso = useSsoConfig()
  const ssoEnabled = sso?.enabled === true
  const ssoOnly = sso?.only === true
  const [ssoMsg, setSsoMsg] = useState<{ ok: boolean; text: string } | null>(null)
  const [linkingSso, setLinkingSso] = useState(false)
  useEffect(() => {
    const p = new URLSearchParams(window.location.search)
    if (p.get('sso_linked')) {
      setSsoMsg({ ok: true, text: t`SSO sign-in linked to your account.` })
      refreshUser()
      window.history.replaceState({}, '', window.location.pathname)
    }
    const err = p.get('sso_link_error')
    if (err) {
      setSsoMsg({ ok: false, text: err === 'already_linked'
        ? t`That SSO identity is already linked to another account.`
        : t`Could not link SSO. Please try again.` })
      window.history.replaceState({}, '', window.location.pathname)
    }
  }, [])

  async function handleLinkSso() {
    setLinkingSso(true)
    try {
      const r = await api.post<{ login_url: string }>('/auth/oidc/link/start', {})
      window.location.href = r.login_url
    } catch {
      setSsoMsg({ ok: false, text: t`Could not start SSO linking.` })
      setLinkingSso(false)
    }
  }

  // ── Profile ───────────────────────────────────────────────────────────────
  const [profileUsername, setProfileUsername] = useState(user?.username ?? '')
  const [profileEmail, setProfileEmail] = useState(user?.email ?? '')
  const [profileSaving, setProfileSaving] = useState(false)
  const [profileError, setProfileError] = useState<string | null>(null)
  const [profileSuccess, setProfileSuccess] = useState(false)

  useEffect(() => {
    setProfileUsername(user?.username ?? '')
    setProfileEmail(user?.email ?? '')
  }, [user])

  const profileChanged = profileUsername !== (user?.username ?? '') || profileEmail !== (user?.email ?? '')

  async function handleProfileSubmit(e: React.FormEvent) {
    e.preventDefault()
    setProfileError(null)
    setProfileSuccess(false)
    setProfileSaving(true)
    try {
      await api.put('/auth/me', { username: profileUsername, email: profileEmail })
      await refreshUser()
      setProfileSuccess(true)
      setTimeout(() => setProfileSuccess(false), 3000)
    } catch (err) {
      setProfileError(err instanceof Error ? err.message : t`Failed to save`)
    } finally {
      setProfileSaving(false)
    }
  }

  // ── Password ──────────────────────────────────────────────────────────────
  const [currentPassword, setCurrentPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [showPasswords, setShowPasswords] = useState(false)
  const [pwSaving, setPwSaving] = useState(false)
  const [pwError, setPwError] = useState<string | null>(null)
  const [pwSuccess, setPwSuccess] = useState(false)
  const [pwRevokeCredentials, setPwRevokeCredentials] = useState(false)

  async function handlePasswordSubmit(e: React.FormEvent) {
    e.preventDefault()
    setPwError(null)
    setPwSuccess(false)
    if (newPassword !== confirmPassword) { setPwError(t`Passwords do not match`); return }
    if (newPassword.length < 8) { setPwError(t`Password must be at least 8 characters`); return }
    setPwSaving(true)
    try {
      await api.put('/auth/me/password', {
        current_password: currentPassword,
        new_password: newPassword,
        revoke_credentials: pwRevokeCredentials,
      })
      setPwSuccess(true)
      setTimeout(() => setPwSuccess(false), 4000)
      setCurrentPassword(''); setNewPassword(''); setConfirmPassword('')
      if (pwRevokeCredentials) {
        // The Access section loads its own lists when it is opened.
        setPwRevokeCredentials(false)
      }
    } catch (err: unknown) {
      setPwError(err instanceof Error ? err.message : t`Failed to change password`)
    } finally {
      setPwSaving(false)
    }
  }

  return (
        <PanelSection>
          <div className="divide-y divide-border/70">

            {/* Profile */}
            <div className="py-6 first:pt-0 last:pb-0">
              <form onSubmit={handleProfileSubmit} className="flex flex-col sm:flex-row gap-3 sm:items-end">
                <div className="flex-1 w-full grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <div>
                    <FormLabel htmlFor="profile-username"><Trans>Username</Trans></FormLabel>
                    <Input
                      id="profile-username"
                      type="text"
                      value={profileUsername}
                      onChange={e => setProfileUsername(e.target.value)}
                      required
                    />
                  </div>
                  <div>
                    <FormLabel htmlFor="profile-email"><Trans>Email</Trans></FormLabel>
                    <Input
                      id="profile-email"
                      type="email"
                      value={profileEmail}
                      onChange={e => setProfileEmail(e.target.value)}
                      required
                    />
                  </div>
                </div>
                <Pill
                  type="submit"
                  disabled={profileSaving || !profileChanged}
                  variant="primary" className="shrink-0"
                >
                  <SameWidth active={profileSaving ? 1 : 0}>
                    {[t`Save changes`, <><RefreshCw className="w-3.5 h-3.5 animate-spin" />{t`Saving…`}</>]}
                  </SameWidth>
                </Pill>
              </form>
              <Note value={profileError}>{e => <p className="text-[13px] text-destructive pt-2">{e}</p>}</Note>
              <Unfold open={profileSuccess}><p className="text-[13px] text-success pt-2"><Trans>Profile updated</Trans></p></Unfold>
            </div>

            {/* Password */}
            <div className="py-6 first:pt-0 last:pb-0">
              <p className="text-[15px] font-semibold text-foreground mb-3"><Trans>Change password</Trans></p>
              {ssoOnly ? (
                <p className="text-sm text-muted-foreground max-w-sm">
                  <Trans>Password sign-in is turned off on this server. You sign in through
                  your identity provider.</Trans>
                </p>
              ) : user?.auth_source === 'oidc' ? (
                <p className="text-sm text-muted-foreground max-w-sm">
                  <Trans>You're signed in via SSO. Manage your credentials at your identity
                  provider; there's no Tome password to change.</Trans>
                </p>
              ) : (
              <form onSubmit={handlePasswordSubmit} className="space-y-3 max-w-sm">
                <PasswordField
                  label={t`Current password`}
                  value={currentPassword}
                  onChange={setCurrentPassword}
                  show={showPasswords}
                  onToggleShow={() => setShowPasswords(v => !v)}
                  showToggle
                />
                <PasswordField label={t`New password`} value={newPassword} onChange={setNewPassword} show={showPasswords} />
                <PasswordField
                  label={t`Confirm new password`}
                  value={confirmPassword}
                  onChange={setConfirmPassword}
                  show={showPasswords}
                  error={!!(pwError && confirmPassword && newPassword !== confirmPassword)}
                />
                <Checkbox
                  checked={pwRevokeCredentials}
                  onChange={e => setPwRevokeCredentials(e.target.checked)}
                  label={t`Also revoke my API tokens, plugin keys and OPDS PINs`}
                  description={t`Devices and scripts that use them stop working until you set them up again.`}
                />
                <Note value={pwError} gap={12}>{e => <p className="text-[13px] text-destructive pt-0.5">{e}</p>}</Note>
                <Unfold open={pwSuccess} gap={12}><p className="text-[13px] text-success pt-0.5"><Trans>Password updated successfully</Trans></p></Unfold>
                <div className="pt-1">
                  <Pill
                    type="submit"
                    disabled={pwSaving || !currentPassword || !newPassword || !confirmPassword}
                    variant="secondary"
                  >
                    <SameWidth active={pwSaving ? 1 : 0}>
                      {[t`Update password`, <><RefreshCw className="w-3.5 h-3.5 animate-spin" />{t`Saving…`}</>]}
                    </SameWidth>
                  </Pill>
                </div>
              </form>
              )}
            </div>

            {/* SSO linking */}
            {ssoEnabled && (
              <div className="py-6 first:pt-0 last:pb-0">
                <p className="text-[15px] font-semibold text-foreground mb-3"><Trans>Single sign-on</Trans></p>
                <Note value={ssoMsg}>{msg => (
                  <div className={cn(
                    'flex items-center gap-2 text-sm p-3 rounded-lg mb-3 border',
                    msg.ok
                      ? 'text-success bg-success/10 border-success/20'
                      : 'text-destructive bg-destructive/10 border-destructive/20'
                  )}>
                    {msg.ok ? <Check className="w-4 h-4 shrink-0" /> : <AlertTriangle className="w-4 h-4 shrink-0" />}
                    {msg.text}
                  </div>
                )}</Note>
                {user?.oidc_linked ? (
                  <p className="flex items-center gap-2 text-sm text-muted-foreground">
                    <Check className="w-4 h-4 text-success" />
                    <Trans>Your account is linked to SSO. You can sign in with your identity provider.</Trans>
                  </p>
                ) : (
                  <div className="space-y-3 max-w-sm">
                    <p className="text-sm text-muted-foreground">
                      {ssoOnly
                        ? <Trans>This account is not linked to your identity provider yet. Password sign-in is turned off on this server, so link it now: without the link you cannot sign in again after signing out.</Trans>
                        : user?.auth_source === 'oidc'
                        ? <Trans>Link your identity provider to this account so you can sign in with SSO. Your existing login keeps working.</Trans>
                        : <Trans>Link your identity provider to this account so you can sign in with SSO. Your existing login and password keep working.</Trans>}
                    </p>
                    <Pill
                      onClick={handleLinkSso}
                      disabled={linkingSso}
                      variant="secondary"
                    >
                      {linkingSso ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Key className="w-3.5 h-3.5" />}
                      <Trans>Link SSO</Trans>
                    </Pill>
                  </div>
                )}
              </div>
            )}
          </div>
        </PanelSection>
  )
}

/** Quick Connect: authorize a new device by the code it shows, or show a QR code for the app. */
function QuickConnectBlock({ onConnected }: { onConnected: () => void }) {
  const { t } = useLingui()
  const { nativeApp } = useFeatures()

  // ── Quick Connect ─────────────────────────────────────────────────────────
  const [qcCode, setQcCode] = useState('')
  const [qcAuthorizing, setQcAuthorizing] = useState(false)
  const [qcError, setQcError] = useState<string | null>(null)
  const [qcSuccess, setQcSuccess] = useState(false)
  const [showConnectPhone, setShowConnectPhone] = useState(false)

  async function handleQcAuthorize(e: React.FormEvent) {
    e.preventDefault()
    setQcError(null)
    setQcSuccess(false)
    const code = qcCode.trim().toUpperCase()
    if (code.length !== 6) { setQcError(t`Code must be 6 characters`); return }
    setQcAuthorizing(true)
    try {
      await api.post('/auth/quick-connect/authorize', { code })
      setQcSuccess(true)
      setQcCode('')
      onConnected()
      setTimeout(() => setQcSuccess(false), 5000)
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : t`Failed to authorize`
      if (msg.includes('not found') || msg.includes('Not Found')) setQcError(t`Code not found. Check the code and try again.`)
      else if (msg.includes('expired')) setQcError(t`Code has expired. Ask the other device to generate a new one.`)
      else if (msg.includes('already authorized')) setQcError(t`Code was already authorized.`)
      else setQcError(msg)
    } finally {
      setQcAuthorizing(false)
    }
  }

  return (
            <div className="py-6 first:pt-0 last:pb-0">
              <div className="mb-4">
                <div>
                  <p className="text-[15px] font-semibold text-foreground"><Trans>Quick Connect</Trans></p>
                  <p className="text-[13px] text-muted-foreground mt-0.5">
                    {nativeApp
                      ? <Trans>Sign in on a new device without entering your password. Show a QR code for the Tome app, or enter the 6-character code a new device displays when you tap "Quick Connect" on its login screen.</Trans>
                      : <Trans>Sign in on a new device without entering your password. On the new device, tap "Quick Connect" on the login screen to get a 6-character code, then enter it here.</Trans>}
                  </p>
                </div>
              </div>
              {nativeApp && (
                <>
                  <Pill
                    type="button"
                    onClick={() => setShowConnectPhone(true)}
                    variant="secondary" className="mb-4"
                  >
                    <QrCode className="w-3.5 h-3.5" />
                    <Trans>Connect a phone</Trans>
                  </Pill>
                  <AnimatePresence>
                    {showConnectPhone && <ConnectPhoneModal key="connect-phone" onClose={() => { setShowConnectPhone(false); onConnected() }} />}
                  </AnimatePresence>
                </>
              )}
              <form onSubmit={handleQcAuthorize} className="flex items-end gap-2 max-w-sm">
                <div className="flex-1">
                  <FormLabel htmlFor="qc-code"><Trans>Code from new device</Trans></FormLabel>
                  <Input
                    id="qc-code"
                    type="text"
                    value={qcCode}
                    onChange={e => setQcCode(e.target.value.toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 6))}
                    placeholder="ABC123"
                    maxLength={6}
                    spellCheck={false}
                    className="font-mono tracking-widest uppercase"
                  />
                </div>
                <Pill
                  type="submit"
                  disabled={qcAuthorizing || qcCode.trim().length !== 6}
                  variant="secondary" className="shrink-0"
                >
                  <SameWidth active={qcAuthorizing ? 1 : 0}>
                    {[t`Authorize`, <><Loader2 className="w-3.5 h-3.5 animate-spin" />{t`Authorizing...`}</>]}
                  </SameWidth>
                </Pill>
              </form>
              <Note value={qcError}>{e => <p className="text-[13px] text-destructive pt-2">{e}</p>}</Note>
              <Unfold open={qcSuccess}>
                <div className="flex items-center gap-1.5 text-[13px] text-success pt-2">
                  <CheckCircle className="w-3.5 h-3.5" />
                  <Trans>Device authorized. The new device is now signed in.</Trans>
                </div>
              </Unfold>
            </div>
  )
}

// ── Connected devices ────────────────────────────────────────────────────

function DevicesBlock({ ask, reloadKey }: { ask: Ask; reloadKey: number }) {
  const { user, logout } = useAuth()
  const { t, i18n } = useLingui()
  const { webIdleDays } = useFeatures()

  // ── Connected devices ─────────────────────────────────────────────────────
  const [clientDevices, setClientDevices] = useState<ClientDevice[] | null>(null) // null = loading
  const [clientDevicesAllUsers, setClientDevicesAllUsers] = useState(false)
  const [clientDevicesTick, setClientDevicesTick] = useState(0)
  const [clientDevicesAll, setClientDevicesAll] = useState(false)
  // The request the list on screen answers; while a newer one runs the list stays, dimmed.
  const devicesWanted = `${clientDevicesAllUsers}-${clientDevicesTick}-${reloadKey}`
  const [devicesShown, setDevicesShown] = useState(devicesWanted)

  useEffect(() => {
    let alive = true
    listDevices(clientDevicesAllUsers)
      .then(list => { if (alive) { setClientDevices(list); setDevicesShown(devicesWanted) } })
      .catch(() => { if (alive) { setClientDevices([]); setDevicesShown(devicesWanted) } })
    return () => { alive = false }
  }, [clientDevicesAllUsers, clientDevicesTick, reloadKey, devicesWanted])

  function handleRevokeClientDevice(d: ClientDevice) {
    const name = d.name
    if (d.current) {
      ask({
        title: t`Sign out of this browser?`,
        body: t`You will have to sign in again here.`,
        action: t`Sign out`,
        run: async () => {
          await revokeDevice(d.id).catch(() => {})
          logout()
        },
      })
      return
    }
    ask({
      title: t`Revoke "${name}"?`,
      body: t`It is signed out immediately and has to sign in again.`,
      action: t`Revoke`,
      run: async () => {
        try {
          await revokeDevice(d.id)
        } finally {
          setClientDevicesTick(n => n + 1)
        }
      },
    })
  }

  return (
        <AccessBlock title={t`Connected devices`}>
            <div>
              <div className="space-y-3">
                <div className="flex items-start justify-between gap-3">
                  <p className="text-[13px] text-muted-foreground">
                    <Trans>Browsers and phones signed in to your account. They stay signed in until you sign out there or revoke them here, which signs them out immediately.</Trans>
                    {webIdleDays > 0 && (
                      <> <Trans>A browser that is not used for {webIdleDays} days is signed out on its own.</Trans></>
                    )}
                  </p>
                  {user?.is_admin && (
                    <label className="flex items-center gap-2 text-[13px] text-muted-foreground cursor-pointer select-none shrink-0">
                      <button
                        type="button"
                        role="switch"
                        aria-checked={clientDevicesAllUsers}
                        onClick={() => setClientDevicesAllUsers(v => !v)}
                        className={cn(
                          'relative w-8 h-[18px] rounded-full transition-colors duration-200 shrink-0 touch-feedback', PRESS,
                          clientDevicesAllUsers ? 'bg-primary' : 'bg-muted-foreground/30'
                        )}
                      >
                        <span className={cn(
                          'absolute left-0 top-0.5 w-3.5 h-3.5 rounded-full bg-white transition-transform duration-200 ease-(--spring)',
                          clientDevicesAllUsers ? 'translate-x-[16px]' : 'translate-x-0.5'
                        )} />
                      </button>
                      <Trans>All users</Trans>
                    </label>
                  )}
                </div>

                {clientDevices === null ? (
                  <RowsSkeleton rows={3} rowClassName="h-[45px] px-3" />
                ) : clientDevices.length === 0 ? (
                  <p className="text-[13px] text-muted-foreground py-2">
                    <Trans>No devices connected yet. Use "Connect a phone" under Quick Connect to sign the Tome app in.</Trans>
                  </p>
                ) : (
                  <div className={cn('border-y border-border/70 text-[13px] divide-y divide-border/70 transition-opacity duration-150', devicesShown !== devicesWanted && 'opacity-50')}>
                    {/* One template for both modes so nothing shifts when the admin toggle flips;
                        the Owner column is simply empty until "All users" is on. */}
                    <div className="hidden sm:grid grid-cols-[12rem_11rem_5.5rem_5.5rem_minmax(4rem,1fr)_2rem] px-3 py-2 text-[12px] font-bold uppercase tracking-[0.1em] text-muted-foreground">
                      <span><Trans>Device</Trans></span>
                      <span><Trans>System</Trans></span>
                      <span><Trans>Last seen</Trans></span>
                      <span><Trans>Added</Trans></span>
                      <span>{clientDevicesAllUsers && user?.is_admin && <Trans>Owner</Trans>}</span>
                      <span />
                    </div>
                    <AnimatePresence initial={false}>
                    {clientDevices.slice(0, LIST_PREVIEW).map(d => (
                      <m.div key={d.id} {...listItem}>{deviceRow(d)}</m.div>
                    ))}
                    </AnimatePresence>
                    <Unfold open={clientDevicesAll && clientDevices.length > LIST_PREVIEW} className="divide-y divide-border/70">
                      <AnimatePresence initial={false}>
                      {clientDevices.slice(LIST_PREVIEW).map(d => (
                        <m.div key={d.id} {...listItem}>{deviceRow(d)}</m.div>
                      ))}
                      </AnimatePresence>
                    </Unfold>
                  </div>
                )}
                {clientDevices && clientDevices.length > LIST_PREVIEW && (
                  <ShowMore all={clientDevicesAll} hidden={clientDevices.length - LIST_PREVIEW} onToggle={() => setClientDevicesAll(v => !v)} />
                )}
              </div>
            </div>
        </AccessBlock>
  )

  function deviceRow(d: ClientDevice) {
                      const isRevoked = d.revoked_at !== null
                      return (
                        <div
                          className={cn(
                            'flex sm:grid sm:grid-cols-[12rem_11rem_5.5rem_5.5rem_minmax(4rem,1fr)_2rem] items-center gap-2 sm:gap-0 px-3 py-2.5 transition-opacity duration-200',
                            isRevoked && 'opacity-50'
                          )}
                        >
                          {/* Phones drop the other columns, so the name cell takes the row
                              (delete icon at the edge) and carries system + last seen as a
                              second line: otherwise every row reads "Browser". */}
                          <div className="min-w-0 flex-1 sm:flex-none pr-4">
                          <span className="flex items-center gap-1.5 font-medium text-foreground truncate min-w-0">
                            {d.kind === 'web'
                              ? <Monitor className="w-3.5 h-3.5 text-muted-foreground shrink-0" />
                              : <Smartphone className="w-3.5 h-3.5 text-muted-foreground shrink-0" />}
                            <span className="truncate">{d.name}</span>
                            {d.current && (
                              <span className="shrink-0 px-1.5 py-0.5 rounded-full text-[12px] font-medium bg-primary/10 text-primary">
                                <Trans>This browser</Trans>
                              </span>
                            )}
                            {d.app_version && (
                              // "0.1 (1)" → show "0.1", keep the build number in the tooltip
                              <span className="text-muted-foreground font-normal shrink-0" title={d.app_version}>
                                {d.app_version.replace(/\s*\(.*\)\s*$/, '')}
                              </span>
                            )}
                            {isRevoked && (
                              <span className="shrink-0 px-1.5 py-0.5 rounded-full text-[12px] font-medium bg-secondary text-muted-foreground">
                                <Trans>Revoked</Trans>
                              </span>
                            )}
                          </span>
                          <span className="sm:hidden mt-0.5 block truncate pl-5 text-[12px] text-muted-foreground">
                            {(() => {
                              const when = d.last_seen_at ? relativeTime(d.last_seen_at) : t`Never`
                              const seen = t`Last seen: ${when}`
                              return d.platform ? `${d.platform} · ${seen}` : seen
                            })()}
                          </span>
                          </div>
                          <span className="text-muted-foreground hidden sm:block truncate pr-4">{d.platform ?? '-'}</span>
                          <span className="text-muted-foreground hidden sm:block shrink-0">
                            {d.last_seen_at ? relativeTime(d.last_seen_at) : t`Never`}
                          </span>
                          <span className="text-muted-foreground hidden sm:block shrink-0">
                            {new Date(d.created_at).toLocaleDateString(i18n.locale)}
                          </span>
                          <span className="text-muted-foreground truncate hidden sm:block">
                            {clientDevicesAllUsers && user?.is_admin ? d.username : ''}
                          </span>
                          <span className="flex justify-end shrink-0">
                            {!isRevoked && (
                              <Pill
                                icon
                                variant="destructive"
                                onClick={() => handleRevokeClientDevice(d)}
                                title={d.current ? t`Sign out` : t`Revoke`}
                                aria-label={d.current ? t`Sign out` : t`Revoke`}
                                className="h-8 w-8"
                              >
                                <Trash2 className="w-3.5 h-3.5" />
                              </Pill>
                            )}
                          </span>
                        </div>
                      )
  }
}

// ── Access ───────────────────────────────────────────────────────────────

/** Every way in to this account other than the password, in one place. */
function AccessSection({ ask }: { ask: Ask }) {
  const [devicesTick, setDevicesTick] = useState(0)
  return (
    <PanelSection description={<Trans>Everything that can sign in to your account besides your password: devices, the KOReader plugin, OPDS readers, KOReader's progress sync and scripts.</Trans>}>
      <div className="divide-y divide-border/70">
        <QuickConnectBlock onConnected={() => setDevicesTick(n => n + 1)} />
        <DevicesBlock ask={ask} reloadKey={devicesTick} />
        <PluginKeysBlock />
        <OpdsPinsBlock />
        <KosyncPasswordBlock />
        <ApiTokensBlock ask={ask} />
      </div>
    </PanelSection>
  )
}

/** One kind of credential inside Access: a title, one line on what it is for, its controls. */
function AccessBlock({ title, description, action, children }: {
  title: React.ReactNode
  description?: React.ReactNode
  action?: React.ReactNode
  children?: React.ReactNode
}) {
  return (
    <div className="py-6 first:pt-0 last:pb-0 space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2">
        <div className="min-w-0 flex-1 basis-64">
          <p className="text-[15px] font-semibold text-foreground">{title}</p>
          {description && <p className="text-[13px] text-muted-foreground mt-0.5 max-w-[70ch]">{description}</p>}
        </div>
        {action && <div className="shrink-0">{action}</div>}
      </div>
      {children}
    </div>
  )
}

// ── Appearance ───────────────────────────────────────────────────────────

function AppearanceSection() {
  const { t } = useLingui()

  // ── Theme ─────────────────────────────────────────────────────────────────
  const [activeTheme, setActiveTheme] = useState<ThemeId>(getStoredTheme)
  const [customThemes, setCustomThemes] = useState<CustomTheme[]>(loadCustomThemes)

  function handleThemeSelect(id: ThemeId) {
    switchTheme(id)
    setActiveTheme(id)
  }

  function handleDeleteCustomTheme(id: string) {
    deleteCustomTheme(id)
    setCustomThemes(loadCustomThemes())
    if (activeTheme === id) {
      switchTheme('light')
      setActiveTheme('light')
    }
  }

  // ── Add custom theme form ─────────────────────────────────────────────────
  const [customFormOpen, setCustomFormOpen] = useState(false)
  const [customName, setCustomName] = useState('')
  const [customColors, setCustomColors] = useState('')
  const [customDark, setCustomDark] = useState(false)
  const [customError, setCustomError] = useState<string | null>(null)

  const parsedPreview = useMemo(() => parseThemeColors(customColors), [customColors])

  function handleAddCustomTheme() {
    setCustomError(null)
    if (!customName.trim()) { setCustomError(t`Theme name is required`); return }
    const vars = parseThemeColors(customColors)
    if (!vars) { setCustomError(t`Must be exactly 10 comma-separated hex values (e.g. #1E1E2E)`); return }
    const id = `custom-${Date.now()}`
    const theme: CustomTheme = { id, label: customName.trim(), dark: customDark, colors: customColors }
    saveCustomTheme(theme)
    setCustomThemes(loadCustomThemes())
    switchTheme(id as ThemeId)
    setActiveTheme(id as ThemeId)
    setCustomName('')
    setCustomColors('')
    setCustomDark(false)
    setCustomFormOpen(false)
  }

  return (
        <PanelSection>
          {/* One ring for every theme card, built-in and custom: it glides to the picked one. */}
          <GlideGroup>

          {/* Built-in themes - neutral core + warm pair */}
          {([[t`Core`, 'core'], [t`Warm`, 'warm']] as const).map(([groupLabel, group]) => (
            <div key={group} className="mt-4">
              <p className="text-[13px] text-muted-foreground mb-1.5">{groupLabel}</p>
              <div className="grid grid-cols-3 sm:grid-cols-4 gap-2">
                {THEMES.filter(t => t.group === group).map(theme => {
                  const active = activeTheme === theme.id
                  return (
                    <div key={theme.id} className="relative">
                    <button
                      onClick={() => handleThemeSelect(theme.id)}
                      className={cn(
                        'group relative block w-full rounded-lg overflow-hidden transition-[box-shadow] duration-150 touch-feedback', PRESS,
                        active
                          ? 'shadow-md'
                          : 'ring-1 ring-border hover:ring-primary/40 hover:shadow-sm'
                      )}
                      title={theme.label}
                    >
                      <div className="h-10 w-full flex items-end p-1.5 gap-1" style={{ background: theme.preview.bg }}>
                        <div className="flex-1 h-4 rounded opacity-90" style={{ background: theme.preview.card }} />
                        <div className="w-2.5 h-2.5 rounded-full shrink-0" style={{ background: theme.preview.primary }} />
                      </div>
                      <div className="px-2 py-1.5 flex items-center justify-between gap-1" style={{ background: theme.preview.card }}>
                        <span className="text-[13px] font-medium leading-tight truncate" style={{ color: theme.preview.text }}>
                          {theme.label}
                        </span>
                        {active && <Check className="w-3.5 h-3.5 shrink-0" style={{ color: theme.preview.primary }} />}
                      </div>
                    </button>
                    {active && <Glide radius={8} className="ring-2 ring-primary ring-offset-2 ring-offset-background" />}
                    </div>
                  )
                })}
              </div>
            </div>
          ))}

          {/* Custom themes */}
          {customThemes.length > 0 && (
            <div className="mt-3 grid grid-cols-3 sm:grid-cols-4 gap-2">
              <AnimatePresence initial={false}>
              {customThemes.map(theme => {
                const active = activeTheme === theme.id
                const vars = parseThemeColors(theme.colors)
                const bg = vars?.['--background'] ?? '#888'
                const card = vars?.['--card'] ?? '#999'
                const primary = vars?.['--primary'] ?? '#fff'
                const text = vars?.['--foreground'] ?? '#fff'
                return (
                  <m.div key={theme.id} {...listItem} className="relative group">
                    <button
                      onClick={() => handleThemeSelect(theme.id as ThemeId)}
                      className={cn(
                        'block w-full rounded-lg overflow-hidden transition-[box-shadow] duration-150 touch-feedback', PRESS,
                        active
                          ? 'shadow-md'
                          : 'ring-1 ring-border hover:ring-primary/40 hover:shadow-sm'
                      )}
                      title={theme.label}
                    >
                      <div className="h-10 w-full flex items-end p-1.5 gap-1" style={{ background: bg }}>
                        <div className="flex-1 h-4 rounded opacity-90" style={{ background: card }} />
                        <div className="w-2.5 h-2.5 rounded-full shrink-0" style={{ background: primary }} />
                      </div>
                      <div className="px-2 py-1.5 flex items-center justify-between gap-1" style={{ background: card }}>
                        <span className="text-[13px] font-medium leading-tight truncate" style={{ color: text }}>
                          {theme.label}
                        </span>
                        {active && <Check className="w-3.5 h-3.5 shrink-0" style={{ color: primary }} />}
                      </div>
                    </button>
                    {active && <Glide radius={8} className="ring-2 ring-primary ring-offset-2 ring-offset-background" />}
                    <button
                      onClick={() => handleDeleteCustomTheme(theme.id)}
                      className={`absolute z-[1] -top-2 -right-2 w-5 h-5 rounded-full bg-destructive text-white flex items-center justify-center opacity-0 group-hover:opacity-100 focus-visible:opacity-100 [@media(hover:none)]:opacity-100 transition-[opacity,transform] duration-150 shadow-sm touch-feedback ${PRESS}`}
                      title={t`Delete theme`}
                      aria-label={t`Delete theme`}
                    >
                      <X className="w-3 h-3" />
                    </button>
                  </m.div>
                )
              })}
              </AnimatePresence>
            </div>
          )}
          </GlideGroup>

          {/* Add custom theme */}
          <div className="mt-5">
            <Pill
              onClick={() => setCustomFormOpen(v => !v)}
              variant="secondary"
            >
              <Plus className="w-3.5 h-3.5" />
              <Trans>Add custom theme</Trans>
              <ChevronDown className={cn('w-3.5 h-3.5 transition-transform duration-200 ease-(--spring)', customFormOpen && 'rotate-180')} />
            </Pill>

            <Unfold open={customFormOpen}>
              <div className="mt-5 space-y-4 max-w-2xl">
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-x-3 gap-y-4 sm:items-end">
                  <div>
                    <FormLabel htmlFor="custom-theme-name"><Trans>Theme name</Trans></FormLabel>
                    <Input
                      id="custom-theme-name"
                      type="text"
                      value={customName}
                      onChange={e => setCustomName(e.target.value)}
                      placeholder={t`My theme`}
                    />
                  </div>
                  <Checkbox
                    checked={customDark}
                    onChange={e => setCustomDark(e.target.checked)}
                    label={<Trans>Dark theme</Trans>}
                    description={<Trans>Turn on when the background is dark, so the parts made for dark mode use their dark look.</Trans>}
                    className="sm:pb-0.5"
                  />
                </div>

                <div>
                  <FormLabel htmlFor="custom-theme-colors" hint={<Trans>10 hex values, comma-separated</Trans>}>
                    <Trans>Colors</Trans>
                  </FormLabel>
                  <Textarea
                    id="custom-theme-colors"
                    value={customColors}
                    onChange={e => { setCustomColors(e.target.value); setCustomError(null) }}
                    // eslint-disable-next-line lingui/no-unlocalized-strings -- example hex values
                    placeholder="#1E1E2E, #CDD6F4, #313244, #CBA6F7, #1E1E2E, #45475A, #A6ADC8, #313244, #585B70, #F38BA8"
                    rows={2}
                    className="min-h-[60px] font-mono text-[13px] resize-none"
                    spellCheck={false}
                  />
                  <p className="text-[13px] text-muted-foreground mt-1.5">
                    <Trans>Order: background, foreground, card, primary, primary-foreground, muted, muted-foreground, accent, border, destructive</Trans>
                  </p>
                </div>

                {/* Live preview */}
                <Note value={parsedPreview} gap={16}>{parsedPreview => (
                  <div className="flex items-center gap-3">
                    <span className="text-[13px] text-muted-foreground shrink-0"><Trans>Preview:</Trans></span>
                    <div
                      className="flex items-center gap-1.5 rounded-lg px-3 py-2 border"
                      style={{
                        background: parsedPreview['--background'],
                        borderColor: parsedPreview['--border'],
                      }}
                    >
                      <div className="w-6 h-6 rounded" style={{ background: parsedPreview['--card'] }} />
                      <div className="w-4 h-4 rounded-full" style={{ background: parsedPreview['--primary'] }} />
                      <span className="text-xs font-medium" style={{ color: parsedPreview['--foreground'] }}>
                        {customName || t`Preview`}
                      </span>
                    </div>
                  </div>
                )}</Note>

                <Note value={customError} gap={16}>{e => <p className="text-[13px] text-destructive">{e}</p>}</Note>

                <Pill
                  onClick={handleAddCustomTheme}
                  variant="primary"
                >
                  <Plus className="w-3.5 h-3.5" />
                  <Trans>Add theme</Trans>
                </Pill>
              </div>
            </Unfold>
          </div>

          <StatsBoardsSetting />

        </PanelSection>
  )
}

/**
 * Stats › Boards: on, the customisable grid from earlier versions is a Boards
 * tab listing every board, the shipped defaults included; off, there is no
 * Boards tab and the saved boards are kept. Never set, it shows on exactly when
 * a board is the reader's own (the tab is there then), so it reads as the page
 * does. Kept in the saved dashboard blob (`showBoards`) so it follows the
 * account; this is the only place that writes the flag, it always writes an
 * explicit true or false, and it changes nothing else in the blob.
 */
function StatsBoardsSetting() {
  const [on, setOn] = useState(() => boardsTabVisible(loadBoardsFlag(), customBoardIds(loadLocalDashboard()?.tabs)))
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState(false)
  // A flip before the first answer arrives wins over that answer.
  const touched = useRef(false)
  useEffect(() => {
    let alive = true
    api.get<{ data: unknown }>('/stats/dashboard')
      .then(r => {
        if (!alive || touched.current) return
        const flag = readShowBoards(r.data)
        const saved = (r.data as { tabs?: unknown } | null)?.tabs
        const tabs = Array.isArray(saved) && saved.length > 0 ? saved : loadLocalDashboard()?.tabs
        setOn(boardsTabVisible(flag, customBoardIds(tabs)))
        saveBoardsFlag(flag)
      })
      .catch(() => {})
    return () => { alive = false }
  }, [])

  async function toggle() {
    const next = !on
    touched.current = true
    setOn(next)
    setBusy(true)
    setFailed(false)
    try {
      // Written onto the server's current blob, so boards saved from another
      // browser meanwhile are kept as they are.
      const r = await api.get<{ data: unknown }>('/stats/dashboard')
      await api.put('/stats/dashboard', { data: withShowBoards(r.data, next) })
      saveBoardsFlag(next)
    } catch {
      setOn(!next)
      setFailed(true)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="mt-6 pt-5 border-t border-border/70">
      <p className="text-[13px] text-muted-foreground mb-3"><Trans>Stats</Trans></p>
      <div className="flex items-center justify-between gap-3 max-w-2xl">
        <div>
          <p id="stats-boards-label" className="text-sm text-foreground"><Trans>Show Boards</Trans></p>
          <p className="text-[13px] text-muted-foreground mt-0.5">
            <Trans>The customisable grid from earlier versions, as an extra tab on Stats. Turning it off hides the tab; your boards are kept.</Trans>
          </p>
          <Unfold open={failed}><p className="text-[13px] text-destructive pt-1"><Trans>Couldn’t save. Try again.</Trans></p></Unfold>
        </div>
        <button
          type="button"
          role="switch"
          aria-checked={on}
          aria-labelledby="stats-boards-label"
          disabled={busy}
          onClick={() => void toggle()}
          className={cn(
            'relative w-9 h-5 rounded-full transition-colors duration-200 shrink-0 touch-feedback', PRESS,
            on ? 'bg-primary' : 'bg-muted-foreground/30'
          )}
        >
          <span className={cn(
            'absolute left-0 top-0.5 w-4 h-4 rounded-full bg-white transition-transform duration-200 ease-(--spring) motion-reduce:transition-none',
            on ? 'translate-x-[18px]' : 'translate-x-0.5'
          )} />
        </button>
      </div>
    </div>
  )
}

// ── Language and region ─────────────────────────────────────────────────────────

function LanguageSection() {
  const { t } = useLingui()
  const [activeLocale, setActiveLocale] = useState<string>(getActiveLocale)

  async function handleLocaleSelect(code: string) {
    // The pill moves at once; the catalogue loads behind it.
    const was = activeLocale
    setActiveLocale(code)
    try { await setLocale(code) } catch { setActiveLocale(was) }
  }

  return (
      <div className="space-y-10">
        {/* Pills work up to roughly a dozen locales; if the list outgrows a
        row or two, swap back to a (styled) select. Labels are the
        language's own name and stay untranslated on purpose. */}
        <PanelSection
          title={<Trans>Language</Trans>}
          description={<Trans>The app's words, and how it writes dates and numbers.</Trans>}
        >
          <PillGroup
            aria-label={t`Language`}
            value={activeLocale}
            onChange={code => void handleLocaleSelect(code)}
            className="gap-2"
            options={LOCALES.map(l => ({ value: l.code, label: <span lang={l.code}>{l.label}</span> }))}
          />
          <p className="text-[13px] text-muted-foreground mt-3">
            <Trans>Translations are community-maintained. Anything not yet translated is shown in English.</Trans>
          </p>
        </PanelSection>
        <WeekStartSetting />
      </div>
  )
}

/** The first day of the reader's week: goals' weeks, their marks and grids follow it. */
function WeekStartSetting() {
  const { user, refreshUser } = useAuth()
  const { i18n } = useLingui()
  const [saving, setSaving] = useState<WeekStart | null>(null)
  const [failed, setFailed] = useState(false)
  const value: WeekStart = saving ?? (user?.week_start === 'sunday' ? 'sunday' : 'monday')
  // The day names in the app's language (Nov 16 and 15, 2026 are a Monday and a Sunday).
  const day = (iso: string) => new Date(iso + 'T12:00:00').toLocaleDateString(i18n.locale, { weekday: 'long' })
  const pick = (next: WeekStart) => {
    if (next === value) return
    setSaving(next)
    setFailed(false)
    saveWeekStart(next)
      .then(() => refreshUser())
      .catch(() => setFailed(true))
      .finally(() => setSaving(null))
  }
  return (
    <PanelSection
      title={<Trans>Week starts on</Trans>}
      description={<Trans>Weeks start on this day across the web app: reading goals, the weekly streak, the calendar and the Stats charts by weekday.</Trans>}
    >
      <PillGroup
        aria-label={t`Week starts on`}
        value={value}
        onChange={pick}
        options={[
          { value: 'monday', label: day('2026-11-16') },
          { value: 'sunday', label: day('2026-11-15') },
        ]}
      />
      <Unfold open={failed}><p role="alert" className="pt-3 text-[13px] text-destructive"><Trans>Could not save the week start. Try again.</Trans></p></Unfold>
    </PanelSection>
  )
}

// ── KOReader ─────────────────────────────────────────────────────────────

function KOReaderSection() {
  const { user } = useAuth()
  const { t } = useLingui()
  const [showScanCode, setShowScanCode] = useState(false)

  const [pluginDownloading, setPluginDownloading] = useState(false)

  async function handleDownloadPlugin() {
    setPluginDownloading(true)
    try {
      const token = localStorage.getItem('tome_token')
      const backendOrigin = window.location.port === '5173'
        ? window.location.origin.replace(':5173', ':8080')
        : window.location.origin
      const res = await fetch(`/api/plugin/koreader?server_url=${encodeURIComponent(backendOrigin)}`, {
        headers: token ? { Authorization: `Bearer ${token}` } : {},
      })
      if (!res.ok) throw new Error('Download failed')
      const blob = await res.blob()
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = 'tomesync.koplugin.zip'
      document.body.appendChild(a)
      a.click()
      document.body.removeChild(a)
      URL.revokeObjectURL(url)
    } finally {
      setPluginDownloading(false)
    }
  }
  const origin = window.location.origin
  const opdsUrl = `${origin}/opds`
  const kosyncUrl = `${origin}/api/v1`

  return (
        <PanelSection>
          <div className="divide-y divide-border/70">

            {/* OPDS Catalog */}
            <div className="py-6 first:pt-0 last:pb-0 space-y-4">
              <div className="flex items-start justify-between gap-3">
                <div>
                  <p className="text-[15px] font-semibold text-foreground mb-1"><Trans>OPDS catalog</Trans></p>
                  <p className="text-[13px] text-muted-foreground">
                    <Trans>Browse and download your library from KOReader or any OPDS client.</Trans>
                  </p>
                </div>
                <a href={docsLink(DOCS.opds)} target="_blank" rel="noopener noreferrer" className={`shrink-0 inline-flex items-center gap-1 text-[13px] text-muted-foreground hover:text-primary transition-colors touch-feedback ${PRESS}`}>
                  <Trans>Learn more</Trans> <ExternalLink className="w-3 h-3" />
                </a>
              </div>
              <ConnectBlock rows={[
                { label: t`URL`, value: opdsUrl, copy: true },
                { label: t`Username`, value: user?.username ?? '-', copy: true },
                { label: t`Password`, value: t`your Tome password` },
              ]} />
              <p className="text-[13px] text-muted-foreground">
                <Trans>In KOReader: Search &rarr; OPDS catalog &rarr; add catalog with the URL above.</Trans>
              </p>

              <p className="text-[13px] text-muted-foreground">
                <Link to="/settings/access" className="text-primary hover:underline"><Trans>OPDS PINs</Trans></Link>{' '}
                <Trans>are shorter passwords for e-readers.</Trans>
              </p>
            </div>

            <KosyncBlock kosyncUrl={kosyncUrl} />

            {/* TomeSync Plugin */}
            <div className="py-6 first:pt-0 last:pb-0 space-y-4">
              <div className="flex items-start justify-between gap-3">
                <div>
                  <p className="text-[15px] font-semibold text-foreground mb-1"><Trans>TomeSync plugin</Trans></p>
                  <p className="text-[13px] text-muted-foreground">
                    <Trans>Native KOReader plugin. Tracks reading sessions and syncs by book ID. More reliable than KOSync.</Trans>
                  </p>
                </div>
                <div className="flex items-center gap-3 shrink-0">
                  <a href={docsLink(DOCS.koreader)} target="_blank" rel="noopener noreferrer" className={`inline-flex items-center gap-1 text-[13px] text-muted-foreground hover:text-primary transition-colors touch-feedback ${PRESS}`}>
                    <Trans>Learn more</Trans> <ExternalLink className="w-3 h-3" />
                  </a>
                  <PluginVersion />
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-2">
                <Pill
                  onClick={handleDownloadPlugin}
                  disabled={pluginDownloading}
                  variant="primary"
                >
                  <SameWidth active={pluginDownloading ? 1 : 0}>
                    {[<><Download className="w-3.5 h-3.5" />{t`Download plugin ZIP`}</>, <><Loader2 className="w-3.5 h-3.5 animate-spin" />{t`Preparing…`}</>]}
                  </SameWidth>
                </Pill>
                <Pill
                  type="button"
                  onClick={() => setShowScanCode(true)}
                  variant="secondary"
                  title={t`Read the QR code an offline KOReader device shows under TomeSync > Show sync code`}
                >
                  <ScanLine className="w-3.5 h-3.5" />
                  <Trans>Scan a sync code</Trans>
                </Pill>
                <AnimatePresence>
                  {showScanCode && <ScanSyncCodeModal key="scan-sync" onClose={() => setShowScanCode(false)} />}
                </AnimatePresence>
              </div>
              <p className="text-[13px] text-muted-foreground -mt-2">
                <Trans>Device offline but your phone is not? "Show sync code" in the plugin turns the unsent sessions and positions into a QR code you can scan here. The live camera needs HTTPS; on a plain http install, take a photo of the screen and pick it.</Trans>
              </p>

              <SetupGuide />

              <p className="text-[13px] text-muted-foreground">
                <Trans>Each download creates a plugin key; manage them under</Trans>{' '}
                <Link to="/settings/access" className="text-primary hover:underline"><Trans>Access</Trans></Link>
              </p>

              <DeviceInventoryList />
            </div>

          </div>
        </PanelSection>
  )
}

/** App-specific PINs for OPDS clients. */
function OpdsPinsBlock() {
  const { t, i18n } = useLingui()

  const [opdsPins, setOpdsPins] = useState<OpdsPin[]>([])
  const [pinsLoaded, setPinsLoaded] = useState(false)
  const [newPinResult, setNewPinResult] = useState<string | null>(null)
  const [pinLabel, setPinLabel] = useState('KOReader')
  const [pinCreating, setPinCreating] = useState(false)
  const [pinRevoking, setPinRevoking] = useState<number | null>(null)

  useEffect(() => {
    api.get<OpdsPin[]>('/opds-pins').then(setOpdsPins).catch(() => {}).finally(() => setPinsLoaded(true))
  }, [])

  async function handleCreatePin() {
    setPinCreating(true)
    setNewPinResult(null)
    try {
      const res = await api.post<{ id: number; label: string; pin: string; pin_preview: string }>(
        '/opds-pins', { label: pinLabel || 'KOReader' }
      )
      setNewPinResult(res.pin)
      setOpdsPins(prev => [...prev, {
        id: res.id,
        label: res.label,
        pin_preview: res.pin_preview,
        created_at: new Date().toISOString(),
        last_used_at: null,
      }])
    } catch {
      // ignore
    } finally {
      setPinCreating(false)
    }
  }

  async function handleRevokePin(id: number) {
    setPinRevoking(id)
    try {
      await api.delete(`/opds-pins/${id}`)
      setOpdsPins(prev => prev.filter(p => p.id !== id))
      if (newPinResult) setNewPinResult(null)
    } finally {
      setPinRevoking(null)
    }
  }

  return (
              <AccessBlock
                title={t`OPDS PINs`}
                description={<Trans>Short app-specific passwords for OPDS, easier to type on an e-reader than your full password.</Trans>}
                action={
                  <div className="flex items-center gap-2">
                    <Input
                      type="text"
                      value={pinLabel}
                      onChange={e => setPinLabel(e.target.value)}
                      placeholder={t`Label (e.g. KOReader)`}
                      aria-label={t`PIN label`}
                      className="w-44"
                    />
                    <Pill
                      onClick={handleCreatePin}
                      disabled={pinCreating}
                      variant="quiet"
                    >
                      {pinCreating ? <Loader2 className="w-3 h-3 animate-spin" /> : <Plus className="w-3 h-3" />}
                      <Trans>Generate PIN</Trans>
                    </Pill>
                  </div>
                }
              >

                <Note value={newPinResult} gap={16}>{pin => (
                  <div className="rounded-lg bg-success/10 border border-success/20 p-3 space-y-1">
                    <p className="text-[13px] text-success font-medium"><Trans>PIN created. Copy it now, it won't be shown again.</Trans></p>
                    <div className="flex items-center gap-2">
                      <code className="text-[13px] font-mono text-foreground break-all flex-1">{pin}</code>
                      <CopyButton value={pin} title={t`Copy`} />
                    </div>
                    <p className="text-[13px] text-muted-foreground"><Trans>Use this as the OPDS password in KOReader (username stays the same).</Trans></p>
                  </div>
                )}</Note>

                {!pinsLoaded ? (
                  <RowsSkeleton rows={2} rowClassName="h-[37px] px-3" />
                ) : opdsPins.length > 0 ? (
                  <div className="border-y border-border/70 text-[13px] divide-y divide-border/70">
                    <AnimatePresence initial={false}>
                    {opdsPins.map(p => (
                      <m.div key={p.id} {...listItem} className="flex items-center gap-3 px-3 py-2">
                        <span className="font-mono text-muted-foreground w-14 shrink-0">{p.pin_preview}</span>
                        <span className="text-foreground flex-1 truncate">{p.label}</span>
                        <span className="text-muted-foreground hidden sm:block shrink-0">
                          {(() => { const d = new Date(p.last_used_at ?? 0).toLocaleDateString(i18n.locale); return p.last_used_at ? t`used ${d}` : t`never used` })()}
                        </span>
                        <button
                          onClick={() => handleRevokePin(p.id)}
                          disabled={pinRevoking === p.id}
                          className={`p-1 rounded hover:bg-destructive/10 text-muted-foreground hover:text-destructive transition-colors touch-feedback ${PRESS}`}
                          title={t`Revoke`}
                        >
                          {pinRevoking === p.id ? <Loader2 className="w-3 h-3 animate-spin" /> : <Trash2 className="w-3 h-3" />}
                        </button>
                      </m.div>
                    ))}
                    </AnimatePresence>
                  </div>
                ) : (
                  <p className="text-[13px] text-muted-foreground"><Trans>No PINs yet. Generate one to use with OPDS clients.</Trans></p>
                )}
              </AccessBlock>
  )
}

/** Progress sync (KOSync): how to connect KOReader's own sync. The password lives under Access. */
function KosyncBlock({ kosyncUrl }: { kosyncUrl: string }) {
  const { user } = useAuth()
  const { t } = useLingui()
  return (
            <div className="py-6 first:pt-0 last:pb-0 space-y-4">
              <div>
                <p className="text-[15px] font-semibold text-foreground mb-1"><Trans>Progress sync</Trans></p>
                <p className="text-[13px] text-muted-foreground">
                  <Trans>Sync reading position between KOReader and Tome.</Trans>
                </p>
              </div>
              <ConnectBlock rows={[
                { label: t`URL`, value: kosyncUrl, copy: true },
                { label: t`Username`, value: user?.username ?? '-', copy: true },
                { label: t`Password`, value: t`your sync password, set under Access` },
              ]} />
              <p className="text-[13px] text-muted-foreground">
                <Trans>In KOReader: Tools &rarr; Progress sync &rarr; Custom sync server.</Trans>{' '}
                <Link to="/settings/access" className="text-primary hover:underline"><Trans>Set the sync password</Trans></Link>
              </p>
            </div>
  )
}

// ── Xteink readers (CrossPoint, CrossInk) ────────────────────────────────

/** The two ways an Xteink reader sends its reading to Tome: the plugin and CrossInk's own sync. */
function XteinkSection() {
  const { user } = useAuth()
  const { t } = useLingui()
  const origin = window.location.origin
  return (
        <PanelSection>
          <div className="divide-y divide-border/70">
            <div className="py-6 first:pt-0 last:pb-0 space-y-2">
              <p className="text-[13px] text-muted-foreground">
                <Trans>On CrossPoint, use the plugin. On CrossInk, the built-in sync brings more (pages, clippings, exact positions), and the plugin can run next to it so sessions arrive by themselves.</Trans>{' '}
                <a href={docsLink(DOCS.xteink)} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-primary hover:underline">
                  <Trans>Which one to use</Trans> <ExternalLink className="w-3 h-3" />
                </a>
              </p>
            </div>

            <CrossPointPluginBlock />

            <div className="py-6 first:pt-0 last:pb-0 space-y-4">
              <div>
                <p className="text-[15px] font-semibold text-foreground mb-1"><Trans>Built-in sync (CrossInk only, experimental)</Trans></p>
                <p className="text-[13px] text-muted-foreground">
                  <Trans>CrossInk 2.0 sends reading sessions, pages and clippings over its KOReader Sync account. You start the sync on the reader.</Trans>
                </p>
              </div>
              <ConnectBlock rows={[
                { label: t`URL`, value: `${origin}/api/v1`, copy: true },
                { label: t`Username`, value: user?.username ?? '-', copy: true },
                { label: t`Password`, value: t`your sync password, set under Access` },
              ]} />
              <ol className="list-decimal pl-5 space-y-1.5 text-[13px] text-muted-foreground">
                <li>
                  <Link to="/settings/access" className="text-primary hover:underline"><Trans>Set a sync password</Trans></Link>{' '}
                  <Trans>if you have none.</Trans>
                </li>
                <li><Trans>On the reader, enter the address and sign-in above under KOReader Sync and authenticate.</Trans></li>
                <li><Trans>Turn on Reading Stats under What to Sync, then sync from inside a book.</Trans></li>
              </ol>
            </div>
          </div>
        </PanelSection>
  )
}

/** Tome's plugin for CrossPoint readers: the ZIP (it holds the server address only), how to link, and what has arrived. */
function CrossPointPluginBlock() {
  const { i18n } = useLingui()
  interface ReaderStatus {
    readers: { id: number; label: string; created_at: string; last_used_at: string | null }[]
    sessions: number
    seconds: number
    last_session_at: string | null
  }
  const [downloading, setDownloading] = useState(false)
  const [failed, setFailed] = useState(false)
  const [status, setStatus] = useState<ReaderStatus | null>(null)

  useEffect(() => {
    api.get<ReaderStatus>('/v1/crosspoint/status').then(setStatus).catch(() => {})
  }, [])

  async function handleDownload() {
    setDownloading(true)
    setFailed(false)
    try {
      const token = localStorage.getItem('tome_token')
      const backendOrigin = window.location.port === '5173'
        ? window.location.origin.replace(':5173', ':8080')
        : window.location.origin
      const res = await fetch(`/api/v1/crosspoint/plugin.zip?server_url=${encodeURIComponent(backendOrigin)}`, {
        headers: token ? { Authorization: `Bearer ${token}` } : {},
      })
      if (!res.ok) throw new Error('Download failed')
      const url = URL.createObjectURL(await res.blob())
      const a = document.createElement('a')
      a.href = url
      a.download = 'tome-crosspoint-plugin.zip'
      document.body.appendChild(a)
      a.click()
      document.body.removeChild(a)
      URL.revokeObjectURL(url)
    } catch {
      setFailed(true)
    } finally {
      setDownloading(false)
    }
  }


  return (
            <div className="py-6 first:pt-0 last:pb-0 space-y-4">
              <div className="flex items-start justify-between gap-3">
                <div>
                  <p className="text-[15px] font-semibold text-foreground mb-1"><Trans>Plugin (CrossPoint 2.0 and CrossInk, experimental)</Trans></p>
                  <p className="text-[13px] text-muted-foreground">
                    <Trans>The reader sends each reading session to Tome by itself when it goes to sleep: reading time and progress, no pages.</Trans>
                  </p>
                </div>
                <a href={docsLink(DOCS.xteink)} target="_blank" rel="noopener noreferrer" className={`inline-flex items-center gap-1 text-[13px] text-muted-foreground hover:text-primary transition-colors shrink-0 touch-feedback ${PRESS}`}>
                  <Trans>Learn more</Trans> <ExternalLink className="w-3 h-3" />
                </a>
              </div>

              <ol className="list-decimal pl-5 space-y-1.5 text-[13px] text-muted-foreground">
                <li><Trans>Download the ZIP below and unpack it onto the reader's SD card, so that the card has a folder <code className="font-mono text-foreground">/plugins/tome</code>.</Trans></li>
                <li><Trans>On the reader, turn on Plugins in the settings, open Plugins, choose Tome and then Sign in.</Trans></li>
                <li>
                  <Trans>Scan the QR code on the reader with your phone and confirm the code.</Trans>{' '}
                  <Link to="/link-reader" className="text-primary hover:underline"><Trans>Or type the code here</Trans></Link>
                </li>
              </ol>

              <div className="flex flex-wrap items-center gap-3">
                <Pill onClick={handleDownload} disabled={downloading} variant="primary">
                  {downloading
                    ? <Loader2 className="w-3.5 h-3.5 animate-spin" />
                    : <Download className="w-3.5 h-3.5" />}
                  <Trans>Download plugin ZIP</Trans>
                </Pill>
                <AnimatePresence>
                  {failed && (
                    <m.span
                      key="failed"
                      initial={{ opacity: 0.4 }}
                      animate={{ opacity: 1 }}
                      exit={{ opacity: 0 }}
                      transition={{ duration: 0.14 }}
                      className="text-[13px] text-destructive"
                    ><Trans>Download failed.</Trans></m.span>
                  )}
                </AnimatePresence>
              </div>

              <p className="text-[13px] text-muted-foreground">
                <Trans>The ZIP holds this server's address and nothing about your account. A connected reader gets its own key, which you can revoke under Access.</Trans>
              </p>

              <Note value={status} gap={16}>{status => (
                <div className="rounded-xl bg-secondary/60 px-4 py-3 space-y-1.5">
                  {status.readers.length === 0 ? (
                    <p className="text-[13px] text-muted-foreground"><Trans>No reader is connected yet.</Trans></p>
                  ) : (
                    <>
                      {status.readers.map(r => (
                        <p key={r.id} className="flex items-center gap-2 text-[13px] text-foreground">
                          <Check className="w-3.5 h-3.5 text-success shrink-0" />
                          <span>{r.label}</span>
                          <span className="text-muted-foreground">
                            {r.last_used_at
                              ? (() => { const d = formatSyncTime(r.last_used_at, i18n.locale); return <Trans>last seen {d}</Trans> })()
                              : <Trans>connected, not seen since</Trans>}
                          </span>
                        </p>
                      ))}
                      <p className="text-[13px] text-muted-foreground">
                        {status.last_session_at
                          ? (() => { const n = status.sessions; const d = formatSyncTime(status.last_session_at, i18n.locale); return <Plural value={n} one={`# session received, the last one ended ${d}`} other={`# sessions received, the last one ended ${d}`} /> })()
                          : <Trans>No session has arrived yet. Read a few pages, then let the reader sleep.</Trans>}
                      </p>
                    </>
                  )}
                </div>
              )}</Note>
            </div>
  )
}

/** The KOSync password and whether KOReader's sync is linked. */
function KosyncPasswordBlock() {
  const { t, i18n } = useLingui()
  interface KOSyncStatus {
    linked: boolean
    synced_documents?: number
    /** ISO string from the API; older servers sent epoch seconds. */
    last_sync?: string | number | null
    last_device?: string | null
  }
  const [kosyncStatus, setKosyncStatus] = useState<KOSyncStatus | null>(null)
  const [kosyncPassword, setKosyncPassword] = useState('')
  const [kosyncSaving, setKosyncSaving] = useState(false)
  const [kosyncError, setKosyncError] = useState<string | null>(null)
  const [kosyncSuccess, setKosyncSuccess] = useState(false)

  useEffect(() => {
    api.get<KOSyncStatus>('/auth/me/kosync').then(setKosyncStatus).catch(() => {})
  }, [])

  async function handleKosyncRegister(e: React.FormEvent) {
    e.preventDefault()
    setKosyncError(null)
    setKosyncSuccess(false)
    setKosyncSaving(true)
    try {
      await api.post('/auth/me/kosync', { password: kosyncPassword })
      setKosyncSuccess(true)
      setKosyncPassword('')
      const updated = await api.get<KOSyncStatus>('/auth/me/kosync')
      setKosyncStatus(updated)
    } catch (err) {
      setKosyncError(err instanceof Error ? err.message : t`Failed to register`)
    } finally {
      setKosyncSaving(false)
    }
  }

  return (
              <AccessBlock
                title={t`Sync password`}
                description={<Trans>The password KOReader's progress sync (KOSync) signs in with. It is separate from your Tome password.</Trans>}
                action={kosyncStatus?.linked && (
                  <span className="flex items-center gap-1 text-[13px] text-success">
                    <Check className="w-3 h-3" /> <Trans>Linked</Trans>
                    {kosyncStatus.synced_documents != null && (
                      <span className="text-muted-foreground ml-1">{(() => { const n = kosyncStatus.synced_documents; return t`· ${n} docs` })()}</span>
                    )}
                  </span>
                )}
              >
              <Note value={kosyncStatus?.last_sync ? kosyncStatus : null} gap={16}>{s => (
                <Swap id={`${s.last_sync}-${s.last_device ?? ''}`}>
                <p className="text-[13px] text-muted-foreground">
                  {(() => { const d = formatSyncTime(s.last_sync ?? '', i18n.locale); return t`Last sync: ${d}` })()}
                  {s.last_device && ` · ${s.last_device}`}
                </p>
                </Swap>
              )}</Note>

              <form onSubmit={handleKosyncRegister} className="flex items-end gap-2 max-w-sm">
                <div className="flex-1">
                  <FormLabel htmlFor="kosync-password">
                    {kosyncStatus?.linked ? t`Update sync password` : t`Set sync password`}
                  </FormLabel>
                  <Input
                    id="kosync-password"
                    type="password"
                    value={kosyncPassword}
                    onChange={e => setKosyncPassword(e.target.value)}
                    placeholder="••••••••"
                  />
                </div>
                <Pill
                  type="submit"
                  disabled={kosyncSaving || !kosyncPassword}
                  variant="secondary" className="shrink-0"
                >
                  <SameWidth active={kosyncSaving ? 2 : kosyncStatus?.linked ? 1 : 0}>
                    {[t`Register`, t`Update`, <><Loader2 className="w-3.5 h-3.5 animate-spin" />{t`Saving…`}</>]}
                  </SameWidth>
                </Pill>
              </form>
              <Note value={kosyncError} gap={16}>{e => <p className="text-[13px] text-destructive">{e}</p>}</Note>
              <Unfold open={kosyncSuccess} gap={16}><p className="text-[13px] text-success"><Trans>KOSync registered successfully</Trans></p></Unfold>
              </AccessBlock>
  )
}

/** Keys the TomeSync plugin signs in with. A plugin download mints one. */
function PluginKeysBlock() {
  const { t, i18n } = useLingui()

  const [apiKeys, setApiKeys] = useState<ApiKey[]>([])
  const [keysLoaded, setKeysLoaded] = useState(false)
  const [newKeyResult, setNewKeyResult] = useState<string | null>(null)
  const [keyCreating, setKeyCreating] = useState(false)
  const [keyRevoking, setKeyRevoking] = useState<number | null>(null)
  const [apiKeysAll, setApiKeysAll] = useState(false)

  useEffect(() => {
    api.get<ApiKey[]>('/plugin/api-keys').then(setApiKeys).catch(() => {}).finally(() => setKeysLoaded(true))
  }, [])

  async function handleCreateKey() {
    setKeyCreating(true)
    setNewKeyResult(null)
    try {
      const res = await api.post<{ id: number; label: string; key: string; created_at: string }>(
        // A plain label, not the one plugin downloads use, so the download cleanup leaves it alone.
        '/plugin/api-keys', { label: `Created in Settings ${new Date().toISOString().slice(0, 10)}` }
      )
      setNewKeyResult(res.key)
      setApiKeys(prev => [...prev, { id: res.id, label: res.label, key_preview: res.key.slice(0, 8) + '…', created_at: res.created_at, last_used_at: null }])
    } catch {
      // ignore
    } finally {
      setKeyCreating(false)
    }
  }

  async function handleRevokeKey(id: number) {
    setKeyRevoking(id)
    try {
      await api.delete(`/plugin/api-keys/${id}`)
      setApiKeys(prev => prev.filter(k => k.id !== id))
      if (newKeyResult) setNewKeyResult(null)
    } finally {
      setKeyRevoking(null)
    }
  }

  return (
              <AccessBlock
                title={t`Plugin keys`}
                description={<Trans>Keys the TomeSync KOReader plugin signs in with, and the keys of connected CrossPoint readers. Downloading the KOReader plugin creates one; download keys that no device has used for a week are removed at the next download.</Trans>}
                action={
                  <Pill
                    onClick={handleCreateKey}
                    disabled={keyCreating}
                    variant="quiet"
                  >
                    {keyCreating ? <Loader2 className="w-3 h-3 animate-spin" /> : <Plus className="w-3 h-3" />}
                    <Trans>New key</Trans>
                  </Pill>
                }
              >

                <Note value={newKeyResult} gap={16}>{key => (
                  <div className="rounded-lg bg-success/10 border border-success/20 p-3 space-y-1">
                    <p className="text-[13px] text-success font-medium"><Trans>Key created. Copy it now, it won't be shown again.</Trans></p>
                    <div className="flex items-center gap-2">
                      <code className="text-[13px] font-mono text-foreground break-all flex-1">{key}</code>
                      <CopyButton value={key} title={t`Copy`} />
                    </div>
                  </div>
                )}</Note>

                {!keysLoaded ? (
                  <RowsSkeleton rows={2} rowClassName="h-[37px] px-3" />
                ) : apiKeys.length > 0 ? (
                  <div>
                  <div className="border-y border-border/70 text-[13px] divide-y divide-border/70">
                    <AnimatePresence initial={false}>
                    {apiKeys.slice(0, LIST_PREVIEW).map(k => (
                      <m.div key={k.id} {...listItem}>{keyRow(k)}</m.div>
                    ))}
                    </AnimatePresence>
                    <Unfold open={apiKeysAll && apiKeys.length > LIST_PREVIEW} className="divide-y divide-border/70">
                      <AnimatePresence initial={false}>
                      {apiKeys.slice(LIST_PREVIEW).map(k => (
                        <m.div key={k.id} {...listItem}>{keyRow(k)}</m.div>
                      ))}
                      </AnimatePresence>
                    </Unfold>
                  </div>
                  {apiKeys.length > LIST_PREVIEW && (
                    <ShowMore all={apiKeysAll} hidden={apiKeys.length - LIST_PREVIEW} onToggle={() => setApiKeysAll(v => !v)} />
                  )}
                  </div>
                ) : (
                  <p className="text-[13px] text-muted-foreground"><Trans>No plugin keys. Download the plugin to create one.</Trans></p>
                )}
              </AccessBlock>
  )

  function keyRow(k: ApiKey) {
    return (
                      <div className="flex items-center gap-3 px-3 py-2">
                        <span className="font-mono text-muted-foreground w-28 shrink-0">{k.key_preview}</span>
                        <span className="text-foreground flex-1 truncate">{k.label}</span>
                        <span className="text-muted-foreground hidden sm:block">
                          {(() => { const d = new Date(k.last_used_at ?? 0).toLocaleDateString(i18n.locale); return k.last_used_at ? t`used ${d}` : t`never used` })()}
                        </span>
                        <button
                          onClick={() => handleRevokeKey(k.id)}
                          disabled={keyRevoking === k.id}
                          className={`p-1 rounded hover:bg-destructive/10 text-muted-foreground hover:text-destructive transition-colors touch-feedback ${PRESS}`}
                          title={t`Revoke`}
                        >
                          {keyRevoking === k.id ? <Loader2 className="w-3 h-3 animate-spin" /> : <Trash2 className="w-3 h-3" />}
                        </button>
                      </div>
    )
  }
}

// ── Send to device ───────────────────────────────────────────────────────

function SendToDeviceSection({ ask }: { ask: Ask }) {
  const { t } = useLingui()

  interface UserDeviceItem { id: number; name: string; email: string; created_at: string }
  const [smtpConfigured, setSmtpConfigured] = useState<boolean | null>(null)
  const [devices, setDevices] = useState<UserDeviceItem[]>([])
  const [newDeviceName, setNewDeviceName] = useState('')
  const [newDeviceEmail, setNewDeviceEmail] = useState('')
  const [deviceAdding, setDeviceAdding] = useState(false)
  const [deviceDeleting, setDeviceDeleting] = useState<number | null>(null)
  const [deviceError, setDeviceError] = useState<string | null>(null)
  const [setupGuideOpen, setSetupGuideOpen] = useState(false)

  useEffect(() => {
    api.get<{ configured: boolean }>('/smtp-status').then(r => {
      setSmtpConfigured(r.configured)
      if (r.configured) {
        api.get<UserDeviceItem[]>('/devices').then(setDevices).catch(() => {})
      }
    }).catch(() => setSmtpConfigured(false))
  }, [])

  async function handleAddDevice(e: React.FormEvent) {
    e.preventDefault()
    setDeviceError(null)
    const name = newDeviceName.trim()
    const email = newDeviceEmail.trim()
    if (!name || !email) return
    setDeviceAdding(true)
    try {
      const d = await api.post<UserDeviceItem>('/devices', { name, email })
      setDevices(prev => [...prev, d])
      setNewDeviceName('')
      setNewDeviceEmail('')
    } catch (err) {
      setDeviceError(err instanceof Error ? err.message : t`Failed to add device`)
    } finally {
      setDeviceAdding(false)
    }
  }

  function askDeleteDevice(d: UserDeviceItem) {
    const name = d.name
    ask({
      title: t`Remove "${name}"?`,
      body: t`Books can no longer be sent to this address until you add it again.`,
      action: t`Remove`,
      run: () => handleDeleteDevice(d.id),
    })
  }

  async function handleDeleteDevice(id: number) {
    setDeviceDeleting(id)
    try {
      await api.delete(`/devices/${id}`)
      setDevices(prev => prev.filter(d => d.id !== id))
    } finally {
      setDeviceDeleting(null)
    }
  }

  return (
        <PanelSection>
          <div>
            <div className="space-y-4">
              <div className="flex items-start justify-between gap-3">
                <div>
                  <div>
                    <p className="text-[15px] font-semibold text-foreground"><Trans>E-reader devices</Trans></p>
                    <p className="text-[13px] text-muted-foreground mt-0.5">
                      <Trans>Add your e-reader or personal email. Books are sent as attachments; works with Kindle, Kobo, or any email address.</Trans>
                    </p>
                  </div>
                </div>
                <a href={docsLink(DOCS.sendToDevice)} target="_blank" rel="noopener noreferrer" className={`shrink-0 inline-flex items-center gap-1 text-[13px] text-muted-foreground hover:text-primary transition-colors touch-feedback ${PRESS}`}>
                  <Trans>Learn more</Trans> <ExternalLink className="w-3 h-3" />
                </a>
              </div>

              {smtpConfigured === false ? (
                <div className="space-y-3">
                  <p className="flex items-center gap-2 text-[13px] text-warning font-medium">
                    <AlertTriangle className="w-3.5 h-3.5 shrink-0" />
                    <Trans>Email delivery is not set up yet.</Trans>
                  </p>
                  <div>
                    <Disclosure open={setupGuideOpen} onToggle={() => setSetupGuideOpen(v => !v)}>
                      <Trans>How to set it up</Trans>
                    </Disclosure>
                    <Unfold open={setupGuideOpen}>
                      <div className="pb-1 pt-2 space-y-3 text-[13px] text-muted-foreground">
                        <p><Trans>Your server admin sets these environment variables. TOME_SMTP_HOST is required. User and password are optional; set both when the mail server needs a login. Without a user, TOME_SMTP_FROM is required as the sender address.</Trans></p>
                        <div className="space-y-2">
                          {/* eslint-disable-next-line lingui/no-unlocalized-strings -- product name */}
                          <p className="font-medium text-foreground">Gmail</p>
                          {/* eslint-disable-next-line lingui/no-unlocalized-strings -- env config example */}
                          <code className="block bg-secondary rounded-lg px-3 py-2 text-[12px] font-mono whitespace-pre-wrap">TOME_SMTP_HOST=smtp.gmail.com{'\n'}TOME_SMTP_PORT=587{'\n'}TOME_SMTP_USER=you@gmail.com{'\n'}TOME_SMTP_PASSWORD=your-app-password</code>
                          <p><Trans>Use a <a href="https://myaccount.google.com/apppasswords" target="_blank" rel="noopener noreferrer" className="text-primary hover:underline">Google App Password</a>, not your regular password.</Trans></p>
                        </div>
                        <div className="space-y-2">
                          {/* eslint-disable-next-line lingui/no-unlocalized-strings -- product name */}
                          <p className="font-medium text-foreground">Fastmail</p>
                          {/* eslint-disable-next-line lingui/no-unlocalized-strings -- env config example */}
                          <code className="block bg-secondary rounded-lg px-3 py-2 text-[12px] font-mono whitespace-pre-wrap">TOME_SMTP_HOST=smtp.fastmail.com{'\n'}TOME_SMTP_PORT=587{'\n'}TOME_SMTP_USER=you@fastmail.com{'\n'}TOME_SMTP_PASSWORD=your-app-password</code>
                        </div>
                        <div className="space-y-2">
                          <p className="font-medium text-foreground"><Trans>Other providers</Trans></p>
                          <p><Trans>Set <code className="text-foreground">TOME_SMTP_HOST</code> and <code className="text-foreground">TOME_SMTP_PORT</code>. Add <code className="text-foreground">TOME_SMTP_USER</code> and <code className="text-foreground">TOME_SMTP_PASSWORD</code> if the server needs a login, otherwise set <code className="text-foreground">TOME_SMTP_FROM</code>.</Trans></p>
                        </div>
                        <div className="space-y-2">
                          <p className="font-medium text-foreground"><Trans>Kindle users</Trans></p>
                          <p><Trans>Add your SMTP sender address to Amazon's <a href="https://www.amazon.com/hz/mycd/myx#/home/settings/payment" target="_blank" rel="noopener noreferrer" className="text-primary hover:underline">Approved Personal Document E-mail List</a>, or emails will be silently dropped.</Trans></p>
                        </div>
                        <p className="text-muted-foreground/70"><Trans>Ask your server admin if you don't manage the Tome installation yourself.</Trans></p>
                      </div>
                    </Unfold>
                  </div>
                </div>
              ) : smtpConfigured ? (
                <div className="space-y-3">
                  {/* Add device form */}
                  <form onSubmit={handleAddDevice} className="flex flex-wrap items-end gap-2">
                    <div className="flex-1 min-w-[10rem]">
                      <FormLabel htmlFor="device-name"><Trans>Device name</Trans></FormLabel>
                      <Input
                        id="device-name"
                        type="text"
                        value={newDeviceName}
                        onChange={e => setNewDeviceName(e.target.value)}
                        placeholder={t`My Kindle`}
                      />
                    </div>
                    <div className="flex-1 min-w-[12rem]">
                      <FormLabel htmlFor="device-email"><Trans>Email address</Trans></FormLabel>
                      <Input
                        id="device-email"
                        type="email"
                        value={newDeviceEmail}
                        onChange={e => setNewDeviceEmail(e.target.value)}
                        placeholder="user_abc@kindle.com"
                      />
                    </div>
                    <Pill
                      type="submit"
                      disabled={deviceAdding || !newDeviceName.trim() || !newDeviceEmail.trim()}
                      variant="primary" className="shrink-0"
                    >
                      {deviceAdding ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Plus className="w-3.5 h-3.5" />}
                      <Trans>Add</Trans>
                    </Pill>
                  </form>
                  <Note value={deviceError} gap={12}>{e => <p className="text-[13px] text-destructive">{e}</p>}</Note>

                  {/* Device list */}
                  {devices.length > 0 ? (
                    <div className="border-y border-border/70 text-[13px] divide-y divide-border/70">
                      <AnimatePresence initial={false}>
                      {devices.map(d => (
                        <m.div key={d.id} {...listItem} className="flex items-center gap-3 px-3 py-2">
                          <Send className="w-3 h-3 text-muted-foreground shrink-0" />
                          <span className="text-foreground font-medium flex-1 truncate">{d.name}</span>
                          <span className="text-muted-foreground hidden sm:block truncate max-w-48">{d.email}</span>
                          <button
                            onClick={() => askDeleteDevice(d)}
                            disabled={deviceDeleting === d.id}
                            className={`p-1 rounded hover:bg-destructive/10 text-muted-foreground hover:text-destructive transition-colors touch-feedback ${PRESS}`}
                            title={t`Remove device`}
                          >
                            {deviceDeleting === d.id ? <Loader2 className="w-3 h-3 animate-spin" /> : <Trash2 className="w-3 h-3" />}
                          </button>
                        </m.div>
                      ))}
                      </AnimatePresence>
                    </div>
                  ) : (
                    <p className="text-[13px] text-muted-foreground"><Trans>No devices yet. Add one to start sending books.</Trans></p>
                  )}
                </div>
              ) : (
                <div aria-hidden className="h-[58px]" />
              )}
            </div>
          </div>
        </PanelSection>
  )
}

// ── Hardcover ────────────────────────────────────────────────────────────

/** Links the Hardcover account. Match review lives on the Hardcover page. */
function HardcoverSection() {
  const [available, setAvailable] = useState(true)
  return (
    <PanelSection>
      {available
        ? <HardcoverSync onAvailable={setAvailable} />
        : <p className="text-[14px] text-muted-foreground"><Trans>Hardcover sync is turned off on this server.</Trans></p>}
    </PanelSection>
  )
}

// ── API tokens ───────────────────────────────────────────────────────────

function ApiTokensBlock({ ask }: { ask: Ask }) {
  const { user } = useAuth()
  const { t } = useLingui()

  const [apiTokens, setApiTokens] = useState<ApiTokenListItem[] | null>(null) // null = first load
  const [apiTokensAllUsers, setApiTokensAllUsers] = useState(false)
  const [apiTokensLoading, setApiTokensLoading] = useState(false)
  const [tokenNewName, setTokenNewName] = useState('')
  const [tokenNewScope, setTokenNewScope] = useState<'full' | 'readonly'>('full')
  const [tokenFormOpen, setTokenFormOpen] = useState(false)
  const [tokenCreating, setTokenCreating] = useState(false)
  const [tokenCreateError, setTokenCreateError] = useState<string | null>(null)
  const [tokenRevealPlaintext, setTokenRevealPlaintext] = useState<string | null>(null)
  const [tokenCopied, setTokenCopied] = useState(false)
  const [tokenRevoking, setTokenRevoking] = useState<number | null>(null)
  useEffect(() => {
    setApiTokensLoading(true)
    listTokens(apiTokensAllUsers)
      .then(setApiTokens)
      // A failed first load ends the skeleton on the empty list, as before.
      .catch(() => setApiTokens(prev => prev ?? []))
      .finally(() => setApiTokensLoading(false))
  }, [apiTokensAllUsers])

  async function handleCreateToken(e: React.FormEvent) {
    e.preventDefault()
    const name = tokenNewName.trim()
    if (!name) return
    setTokenCreateError(null)
    setTokenCreating(true)
    try {
      const res = await createToken(name, tokenNewScope)
      setTokenRevealPlaintext(res.token)
      setTokenNewName('')
      setTokenNewScope('full')
      setTokenFormOpen(false)
      const updated = await listTokens(apiTokensAllUsers)
      setApiTokens(updated)
    } catch (err) {
      setTokenCreateError(err instanceof Error ? err.message : t`Failed to create token`)
    } finally {
      setTokenCreating(false)
    }
  }

  function askRevokeApiToken(id: number) {
    ask({
      title: t`Revoke this token?`,
      body: t`Any scripts or tools using it will stop working immediately.`,
      action: t`Revoke`,
      run: () => handleRevokeApiToken(id),
    })
  }

  async function handleRevokeApiToken(id: number) {
    setTokenRevoking(id)
    try {
      await revokeToken(id)
      const updated = await listTokens(apiTokensAllUsers)
      setApiTokens(updated)
    } catch {
      // ignore
    } finally {
      setTokenRevoking(null)
    }
  }

  function handleCopyToken() {
    if (!tokenRevealPlaintext) return
    navigator.clipboard.writeText(tokenRevealPlaintext).then(() => {
      setTokenCopied(true)
      setTimeout(() => setTokenCopied(false), 2000)
    })
  }

  return (
        <AccessBlock
          title={t`API tokens`}
          description={<>
            <Trans>Long-lived tokens for scripts and tools (e.g. Scribe). Each token is shown once on creation.</Trans>{' '}
            <a href={docsLink(DOCS.apiTokens)} target="_blank" rel="noopener noreferrer" className={`inline-flex items-center gap-0.5 text-foreground/80 hover:text-primary transition-colors touch-feedback ${PRESS}`}>
              <Trans>Learn more</Trans> <ExternalLink className="w-3 h-3" />
            </a>
          </>}
          action={
            <Pill
              onClick={() => { setTokenFormOpen(v => !v); setTokenCreateError(null) }}
              variant="secondary"
            >
              <Plus className="w-3.5 h-3.5" />
              <Trans>New token</Trans>
            </Pill>
          }
        >
          <div>
            <div className="space-y-4">
              {user?.is_admin && apiTokens && apiTokens.length > 0 && (
                <div className="flex items-center gap-2">
                    <Checkbox
                      checked={apiTokensAllUsers}
                      onChange={e => setApiTokensAllUsers(e.target.checked)}
                      label={<span className="text-[13px] text-muted-foreground"><Trans>All users</Trans></span>}
                    />
                </div>
              )}

              {/* Create form */}
              <Unfold open={tokenFormOpen} gap={16}>
                <form onSubmit={handleCreateToken} className="flex flex-wrap items-end gap-2">
                  <div className="flex-1 min-w-[12rem]">
                    <FormLabel htmlFor="token-name"><Trans>Token name</Trans></FormLabel>
                    <Input
                      id="token-name"
                      type="text"
                      value={tokenNewName}
                      onChange={e => { setTokenNewName(e.target.value); setTokenCreateError(null) }}
                      placeholder={t`e.g. scribe-laptop`}
                      autoFocus
                    />
                  </div>
                  <div className="shrink-0">
                    <FormLabel htmlFor="token-scope"><Trans>Scope</Trans></FormLabel>
                    <Select
                      id="token-scope"
                      value={tokenNewScope}
                      onChange={e => setTokenNewScope(e.target.value as 'full' | 'readonly')}
                      className="w-auto min-w-[9.5rem]"
                    >
                      <option value="full">{t`Full access`}</option>
                      <option value="readonly">{t`Read-only`}</option>
                    </Select>
                  </div>
                  <Pill
                    type="submit"
                    disabled={tokenCreating || !tokenNewName.trim()}
                    variant="primary" className="shrink-0"
                  >
                    <SameWidth active={tokenCreating ? 1 : 0}>
                      {[t`Create`, <><Loader2 className="w-3.5 h-3.5 animate-spin" />{t`Creating...`}</>]}
                    </SameWidth>
                  </Pill>
                  <Pill
                    type="button"
                    onClick={() => { setTokenFormOpen(false); setTokenNewName(''); setTokenCreateError(null) }}
                    variant="quiet" className="shrink-0"
                  >
                    <Trans>Cancel</Trans>
                  </Pill>
                </form>
              </Unfold>
              <Note value={tokenCreateError} gap={16}>{e => <p className="text-[13px] text-destructive">{e}</p>}</Note>

              {/* One-time token reveal */}
              <Note value={tokenRevealPlaintext} gap={16}>{token => (
                <div className="rounded-lg bg-warning/10 border border-warning/30 p-4 space-y-3">
                  <div className="flex items-start gap-2">
                    <AlertTriangle className="w-4 h-4 text-warning dark:text-warning shrink-0 mt-0.5" />
                    <p className="text-[13px] font-medium text-warning">
                      <Trans>This is the only time you will see this token. Store it somewhere safe; it cannot be recovered.</Trans>
                    </p>
                  </div>
                  <div className="flex items-center gap-2 rounded-lg bg-secondary px-3 py-2">
                    <code className="text-[13px] font-mono text-foreground break-all flex-1 select-all">
                      {token}
                    </code>
                    <button
                      onClick={handleCopyToken}
                      className={`p-1.5 rounded hover:bg-accent transition-colors text-muted-foreground hover:text-foreground shrink-0 touch-feedback ${PRESS}`}
                      title={t`Copy token`}
                    >
                      <CopiedIcon copied={tokenCopied} className="w-3.5 h-3.5" />
                    </button>
                  </div>
                  <Pill
                    onClick={() => { setTokenRevealPlaintext(null); setTokenCopied(false) }}
                    variant="primary"
                  >
                    <Trans>Done</Trans>
                  </Pill>
                </div>
              )}</Note>

              {/* Token list: the first load holds the rows' place; a reload keeps the list, dimmed. */}
              {apiTokens === null ? (
                <RowsSkeleton rows={2} rowClassName="h-[45px] px-3" />
              ) : apiTokens.length === 0 ? (
                <p className="text-[13px] text-muted-foreground py-2">
                  <Trans>No API tokens yet. Create one to use Scribe or scripts against Tome.</Trans>
                </p>
              ) : (
                <div className={cn('border-y border-border/70 text-[13px] divide-y divide-border/70 transition-opacity duration-150', apiTokensLoading && 'opacity-50')}>
                  {/* Header */}
                  <div className={cn(
                    'hidden sm:grid gap-x-4 px-3 py-2 text-[12px] font-bold uppercase tracking-[0.1em] text-muted-foreground',
                    apiTokensAllUsers && user?.is_admin ? 'grid-cols-[minmax(0,1fr)_9rem_6.5rem_6.5rem_5rem_2rem]' : 'grid-cols-[minmax(0,1fr)_9rem_6.5rem_6.5rem_2rem]'
                  )}>
                    <span><Trans>Name</Trans></span>
                    <span><Trans>Prefix</Trans></span>
                    <span><Trans>Last used</Trans></span>
                    <span><Trans>Created</Trans></span>
                    {apiTokensAllUsers && user?.is_admin && <span><Trans>Owner</Trans></span>}
                    <span />
                  </div>
                  <AnimatePresence initial={false}>
                  {apiTokens.map(tok => {
                    const isRevoked = tok.revoked_at !== null
                    return (
                      <m.div key={tok.id} {...listItem}>
                      <div
                        className={cn(
                          'flex sm:grid items-center gap-2 sm:gap-x-4 px-3 py-2.5 transition-opacity duration-200',
                          apiTokensAllUsers && user?.is_admin ? 'sm:grid-cols-[minmax(0,1fr)_9rem_6.5rem_6.5rem_5rem_2rem]' : 'sm:grid-cols-[minmax(0,1fr)_9rem_6.5rem_6.5rem_2rem]',
                          isRevoked && 'opacity-50'
                        )}
                      >
                        <span className="flex items-center gap-1.5 font-medium text-foreground flex-1 truncate min-w-0">
                          {tok.name}
                          {(tok.scope ?? 'full') === 'readonly' && (
                            <span className="shrink-0 px-1.5 py-0.5 rounded-full text-[12px] font-medium bg-info/10 text-info">
                              <Trans>Read-only</Trans>
                            </span>
                          )}
                          {isRevoked && (
                            <span className="shrink-0 px-1.5 py-0.5 rounded-full text-[12px] font-medium bg-secondary text-muted-foreground">
                              <Trans>Revoked</Trans>
                            </span>
                          )}
                        </span>
                        <span className="font-mono text-muted-foreground shrink-0 min-w-0 truncate" title={`tome_${tok.prefix}`}>
                          tome_{tok.prefix}…
                        </span>
                        <span className="text-muted-foreground hidden sm:block shrink-0 truncate">
                          {tok.last_used_at ? relativeTime(tok.last_used_at) : t`Never`}
                        </span>
                        <span className="text-muted-foreground hidden sm:block shrink-0 truncate">
                          {formatLongDate(tok.created_at)}
                        </span>
                        {apiTokensAllUsers && user?.is_admin && (
                          <span className="text-muted-foreground hidden sm:block shrink-0 truncate">
                            {tok.username}
                          </span>
                        )}
                        <div className="flex items-center justify-end shrink-0">
                          {!isRevoked && (
                            <button
                              onClick={() => askRevokeApiToken(tok.id)}
                              disabled={tokenRevoking === tok.id}
                              className={`p-1 rounded hover:bg-destructive/10 text-muted-foreground hover:text-destructive transition-colors touch-feedback ${PRESS}`}
                              title={t`Revoke token`}
                            >
                              {tokenRevoking === tok.id
                                ? <Loader2 className="w-3.5 h-3.5 animate-spin" />
                                : <Trash2 className="w-3.5 h-3.5" />
                              }
                            </button>
                          )}
                        </div>
                      </div>
                      </m.div>
                    )
                  })}
                  </AnimatePresence>
                </div>
              )}
            </div>
          </div>
        </AccessBlock>
  )
}

// ── Import reading history ───────────────────────────────────────────────

function ImportSection() {
  const { user } = useAuth()
  return (
    <PanelSection>
      <ReadingImport />
      {/* KOSync data needs a member account; the routes answer guests 403. */}
      {isMember(user) && <CrossPointImport />}
    </PanelSection>
  )
}

// ── Export catalogue ─────────────────────────────────────────────────────

function ExportSection() {

  const [exporting, setExporting] = useState<'json' | 'csv' | null>(null)

  async function handleExport(format: 'json' | 'csv') {
    setExporting(format)
    try {
      const token = localStorage.getItem('tome_token')
      const res = await fetch(`/api/books/export?format=${format}`, {
        headers: token ? { Authorization: `Bearer ${token}` } : {},
      })
      if (!res.ok) throw new Error('Export failed')
      const blob = await res.blob()
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      const date = new Date().toISOString().slice(0, 10)
      a.download = `tome-export-${date}.${format}`
      document.body.appendChild(a)
      a.click()
      document.body.removeChild(a)
      URL.revokeObjectURL(url)
    } finally {
      setExporting(null)
    }
  }

  return (
        <PanelSection
          description={<Trans>Download your entire library catalog: all titles, authors, series, tags and formats.</Trans>}
        >
          <div>

            <div className="flex flex-wrap gap-2">
              <ExportButton format="json" label="JSON" exporting={exporting} onExport={handleExport} />
              <ExportButton format="csv" label="CSV" exporting={exporting} onExport={handleExport} />
            </div>
          </div>
        </PanelSection>
  )
}

// ── Download my data ─────────────────────────────────────────────────────

function BackupSection() {
  const { user } = useAuth()
  const { t } = useLingui()

  const [backingUp, setBackingUp] = useState(false)

  async function handleBackup() {
    setBackingUp(true)
    try {
      const token = localStorage.getItem('tome_token')
      const res = await fetch('/api/auth/me/backup', {
        headers: token ? { Authorization: `Bearer ${token}` } : {},
      })
      if (!res.ok) throw new Error('Backup failed')
      const serverData = await res.json()

      // Merge client-side preferences (theme, view modes, filters) so the
      // backup is a complete picture of "what makes Tome feel like mine".
      const clientPreferences: Record<string, string | null> = {}
      for (let i = 0; i < localStorage.length; i++) {
        const key = localStorage.key(i)
        if (!key || key === 'tome_token') continue
        if (!key.startsWith('tome_') && !key.startsWith('theme') && !key.startsWith('reader')) continue
        clientPreferences[key] = localStorage.getItem(key)
      }
      const payload = { ...serverData, client_preferences: clientPreferences }

      const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' })
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      const date = new Date().toISOString().slice(0, 10)
      a.download = `tome-backup-${user?.username ?? 'me'}-${date}.json`
      document.body.appendChild(a)
      a.click()
      document.body.removeChild(a)
      URL.revokeObjectURL(url)
    } finally {
      setBackingUp(false)
    }
  }

  return (
        <PanelSection
          description={<Trans>Download a JSON snapshot of <strong>your personal data</strong>: reading status,
              every reading session, sync positions, shelves, and your local preferences.
              Book files themselves are not included, since Tome only references them on disk.
              API tokens and plugin keys are also excluded so the file isn't a credential.</Trans>}
        >
          <div>

            <Pill
              onClick={handleBackup}
              disabled={backingUp}
              variant="secondary"
            >
              <SameWidth active={backingUp ? 1 : 0}>
                {[<><Download className="w-3.5 h-3.5" />{t`Download my data`}</>, <><Loader2 className="w-3.5 h-3.5 animate-spin" />{t`Preparing…`}</>]}
              </SameWidth>
            </Pill>
          </div>
        </PanelSection>
  )
}

// ── About ────────────────────────────────────────────────────────────────

function AboutSection() {
  const { user } = useAuth()
  const { t } = useLingui()

  const [tomeVersion, setTomeVersion] = useState('…')
  useEffect(() => {
    api.get<{ version: string }>('/health').then(r => setTomeVersion(r.version)).catch(() => {})
  }, [])

  // Quiet update indicator (admins): daily-cached server-side check against
  // GitHub releases; renders a link in About only when something is newer.
  const [updateInfo, setUpdateInfo] = useState<{ latest: string; url: string } | null>(null)
  useEffect(() => {
    if (!user?.is_admin) return
    api
      .get<{ update_available: boolean; latest: string | null; url: string }>('/meta/update-check')
      .then(r => {
        if (r.update_available && r.latest) setUpdateInfo({ latest: r.latest, url: r.url })
      })
      .catch(() => {})
  }, [user?.is_admin])

  return (
        <PanelSection>
          <div>
            <div className="flex flex-wrap items-center gap-3">
              <div className="flex items-center gap-2.5">
                <Info className="w-4 h-4 text-muted-foreground" />
                <span className="text-[15px] font-semibold text-foreground">Tome</span>

                <span className="rounded-md bg-secondary px-2 py-0.5 font-mono text-[13px] text-muted-foreground">
                  <Swap id={tomeVersion} className="inline-block">v{tomeVersion}</Swap>
                </span>
              </div>
              <div className="ml-auto flex items-center gap-2">
                {updateInfo && (
                  <a
                    href={updateInfo.url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className={`inline-flex items-center gap-1.5 h-9 rounded-full bg-primary px-4 text-[14px] font-semibold text-primary-foreground transition-colors hover:bg-primary/90 touch-feedback ${PRESS}`}
                  >
                    <ArrowUpCircle className="w-3.5 h-3.5" />
                    {(() => { const v = updateInfo.latest; return t`Update to v${v}` })()}
                  </a>
                )}
                <a
                  href="https://github.com/bndct-devops/tome"
                  target="_blank"
                  rel="noopener noreferrer"
                  className={`inline-flex items-center gap-1.5 h-9 rounded-full bg-secondary px-4 text-[14px] font-medium text-foreground transition-colors hover:bg-surface-hover touch-feedback ${PRESS}`}
                >
                  <ExternalLink className="w-3.5 h-3.5" />
                  GitHub
                </a>
              </div>
            </div>
            <Unfold open={!!updateInfo}>
              <p className="pt-3 text-[13px] text-muted-foreground">
                <Trans>A newer release is available. The link opens the release notes.
                Update by pulling the new image and restarting the container.</Trans>
              </p>
            </Unfold>
            {SUPPORTERS.length > 0 && (
              <div className="mt-4 border-t border-border/50 pt-4">
                <p className="text-[13px] font-medium text-muted-foreground">
                  <Trans>Thank you to everyone who supports Tome</Trans>
                </p>
                <p className="mt-1.5 text-sm text-foreground">{SUPPORTERS.join(', ')}</p>
              </div>
            )}
            <TelemetrySettings />
          </div>
        </PanelSection>
  )
}

/** Small confirm for a destructive action: what happens, Cancel, the action. */
function ConfirmDialog({ ask, onClose }: { ask: ConfirmAsk | null; onClose: () => void }) {
  const [busy, setBusy] = useState(false)
  // Keep the last ask while the dialog animates out.
  const [shown, setShown] = useState<ConfirmAsk | null>(ask)
  if (ask && ask !== shown) setShown(ask)
  async function go() {
    if (!ask) return
    setBusy(true)
    try { await ask.run() } finally { setBusy(false); onClose() }
  }
  return (
    <ModalShell
      open={ask !== null}
      onClose={busy ? undefined : onClose}
      size="sm"
      title={shown?.title}
      footer={
        <>
          <Pill variant="quiet" onClick={onClose} disabled={busy}><Trans>Cancel</Trans></Pill>
          <Pill variant="destructive" className="bg-destructive/10 text-destructive" onClick={go} disabled={busy}>
            {busy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Trash2 className="w-3.5 h-3.5" />}
            {shown?.action}
          </Pill>
        </>
      }
    >
      <p className="text-[14px] text-muted-foreground">{shown?.body}</p>
    </ModalShell>
  )
}

// ── Helpers ───────────────────────────────────────────────────────────────────

/** The KOSync last-sync time: the API sends an ISO string; accept epoch
 *  seconds too. Unparseable input comes back as it was, never "Invalid Date". */
function formatSyncTime(value: string | number, locale: string): string {
  const d = typeof value === 'number'
    ? new Date(value < 1e12 ? value * 1000 : value)
    : new Date(/[zZ]|[+-]\d\d:\d\d$/.test(value) ? value : `${value}Z`)
  return Number.isNaN(d.getTime()) ? String(value) : d.toLocaleString(locale)
}

/** Long lists show this many rows, then "Show more". */
const LIST_PREVIEW = 8

function ShowMore({ all, hidden, onToggle }: { all: boolean; hidden: number; onToggle: () => void }) {
  return (
    <div className="pt-2">
      <Pill variant="quiet" onClick={onToggle} className="-ml-4">
        <ChevronDown className={cn('w-3.5 h-3.5 transition-transform duration-200 ease-(--spring)', all && 'rotate-180')} />
        {all ? <Trans>Show less</Trans> : <Plural value={hidden} one="Show # more" other="Show # more" />}
      </Pill>
    </div>
  )
}

function relativeTime(iso: string): string {
  const diff = Date.now() - new Date(iso).getTime()
  const seconds = Math.floor(diff / 1000)
  if (seconds < 60) return t`Just now`
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return t`${minutes}m ago`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return t`${hours}h ago`
  const days = Math.floor(hours / 24)
  if (days < 30) return t`${days}d ago`
  return new Date(iso).toLocaleDateString()
}

// ── Sub-components ────────────────────────────────────────────────────────────

function ConnectBlock({ rows }: { rows: { label: string; value: string; copy?: boolean }[] }) {
  const [copied, setCopied] = useState<string | null>(null)
  function copyValue(value: string) {
    navigator.clipboard.writeText(value).then(() => {
      setCopied(value)
      setTimeout(() => setCopied(null), 1500)
    })
  }
  return (
    <div className="rounded-[var(--radius-panel)] bg-card overflow-hidden text-[13px] px-1">
      {rows.map(({ label, value, copy }, i) => (
        <div key={i} className={cn('flex items-center gap-3 px-3 py-2.5', i > 0 && 'border-t border-border/50')}>
          <span className="text-muted-foreground w-20 shrink-0">{label}</span>
          <span className={cn('flex-1 truncate', copy ? 'font-mono text-foreground' : 'text-muted-foreground')}>{value}</span>
          {copy && (
            <button
              onClick={() => copyValue(value)}
              className={`p-1 rounded hover:bg-accent transition-colors text-muted-foreground hover:text-foreground shrink-0 touch-feedback ${PRESS}`}
              title={t`Copy`}
            >
              <CopiedIcon copied={copied === value} className="w-3 h-3" />
            </button>
          )}
        </div>
      ))}
    </div>
  )
}

/** Copy ↔ copied: the two icons cross-fade in place. */
function CopiedIcon({ copied, className }: { copied: boolean; className?: string }) {
  return (
    <Swap id={copied ? 'copied' : 'copy'} className="inline-flex">
      {copied ? <Check className={cn(className, 'text-success')} /> : <Copy className={className} />}
    </Swap>
  )
}

/** A small copy button that confirms with a check for a moment. */
function CopyButton({ value, title }: { value: string; title: string }) {
  const [copied, setCopied] = useState(false)
  return (
    <button
      onClick={() => navigator.clipboard.writeText(value).then(() => {
        setCopied(true)
        setTimeout(() => setCopied(false), 1500)
      })}
      className={`p-1 rounded hover:bg-accent transition-colors text-muted-foreground hover:text-foreground shrink-0 touch-feedback ${PRESS}`}
      title={title}
    >
      <CopiedIcon copied={copied} className="w-3 h-3" />
    </button>
  )
}

function PasswordField({
  label, value, onChange, show, onToggleShow, showToggle = false, error = false,
}: {
  label: string
  value: string
  onChange: (v: string) => void
  show: boolean
  onToggleShow?: () => void
  showToggle?: boolean
  error?: boolean
}) {
  return (
    <div>
      <label className="block text-[13px] text-muted-foreground mb-1.5">{label}</label>
      <div className="relative">
        <input
          type={show ? 'text' : 'password'}
          value={value}
          onChange={e => onChange(e.target.value)}
          required
          className={cn(
            'w-full h-9 rounded-lg bg-secondary pl-3 pr-10 text-[14px] text-foreground focus:outline-none focus:ring-1 focus:ring-ring',
            error && 'ring-1 ring-destructive'
          )}
        />
        {showToggle && onToggleShow && (
          <button
            type="button"
            onClick={onToggleShow}
            className="absolute right-0.5 top-1/2 -translate-y-1/2 p-2.5 text-muted-foreground hover:text-foreground transition-colors"
            tabIndex={-1}
          >
            <Swap id={show ? 'hide' : 'show'} className="inline-flex">{show ? <EyeOff className="w-3.5 h-3.5" /> : <Eye className="w-3.5 h-3.5" />}</Swap>
          </button>
        )}
      </div>
    </div>
  )
}

function PluginVersion() {
  const [label, setLabel] = useState<string | null>(null)
  useEffect(() => {
    api.get<{ version: string; build?: number; semver?: string }>('/plugin/version')
      // eslint-disable-next-line lingui/no-unlocalized-strings -- version identifier
      .then(r => setLabel(r.semver ? `v${r.semver} (build ${r.build ?? r.version})` : `v${r.version}`))
      .catch(() => {})
  }, [])
  if (!label) return null
  return (
    <span className="text-[12px] font-mono text-muted-foreground bg-secondary px-1.5 py-0.5 rounded shrink-0">
      {label}
    </span>
  )
}

const SETUP_STEPS: { title: MessageDescriptor; body: MessageDescriptor; mono?: string }[] = [
  {
    title: msg`Download the plugin`,
    body: msg`Click "Download plugin ZIP" above. A plugin key is automatically created and baked into the plugin, so there is nothing to configure by hand.`,
  },
  {
    title: msg`Copy to KOReader`,
    body: msg`Unzip the file and copy via SSH (or USB). Remove the old plugin first to ensure a clean install.`,
    // eslint-disable-next-line lingui/no-unlocalized-strings -- shell command
    mono: 'ssh root@<kindle-ip> "rm -rf /mnt/us/koreader/plugins/tomesync.koplugin" && scp -r tomesync.koplugin root@<kindle-ip>:/mnt/us/koreader/plugins/',
  },
  {
    title: msg`Restart KOReader`,
    body: msg`In KOReader: Settings > Device > Restart KOReader. The plugin loads automatically.`,
  },
  {
    title: msg`Open a book downloaded via OPDS`,
    body: msg`Books downloaded through the OPDS catalog are automatically mapped to their Tome book ID. Open one and TomeSync will start tracking your session immediately.`,
  },
  {
    title: msg`Verify it's working`,
    body: msg`In KOReader: main menu -> TomeSync -> "Test connection" to confirm the plugin can reach your Tome server.`,
  },
  {
    title: msg`Note on KOSync coexistence`,
    body: msg`TomeSync and KOSync can both be active. TomeSync tracks full reading sessions; KOSync only stores your last position.`,
  },
]

function SetupGuide() {
  const { i18n } = useLingui()
  const [open, setOpen] = useState(false)

  return (
    <div>
      <Disclosure open={open} onToggle={() => setOpen(v => !v)}>
        <Trans>Setup instructions</Trans>
      </Disclosure>
      <Unfold open={open}>
        <ol className="divide-y divide-border/70 border-b border-border/70">
          {SETUP_STEPS.map((step, i) => (
            <li key={i} className="flex gap-3 py-3">
              <span className="w-5 h-5 rounded-full bg-primary/10 text-primary font-bold flex items-center justify-center shrink-0 text-[11px] mt-0.5 tabular-nums">
                {i + 1}
              </span>
              <div className="min-w-0 space-y-1 text-[13px]">
                <p className="text-[14px] font-medium text-foreground">{i18n._(step.title)}</p>
                <p className="text-muted-foreground leading-relaxed">{i18n._(step.body)}</p>
                {step.mono && (
                  <p className="font-mono text-[12px] text-muted-foreground/80 break-all">{step.mono}</p>
                )}
              </div>
            </li>
          ))}
        </ol>
      </Unfold>
    </div>
  )
}

/** A plain disclosure row: the label and a chevron on a hairline, no box. */
function Disclosure({ open, onToggle, children }: { open: boolean; onToggle: () => void; children: React.ReactNode }) {
  return (
    <button
      type="button"
      onClick={onToggle}
      aria-expanded={open}
      className={`group flex w-full items-center gap-2 border-y border-border/70 py-2.5 text-left text-[14px] font-medium text-foreground transition-colors hover:text-primary touch-feedback ${PRESS}`}
    >
      <ChevronRight className={cn('w-4 h-4 text-muted-foreground transition-transform duration-200 ease-(--spring) group-hover:text-primary', open && 'rotate-90')} />
      {children}
    </button>
  )
}

function ExportButton({ format, label, exporting, onExport }: {
  format: 'json' | 'csv'
  label: string
  exporting: 'json' | 'csv' | null
  onExport: (f: 'json' | 'csv') => void
}) {
  const { t } = useLingui()
  const busy = exporting === format
  return (
    <Pill
      onClick={() => onExport(format)}
      disabled={exporting !== null}
      variant="secondary"
    >
      <SameWidth active={busy ? 1 : 0}>
        {[<><Download className="w-3 h-3 text-muted-foreground" />{t`Export ${label}`}</>, <><RefreshCw className="w-3 h-3 animate-spin" />{t`Exporting...`}</>]}
      </SameWidth>
    </Pill>
  )
}
