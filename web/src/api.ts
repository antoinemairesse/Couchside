// Session (profiles in this browser), Couchside API and direct Jellyfin calls.
import type { Account, SubtitleSearch, LiveSession, PartyInfo, AdminRequest, CalendarEntry, Card, Details, Episode, Home, Issue, LetterboxdStatus, LibraryPage, Me, News, Prefs, Quality, AfterPick, SearchResult, ServerLoadInfo, Stats, StatsOverview, StatsPeriod, StorageItem, Storage } from './types'
import { decimal, locale, t } from './i18n'

export interface Profile {
  userId: string
  name: string
  token: string
  deviceId: string
  imageTag?: string | null
  color: number
  avatar?: string | null      // chosen in Settings (or the API's default), cached for the "Who's watching?" screen
}

/** Profile names start with a capital letter ("alex" → "Alex"), whatever Jellyfin has. */
export const displayName = (name?: string | null) => (name ? name.charAt(0).toLocaleUpperCase() + name.slice(1) : '')

export const avatarUrl = (id?: string | null) => (id ? `${location.origin}/avatars/${id}.png` : null)
export const AVATARS = Array.from({ length: 24 }, (_, i) => String(i + 1))

/** The API says which avatar a profile has: keep it with the profile in this browser. */
export function rememberMe(me: Me) {
  session.me = me
  const p = session.current
  if (p && me.avatar && p.avatar !== me.avatar) {
    p.avatar = me.avatar
    session.profiles = session.profiles.map(x => (x.userId === p.userId ? { ...x, avatar: me.avatar } : x))
    persist()
  }
}

const STORE = 'couchside.profiles'
const CURRENT = 'couchside.current'

function load(): Profile[] {
  try { return JSON.parse(localStorage.getItem(STORE) || '[]') } catch { return [] }
}

export const session = {
  profiles: load(),
  current: null as Profile | null,
  jellyfin: '',
  publicUrl: '',          // Couchside's public address — what invitation links use, even from the LAN address
  me: null as Me | null,
  configured: true,
  versions: [] as VersionInfo[],     // configured versions (one in most setups; VF / VO…)
  language: 'en',                    // the instance's default language
}

function persist() {
  try { localStorage.setItem(STORE, JSON.stringify(session.profiles)) } catch { /* private mode */ }
}

export function addProfile(p: Profile) {
  const color = p.color || session.profiles.length + 1
  session.profiles = [...session.profiles.filter(x => x.userId !== p.userId), { ...p, color }]
  persist()
}

export function removeProfile(p: Profile) {
  session.profiles = session.profiles.filter(x => x.userId !== p.userId)
  if (session.current?.userId === p.userId) selectProfile(null)
  persist()
}

export function selectProfile(p: Profile | null) {
  session.current = p
  session.me = null
  try { p ? sessionStorage.setItem(CURRENT, p.userId) : sessionStorage.removeItem(CURRENT) } catch { /* ignore */ }
}

export function rememberedProfile(): Profile | null {
  try {
    const id = sessionStorage.getItem(CURRENT)
    return session.profiles.find(p => p.userId === id) ?? null
  } catch { return null }
}

export function newDeviceId() {
  return 'couchside-web-' + crypto.getRandomValues(new Uint32Array(3)).join('').slice(0, 20)
}

export class HttpError extends Error {
  constructor(public code: number, message: string) { super(message) }
}

export function friendly(e: unknown): string {
  if (e instanceof HttpError) return e.code === 401 ? t('Session expired, sign this profile in again') : t(e.message)
  if (e instanceof TypeError) return t('Server unreachable')
  return e instanceof Error ? t(e.message) : t('Unexpected error')
}

async function parse<T>(r: Response): Promise<T> {
  const text = await r.text()
  if (!r.ok) {
    let detail = t('Error {n}', { n: r.status })
    try {
      const d = JSON.parse(text).detail
      // FastAPI's validation errors are a list: say which field, in plain words.
      detail = typeof d === 'string' ? d : Array.isArray(d) ? t('Value refused: {fields}', { fields: d.map(x => x?.loc?.slice(-1)[0] ?? '?').join(', ') }) : detail
    } catch { /* not json */ }
    throw new HttpError(r.status, detail)
  }
  return (text ? JSON.parse(text) : null) as T
}

