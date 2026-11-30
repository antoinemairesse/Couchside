// Title page: backdrop on the right fading into the page, the title's logo, facts, synopsis and buttons on the left;
// then "Episodes" (seasons on the left, the episodes as a list with their synopsis on the right) and "More like this".
import { useEffect, useRef, useState } from 'react'
import { Api, formatEta, friendly, image, myList, session, versionLabel } from '../api'
import type { Card, Details, Episode, LetterboxdFilm, Quality, SeasonInfo } from '../types'
import { AgeTag, Button, Chip, ErrorBox, GridSkeleton, ImdbRating, LangTag, MyListButton, PosterCard, Progress, RateButton, TitleLogo } from '../components/ui'
import { Icon } from '../components/icons'
import { go } from '../router'
import { enterImmersive, openCard, playPath } from '../play'
import { ratingLabel, runtimeLabel, seasonLabel } from '../labels'
import { startParty } from './Party'
import { locale, t, tn } from '../i18n'

export { playPath }
const play = (path: string) => { enterImmersive(); go(path) }

const longDate = (iso?: string | null) =>
  iso ? new Date(iso.slice(0, 10)).toLocaleDateString(locale(), { day: 'numeric', month: 'long', year: 'numeric' }) : null

export function DetailPage({ itemKey, season }: { itemKey: string; season: string | null }) {
  const [d, setD] = useState<Details | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [reload, setReload] = useState(0)
  const [dialog, setDialog] = useState<number[] | null>(null)
  const [toast, setToast] = useState<string | null>(null)
  const [trailer, setTrailer] = useState(false)
  const [quality, setQuality] = useState<Quality[]>([])   // what is on the server: loaded apart, the page never waits for it

  useEffect(() => {
    Api.details(itemKey).then(x => {
      if (x.redirect) location.replace('#/title/' + x.redirect)   // not a new history entry: Back must not land here again
      else {
        if (x.inMyList) myList.keys.add(x.key); else myList.keys.delete(x.key)
        setD(x); setError(null)
      }
    }).catch(e => setError(friendly(e)))
  }, [itemKey, reload])
  useEffect(() => {
    let stale = false
    setQuality([])
    Api.quality(itemKey).then(q => { if (!stale) setQuality(q) }).catch(() => {})
    return () => { stale = true }
  }, [itemKey, d?.status])
  useEffect(() => {   // refresh while something is downloading so the progress moves
    if (d && (d.status === 'downloading' || d.status === 'requested')) {
      const t = setTimeout(() => setReload(r => r + 1), 20000)
      return () => clearTimeout(t)
    }
  }, [d])

  if (error && !d) return <ErrorBox message={error} onRetry={() => setReload(r => r + 1)} />
  if (!d) return <DetailSkeleton />

  const missing = d.seasons.filter(s => s.status === 'missing').map(s => s.number)
  const canRequest = d.requestLangs.length > 0
  const pb = d.playback
  const nu = d.nextUp
  const resume = (d.positionTicks ?? 0) > 0
  const meta = [d.year?.toString(), d.runtime ? runtimeLabel(d.runtime, d.mediaType === 'movie') : null,
    d.mediaType === 'tv' ? tn(d.seasons.length, '{n} season', '{n} seasons') : null,
    !d.imdb && d.rating ? ratingLabel(d.rating) : null].filter(Boolean)

  return (
    <div className="detail">
      <div className="detail-art">{(d.backdrop ?? d.poster) && <img src={image(d.backdrop ?? d.poster)} alt="" />}</div>
      <div className="detail-col">
        <div className="detail-head">
          <TitleLogo as="h1" className="detail-title" title={d.title} logo={d.logo} />
          <div className="detail-meta">
            {meta.map((m, i) => <span key={i}>{m}</span>)}
            <AgeTag rating={d.officialRating} />
            <ImdbRating imdb={d.imdb} />
            {(d.status === 'available' || d.status === 'partial') && <LangTag lang={d.lang} />}
            {quality[0] && <span className="q-tag">{quality[0].badge}</span>}
          </div>
          <Status d={d} />
          {d.letterboxd && <LetterboxdLine f={d.letterboxd} />}
          {d.saga && <SagaLine d={d} />}
          {d.overview && <p className="detail-overview">{d.overview}</p>}
        </div>
        <div className="detail-buttons">
          {pb && <Button icon="play" onClick={() => play(playPath(pb.itemId, pb, resume ? d.positionTicks! : 0, d.title, d.key))}>
            {resume ? t('Resume') : t('Play')}</Button>}
          {pb && resume && <Button kind="secondary" icon="replay" onClick={() => play(playPath(pb.itemId, pb, 0, d.title, d.key))}>
            {t('From the beginning')}</Button>}
          {!pb && nu && <Button icon="play" onClick={() => play(playPath(nu.jellyfinId, d.playbackLangs, nu.resume ? nu.positionTicks : 0, d.title, d.key))}>
            {nu.resume && nu.positionTicks > 0 ? t('Resume') : t('Play')} {t('S{s} · E{e}', { s: nu.season, e: nu.episode })}</Button>}
          {canRequest && d.mediaType === 'movie' && ['missing', 'cinema', 'upcoming'].includes(d.status) &&
            <Button icon="add" onClick={() => setDialog([])}>{t('Request')}</Button>}
          {canRequest && d.mediaType === 'tv' && missing.length > 0 &&
            <Button kind={pb || nu ? 'secondary' : 'primary'} icon="add" onClick={() => setDialog(pb || nu ? missing.slice(-1) : missing)}>
              {pb || nu ? t('Request more seasons') : t('Request')}</Button>}
          {(d.status === 'requested' || d.status === 'downloading') && !pb && !nu &&
            <Button kind="secondary" icon="check" disabled>{t('Requested')}</Button>}
          <MyListButton itemKey={d.key} />
          {/^(movie|tv):/.test(d.key) && <RateButton itemKey={d.key} rating={d.myRating} seen={d.seenElsewhere} onChange={(r, seen) => {
            setD({ ...d, myRating: r, seenElsewhere: seen })
            setToast(r === -1 ? t('Got it: it will not be suggested again.') : r || seen ? t('Thanks, the recommendations take it into account.') : t('Rating removed.'))
          }} />}
          {(pb || nu) && session.me?.isAdmin && <Button kind="secondary" icon="group" onClick={() => {
            const id = pb ? pb.itemId : nu!.jellyfinId
            const langs = pb ?? d.playbackLangs
            startParty(id, d.key, langs?.audio, langs?.subtitles, langs?.subtitlesOnlyIfAudioMissing !== false).catch(e => alert(friendly(e)))
          }}>{t('Watch party')}</Button>}
          {d.trailer && <Button kind="secondary" icon="trailer" onClick={() => setTrailer(true)}>{t('Trailer')}</Button>}
        </div>
        {toast && <div className="toast">{toast}</div>}
        {(d.genres.length > 0 || d.cast.length > 0 || !!d.directors?.length || !!d.creators?.length || !!d.studios?.length || quality.length > 0) && (
          <div className="detail-facts">
            {!!d.directors?.length && <p><span>{t('Director: ')}</span>{d.directors.join(', ')}</p>}
            {!!d.creators?.length && <p><span>{t('Created by: ')}</span>{d.creators.join(', ')}</p>}
            {!!d.studios?.length && <p><span>{d.mediaType === 'tv' ? t('Network and studio: ') : t('Studio: ')}</span>{d.studios.map((s, i) => (
              <span key={s}>{i > 0 && ', '}<a className="studio-link" href={'#/search?q=' + encodeURIComponent(s)}>{s}</a></span>))}</p>}
            {d.cast.length > 0 && <p><span>{t('Cast: ')}</span>{d.cast.slice(0, 6).map(c => c.name).join(', ')}</p>}
            {d.genres.length > 0 && <p><span>{t('Genres: ')}</span>{d.genres.slice(0, 4).join(', ')}</p>}
            {quality.map(q => <QualityLines key={q.lang} q={q} many={quality.length > 1} />)}
          </div>
        )}
        {/* Cast before the episodes: after a long list of episodes nobody saw it. */}
        {d.cast.some(c => c.photo) && <CastRow cast={d.cast} />}
        {d.mediaType === 'tv' && d.seasons.length > 0 &&
          <Seasons d={d} initial={season ? Number(season) : nu?.season} onRequest={setDialog} />}
        {d.saga && <section className="saga-row">
          <h2 className="section-title">{t('{name} · the series', { name: d.saga.name })}</h2>
          <div className="poster-grid">{d.saga.parts.map(c => (
            <div key={c.key} className={c.key === d.key ? 'saga-here' : ''}><PosterCard card={c} onOpen={openCard} /></div>))}</div>
        </section>}
        <Similar itemKey={d.key} />
      </div>
      {trailer && d.trailer && <TrailerModal videoKey={d.trailer.key} title={d.title} onClose={() => setTrailer(false)} />}
      {dialog && <RequestDialog d={d} preselected={dialog} onCancel={() => setDialog(null)}
        onDone={msg => { setDialog(null); setToast(msg); setReload(r => r + 1) }} />}
    </div>
  )
}

