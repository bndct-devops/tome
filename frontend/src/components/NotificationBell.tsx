import { useState, useEffect, useRef, useCallback } from 'react'
import { Bell, BellOff, Check, BookOpen, Target, Timer } from 'lucide-react'
import { useNavigate } from 'react-router-dom'
import { cn } from '@/lib/utils'
import { useEscape } from '@/components/ModalShell'
import { AnimatePresence, m } from 'motion/react'
import { EASE, Pop, RunningNumber, listItem } from '@/components/motion'
import {
  listNotifications,
  markRead,
  markAllRead,
  type NotificationOut,
} from '@/lib/notifications'
import { Trans, useLingui } from '@lingui/react/macro'
import { t } from '@lingui/core/macro'

const POLL_INTERVAL_MS = 60_000 // 1 minute

// The unread badge and a row's unread dot grow in and shrink away (160 ms).
const GROW = { initial: { scale: 0 }, animate: { scale: 1 }, exit: { scale: 0 }, transition: { duration: 0.16, ease: EASE } } as const

// Uses the core t macro (global i18n) - called during render, so a locale
// switch re-renders it through I18nProvider like everything else.
function relativeTime(iso: string): string {
  const diff = Date.now() - new Date(iso).getTime()
  const mins = Math.floor(diff / 60_000)
  if (mins < 1) return t`just now`
  if (mins < 60) return t`${mins}m ago`
  const hrs = Math.floor(mins / 60)
  if (hrs < 24) return t`${hrs}h ago`
  const days = Math.floor(hrs / 24)
  return t`${days}d ago`
}

