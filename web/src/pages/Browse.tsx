// Movies / Shows grids and Search.
import { useEffect, useRef, useState } from 'react'
import { Api, friendly, session } from '../api'
import type { Card, LibraryPage, SearchResult } from '../types'
import { ErrorBox, FilterMenu, Loading, PosterCard, genreOptions } from '../components/ui'
import { Icon } from '../components/icons'
import { openCard } from '../play'
import { t, tn } from '../i18n'

// Functions, not constants: the labels follow the interface language.
const sortChoices = () => [{ value: 'added', label: t('Recently added') }, { value: 'rating', label: t('Top rated') },
  { value: 'year', label: t('Newest') }, { value: 'title', label: t('A to Z') }, { value: 'runtime', label: t('Shortest') }]
const ratingFilters = (): { value: number | null; label: string }[] => [{ value: null, label: t('All ratings') },
  ...[6, 7, 8, 9].map(n => ({ value: n, label: t('{n} and up', { n }) }))]
// Movies, for the profiles linked to Letterboxd (the API's letterboxd.FILTERS).
const lbFilters = (): { value: string | null; label: string }[] => [{ value: null, label: t('All') },
  { value: '5', label: t('★★★★★ 5 stars') }, { value: '4.5', label: t('★★★★½ and up') }, { value: '4', label: t('★★★★ and up') },
  { value: 'liked', label: t('♥ Liked') }, { value: 'watched', label: t('Already seen') },
  { value: 'unwatched', label: t('Not seen yet') }, { value: 'watchlist', label: t('My watchlist') }]
const lbShort = (k: string) => ({ '5': '★★★★★', '4.5': t('★★★★½ and +'), '4': t('★★★★ and +'), liked: '♥',
  watched: t('Already seen'), unwatched: t('Not seen yet'), watchlist: t('Watchlist') } as Record<string, string>)[k]

/** What Movies / Shows showed, so coming back from a title page shows the same filters and list at once (the TV keeps
 *  the same in TabMemory). Forgotten when the profile changes. */
type BrowseMemory = { sort: string; genre: string | null; minRating: number | null; lb: string | null; quality: string | null; page: LibraryPage | null; genres: string[]
  discover: Card[]; next: number; more: boolean }
const memory: Record<string, BrowseMemory> = {}
let memoryOwner: string | undefined

export function BrowsePage({ type }: { type: 'movie' | 'tv' }) {
  if (memoryOwner !== session.current?.userId) { Object.keys(memory).forEach(k => delete memory[k]); memoryOwner = session.current?.userId }
  const mem = memory[type]
  const [sort, setSort] = useState(mem?.sort ?? 'added')
  const [genre, setGenre] = useState<string | null>(mem?.genre ?? null)
  const [minRating, setMinRating] = useState<number | null>(mem?.minRating ?? null)
  const [lb, setLb] = useState<string | null>(mem?.lb ?? null)
  const [quality, setQuality] = useState<string | null>(mem?.quality ?? null)     // "4K": only what plays in 4K
  const lbOn = type === 'movie' && !!session.me?.letterboxd      // Letterboxd has films only
  const sorts = lbOn ? [...sortChoices(), { value: 'lb', label: t('My Letterboxd rating') }] : sortChoices()
  const [page, setPage] = useState<LibraryPage | null>(mem?.page ?? null)
  const [genres, setGenres] = useState<string[]>(mem?.genres ?? [])
  const first = useRef(!!mem?.page)
  useEffect(() => { memory[type] = { ...(memory[type] ?? { discover: [], next: 1, more: true }), sort, genre, minRating, lb, quality, page, genres } }, [type, sort, genre, minRating, lb, quality, page, genres])
  const [error, setError] = useState<string | null>(null)
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    if (first.current) { first.current = false; return }    // shown from memory (Back): no reload
    let alive = true
    ;(async () => {
      try {
        let p = await Api.library(type, sort, genre, 0, 200, minRating, lb, quality)
        while (p.items.length < p.total && p.items.length < 1000) {
          const more = await Api.library(type, sort, genre, p.items.length, 200, minRating, lb, quality)
          if (!more.items.length) break
          p = { ...p, items: [...p.items, ...more.items] }
        }
        if (!alive) return
        setPage(p); setError(null)
        if (!genre && !minRating && !lb && !quality) setGenres(p.genres)
      } catch (e) { if (alive) setError(friendly(e)) }
    })()
    return () => { alive = false }
  }, [type, sort, genre, minRating, lb, quality, attempt])

  return (
    <div className="page browse">
      {/* The title, then one button per filter ("Genres ▾"…) instead of a wall of chips. Same on the TV. */}
      <div className="browse-head">
        <h1 className="page-title">{type === 'tv' ? t('Shows') : t('Movies')}</h1>
        <div className="filters">
          <FilterMenu title={t('Genres')} label={genre ?? t('Genres')} active={!!genre} value={genre} columns={3} onChange={setGenre}
            options={genreOptions(genres)} />
          <FilterMenu title={t('Sort by')} label={t('Sort: {s}', { s: sorts.find(o => o.value === sort)?.label ?? '' })} active={sort !== 'added'}
            value={sort} options={sorts} onChange={setSort} />
          <FilterMenu title={t('Rating')} label={minRating ? t('Rating: {n} and up', { n: minRating }) : t('All ratings')} active={!!minRating}
            value={minRating} options={ratingFilters()} onChange={setMinRating} />
          <FilterMenu title={t('Quality')} label={quality ? '4K' : t('All qualities')} active={!!quality} value={quality}
            options={[{ value: null as string | null, label: t('All qualities') }, { value: '4k' as string | null, label: '4K' }]} onChange={setQuality} />
          {lbOn && <FilterMenu title="Letterboxd" label={lb ? t('Letterboxd: {v}', { v: lbShort(lb) }) : 'Letterboxd'} active={!!lb}
            value={lb} options={lbFilters()} onChange={setLb} />}
          {(genre || minRating || lb || quality || sort !== 'added') && (
            <button className="freset" onClick={() => { setGenre(null); setMinRating(null); setLb(null); setQuality(null); setSort('added') }}>
              <Icon name="close" size="1.1em" />{t('Clear')}
            </button>
          )}
        </div>
      </div>
      {error && !page && <ErrorBox message={error} onRetry={() => setAttempt(a => a + 1)} />}
      <div className="browse-count">{page ? tn(page.total, '{n} title', '{n} titles') : error ? '' : t('Loading…')}</div>
      {page && (
        <div className="poster-grid">
          {page.items.map(c => <PosterCard key={c.key} card={c} onOpen={openCard} />)}
        </div>
      )}
      {/* "To discover" lists titles to request: nothing to do with the server's 4K files. */}
      {page && !quality && <Discover key={`${type}-${genre ?? ''}-${minRating ?? ''}-${lb ?? ''}`} type={type} genre={genre} minRating={minRating} lb={lbOn ? lb : null} />}
    </div>
  )
}