/** "Cast": the actors with their photo and role; one opens the search of their movies and shows (the search knows
 *  actors, people.py). */
function CastRow({ cast }: { cast: Details['cast'] }) {
  return (
    <section className="cast">
      <h2 className="section-title">{t('Cast')}</h2>
      <div className="cast-track">
        {cast.map(c => (
          <a key={c.name + (c.character ?? '')} className="cast-person" href={'#/search?q=' + encodeURIComponent(c.name)}
            title={t('Movies and shows with {name}', { name: c.name })}>
            <span className="cast-photo">{c.photo ? <img src={c.photo} alt="" loading="lazy" />
              : <span>{c.name.split(/\s+/).map(w => w[0]).slice(0, 2).join('')}</span>}</span>
            <span className="cast-name">{c.name}</span>
            {c.character && <span className="cast-role">{c.character}</span>}
          </a>
        ))}
      </div>
    </section>
  )
}

/** The trailer (YouTube, privacy-enhanced mode) over the page; Escape or a click outside closes it. */
function TrailerModal({ videoKey, title, onClose }: { videoKey: string; title?: string | null; onClose: () => void }) {
  useEffect(() => {
    const f = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', f)
    return () => window.removeEventListener('keydown', f)
  }, [onClose])
  return (
    <div className="overlay trailer" onClick={onClose}>
      <div className="trailer-box" onClick={e => e.stopPropagation()}>
        <iframe title={`${t('Trailer')} — ${title ?? ''}`} allow="autoplay; encrypted-media; fullscreen; picture-in-picture" allowFullScreen
          src={`https://www.youtube-nocookie.com/embed/${encodeURIComponent(videoKey)}?autoplay=1&rel=0&modestbranding=1&playsinline=1`} />
        <button className="icon-btn trailer-close" onClick={onClose} aria-label={t('Close')}><Icon name="close" size={30} /></button>
      </div>
    </div>
  )
}

