// Interface language. The source text is English and is its own key: t('Continue watching') → the French text from
// locales/fr.json, or the English one when no translation exists. {name} placeholders are filled from `vars`.
import fr from './locales/fr.json'

export type Lang = 'en' | 'fr'
export const LANGS: Lang[] = ['en', 'fr']
const KEY = 'couchside.lang'
const tables: Record<Lang, Record<string, string>> = { en: {}, fr }

function initial(): Lang {
  try {
    const saved = localStorage.getItem(KEY)
    if (saved === 'en' || saved === 'fr') return saved
  } catch { /* storage blocked */ }
  return navigator.language?.toLowerCase().startsWith('fr') ? 'fr' : 'en'
}

let lang: Lang = initial()
const listeners = new Set<() => void>()
document.documentElement.lang = lang

export const getLang = () => lang

/** Switches the whole interface (App re-renders from the top when it changes). */
export function setLang(l: string | null | undefined) {
  const next: Lang = l === 'fr' ? 'fr' : 'en'
  try { localStorage.setItem(KEY, next) } catch { /* storage blocked */ }
  if (next === lang) return
  lang = next
  document.documentElement.lang = next
  listeners.forEach(f => f())
}

export function onLangChange(f: () => void) {
  listeners.add(f)
  return () => { listeners.delete(f) }
}

export function t(en: string, vars?: Record<string, string | number | null | undefined>): string {
  let s = tables[lang][en] ?? en
  if (vars) s = s.replace(/\{(\w+)\}/g, (m, k: string) => (k in vars && vars[k] != null ? String(vars[k]) : m))
  return s
}

/** Singular / plural, {n} = the count. French puts 0 and 1 in the singular, English only 1. */
export function tn(n: number, one: string, many: string, vars?: Record<string, string | number | null | undefined>): string {
  const single = lang === 'fr' ? Math.abs(n) < 2 : n === 1
  return t(single ? one : many, { n, ...vars })
}

/** For dates and numbers. */
export const locale = () => (lang === 'fr' ? 'fr-FR' : 'en-US')

/** "3,5" in French, "3.5" in English. */
export const decimal = (x: number, digits = 1) => x.toLocaleString(locale(), { minimumFractionDigits: digits, maximumFractionDigits: digits })