/** After what is on the server: suggestions to request, endless (this profile's picks first, then what is popular). */
function Discover({ type, genre, minRating, lb }: { type: 'movie' | 'tv'; genre: string | null; minRating: number | null; lb: string | null }) {
  const mem = memory[type]
  const kept = mem && mem.genre === genre && mem.minRating === minRating && mem.lb === lb && mem.discover.length ? mem : null      // Back: the same suggestions
  const fromLetterboxd = !!lb && lb !== 'unwatched'       // the Letterboxd films of the filter that are not on the server
  const [items, setItems] = useState<Card[]>(kept?.discover ?? [])
  const [next, setNext] = useState(kept?.next ?? 1)
  const [more, setMore] = useState(kept?.more ?? true)
  const [busy, setBusy] = useState(false)
  const sentinel = useRef<HTMLDivElement>(null)
  const seen = useRef(new Set<string>(items.map(c => c.key)))
  const generation = useRef(0)
  useEffect(() => { if (memory[type]) memory[type] = { ...memory[type], discover: items, next, more } }, [type, items, next, more])

  useEffect(() => {
    const el = sentinel.current
    if (!el || !more || busy) return
    const io = new IntersectionObserver(entries => {
      if (!entries[0].isIntersecting) return
      io.disconnect()
      const gen = generation.current
      setBusy(true)
      Api.discover(type, next, genre, minRating, lb).then(r => {
        if (gen !== generation.current) return
        const fresh = r.items.filter(c => !seen.current.has(c.key) && seen.current.add(c.key))
        setItems(cur => [...cur, ...fresh]); setNext(r.page + 1); setMore(r.hasMore)
      }).catch(() => setMore(false)).finally(() => gen === generation.current && setBusy(false))
    }, { rootMargin: '900px 0px' })
    io.observe(el)
    return () => io.disconnect()
  }, [type, genre, minRating, lb, next, more, busy])

  return (
    <section className="discover">
      {items.length > 0 && <h2 className="discover-title">{fromLetterboxd ? t('On Letterboxd, not on the server yet') : t('To discover') + (genre ? ` · ${genre}` : '')}</h2>}
      {items.length > 0 && <p className="discover-sub">{fromLetterboxd ? t('Open a title to request it.') : t('Not on the server yet: open a title to request it.')}</p>}
      <div className="poster-grid">
        {items.map(c => <PosterCard key={c.key} card={c} onOpen={openCard} />)}
      </div>
      <div ref={sentinel} className="discover-more">{more ? (busy ? t('Loading…') : '') : items.length ? t('End of the list') : ''}</div>
    </section>
  )
}

/** The last search, so Back from a title page shows the same results (and the extra pages) at once. */
let searchMemory: { owner?: string; query: string; result: SearchResult; extra: Card[]; next: number; more: boolean } | null = null