// ---------- Couchside API (same origin) ----------

async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  if (session.current) headers.Authorization = `Bearer ${session.current.token}`
  return parse<T>(await fetch(path, { ...init, headers: { ...headers, ...(init.headers as object) } }))
}

export interface VersionInfo { id: string; label: string; dubbed: boolean; audio: string }

export async function initConfig() {
  const cfg = await api<{ configured: boolean; language: string; jellyfin: { lan: string; public: string }; api?: { public?: string };
    versions: VersionInfo[] }>('/api/config')
  session.configured = cfg.configured
  session.versions = cfg.versions ?? []
  session.language = cfg.language
  // An https page cannot load http LAN media; only use the LAN address when the page itself is http.
  session.jellyfin = location.protocol === 'http:' && cfg.jellyfin.lan ? cfg.jellyfin.lan : cfg.jellyfin.public
  session.publicUrl = (cfg.api?.public || location.origin).replace(/\/$/, '')
}

/** A version's name as shown ("VF", "VO"…); empty when there is only one. */
export const versionLabel = (id?: string | null) => session.versions.find(v => v.id === id)?.label || ''
export const multiVersion = () => session.versions.length > 1

export const Api = {
  me: () => api<Me>('/api/me'),
  home: (fast = false) => api<Home>(fast ? '/api/home?part=fast' : '/api/home'),
  details: async (key: string): Promise<Details> => {
    const [type, id] = key.split(':', 2)
    const d = await api<Details>(type === 'jf' ? `/api/item/jf/${id}` : `/api/item/${type}/${id}`)
    // Films come without "seasons" (and some titles without genres/cast): lists default to empty, like the TV app's
    // models do. Reading them as-is crashed every film page (blank page, nothing to play, "Au hasard" grey page).
    return { ...d, seasons: d.seasons ?? [], genres: d.genres ?? [], cast: d.cast ?? [], requestLangs: d.requestLangs ?? [] }
  },
  similar: (key: string) => {
    const [type, id] = key.split(':', 2)
    return type === 'jf' ? Promise.resolve([] as Card[]) : api<Card[]>(`/api/item/${type}/${id}/similar`)
  },
  /** "Continue with…" at the end of a movie / a show's last episode (api features.after). */
  after: (key: string) => {
    const [type, id] = key.split(':', 2)
    return type === 'jf' ? Promise.resolve({ card: null } as AfterPick) : api<AfterPick>(`/api/item/${type}/${id}/after`)
  },
  /** The YouTube trailer key, for the hover preview on computers. */
  trailerKey: (key: string) => {
    const [type, id] = key.split(':', 2)
    return type === 'jf' ? Promise.resolve({ key: null }) : api<{ key: string | null }>(`/api/item/${type}/${id}/trailer`)
  },
  quality: (key: string) => api<Quality[]>(`/api/quality/${encodeURIComponent(key)}`),
  /** A season's episodes from TMDB merged with the server's (missing ones included). */
  season: (tmdbId: number, season: number) => api<Episode[]>(`/api/item/tv/${tmdbId}/season/${season}`),
  episodes: (seriesId: string, season: number) => api<Episode[]>(`/api/series/${seriesId}/season/${season}`),
  search: (q: string, page = 1) => api<SearchResult>(`/api/search?q=${encodeURIComponent(q)}&page=${page}`),
  discover: (type: 'movie' | 'tv', page: number, genre: string | null, minRating: number | null = null, lb: string | null = null) =>
    api<{ items: Card[]; page: number; hasMore: boolean }>(`/api/discover/${type}?page=${page}${genre ? '&genre=' + encodeURIComponent(genre) : ''}${minRating ? '&minRating=' + minRating : ''}${lb ? '&lb=' + lb : ''}`),
  requests: () => api<Card[]>('/api/requests'),
  calendar: (days = 21) => api<CalendarEntry[]>(`/api/calendar?days=${days}`),
  random: () => api<Card>('/api/random'),
  library: (type: string, sort: string, genre: string | null, start = 0, limit = 200, minRating: number | null = null, lb: string | null = null,
    quality: string | null = null) =>
    api<LibraryPage>(`/api/library/${type}?sort=${sort}&start=${start}&limit=${limit}` +
      (genre ? `&genre=${encodeURIComponent(genre)}` : '') + (minRating ? `&minRating=${minRating}` : '') + (lb ? `&lb=${lb}` : '') +
      (quality ? `&quality=${quality}` : '')),
  letterboxd: {
    status: () => api<LetterboxdStatus>('/api/letterboxd'),
    setUsername: (username: string | null) => api<LetterboxdStatus>('/api/letterboxd', { method: 'PUT', body: JSON.stringify({ username }) }),
    importZip: (file: Blob) => api<LetterboxdStatus>('/api/letterboxd/import', { method: 'POST', body: file, headers: { 'Content-Type': 'application/zip' } }),
    forget: () => api('/api/letterboxd', { method: 'DELETE' }),
  },
  request: (body: { mediaType: string; tmdbId: number; seasons?: number[] | null; lang: string }) =>
    api<{ ok: boolean }>('/api/requests', { method: 'POST', body: JSON.stringify(body) }),
  setPrefs: (prefs: Prefs) =>
    api('/api/me/prefs', { method: 'PUT', body: JSON.stringify(prefs) }),
  refresh: () => api('/api/refresh', { method: 'POST', body: '{}' }),
  hideContinue: (key: string) => api('/api/continue/hide', { method: 'POST', body: JSON.stringify({ key }) }),
  hideSeason: (key: string, season: number) => api('/api/new-seasons/hide', { method: 'POST', body: JSON.stringify({ key, season }) }),
  setPlayed: (itemId: string, played = true) => api(`/api/played/${itemId}`, { method: 'POST', body: JSON.stringify({ played }) }),
  report: (body: { kind: string; key?: string | null; title?: string | null; itemId?: string; season?: number; episode?: number
    positionMs?: number; message?: string }) => api<{ ok: boolean }>('/api/issues', { method: 'POST', body: JSON.stringify(body) }),
  news: () => api<{ items: News[]; unseen: number; vapidPublicKey: string }>('/api/notifications'),
  newsSeen: () => api('/api/notifications/seen', { method: 'POST', body: '{}' }),
  pushSubscribe: (subscription: PushSubscriptionJSON) => api('/api/push/subscribe', { method: 'POST', body: JSON.stringify({ subscription }) }),
  pushUnsubscribe: (endpoint: string) => api('/api/push/unsubscribe', { method: 'POST', body: JSON.stringify({ endpoint }) }),
  pushTest: () => api<{ sent: number }>('/api/push/test', { method: 'POST', body: '{}' }),
  /** 👎 / 👍 / 👍👍 and "Déjà vu ailleurs" (recommendations). */
  feedback: (key: string, rating: -1 | 1 | 2 | null, seen: boolean) =>
    api(`/api/feedback/${encodeURIComponent(key)}`, { method: 'PUT', body: JSON.stringify({ rating, seen }) }),
  admin: {
    live: () => api<{ playing: LiveSession[]; recent: LiveSession[]; now: number }>('/api/admin/live'),
    issues: () => api<Issue[]>('/api/admin/issues'),
    resolve: (id: number, resolved: boolean) => api(`/api/admin/issues/${id}`, { method: 'POST', body: JSON.stringify({ resolved }) }),
    requests: () => api<AdminRequest[]>('/api/admin/requests'),
    storage: () => api<{ storage: Storage; items: StorageItem[]; count: number }>('/api/admin/storage'),
    accounts: () => api<Account[]>('/api/admin/accounts'),
    createAccount: (body: { name: string; password: string; access: string; lang: string; autoApprove: boolean; uiLang?: string }) =>
      api<{ ok: boolean; id: string; name: string; problem: string | null }>('/api/admin/accounts', { method: 'POST', body: JSON.stringify(body) }),
    updateAccount: (id: string, body: { password?: string; access?: string; disabled?: boolean; autoApprove?: boolean; subtitles?: boolean }) =>
      api<{ ok: boolean; problem: string | null }>(`/api/admin/accounts/${id}`, { method: 'PATCH', body: JSON.stringify(body) }),
  },
  /** Player → "More subtitles": Bazarr or OpenSubtitles through Jellyfin. */
  subtitles: {
    search: (itemId: string, lang: 'fr' | 'en') => api<SubtitleSearch>(`/api/subtitles/${itemId}?lang=${lang}`),
    download: (itemId: string, id: string) =>
      api<{ ok: boolean; index?: number; pending?: boolean; message?: string }>(`/api/subtitles/${itemId}`, { method: 'POST', body: JSON.stringify({ id }) }),
    sync: (itemId: string, index: number) => api<{ ok: boolean; index: number }>(`/api/subtitles/${itemId}/sync`, { method: 'POST', body: JSON.stringify({ index }) }),
    remove: (itemId: string, index: number) => api(`/api/subtitles/${itemId}/${index}`, { method: 'DELETE' }),
  },
  party: {
    create: (body: { itemId: string; key?: string | null; audio?: string | null; subtitles?: string | null; subtitlesOnlyIfMissing?: boolean }) =>
      api<{ code: string; member: string }>('/api/party', { method: 'POST', body: JSON.stringify(body) }),
    get: (code: string) => api<PartyInfo>(`/api/party/${code}`),
    join: (code: string, name: string) => api<{ member: string; name: string }>(`/api/party/${code}/join`, { method: 'POST', body: JSON.stringify({ name }) }),
    end: (code: string) => api(`/api/party/${code}`, { method: 'DELETE' }),
  },
  myList: (key: string, present: boolean) => api(`/api/mylist/${encodeURIComponent(key)}`, { method: present ? 'PUT' : 'DELETE' }),
  myListCards: () => api<Card[]>('/api/mylist'),
  server: () => api<ServerLoadInfo>('/api/server'),
  stats: (period: StatsPeriod, user?: string | null) => api<Stats>(`/api/stats?period=${period}${user ? '&user=' + user : ''}`),
  statsOverview: (period: StatsPeriod) => api<StatsOverview>(`/api/admin/stats?period=${period}`),
}

