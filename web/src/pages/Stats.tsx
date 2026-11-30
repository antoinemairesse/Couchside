// My stats — what this profile watched: hours, genres, shows and movies, when and on which screen, and what its
// requests weigh on the server. The admin can look at every profile (Administration → Stats links here with ?user=).
// Data: api/couchside/stats.py (Jellyfin's Playback Reporting plugin).
import { useEffect, useState } from 'react'
import { Api, friendly, gigabytes, image, session } from '../api'
import type { Stats, StatsOverview, StatsPeriod, StatsTitle } from '../types'
import { ErrorBox, FilterMenu, Loading } from '../components/ui'
import { go } from '../router'
import { decimal, locale, t, tn } from '../i18n'

const PERIODS: { value: StatsPeriod; label: string }[] = [
  { value: '30', label: 'Last 30 days' }, { value: '365', label: 'Last 12 months' }, { value: 'all', label: 'All time' }]
const periods = () => PERIODS.map(p => ({ ...p, label: t(p.label) }))
const WEEKDAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']

/** "123 h", "4.4 h", "35 min". */
function fmtHours(h: number): string {
  if (h <= 0) return '0 h'
  if (h < 1) return `${Math.max(1, Math.round(h * 60))} min`
  return `${h >= 20 ? Math.round(h) : decimal(h, h % 1 ? 1 : 0)} h`
}
// The API counts in gigabytes; gigabytes() takes bytes and writes the units in the interface language (Go / To).
const fmtGb = (gb: number) => gigabytes(gb * 1e9)
const dayLabel = (iso: string, opts: Intl.DateTimeFormatOptions) => new Date(iso + 'T12:00:00').toLocaleDateString(locale(), opts)