export function NotificationBell() {
  const { t } = useLingui()
  const [open, setOpen] = useState(false)
  const [notifications, setNotifications] = useState<NotificationOut[]>([])
  const [unreadCount, setUnreadCount] = useState(0)
  const [markingAll, setMarkingAll] = useState(false)
  const ref = useRef<HTMLDivElement>(null)
  const navigate = useNavigate()

  const fetchUnread = useCallback(async () => {
    try {
      const items = await listNotifications(true)
      setUnreadCount(items.length)
    } catch {
      // silently ignore - bell is non-critical
    }
  }, [])

  const fetchAll = useCallback(async () => {
    try {
      const items = await listNotifications()
      setNotifications(items)
      setUnreadCount(items.filter(n => !n.read).length)
    } catch {
      // silently ignore
    }
  }, [])

  // Poll for unread count
  useEffect(() => {
    fetchUnread()
    const interval = setInterval(fetchUnread, POLL_INTERVAL_MS)
    return () => clearInterval(interval)
  }, [fetchUnread])

  // When dropdown opens, load full list
  useEffect(() => {
    if (open) {
      fetchAll()
    }
  }, [open, fetchAll])

  // Close on outside click
  useEffect(() => {
    function handler(e: MouseEvent) {
      if (ref.current && !ref.current.contains(e.target as Node)) {
        setOpen(false)
      }
    }
    document.addEventListener('mousedown', handler)
    return () => document.removeEventListener('mousedown', handler)
  }, [])

  const close = useCallback(() => setOpen(false), [])
  useEscape(open, close)

  async function handleClickNotification(n: NotificationOut) {
    if (!n.read) {
      try {
        await markRead(n.id)
        setNotifications(prev => prev.map(x => x.id === n.id ? { ...x, read: true } : x))
        setUnreadCount(c => Math.max(0, c - 1))
      } catch {
        // best-effort
      }
    }
    if (n.link) {
      setOpen(false)
      // Internal links start with /
      if (n.link.startsWith('/')) {
        navigate(n.link)
      } else {
        window.open(n.link, '_blank', 'noopener,noreferrer')
      }
    }
  }

  async function handleMarkAll() {
    setMarkingAll(true)
    try {
      await markAllRead()
      setNotifications(prev => prev.map(n => ({ ...n, read: true })))
      setUnreadCount(0)
    } catch {
      // best-effort
    } finally {
      setMarkingAll(false)
    }
  }

  return (
    <div ref={ref} className="relative">
      <button
        onClick={() => setOpen(o => !o)}
        title={t`Notifications`}
        aria-label={t`Notifications`}
        className={cn(
          'relative flex items-center justify-center w-9 h-9 rounded-full transition-colors touch-feedback',
          open
            ? 'bg-background text-foreground'
            : 'text-muted-foreground hover:text-foreground hover:bg-background/70'
        )}
      >
        <Bell className="w-4 h-4" />
        <AnimatePresence initial={false}>
          {unreadCount > 0 && (
            <m.span key="badge" {...GROW} className="absolute top-0.5 right-0.5 flex items-center justify-center min-w-[16px] h-[16px] rounded-full bg-primary text-primary-foreground text-[10px] font-bold leading-none px-1 tabular-nums">
              {unreadCount > 99 ? '99+' : <RunningNumber value={unreadCount} />}
            </m.span>
          )}
        </AnimatePresence>
      </button>

      <Pop
          open={open}
          origin="top-right"
          // Below md the panel anchors to the viewport (a 380px panel hung off
          // a bell near the right edge ran off a 400px screen).
          className="z-50 flex flex-col overflow-hidden bg-card rounded-[var(--radius-panel)] shadow-2xl shadow-black/30 ring-1 ring-panel-ring max-md:fixed max-md:inset-x-3 max-md:top-[calc(3.5rem+env(safe-area-inset-top))] max-md:max-h-[calc(100dvh-5rem)] md:absolute md:right-0 md:top-full md:mt-2 md:w-[380px] md:max-h-[480px]">
          {/* Header */}
          <div className="flex items-center justify-between pl-5 pr-3 pt-4 pb-2 shrink-0 border-b border-border/70">
            <span className="font-display text-[17px] font-bold text-foreground"><Trans>Notifications</Trans></span>
            {unreadCount > 0 && (
              <button
                onClick={handleMarkAll}
                disabled={markingAll}
                className="inline-flex items-center gap-1.5 h-8 px-3 rounded-full text-[13px] text-muted-foreground hover:text-foreground hover:bg-secondary transition-colors disabled:opacity-50 touch-feedback"
              >
                <Check className="w-3.5 h-3.5" />
                <Trans>Mark all read</Trans>
              </button>
            )}
          </div>

          {/* List */}
          <div className="flex-1 overflow-y-auto pb-2">
            {notifications.length === 0 ? (
              <div className="py-10 text-center">
                <p className="text-[15px] font-medium text-foreground"><Trans>No notifications yet</Trans></p>
              </div>
            ) : (
              <div className="divide-y divide-border/70 border-b border-border/70">
              {/* New arrivals push the rows down by gliding, not jumping. */}
              <AnimatePresence initial={false}>
              {notifications.map(n => (
                <m.button
                  key={n.id}
                  {...listItem}
                  onClick={() => handleClickNotification(n)}
                  className="w-full flex items-start gap-3.5 px-5 py-3.5 text-left transition-colors hover:bg-secondary/50"
                >
                  <div className={cn(
                    'mt-0.5 flex items-center justify-center w-9 h-9 rounded-full shrink-0',
                    n.kind === 'wish_fulfilled' || n.kind === 'goal_reached'
                      ? 'bg-success/15 text-success'
                      : n.kind === 'yearbook'
                        ? 'bg-primary/15 text-primary'
                      : n.kind === 'channel_blocked'
                        ? 'bg-destructive/15 text-destructive'
                        : 'bg-secondary text-muted-foreground'
                  )}>
                    {n.kind === 'goal_reached' ? <Target className="w-4 h-4" /> : n.kind === 'channel_blocked' ? <BellOff className="w-4 h-4" /> : n.kind === 'session_suspect' ? <Timer className="w-4 h-4" /> : <BookOpen className="w-4 h-4" />}
                  </div>
                  <div className="flex-1 min-w-0">
                    <p className={cn(
                      'text-[14px] leading-snug line-clamp-2',
                      !n.read ? 'font-semibold text-foreground' : 'text-foreground/80'
                    )}>
                      {n.title}
                    </p>
                    {n.body && (
                      <p className="text-[13px] text-muted-foreground line-clamp-2 mt-1 leading-snug">{n.body}</p>
                    )}
                    <p className="text-[12px] text-muted-foreground/70 mt-1.5">{relativeTime(n.created_at)}</p>
                  </div>
                  {/* The dot's slot stays, so marking read moves nothing. */}
                  <span className="mt-2 w-2 h-2 shrink-0">
                    <AnimatePresence initial={false}>
                      {!n.read && <m.span key="dot" {...GROW} className="block w-2 h-2 rounded-full bg-primary" />}
                    </AnimatePresence>
                  </span>
                </m.button>
              ))}
              </AnimatePresence>
              </div>
            )}
          </div>
      </Pop>
    </div>
  )
}