/** "Ma liste" keys of the current profile (from the home page and title pages), shared by every button. */
export const myList = {
  keys: new Set<string>(),
  listeners: new Set<() => void>(),
  set(keys: string[]) { this.keys = new Set(keys); this.listeners.forEach(f => f()) },
  async toggle(key: string) {
    const present = !this.keys.has(key)
    present ? this.keys.add(key) : this.keys.delete(key)
    this.listeners.forEach(f => f())
    try { await Api.myList(key, present) } catch (e) {
      present ? this.keys.delete(key) : this.keys.add(key)
      this.listeners.forEach(f => f())
      throw e
    }
  },
}

export function image(path?: string | null): string | undefined {
  if (!path) return undefined
  return path.startsWith('/') ? session.jellyfin + path : path
}

// ---------- Jellyfin ----------

/** "Chrome - Windows", "Safari - iPhone"… — what the admin page shows for this device. */
export function deviceName(): string {
  const ua = navigator.userAgent
  const os = /iPhone/.test(ua) ? 'iPhone' : /iPad/.test(ua) ? 'iPad' : /Android/.test(ua) ? (/Mobile/.test(ua) ? 'Android' : 'Android tablet')
    : /Windows/.test(ua) ? 'Windows' : /Mac OS X/.test(ua) ? 'Mac' : /CrOS/.test(ua) ? 'Chromebook' : /Linux/.test(ua) ? 'Linux' : 'Browser'
  const app = matchMedia('(display-mode: standalone)').matches ? 'App' : /Edg\//.test(ua) ? 'Edge' : /Firefox\//.test(ua) ? 'Firefox'
    : /OPR\//.test(ua) ? 'Opera' : /Chrome\//.test(ua) ? 'Chrome' : /Safari\//.test(ua) ? 'Safari' : 'Web'
  // ASCII only: Chrome and Firefox send other characters in a way Jellyfin rejects (400 without CORS headers →
  // "Server unreachable" on every playback); only Safari got through.
  return `${app} - ${os}`
}