/** Picture, sound and file of a version on the server. */
function QualityLines({ q, many }: { q: Quality; many: boolean }) {
  const of = many ? ` ${versionLabel(q.lang) || q.lang.toUpperCase()}` : ''
  return (
    <div className="q-lines">
      {q.video && <p><span>{t('Picture{of}: ', { of })}</span>{q.video}</p>}
      {q.audio && <p><span>{t('Sound{of}: ', { of })}</span>{q.audio}</p>}
      {q.file && <p><span>{t('File{of}: ', { of })}</span>{q.file}</p>}
    </div>
  )
}

function DetailSkeleton() {
  return (
    <div className="detail">
      <div className="detail-col">
        <div className="detail-head">
          <div className="skel" style={{ width: '60%', height: 'calc(90 * var(--dp))' }} />
          <div className="skel" style={{ width: '40%', height: 'calc(18 * var(--dp))', marginTop: 'calc(20 * var(--dp))' }} />
          <div className="skel" style={{ width: '90%', height: 'calc(80 * var(--dp))', marginTop: 'calc(20 * var(--dp))' }} />
        </div>
      </div>
    </div>
  )
}

/** "Film 2 of 3 · The Lord of the Rings", and what to watch first when earlier parts are not seen yet. */
function SagaLine({ d }: { d: Details }) {
  const s = d.saga!
  return (
    <div className="saga">
      <div className="saga-pos"><b>{s.index ? t('Film {i} of {n}', { i: s.index, n: s.total }) : t('{n} films', { n: s.total })}</b> · {s.name}</div>
      {s.before.length > 0 && (
        <div className="saga-before">
          <Icon name="info" size="1.2em" />
          <span>{t('Watch first: ')}{s.before.map((b, i) => (
            <span key={b.key}>{i > 0 && ', '}<a href={'#/title/' + b.key}>{b.title} ({b.n})</a></span>))}</span>
        </div>
      )}
    </div>
  )
}

