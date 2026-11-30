// Starting playback from anywhere (hero "Play", detail buttons, episodes).
import { Api, friendly } from './api'
import type { Card, PlaybackLangs } from './types'
import { go, replace as replacePath, titlePath } from './router'

export function playPath(itemId: string, langs: PlaybackLangs | null | undefined, startTicks: number, title?: string | null,
                         key?: string | null) {
  const p = new URLSearchParams()
  if (langs?.audio) p.set('a', langs.audio)
  if (langs?.subtitles) p.set('s', langs.subtitles)
  p.set('m', langs?.subtitlesOnlyIfAudioMissing === false ? '0' : '1')
  if (startTicks > 0) p.set('t', String(startTicks))
  if (title) p.set('title', title)
  if (key) p.set('k', key)        // the title's key, for "Report a problem"
  return `/watch/${itemId}?${p}`
}

export const isPhone = () => matchMedia('(pointer: coarse)').matches && Math.min(screen.width, screen.height) < 600

/** Phones: full screen + landscape. Must run inside the tap's handler (user activation). */
export function enterImmersive() {
  if (!isPhone()) return
  const el = document.documentElement
  if (!document.fullscreenElement && el.requestFullscreen) {
    el.requestFullscreen({ navigationUI: 'hide' })
      .then(() => (screen.orientation as ScreenOrientation & { lock?: (o: string) => Promise<void> }).lock?.('landscape'))
      .catch(() => undefined)
  }
}

export function leaveImmersive() {
  try { screen.orientation?.unlock?.() } catch { /* not supported */ }
  if (document.fullscreenElement) document.exitFullscreen().catch(() => undefined)
}

export const openCard = (c: Card) => go(titlePath(c.key, c.season))

/** Play what a card points to: the resume point / next episode, as the detail page's main button would. */
export async function playCard(c: Card, replace = false) {     // replace: from the player (Back leaves it)
  enterImmersive()
  const to = (path: string) => (replace ? replacePath(path) : go(path))
  try {
    const d = await Api.details(c.key)
    if (d.playback) to(playPath(d.playback.itemId, d.playback, d.positionTicks ?? 0, d.title, d.key))
    else if (d.nextUp) to(playPath(d.nextUp.jellyfinId, d.playbackLangs, d.nextUp.resume ? d.nextUp.positionTicks : 0, d.title, d.key))
    else { leaveImmersive(); to(titlePath(c.key, c.season)) }   // replace mode kept: Back must not restart the finished film
  } catch (e) { leaveImmersive(); alert(friendly(e)) }
}

/** hls.js (its own chunk). A tab opened before a deploy asks for a chunk name that no longer exists: reload the page
 *  once (the new version), instead of "Server unreachable" at every playback. */
export async function loadHls() {
  try {
    const m = await import('hls.js')
    try { sessionStorage.removeItem('couchside.chunk-reload') } catch { /* storage blocked */ }
    return m.default
  } catch (e) {
    let again = false
    try { again = !sessionStorage.getItem('couchside.chunk-reload'); sessionStorage.setItem('couchside.chunk-reload', '1') } catch { /* storage blocked */ }
    if (again) { location.reload(); await new Promise(() => undefined) }
    throw e
  }
}