export function jfHeader(deviceId: string, token?: string) {
  const base = `MediaBrowser Client="Couchside Web", Device="${deviceName()}", DeviceId="${deviceId}", Version="0.1.0"`
  return token ? `${base}, Token="${token}"` : base
}

export function currentHeader() {
  const p = session.current
  if (!p) throw new Error(t('No profile'))
  return jfHeader(p.deviceId, p.token)
}

export async function jf<T>(path: string, init: RequestInit = {}, header = currentHeader()): Promise<T> {
  return parse<T>(await fetch(session.jellyfin + path, {
    ...init,
    headers: { Authorization: header, 'Content-Type': 'application/json', ...(init.headers as object) },
  }))
}

export interface AuthResult { User: { Id: string; Name: string; PrimaryImageTag?: string }; AccessToken: string }

export const Jellyfin = {
  quickConnectInitiate: (deviceId: string) =>
    jf<{ Code: string; Secret: string }>('/QuickConnect/Initiate', { method: 'POST' }, jfHeader(deviceId)),
  quickConnectState: (deviceId: string, secret: string) =>
    jf<{ Authenticated: boolean }>(`/QuickConnect/Connect?secret=${secret}`, {}, jfHeader(deviceId)),
  quickConnectAuth: (deviceId: string, secret: string) =>
    jf<AuthResult>('/Users/AuthenticateWithQuickConnect', { method: 'POST', body: JSON.stringify({ Secret: secret }) }, jfHeader(deviceId)),
  login: (deviceId: string, user: string, pw: string) =>
    jf<AuthResult>('/Users/AuthenticateByName', { method: 'POST', body: JSON.stringify({ Username: user, Pw: pw }) }, jfHeader(deviceId)),
  logout: () => jf('/Sessions/Logout', { method: 'POST' }).catch(() => undefined),
}