/** One line about where the title stands. */
function Status({ d }: { d: Details }) {
  const dl = d.download
  if (d.status === 'downloading' && dl) return (
    <div className="status" style={{ color: 'var(--blue)' }}>
      {t('Downloading — {n} %', { n: Math.round(dl.progress * 100) })}{formatEta(dl.eta) ? ` · ${formatEta(dl.eta)}` : ''}
      <Progress className="status-progress" value={dl.progress} color="var(--blue)" />
    </div>
  )
  // Still in cinemas / not out yet (requested or not): say it plainly, with when it comes out online.
  if (d.releaseNote || d.status === 'cinema' || d.status === 'upcoming') return (
    <div className="release-box"><Icon name="ticket" size="1.4em" /><span>{d.releaseNote ?? t('Not out yet')}</span></div>
  )
  if (d.status === 'requested') return <div className="status dim">{t('Requested — the download starts as soon as a release is found')}</div>
  if (d.status === 'missing') return <div className="status dim">{t('Not on the server yet')}</div>
  if (d.mediaType === 'tv' && d.status === 'available' && d.seasons.some(s => s.status === 'missing'))
    return <div className="status-note">{t('Some seasons are not on the server yet')}</div>
  return null
}

/** "Episodes": the seasons on the left (chips on phones), the chosen season's episodes as a list. */
function Seasons({ d, initial, onRequest }: { d: Details; initial?: number; onRequest: (s: number[]) => void }) {
  const pick = () => (initial && d.seasons.some(s => s.number === initial) ? initial : d.seasons.find(s => s.inLibrary > 0)?.number ?? d.seasons[0].number)
  const [sel, setSel] = useState(pick)
  const season = d.seasons.find(s => s.number === sel)!
  return (
    <section className="eps">
      <h2 className="section-title">{t('Episodes')}</h2>
      <div className="eps-body">
        <nav className="eps-seasons" aria-label={t('Seasons')}>
          {d.seasons.map(s => (
            <button key={s.number} className={`eps-season ${s.number === sel ? 'on' : ''}`} onClick={() => setSel(s.number)}>
              <span>{t('Season {n}', { n: s.number })}</span><SeasonMark s={s} />
            </button>
          ))}
        </nav>
        <div className="eps-chips chips">
          {d.seasons.map(s => <Chip key={s.number} on={s.number === sel} onClick={() => setSel(s.number)}>{seasonLabel(s)}</Chip>)}
        </div>
        <div className="eps-main">
          {season.status === 'partial' && <p className="note eps-note">{t('{have} of {n} episodes on the server', { have: season.inLibrary, n: season.episodes })}</p>}
          {season.inLibrary === 0 && (
            <div className="box eps-box">
              <div>{season.status === 'requested' ? t('Season {n} requested — it will arrive by itself.', { n: season.number })
                : season.status === 'upcoming' ? (longDate(season.airDate) ? t('Season {n}: out on {date}.', { n: season.number, date: longDate(season.airDate) })
                  : t('Season {n}: release date not announced yet.', { n: season.number }))
                : t('Season {n} ({e} episodes) is not on the server yet.', { n: season.number, e: season.episodes })}</div>
              {season.status === 'missing' && d.requestLangs.length > 0 &&
                <Button icon="add" onClick={() => onRequest([season.number])}>{t('Request season {n}', { n: season.number })}</Button>}
            </div>
          )}
          {/* Every season shows its episodes (TMDB's list), the ones not on the server greyed out. */}
          {(d.tmdbId || (season.inLibrary > 0 && d.seriesJellyfinId)) && (
            <Episodes key={season.number} d={d} season={season.number}
              nextUpId={d.nextUp?.season === season.number ? d.nextUp.jellyfinId : undefined} />
          )}
        </div>
      </div>
    </section>
  )
}

