// Short labels for title pages and the player.
import type { SeasonInfo } from './types'
import { decimal, getLang, t } from './i18n'

const SEASON_MARK: Record<string, string> = { available: '', partial: ' · incomplete', requested: ' · requested', upcoming: ' · upcoming' }
export const seasonLabel = (s: SeasonInfo) => t('Season {n}', { n: s.number }) + (s.status in SEASON_MARK ? (SEASON_MARK[s.status] && t(SEASON_MARK[s.status])) : ' +')

/** Age rating as an age ("13+"), from Jellyfin's (mostly US) official rating. */
const AGES: Record<string, string> = {
  'G': 'All ages', 'TV-G': 'All ages', 'TV-Y': 'All ages', 'TV-Y7': '7+', 'TV-Y7-FV': '7+', 'PG': '7+', 'TV-PG': '7+',
  'PG-13': '13+', 'TV-14': '13+', 'R': '16+', 'TV-MA': '16+', 'NC-17': '18+', 'X': '18+', 'NR': '', 'UNRATED': '', 'NOT RATED': '',
}
export function ageLabel(rating?: string | null): string | null {
  if (!rating) return null
  const r = rating.trim().toUpperCase()
  if (r in AGES) return AGES[r] ? t(AGES[r]) : null
  const n = r.match(/(\d{1,2})\s*\+?$/)       // "FR-12", "DE-16", "12"
  if (n) return `${Number(n[1])}+`
  if (/^(FR-)?(U|TP|TOUS PUBLICS)$/.test(r)) return t('All ages')
  return null
}

export const ratingLabel = (r: number) => `★ ${decimal(r)}`

export const runtimeLabel = (minutes: number, movie: boolean) =>
  movie ? `${Math.floor(minutes / 60)} h ${String(minutes % 60).padStart(2, '0')}` : t('{n} min / ep.', { n: minutes })

// Per interface language: built once at load, the track names stayed in the first language after a switch.
const namesByLang = new Map<string, Intl.DisplayNames | null>()
const names = () => {
  const l = getLang()
  if (!namesByLang.has(l)) {
    let n: Intl.DisplayNames | null = null
    try { n = new Intl.DisplayNames([l], { type: 'language' }) } catch { /* old browser */ }
    namesByLang.set(l, n)
  }
  return namesByLang.get(l) ?? null
}
const ISO3: Record<string, string> = { fre: 'fr', fra: 'fr', eng: 'en', jpn: 'ja', spa: 'es', ger: 'de', deu: 'de', ita: 'it', por: 'pt', kor: 'ko', chi: 'zh', zho: 'zh', rus: 'ru', ara: 'ar', dut: 'nl', nld: 'nl', pol: 'pl', swe: 'sv', dan: 'da', nor: 'no', fin: 'fi', tur: 'tr', hin: 'hi', heb: 'he' }

/** Jellyfin's three-letter language codes ("fre", "eng") as two letters ("fr", "en"), to compare with the profile's. */
export function lang2(code?: string | null): string | null {
  if (!code) return null
  const c = code.toLowerCase()
  return ISO3[c] ?? c.slice(0, 2)
}

function languageName(code?: string | null): string | null {
  const c = code?.trim().toLowerCase()
  if (!c || c === 'und') return null
  const two = c.length === 3 ? ISO3[c] ?? c : c
  try {
    const n = names()?.of(two)
    if (n && n.toLowerCase() !== two) return n.charAt(0).toUpperCase() + n.slice(1)
  } catch { /* unknown code */ }
  return code!
}

const channels = (n?: number | null) => n == null ? null : ({ 1: 'Mono', 2: t('Stereo'), 6: '5.1', 8: '7.1' } as Record<number, string>)[n] ?? t('{n} channels', { n })

interface StreamLike { Language?: string | null; Title?: string | null; Channels?: number | null; IsForced?: boolean; IsHearingImpaired?: boolean }

const extra = (s: StreamLike, lang: string) =>
  s.Title && s.Title.toLowerCase() !== lang.toLowerCase() && s.Title.toLowerCase() !== (s.Language ?? '').toLowerCase() ? s.Title : null

export function audioLabel(s: StreamLike) {
  const lang = languageName(s.Language) ?? t('Unknown language')
  return [lang, extra(s, lang), channels(s.Channels)].filter(Boolean).join(' · ')
}

export function textLabel(s: StreamLike) {
  const lang = languageName(s.Language) ?? s.Title ?? t('Unknown')
  const x = extra(s, lang)
  return [lang, x, s.IsForced ? t('forced') : null, s.IsHearingImpaired && !/sdh/i.test(x ?? '') ? t('hearing impaired') : null].filter(Boolean).join(' · ')
}

export const clock = (ms: number) => {
  const s = Math.max(0, Math.floor(ms / 1000))
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60
  return h ? `${h}:${String(m).padStart(2, '0')}:${String(sec).padStart(2, '0')}` : `${m}:${String(sec).padStart(2, '0')}`
}