export function SearchPage({ q }: { q: string }) {
  if (searchMemory && searchMemory.owner !== session.current?.userId) searchMemory = null
  const kept = searchMemory && searchMemory.query === q.trim() ? searchMemory : null
  const [text, setText] = useState(q)
  const [result, setResult] = useState<SearchResult | null>(kept?.result ?? null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const input = useRef<HTMLInputElement>(null)
  const skipFirst = useRef(!!kept)
  // Endless: more titles to request, page after page (the TV does the same).
  const [extra, setExtra] = useState<Card[]>(kept?.extra ?? [])
  const [next, setNext] = useState(kept?.next ?? 2)
  const [more, setMore] = useState(kept?.more ?? false)
  const [loadingMore, setLoadingMore] = useState(false)
  const sentinel = useRef<HTMLDivElement>(null)
  const generation = useRef(0)

  useEffect(() => { if (!kept) input.current?.focus() }, [])
  useEffect(() => {
    if (result) searchMemory = { owner: session.current?.userId, query: text.trim(), result, extra, next, more }
  }, [result, extra, next, more])
  useEffect(() => {
    const query = text.trim()
    // Keep the address in sync without adding history entries (Back leaves the search page).
    // Safari throws after 100 calls in 30 s: the search page crashed while typing.
    try { history.replaceState(history.state, '', '#/search' + (query ? '?q=' + encodeURIComponent(query) : '')) } catch { /* rate-limited */ }
    if (skipFirst.current) { skipFirst.current = false; return }
    const gen = ++generation.current
    if (query.length < 2) { setResult(null); setBusy(false); setExtra([]); setMore(false); return }
    const t = setTimeout(() => {
      setBusy(true)
      Api.search(query).then(r => {
        if (gen !== generation.current) return
        setResult(r); setError(null); setExtra([]); setNext(2); setMore(!!r.hasMore); setLoadingMore(false)
      }).catch(e => gen === generation.current && setError(friendly(e)))
        .finally(() => gen === generation.current && setBusy(false))
    }, 350)
    return () => clearTimeout(t)
  }, [text])

  useEffect(() => {
    const el = sentinel.current
    if (!el || !more || loadingMore || !result) return
    const io = new IntersectionObserver(entries => {
      if (!entries[0].isIntersecting) return
      io.disconnect()
      const gen = generation.current
      setLoadingMore(true)
      Api.search(text.trim(), next).then(r => {
        if (gen !== generation.current) return
        setExtra(cur => {
          const seen = new Set([...result.library, ...result.requestable, ...cur].map(c => c.key))
          return [...cur, ...r.requestable.filter(c => !seen.has(c.key) && seen.add(c.key))]
        })
        setNext(next + 1); setMore(!!r.hasMore)
      }).catch(() => gen === generation.current && setMore(false))
        .finally(() => gen === generation.current && setLoadingMore(false))
    }, { rootMargin: '900px 0px' })
    io.observe(el)
    return () => io.disconnect()
  }, [result, next, more, loadingMore])

  const toRequest = result ? [...result.requestable, ...extra] : []
  return (
    <div className="search">
      <div className="search-bar">
        <label className="field search-field">
          <Icon name="search" size="1.2em" />
          <input ref={input} value={text} onChange={e => setText(e.target.value)} placeholder={t('Title, actor, director, studio…')}
            enterKeyHint="search" autoCapitalize="off" autoCorrect="off" spellCheck={false} />
        </label>
        {busy && <span className="search-busy">{t('Searching…')}</span>}
      </div>
      {error && <p className="search-hint" style={{ color: 'var(--red)' }}>{error}</p>}
      {result ? (
        <div className="search-results">
          {!!result.studios?.length && (
            <p className="search-people">{t('Titles from:')}
              {result.studios.map(s => <span key={s.name} className="search-person"><Icon name="movie" size="1.2em" />{s.name}</span>)}
            </p>)}
          {!!result.people?.length && (
            <p className="search-people">{t('Titles with:')}
              {result.people.map(p => (
                <span key={p.id} className="search-person">
                  {p.photo ? <img src={p.photo} alt="" loading="lazy" /> : <Icon name="person" size="1.2em" />}{p.name}
                </span>))}
            </p>)}
          {result.library.length > 0 && <>
            <h2 className="search-section">{t('On the server')}</h2>
            <div className="poster-grid">{result.library.map(c => <PosterCard key={c.key} card={c} onOpen={openCard} />)}</div>
          </>}
          {toRequest.length > 0 && <>
            <h2 className="search-section">{t('Not on the server yet — request it')}</h2>
            <div className="poster-grid">{toRequest.map(c => <PosterCard key={c.key} card={c} onOpen={openCard} />)}</div>
          </>}
          {!result.library.length && !toRequest.length && <p className="search-empty">{t('No results')}</p>}
          <div ref={sentinel} className="discover-more">{more ? (loadingMore ? t('Loading…') : '') : ''}</div>
        </div>
      ) : !text.trim() ? (
        <p className="search-hint">{t('A title, an actor, a director or a studio (Ghibli, Disney…). What is not on the server can be requested from its page.')}</p>
      ) : busy ? null : text.trim().length < 2 ? null : <Loading text={t('Searching…')} />}
    </div>
  )
}