function SeasonMark({ s }: { s: SeasonInfo }) {
  const marks: Record<string, string> = { partial: t('incomplete'), requested: t('requested'), upcoming: t('upcoming'), missing: t('to request') }
  return marks[s.status] ? <span className={`eps-mark ${s.status}`}>{marks[s.status]}</span> : null
}

/** The season's episodes: number, still (play on hover, progress), title, length, synopsis.
 *  The episode to watch is highlighted. */
function Episodes({ d, season, nextUpId }: { d: Details; season: number; nextUpId?: string }) {
  const [eps, setEps] = useState<Episode[] | null>(null)
  const current = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    setEps(null)
    ;(d.tmdbId ? Api.season(d.tmdbId, season) : Api.episodes(d.seriesJellyfinId!, season)).then(setEps).catch(() => setEps([]))
  }, [d.tmdbId, d.seriesJellyfinId, season])
  if (!eps) return <div className="ep-list">{[0, 1, 2].map(i => <div key={i} className="skel ep-skel" />)}</div>
  const target = nextUpId ? eps.find(e => e.jellyfinId === nextUpId) : eps.find(e => e.available && !e.played)
  return (
    <div className="ep-list">
      {eps.map(ep => {
        const pct = !ep.played && ep.playedPct > 0.01 ? ep.playedPct : 0
        const minutes = ep.runtimeTicks ? Math.round(ep.runtimeTicks / 600_000_000) : null
        const num = ep.episodeEnd && ep.episodeEnd !== ep.episode ? `${ep.episode}-${ep.episodeEnd}` : String(ep.episode ?? '')
        return (
          <div key={ep.jellyfinId ?? `${ep.season}-${ep.episode}`} className="ep-wrap">
          <button ref={ep === target ? current : undefined}
            className={`ep ${ep === target ? 'current' : ''} ${ep.available ? '' : 'off'}`} disabled={!ep.available || !ep.jellyfinId}
            onClick={() => ep.jellyfinId && play(playPath(ep.jellyfinId, d.playbackLangs, pct && ep.runtimeTicks ? Math.round(ep.runtimeTicks * pct) : 0, d.title, d.key))}>
            <span className="ep-num">{num}</span>
            <span className="ep-thumb">
              {ep.thumb ? <img src={image(ep.thumb)} alt="" loading="lazy" /> : <span className="lcard-ph" />}
              {ep.available ? <span className="ep-play"><Icon name="play" size="42%" /></span>
                : <span className="ep-off">{ep.status === 'upcoming' ? t('Coming soon') : t('Not on the server')}</span>}
              {pct > 0 && <Progress className="ep-progress" value={pct} />}
            </span>
            <span className="ep-text">
              <span className="ep-top">
                <span className="ep-title"><span className="ep-num-inline">{num}. </span>{ep.title}</span>
                <span className="ep-dur">{ep.played ? <><Icon name="check" size="1.1em" />{t('Watched')}</> : minutes ? `${minutes} min` : ''}</span>
              </span>
              {ep.overview && <span className="ep-overview">{ep.overview}</span>}
              {ep.quality && <span className="ep-quality">{ep.quality}</span>}
              {!ep.available && ep.status === 'upcoming' && <span className="ep-air">{ep.airDate ? t('Airs on {date}', { date: longDate(ep.airDate) }) : t('Air date unknown')}</span>}
            </span>
          </button>
          </div>
        )
      })}
    </div>
  )
}

/** "More like this": posters, library titles first in TMDB's ranking order. */
function Similar({ itemKey }: { itemKey: string }) {
  const [items, setItems] = useState<Card[] | null>(null)
  useEffect(() => { setItems(null); Api.similar(itemKey).then(setItems).catch(() => setItems([])) }, [itemKey])
  if (items && !items.length) return null
  return (
    <section className="similar">
      <h2 className="section-title">{t('More like this')}</h2>
      {items ? <div className="poster-grid">{items.map(c => <PosterCard key={c.key} card={c} onOpen={openCard} />)}</div> : <GridSkeleton count={6} />}
    </section>
  )
}

