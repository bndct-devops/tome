/** Wall clock of an instant in the reader's locale: "00:58", or "12:58 AM" where that is how times are told. */
export function clock(iso: string): string {
  const h12 = new Intl.DateTimeFormat(undefined, { hour: 'numeric' }).resolvedOptions().hour12
  return new Date(iso).toLocaleTimeString(undefined, { hour: h12 ? 'numeric' : '2-digit', minute: '2-digit' })
}

/** A wall clock the server names ("02:10"), told the same way. */
export const wallClock = (hhmm: string) => clock(`2000-01-01T${hhmm}:00`)
