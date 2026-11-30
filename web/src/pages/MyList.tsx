// My list — every title of the profile's list on one page, with filters. The list is small (a few dozen titles):
// it comes in one call and is filtered here.
import { useEffect, useState } from 'react'
import { Api, friendly, myList, session } from '../api'
import type { Card } from '../types'
import { ErrorBox, FilterMenu, PosterCard } from '../components/ui'
import { Icon } from '../components/icons'
import { t, tn } from '../i18n'
import { openCard } from '../play'

export const MYLIST_TYPES: { value: string | null; label: string }[] = [
  { value: null, label: 'Movies and shows' }, { value: 'movie', label: 'Movies' }, { value: 'tv', label: 'Shows' }]
export const MYLIST_AVAIL: { value: string | null; label: string }[] = [
  { value: null, label: 'Available or not' }, { value: 'server', label: 'On the server' }, { value: 'request', label: 'Not on the server yet' }]
export const MYLIST_SEEN: { value: string | null; label: string }[] = [
  { value: null, label: 'Watched or not' }, { value: 'unwatched', label: 'Not watched yet' }, { value: 'started', label: 'Started' },
  { value: 'watched', label: 'Watched' }]
export const MYLIST_SORTS = [{ value: 'added', label: 'Recently added' }, { value: 'title', label: 'A to Z' },
  { value: 'year', label: 'Newest' }, { value: 'rating', label: 'Top rated' }]

type Filters = { type: string | null; avail: string | null; seen: string | null; genre: string | null; sort: string }
const NO_FILTERS: Filters = { type: null, avail: null, seen: null, genre: null, sort: 'added' }

/** Back from a title page: same filters and titles at once (the list is reloaded quietly behind). */
let memory: { owner?: string; filters: Filters; cards: Card[] } | null = null

export function applyMyListFilters(cards: Card[], f: Filters): Card[] {
  const started = (c: Card) => !c.played && (c.playedPct ?? 0) > 0.01
  const out = cards.filter(c =>
    (!f.type || c.mediaType === f.type)
    && (!f.avail || (f.avail === 'server') === (c.status === 'available'))
    && (!f.seen || (f.seen === 'watched' ? !!c.played : f.seen === 'started' ? started(c) : !c.played && !started(c)))
    && (!f.genre || (c.genres ?? []).includes(f.genre)))
  const score = (c: Card) => c.imdbRating ?? c.rating ?? 0
  if (f.sort === 'title') out.sort((a, b) => (a.title ?? '').localeCompare(b.title ?? '', undefined, { sensitivity: 'base' }))
  else if (f.sort === 'year') out.sort((a, b) => (b.year ?? 0) - (a.year ?? 0))
  else if (f.sort === 'rating') out.sort((a, b) => score(b) - score(a))
  return out
}

export function MyListPage() {
  if (memory && memory.owner !== session.current?.userId) memory = null
  const [cards, setCards] = useState<Card[] | null>(memory?.cards ?? null)
  const [f, setF] = useState<Filters>(memory?.filters ?? NO_FILTERS)
  const [error, setError] = useState<string | null>(null)
  const [attempt, setAttempt] = useState(0)
  const [, bump] = useState(0)
  useEffect(() => { const l = () => bump(x => x + 1); myList.listeners.add(l); return () => { myList.listeners.delete(l) } }, [])
  useEffect(() => { if (cards) memory = { owner: session.current?.userId, filters: f, cards } }, [cards, f])
  useEffect(() => {
    let alive = true
    Api.myListCards().then(c => {
      if (!alive) return
      setCards(c); setError(null)
      myList.set(c.map(x => x.key))
    }).catch(e => alive && setError(friendly(e)))
    return () => { alive = false }
  }, [attempt])

  // A title taken off the list (its menu, or its page) leaves the page at once.
  const listed = (cards ?? []).filter(c => myList.keys.has(c.key))
  const genres = [...new Set(listed.flatMap(c => c.genres ?? []))].sort((a, b) => a.localeCompare(b))
  const shown = applyMyListFilters(listed, f)
  const set = (patch: Partial<Filters>) => setF(cur => ({ ...cur, ...patch }))
  const filtered = f.type || f.avail || f.seen || f.genre || f.sort !== 'added'
  const label = (opts: { value: string | null; label: string }[], v: string | null) => t(opts.find(o => o.value === v)?.label ?? '')
  const tr = <T,>(opts: { value: T; label: string }[]) => opts.map(o => ({ ...o, label: t(o.label) }))

  return (
    <div className="page browse">
      <div className="browse-head">
        <h1 className="page-title">{t('My list')}</h1>
        <div className="filters">
          <FilterMenu title={t('Type')} label={label(MYLIST_TYPES, f.type)} active={!!f.type} value={f.type} options={tr(MYLIST_TYPES)} onChange={v => set({ type: v })} />
          <FilterMenu title={t('Genres')} label={f.genre ?? t('Genres')} active={!!f.genre} value={f.genre} columns={3} onChange={v => set({ genre: v })}
            options={[{ value: null as string | null, label: t('All genres') }, ...genres.map(g => ({ value: g as string | null, label: g }))]} />
          <FilterMenu title={t('Availability')} label={label(MYLIST_AVAIL, f.avail)} active={!!f.avail} value={f.avail} options={tr(MYLIST_AVAIL)} onChange={v => set({ avail: v })} />
          <FilterMenu title={t('Watched')} label={label(MYLIST_SEEN, f.seen)} active={!!f.seen} value={f.seen} options={tr(MYLIST_SEEN)} onChange={v => set({ seen: v })} />
          <FilterMenu title={t('Sort by')} label={t('Sort: {sort}', { sort: label(MYLIST_SORTS, f.sort) })} active={f.sort !== 'added'} value={f.sort}
            options={tr(MYLIST_SORTS)} onChange={v => set({ sort: v })} />
          {filtered && <button className="freset" onClick={() => setF(NO_FILTERS)}><Icon name="close" size="1.1em" />{t('Clear')}</button>}
        </div>
      </div>
      {error && !cards && <ErrorBox message={error} onRetry={() => setAttempt(a => a + 1)} />}
      <div className="browse-count">{cards ? tn(shown.length, '{n} title', '{n} titles') : error ? '' : t('Loading…')}</div>
      {cards && !listed.length && (
        <p className="page-empty">{t('Your list is empty. On a movie or show page, “+ My list” keeps it here for later.')}</p>
      )}
      {cards && !!listed.length && !shown.length && <p className="page-empty">{t('No title of your list matches these filters.')}</p>}
      <div className="poster-grid">
        {shown.map(c => <PosterCard key={c.key} card={c} onOpen={openCard} hoverPreview />)}
      </div>
    </div>
  )
}