/** The activity bars: one per day over 30 days, else one per month (empty days / months count as 0). */
function activity(s: Stats): { label: string; tip: string; hours: number }[] {
  const by = new Map(s.byDay.map(d => [d.date, d.hours]))
  const today = new Date()
  if (s.period === '30') {
    return Array.from({ length: 30 }, (_, i) => {
      const d = new Date(today.getFullYear(), today.getMonth(), today.getDate() - 29 + i)
      const iso = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
      const h = by.get(iso) ?? 0
      return { label: d.getDate() === 1 || i === 0 ? dayLabel(iso, { day: 'numeric', month: 'short' }) : String(d.getDate()),
        tip: `${dayLabel(iso, { weekday: 'long', day: 'numeric', month: 'long' })}: ${fmtHours(h)}`, hours: h }
    })
  }
  const months = new Map<string, number>()
  for (const d of s.byDay) months.set(d.date.slice(0, 7), (months.get(d.date.slice(0, 7)) ?? 0) + d.hours)
  const first = s.period === '365' ? new Date(today.getFullYear(), today.getMonth() - 11, 1)
    : s.byDay.length ? new Date(s.byDay[0].date.slice(0, 7) + '-01T12:00:00') : today
  const out = []
  for (let d = new Date(first.getFullYear(), first.getMonth(), 1); d <= today; d = new Date(d.getFullYear(), d.getMonth() + 1, 1)) {
    const k = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`
    const h = months.get(k) ?? 0
    out.push({ label: d.toLocaleDateString(locale(), { month: 'short' }).replace('.', ''),
      tip: `${d.toLocaleDateString(locale(), { month: 'long', year: 'numeric' })}: ${fmtHours(h)}`, hours: h })
  }
  return out
}

/** Vertical bars, one series (no legend): thin marks on a recessive baseline, the value in a bubble on hover/tap. */
function Bars({ data, label, every = 1 }: { data: { label: string; tip: string; hours: number }[]; label: string; every?: number }) {
  const max = Math.max(...data.map(d => d.hours), 0.0001)
  return (
    <div className="sbars" role="img" aria-label={label + ': ' + data.map(d => d.tip).join(', ')}>
      {data.map((d, i) => (
        <div key={i} className="sbar" tabIndex={-1} data-tip={d.tip}>
          <div className="sbar-track"><div className="sbar-fill" style={{ height: `${(d.hours / max) * 100}%` }} /></div>
          <div className="sbar-label">{i % every === 0 ? d.label : ''}</div>
        </div>
      ))}
    </div>
  )
}

/** Horizontal bars with the name and the value written next to each (genres, screens). */
function HBars({ data }: { data: { name: string; hours: number }[] }) {
  const max = Math.max(...data.map(d => d.hours), 0.0001)
  return (
    <div className="shbars">
      {data.map(d => (
        <div key={d.name} className="shbar">
          <span className="shbar-name">{d.name}</span>
          <span className="shbar-track"><span className="shbar-fill" style={{ width: `${Math.max(1.5, (d.hours / max) * 100)}%` }} /></span>
          <span className="shbar-value">{fmtHours(d.hours)}</span>
        </div>
      ))}
    </div>
  )
}

function TopTitles({ titles }: { titles: StatsTitle[] }) {
  return (
    <div className="stop">
      {titles.map((x, i) => (
        <button key={`${x.title}-${i}`} className="stop-item" disabled={!x.key} onClick={() => x.key && go('/title/' + x.key)}>
          <span className="stop-rank">{i + 1}</span>
          <span className="stop-poster">{x.poster ? <img src={image(x.poster)} alt="" loading="lazy" /> : <span>{x.title}</span>}</span>
          <span className="stop-info">
            <span className="stop-title">{x.title}</span>
            <span className="stop-meta">{fmtHours(x.hours)}{x.episodes ? ' · ' + tn(x.episodes, '{n} episode', '{n} episodes') : ''}</span>
          </span>
        </button>
      ))}
    </div>
  )
}

function Tile({ value, label, sub }: { value: string; label: string; sub?: string }) {
  return <div className="stile"><div className="stile-value">{value}</div><div className="stile-label">{label}</div>{sub && <div className="stile-sub">{sub}</div>}</div>
}

const NoPlugin = () => <p className="page-empty">{t('Viewing history needs Jellyfin’s “Playback Reporting” plugin (Dashboard → Plugins → Catalog), and jellyfin.db mounted read-only next to it.')}</p>

let lastPeriod: StatsPeriod = '365'

export function StatsPage({ user }: { user: string | null }) {
  const admin = !!session.me?.isAdmin
  const [period, setPeriod] = useState<StatsPeriod>(lastPeriod)
  const [stats, setStats] = useState<Stats | null>(null)
  const [people, setPeople] = useState<StatsOverview['users']>([])
  const [error, setError] = useState<string | null>(null)
  const [attempt, setAttempt] = useState(0)
  useEffect(() => { lastPeriod = period }, [period])
  useEffect(() => {
    let alive = true
    setError(null)
    Api.stats(period, user).then(s => { if (alive) setStats(s) }).catch(e => alive && setError(friendly(e)))
    return () => { alive = false }
  }, [period, user, attempt])
  useEffect(() => { if (admin) Api.statsOverview(period).then(o => setPeople(o.users)).catch(() => undefined) }, [admin, period])

  const mine = !user || user === session.current?.userId
  const who = people.find(p => p.id === user)?.name
  const s = stats
  const n = s?.totals
  return (
    <div className="page stats">
      <div className="browse-head">
        <h1 className="page-title">{mine ? t('My stats') : t('Stats of {name}', { name: who ?? '…' })}</h1>
        <div className="filters">
          <FilterMenu title={t('Period')} label={t(PERIODS.find(p => p.value === period)!.label)} active={period !== '365'} value={period}
            options={periods()} onChange={setPeriod} />
          {admin && people.length > 0 && (
            <FilterMenu title={t('Profile')} label={mine ? t('My profile') : who ?? t('Profile')} active={!mine} value={user ?? session.current?.userId ?? null}
              options={people.map(p => ({ value: p.id as string | null, label: p.name }))}
              onChange={v => go(v === session.current?.userId ? '/stats' : '/stats?user=' + v)} />
          )}
          {admin && <a className="freset" href="#/admin?tab=stats">{t('Everyone')}</a>}
        </div>
      </div>
      {error && !s && <ErrorBox message={error} onRetry={() => setAttempt(a => a + 1)} />}
      {!s && !error && <Loading />}
      {s && n && !s.available && <NoPlugin />}
      {s && n && s.available && (
        <>
          {s.since && period === 'all' && <p className="page-sub">{t('Since {date}', { date: new Date(s.since).toLocaleDateString(locale(), { day: 'numeric', month: 'long', year: 'numeric' }) })}</p>}
          {n.hours === 0 ? <p className="page-empty">{t('Nothing watched in this period.')}</p> : <>
            <div className="stiles">
              <Tile value={fmtHours(n.hours)} label={t('watched')} sub={tn(n.days, '{n} day with something played', '{n} days with something played')} />
              <Tile value={String(n.episodes)} label={tn(n.episodes, 'episode', 'episodes')} sub={tn(n.series, 'of {n} show', 'of {n} shows')} />
              <Tile value={String(n.movies)} label={tn(n.movies, 'movie', 'movies')} />
              {s.bestDay && <Tile value={fmtHours(s.bestDay.hours)} label={t('record in one day')} sub={dayLabel(s.bestDay.date, { weekday: 'long', day: 'numeric', month: 'long' })} />}
            </div>
            <section className="ssec">
              <h2 className="ssec-title">{t('Activity')}</h2>
              <Bars data={activity(s)} label={t('Hours watched')} every={s.period === '30' ? 5 : 1} />
            </section>
            <div className="sgrid">
              {s.genres.length > 0 && <section className="ssec"><h2 className="ssec-title">{t('Favourite genres')}</h2><HBars data={s.genres.slice(0, 6)} /></section>}
              {s.apps.length > 0 && <section className="ssec"><h2 className="ssec-title">{t('On which screen')}</h2><HBars data={s.apps} /></section>}
              <section className="ssec"><h2 className="ssec-title">{t('Which day')}</h2>
                <Bars data={s.weekdays.map((h, i) => ({ label: t(WEEKDAYS[i]).slice(0, 3), tip: `${t(WEEKDAYS[i])}: ${fmtHours(h)}`, hours: h }))}
                  label={t('Hours by day of the week')} /></section>
              <section className="ssec"><h2 className="ssec-title">{t('What time')}</h2>
                <Bars data={s.hours.map((h, i) => ({ label: `${i}h`, tip: `${i}h – ${i + 1}h: ${fmtHours(h)}`, hours: h }))} label={t('Hours by time of day')} every={6} /></section>
            </div>
            {s.topSeries.length > 0 && <section className="ssec"><h2 className="ssec-title">{t('Most watched shows')}</h2><TopTitles titles={s.topSeries.slice(0, 5)} /></section>}
            {s.topMovies.length > 0 && <section className="ssec"><h2 className="ssec-title">{t('Movies')}</h2><TopTitles titles={s.topMovies.slice(0, 5)} /></section>}
          </>}
        </>
      )}
      {s && (
        <section className="ssec">
          <h2 className="ssec-title">{t('Requests')}</h2>
          <div className="stiles">
            <Tile value={String(s.requests.count)} label={tn(s.requests.count, 'request', 'requests')} sub={t('all time')} />
            <Tile value={fmtGb(s.requests.gigabytes)} label={t('downloaded')} sub={tn(s.requests.available, '{n} requested title on the server', '{n} requested titles on the server')} />
          </div>
        </section>
      )}
    </div>
  )
}

/** Administration → Stats: one line per profile; a line opens that profile's stats. */
export function StatsOverviewPane() {
  const [period, setPeriod] = useState<StatsPeriod>(lastPeriod)
  const [o, setO] = useState<StatsOverview | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    let alive = true        // a quick period change: only the last period's answer
    setO(null)
    Api.statsOverview(period).then(x => alive && setO(x)).catch(e => alive && setError(friendly(e)))
    return () => { alive = false }
  }, [period])
  if (error && !o) return <ErrorBox message={error} />
  return (
    <div className="stats">
      <div className="filters" style={{ marginBottom: 'calc(16 * var(--dp))' }}>
        <FilterMenu title={t('Period')} label={t(PERIODS.find(p => p.value === period)!.label)} active={period !== '365'} value={period}
          options={periods()} onChange={setPeriod} />
        {o && o.available && <span className="muted">{t('{hours} watched in all', { hours: fmtHours(o.totalHours) })}</span>}
      </div>
      {!o ? <Loading /> : !o.available ? <NoPlugin /> : (
        <div className="stable-wrap">
          <table className="stable">
            <thead><tr><th>{t('Profile')}</th><th>{t('Watched')}</th><th>{t('Episodes')}</th><th>{t('Movies')}</th><th>{t('Favourite genre')}</th>
              <th>{t('Requests')}</th><th>{t('Downloaded')}</th><th>{t('Last played')}</th></tr></thead>
            <tbody>
              {o.users.map(u => (
                <tr key={u.id} onClick={() => go('/stats?user=' + u.id)} tabIndex={0} onKeyDown={e => e.key === 'Enter' && go('/stats?user=' + u.id)}>
                  <td className="stable-name">{u.name}</td><td>{fmtHours(u.hours)}</td><td>{u.episodes}</td><td>{u.movies}</td>
                  <td>{u.topGenre ?? '—'}</td><td>{u.requests}</td><td>{u.gigabytes ? fmtGb(u.gigabytes) : '—'}</td>
                  <td>{u.lastPlayed ? new Date(u.lastPlayed).toLocaleDateString(locale(), { day: 'numeric', month: 'short' }) : '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