export function profileFromAuth(auth: AuthResult, deviceId: string): Profile {
  return {
    userId: auth.User.Id.replace(/-/g, '').toLowerCase(),
    name: auth.User.Name,
    token: auth.AccessToken,
    deviceId,
    imageTag: auth.User.PrimaryImageTag ?? null,
    color: 0,
  }
}

// ---------- language helpers ----------

const ISO3_TO_2: Record<string, string> = {
  fre: 'fr', fra: 'fr', eng: 'en', jpn: 'ja', spa: 'es', ger: 'de', deu: 'de', ita: 'it', kor: 'ko',
  chi: 'zh', zho: 'zh', por: 'pt', rus: 'ru', dut: 'nl', nld: 'nl', swe: 'sv', dan: 'da', nor: 'no',
  pol: 'pl', tur: 'tr', hin: 'hi', ara: 'ar', heb: 'he', fin: 'fi',
}

export function lang2(code?: string | null): string | null {
  if (!code) return null
  const c = code.toLowerCase()
  return ISO3_TO_2[c] ?? c.slice(0, 2)
}

export function gigabytes(bytes: number) {
  const gb = bytes / 1e9
  return gb >= 1000 ? `${decimal(gb / 1000)} ${t('TB')}` : `${Math.round(gb)} ${t('GB')}`
}

/** "1.4 GB", "850 MB", "26 GB": file sizes (one decimal under 10 GB). */
export function fileSize(bytes: number) {
  const gb = bytes / 1e9
  if (gb < 1) return `${Math.max(1, Math.round(bytes / 1e6))} ${t('MB')}`
  return gb < 10 ? `${decimal(gb)} ${t('GB')}` : gigabytes(bytes)
}

export function formatEta(iso?: string | null): string | null {
  if (!iso) return null
  const minutes = Math.round((new Date(iso).getTime() - Date.now()) / 60000)
  if (Number.isNaN(minutes)) return null
  if (minutes <= 1) return t('almost done')
  if (minutes < 60) return t('{n} min left', { n: minutes })
  if (minutes < 1440) return t('{h} h {m} min left', { h: Math.floor(minutes / 60), m: minutes % 60 })
  return t('done by {date}', { date: new Date(iso).toLocaleString(locale(), { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) })
}

/** Couchside API call with extra headers (setup wizard: the setup code). */
export const apiCall = <T,>(path: string, init: RequestInit = {}) => api<T>(path, init)
