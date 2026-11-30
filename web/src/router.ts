// Hash router helpers (kept out of App.tsx to avoid circular imports).
export function go(path: string) { location.hash = path }

/** History index of this tab (history.state.idx: 0 = the page the app opened on), kept by App.tsx. */
let historyIdx = 0
let replacing = false             // the next entry replaces the current one (same index), see replace()
const stateIdx = () => (history.state as { idx?: number } | null)?.idx

/** Called by App on each page change: a page opened anew gets the next index, Back / Forward bring their own, a
 *  replaced page keeps the index of the one it replaced. */
export function stampHistory() {
  const st = (history.state ?? {}) as { idx?: number }
  if (typeof st.idx === 'number') { historyIdx = st.idx; replacing = false; return }
  if (!replacing) historyIdx += 1
  replacing = false
  try { history.replaceState({ ...st, idx: historyIdx }, '') } catch { /* rate-limited */ }
}

/** Another page in place of this one (next episode, a redirect): Back skips it. */
export function replace(path: string) { replacing = true; location.replace('#' + path) }

/** Somewhere in the app to go back to (the app installed on a phone or a computer has no browser buttons). */
export const canGoBack = () => (stateIdx() ?? 0) > 0
/** Back in the app, else home — never out of the app (a player link opened in a tab that saw another site first). */
export const goBack = () => (canGoBack() ? history.back() : go('/'))

/** A title page, opened on a given season ("?s=2") when there is one. */
export const titlePath = (key: string, season?: number | null) => '/title/' + key + (season ? `?s=${season}` : '')