function RequestDialog({ d, preselected, onDone, onCancel }: { d: Details; preselected: number[]; onDone: (m: string) => void; onCancel: () => void }) {
  const [seasons, setSeasons] = useState(new Set(preselected))
  const [lang, setLang] = useState(d.defaultRequestLang && d.requestLangs.includes(d.defaultRequestLang) ? d.defaultRequestLang : d.requestLangs[0])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const requestable = d.seasons.filter(s => s.status === 'missing' || s.status === 'upcoming')
  useEffect(() => {
    const f = (e: KeyboardEvent) => { if (e.key === 'Escape') onCancel() }
    window.addEventListener('keydown', f)
    return () => window.removeEventListener('keydown', f)
  }, [onCancel])
  const send = async () => {
    if (d.mediaType === 'tv' && seasons.size === 0) { setError(t('Pick at least one season')); return }
    setBusy(true)
    try {
      await Api.request({ mediaType: d.mediaType, tmdbId: d.tmdbId!, seasons: d.mediaType === 'tv' ? [...seasons].sort((a, b) => a - b) : null, lang })
      onDone(versionLabel(lang) ? t('Request sent in {v} ✓ — follow it in “My requests”', { v: versionLabel(lang) }) : t('Request sent ✓ — follow it in “My requests”'))
    } catch (e) { setError(friendly(e)); setBusy(false) }
  }
  return (
    <div className="overlay" onClick={onCancel}>
      <div className="dialog" onClick={e => e.stopPropagation()}>
        <h2>{t('Request “{title}”', { title: d.title })}</h2>
        {(d.status === 'cinema' || d.status === 'upcoming') && <p className="dialog-note">{d.releaseNote}</p>}
        {d.mediaType === 'tv' && (
          <>
            <h3>{t('Seasons')}</h3>
            <div className="chips">
              {requestable.map(s => (
                <Chip key={s.number} on={seasons.has(s.number)} onClick={() => {
                  const n = new Set(seasons); n.has(s.number) ? n.delete(s.number) : n.add(s.number); setSeasons(n)
                }}>S{s.number}{s.status === 'upcoming' ? ` (${t('upcoming')})` : ''}</Chip>
              ))}
            </div>
          </>
        )}
        {d.requestLangs.length > 1 && (
          <>
            <h3>{t('Version')}</h3>
            <div className="chips">
              {d.requestLangs.map(v => <Chip key={v} on={lang === v} onClick={() => setLang(v)}>{versionLabel(v) || v}</Chip>)}
            </div>
          </>
        )}
        <div className="dialog-buttons">
          <Button disabled={busy} onClick={send}>{busy ? t('Sending…') : t('Send the request')}</Button>
          <Button kind="secondary" onClick={onCancel}>{t('Cancel')}</Button>
        </div>
        {error && <div className="error">{error}</div>}
      </div>
    </div>
  )
}

/** Letterboxd stars as text: 4.5 → "★★★★½". */
export function lbStars(r: number): string {
  return '★'.repeat(Math.floor(r)) + (r % 1 ? '½' : '')
}

/** What this profile logged on Letterboxd for this film. */
function LetterboxdLine({ f }: { f: LetterboxdFilm }) {
  const when = f.date ? new Date(f.date + 'T12:00:00').toLocaleDateString(locale(), { day: 'numeric', month: 'long', year: 'numeric' }) : null
  const parts = f.watched
    ? [f.rating != null ? <span key="r" className="lb-stars">{lbStars(f.rating)}</span> : null,
      f.liked ? <span key="l" className="lb-like">♥</span> : null,
      <span key="w">{when ? t('seen on {date}', { date: when }) : t('seen')}</span>]
    : f.watchlist ? [<span key="w">{t('in your watchlist')}</span>] : f.rating != null ? [<span key="r" className="lb-stars">{lbStars(f.rating)}</span>] : []
  if (!parts.some(Boolean)) return null
  return <div className="detail-lb"><span className="lb-name">Letterboxd</span>{parts}</div>
}
