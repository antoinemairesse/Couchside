import { useEffect, useState } from 'react'
import { friendly } from './api'

/** Same test as the phone layout in styles.css: narrow, or a phone held sideways. */
const PHONE_QUERY = '(max-width: 760px), (pointer: coarse) and (max-height: 500px)'

export function useMedia(query: string) {
  const [match, setMatch] = useState(() => matchMedia(query).matches)
  useEffect(() => {
    const m = matchMedia(query)
    const f = () => setMatch(m.matches)
    f()
    m.addEventListener('change', f)
    return () => m.removeEventListener('change', f)
  }, [query])
  return match
}

export const usePhone = () => useMedia(PHONE_QUERY)

/** Loads now, then every `everyMs` while the page is open (live progress). The last answer stays on screen when a
 *  later call fails; answers that arrive after the page closed are dropped. `load` is read once, on mount. */
export function usePolling<T>(load: () => Promise<T>, everyMs: number): { data: T | null; error: string | null } {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    let alive = true
    const poll = () => load().then(x => { if (alive) { setData(x); setError(null) } }).catch(e => alive && setError(friendly(e)))
    poll()
    // Not while the tab is hidden (a phone in a pocket); fresh at once when it comes back.
    const timer = setInterval(() => { if (!document.hidden) poll() }, everyMs)
    const shown = () => { if (!document.hidden) poll() }
    document.addEventListener('visibilitychange', shown)
    return () => { alive = false; clearInterval(timer); document.removeEventListener('visibilitychange', shown) }
  }, [])   // eslint-disable-line react-hooks/exhaustive-deps
  return { data, error }
}
