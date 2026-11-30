// Home: a billboard with
// the featured title's logo, synopsis and buttons, then the rows; the page scrolls (a computer is not a TV).
// Phones get another home: a big poster card over a blurred backdrop, then rows of posters.
import { useEffect, useState } from 'react'
import { Api, friendly, image, myList, session } from '../api'
import type { Card, Home } from '../types'
import { AgeTag, Button, CardRow, ErrorBox, LangTag, MyListButton, RowSkeleton, StorageWidget, TitleLogo } from '../components/ui'
import { openCard, playCard } from '../play'
import { usePhone } from '../hooks'
import { stopReported } from './Player'
import { t } from '../i18n'

export { openCard }

export function heroMeta(c: Card) {
  const parts = [c.year?.toString()]
  const status: Record<string, string> = {
    available: c.mediaType === 'tv' ? t('Show') : t('Movie'), missing: t('Not on the server yet'), requested: t('Requested'),
    downloading: t('Downloading'), upcoming: t('Coming soon'), cinema: t('In cinemas'),
  }
  parts.push(status[c.status])
  return parts.filter(Boolean).join('  ·  ')
}

/** The featured title: something on the server with art and a logo, picked once per visit (the billboard
 *  it does not change every time you come back to the home page). On the TV the billboard follows the focused card. */
export function pickHero(home: Home): Card | null {
  const rows = Object.fromEntries(home.rows.map(r => [r.id, r.items]))
  const pool = [...(rows['ready'] ?? []).slice(0, 3), ...(rows['for-you-server'] ?? []).slice(0, 6),
    ...(rows['latest-movies'] ?? []).slice(0, 3), ...(rows['latest-series'] ?? []).slice(0, 2)]
    .filter(c => c.status === 'available' && c.backdrop && c.logo)
  const all = home.rows.flatMap(r => r.items)
  try {
    const kept = sessionStorage.getItem('couchside.hero')
    const again = kept && all.find(c => c.key === kept && c.backdrop)
    if (again) return again
  } catch { /* storage blocked */ }
  const pick = pool.length ? pool[Math.floor(Math.random() * pool.length)] : all.find(c => c.backdrop) ?? all[0] ?? null
  try { if (pick) sessionStorage.setItem('couchside.hero', pick.key) } catch { /* ignore */ }
  return pick
}

function HeroButtons({ hero, phone }: { hero: Card; phone?: boolean }) {
  const resume = !hero.played && (hero.playedPct ?? 0) > 0.01
  return (
    <>
      {hero.status === 'available'
        ? <Button icon="play" onClick={() => playCard(hero)}>{resume ? t('Resume') : t('Play')}</Button>
        : <Button icon="add" onClick={() => openCard(hero)}>{t('Request')}</Button>}
      {/* "More info" on a computer, "My list" on phones (the poster itself opens the title). */}
      {phone ? <MyListButton itemKey={hero.key} /> : <Button kind="secondary" icon="info" onClick={() => openCard(hero)}>{t('More info')}</Button>}
    </>
  )
}

function Billboard({ hero, home }: { hero: Card | null; home: Home }) {
  const art = hero && image(hero.backdrop ?? hero.thumb ?? hero.poster)
  return (
    <div className="bb">
      <div className="bb-art">{art && <img key={art} src={art} alt="" />}</div>
      {hero && (
        <div className="bb-info">
          <TitleLogo as="h1" className="bb-title" title={hero.title} logo={hero.logo} />
          <div className="bb-meta">
            {[hero.year, ...(hero.genres ?? []).slice(0, 2)].filter(Boolean).map((m, i) => <span key={i}>{m}</span>)}
            <AgeTag rating={hero.officialRating} />
            <LangTag lang={hero.lang} />
          </div>
          {hero.overview && <p className="bb-overview">{hero.overview}</p>}
          <div className="bb-buttons"><HeroButtons hero={hero} /></div>
        </div>
      )}
      <StorageWidget s={home.storage} />
    </div>
  )
}

/** Phones: the featured title as a big poster card, its colours blurred behind it. */
function PhoneHero({ hero }: { hero: Card | null }) {
  if (!hero) return null
  // The clean art (backdrop), cropped to a portrait card: Jellyfin posters have the title painted in, which the
  // logo then repeated. A poster only when there is no backdrop (and then no logo over it).
  const poster = image(hero.backdrop ?? hero.poster)
  const showLogo = !!hero.backdrop
  return (
    <div className="mhero">
      {poster && <div className="mhero-bg" style={{ backgroundImage: `url("${poster}")` }} />}
      <div className="mhero-card">
        {poster && <img className="mhero-img" src={poster} alt="" onClick={() => openCard(hero)} />}
        <div className="mhero-shade" />
        <div className="mhero-info">
          {showLogo && <TitleLogo as="h1" className="mhero-title" title={hero.title} logo={hero.logo} />}
          {(hero.genres?.length ?? 0) > 0 && <div className="mhero-genres">{hero.genres!.slice(0, 3).join('  •  ')}</div>}
          <div className="mhero-buttons"><HeroButtons hero={hero} phone /></div>
        </div>
      </div>
    </div>
  )
}

let lastHome: { owner?: string; home: Home; hero: Card | null } | null = null   // Back: rows at once, same scroll

export function HomePage() {
  const kept = lastHome?.owner === session.current?.userId ? lastHome : null
  const [home, setHome] = useState<Home | null>(kept?.home ?? null)
  const [error, setError] = useState<string | null>(null)
  const [attempt, setAttempt] = useState(0)
  const [hero, setHero] = useState<Card | null>(kept?.hero ?? null)
  useEffect(() => { if (home) lastHome = { owner: session.current?.userId, home, hero } }, [home, hero])
  const phone = usePhone()

  useEffect(() => {   // "Marquer comme vu" / "Retirer": reload the rows
    const f = () => setAttempt(a => a + 1)
    window.addEventListener('couchside-home-changed', f)
    return () => window.removeEventListener('couchside-home-changed', f)
  }, [])
  useEffect(() => {
    setError(null)
    let full = false
    const show = (h: Home) => { myList.set(h.myList ?? []); setHome(h); setHero(cur => cur ?? pickHero(h)) }
    // The rows that come straight from the server first (Reprendre, Ma liste…), the recommendations when they are ready.
    if (!home) Api.home(true).then(h => { if (!full) show(h) }).catch(() => { /* the full page will tell */ })
    stopReported().then(() => Api.home()).then(h => { full = true; show(h) }).catch(e => setError(friendly(e)))
  }, [attempt])

  if (error && !home) return <ErrorBox message={error} onRetry={() => setAttempt(a => a + 1)} />
  if (!home) return <HomeSkeleton />
  return (
    <div className="home">
      {phone ? <PhoneHero hero={hero} /> : <Billboard hero={hero} home={home} />}
      <div className="home-rows">
        {home.rows.map(r => <CardRow key={r.id} title={r.title} cards={r.items} onOpen={openCard} posters={phone} rowId={r.id}
          link={r.id === 'my-list' ? '/my-list' : undefined} />)}
        {home.partial && [0, 1].map(i => <RowSkeleton key={`more-${i}`} posters={phone} />)}
        {phone && <div className="home-storage"><StorageWidget s={home.storage} /></div>}
      </div>
    </div>
  )
}

function HomeSkeleton() {
  return (
    <div className="home">
      <div className="bb skel-bb" />
      <div className="home-rows">{[0, 1, 2].map(i => <RowSkeleton key={i} />)}</div>
    </div>
  )
}
