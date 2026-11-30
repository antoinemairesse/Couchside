// My requests, Calendar, Settings.
import { useEffect, useRef, useState } from 'react'
import { AVATARS, Api, Jellyfin, avatarUrl, displayName, formatEta, friendly, image, rememberMe, removeProfile, selectProfile, session, versionLabel } from '../api'
import type { CalendarEntry, Card, LetterboxdStatus, Me } from '../types'
import { Avatar, Button, Chip, ErrorBox, LangTag, Loading, Progress } from '../components/ui'
import { go } from '../router'
import { disablePush, enablePush, currentSubscription, isIos, pushSupported, standalone } from '../push'
import { openCard } from './Home'
import { getLang, locale, setLang, t, tn } from '../i18n'

export function RequestsPage() {
  const [items, setItems] = useState<Card[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    let alive = true
    const load = () => Api.requests().then(x => { if (alive) { setItems(x); setError(null) } }).catch(e => alive && setError(friendly(e)))
    load()
    const timer = setInterval(load, 15000)   // live progress while the page is open
    return () => { alive = false; clearInterval(timer) }
  }, [])
  return (
    <div className="page">
      <h1 className="page-title">{t('My requests')}</h1>
      {error && !items && <ErrorBox message={error} />}
      {!items ? (!error && <Loading />) : items.length === 0
        ? <p className="page-empty">{t('No requests yet. Search for a title and request it from its page.')}</p> : (
        <div className="list">
          {items.map((c, i) => {
            const r = c.request
            const color = r?.status === 'available' ? 'var(--green)' : r?.status === 'downloading' ? 'var(--blue)'
              : ['not_found', 'failed', 'declined'].includes(r?.status ?? '') ? 'var(--amber)' : 'var(--dim)'
            return (
              <button key={`${i}-${c.key}`} className="list-row" onClick={() => openCard(c)}>
                {c.poster ? <img className="list-poster" src={image(c.poster)} alt="" /> : <div className="list-poster" />}
                <div className="list-text">
                  <div className="list-title"><span>{c.title}</span><LangTag lang={r?.lang} /></div>
                  <div className="list-status" style={{ color }}>{c.subtitle}</div>
                  {r?.download && (
                    <div className="list-dl">
                      <Progress className="list-progress" value={r.download.progress} color="var(--blue)" />
                      <span>{Math.round(r.download.progress * 100)} %{formatEta(r.download.eta) ? ` · ${formatEta(r.download.eta)}` : ''}</span>
                    </div>
                  )}
                </div>
              </button>
            )
          })}
        </div>
      )}
    </div>
  )
}

export function CalendarPage() {
  const [items, setItems] = useState<CalendarEntry[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => { Api.calendar(21).then(setItems).catch(e => setError(friendly(e))) }, [])
  const today = new Date().toDateString()
  const tomorrow = new Date(Date.now() + 86400000).toDateString()
  let last = ''
  return (
    <div className="page">
      <h1 className="page-title">{t('Upcoming episodes')}</h1>
      <p className="page-sub">{t('The shows you watch or requested, over the next 3 weeks')}</p>
      {error && <ErrorBox message={error} />}
      {!items ? (!error && <Loading />) : items.length === 0 ? <p className="page-empty">{t('Nothing planned for your shows in the next 3 weeks.')}</p> : (
        <div className="list cal">
          {items.map((e, i) => {
            const at = e.airDateUtc ? new Date(e.airDateUtc) : null
            const day = at?.toDateString() ?? ''
            const header = day !== last
            last = day
            const label = !at ? t('Unknown date') : day === today ? t('Today') : day === tomorrow ? t('Tomorrow')
              : at.toLocaleDateString(locale(), { weekday: 'long', day: 'numeric', month: 'long' })
            return (
              <div key={i}>
                {header && <div className="day">{label.charAt(0).toUpperCase() + label.slice(1)}</div>}
                <button className="list-row small" onClick={() => go('/title/' + e.key + (e.season ? `?s=${e.season}` : ''))}>
                  {e.poster ? <img className="list-poster" src={e.poster} alt="" /> : <div className="list-poster" />}
                  <div className="list-text">
                    <div className="list-title"><span>{e.title}</span></div>
                    <div className="list-status">{t('S{s} · E{e}', { s: e.season, e: e.episode })}{e.episodeTitle ? ` · ${e.episodeTitle}` : ''}</div>
                  </div>
                  <span className="list-side" style={{ color: e.hasFile ? 'var(--green)' : 'var(--dim)' }}>
                    {e.hasFile ? t('Available') : at?.toLocaleTimeString(locale(), { hour: '2-digit', minute: '2-digit' })}</span>
                </button>
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}

export function SettingsPage({ onChange }: { onChange: () => void }) {
  const [me, setMe] = useState<Me | null>(session.me)
  const [msg, setMsg] = useState<string | null>(null)
  const [picking, setPicking] = useState(false)
  useEffect(() => { Api.me().then(m => { rememberMe(m); setMe(m) }).catch(e => setMsg(friendly(e))) }, [])
  const save = async (prefs: Me['prefs']) => {
    // Shown at once: a second tap right after builds on this choice instead of the old one (it undid the first).
    setMe(m => m && { ...m, prefs })
    try { await Api.setPrefs(prefs); const m = await Api.me(); rememberMe(m); setMe(m); setMsg(t('Saved')); if (prefs.uiLang && prefs.uiLang !== getLang()) setLang(prefs.uiLang); onChange() }
    catch (e) { setMsg(friendly(e)) }
  }
  if (!me) return <Loading />
  const p = session.current
  const several = me.langs.length > 1
  const label = (v: string) => versionLabel(v) || v.toUpperCase()
  // "All versions": every title, in the original-audio version when there is one.
  const preferred = me.langs.find(v => !session.versions.find(x => x.id === v)?.dubbed) ?? me.langs[0]
  return (
    <div className="page settings">
      <h1 className="page-title">{t('Settings')}</h1>
      <div className="settings-profile">
        <button className="settings-avatar" onClick={() => setPicking(x => !x)} title={t('Change avatar')}>
          <Avatar name={me.name} color={p?.color ?? 1} size="calc(84 * var(--dp))" img={avatarUrl(me.avatar)} />
          <span className="settings-avatar-edit">{t('Edit')}</span>
        </button>
        <div>
          <div className="settings-name">{displayName(me.name)}</div>
          <div className="settings-note">{t('Jellyfin profile')}</div>
        </div>
      </div>
      {picking && (
        <div className="avatar-picker">
          <h3 className="settings-label">{t('Pick your avatar')}</h3>
          <div className="avatar-grid">
            {AVATARS.map(a => (
              <button key={a} className={`avatar-choice ${a === me.avatar ? 'on' : ''}`} onClick={() => { setPicking(false); save({ ...me.prefs, avatar: a }) }}>
                <img src={avatarUrl(a)!} alt={`Avatar ${a}`} loading="lazy" />
              </button>
            ))}
          </div>
        </div>
      )}
      <a className="btn btn-secondary settings-stats" href="#/stats"><span>{t('My viewing stats')}</span></a>
      <h3 className="settings-label">{t('Language')}</h3>
      <div className="chips">
        <Chip on={(me.prefs.uiLang ?? getLang()) === 'en'} onClick={() => save({ ...me.prefs, uiLang: 'en' })}>English</Chip>
        <Chip on={(me.prefs.uiLang ?? getLang()) === 'fr'} onClick={() => save({ ...me.prefs, uiLang: 'fr' })}>Français</Chip>
      </div>
      <p className="settings-note">{t('Language of the menus and buttons.')}</p>
      {several && <>
        <h3 className="settings-label">{t('Version')}</h3>
        <div className="chips">
          {me.langs.map(v => <Chip key={v} on={me.prefs.lang === v && !!me.prefs.langOnly}
            onClick={() => save({ ...me.prefs, lang: v, langOnly: true })}>{label(v)}</Chip>)}
          <Chip on={!me.prefs.langOnly} onClick={() => save({ ...me.prefs, lang: preferred, langOnly: false })}>{me.langs.map(label).join(' + ')}</Chip>
        </div>
        <p className="settings-note">{me.prefs.langOnly ? t('Only the movies and shows available in {v}.', { v: label(me.prefs.lang) })
          : t('Every movie and show: in {v} when it exists, otherwise in the other version.', { v: label(preferred) })}</p>
      </>}
      <h3 className="settings-label">{t('Titles and synopses')}</h3>
      <div className="chips">
        <Chip on={me.prefs.metaLang === 'en'} onClick={() => save({ ...me.prefs, metaLang: 'en' })}>English</Chip>
        <Chip on={me.prefs.metaLang === 'fr'} onClick={() => save({ ...me.prefs, metaLang: 'fr' })}>Français</Chip>
      </div>
      <p className="settings-note">{t('Language of the titles of movies, shows and episodes, and of their synopses.')}</p>
      <h3 className="settings-label">{t('Subtitles when the audio is in another language')}</h3>
      <div className="chips">
        {[['en', 'English'], ['fr', 'Français'], ['none', t('None')]].map(([v, l]) =>
          <Chip key={v} on={(me.prefs.voSubtitles || me.prefs.uiLang || getLang()) === v} onClick={() => save({ ...me.prefs, voSubtitles: v })}>{l}</Chip>)}
      </div>
      <h3 className="settings-label">{t('Subtitles')}</h3>
      <div className="chips">
        {([['small', t('Small')], ['normal', t('Normal')], ['large', t('Large')]] as const).map(([v, l]) =>
          <Chip key={v} on={(me.prefs.subSize ?? 'normal') === v} onClick={() => save({ ...me.prefs, subSize: v })}>{l}</Chip>)}
        <span className="chip-gap" />
        <Chip on={!me.prefs.subBackground} onClick={() => save({ ...me.prefs, subBackground: false })}>{t('No background')}</Chip>
        <Chip on={!!me.prefs.subBackground} onClick={() => save({ ...me.prefs, subBackground: true })}>{t('Black background')}</Chip>
      </div>
      <p className="settings-note">{t('Size of the subtitles in the player, and a black box to read them better.')}</p>
      <h3 className="settings-label">{t('Opening credits')}</h3>
      <div className="chips">
        <Chip on={!me.prefs.skipIntro} onClick={() => save({ ...me.prefs, skipIntro: false })}>{t('“Skip intro” button')}</Chip>
        <Chip on={!!me.prefs.skipIntro} onClick={() => save({ ...me.prefs, skipIntro: true })}>{t('Skip automatically')}</Chip>
      </div>
      <p className="settings-note">{t('Automatically: the intro and the recap are skipped by themselves after a second and a half. Going back into the intro lets it play.')}</p>
      {me.letterboxd && <LetterboxdSettings />}
      <PushSettings />
      <div className="settings-buttons">
        {me.isAdmin && <Button icon="shield" onClick={() => go('/admin')}>{t('Administration')}</Button>}
        <Button kind="secondary" onClick={() => { selectProfile(null); onChange(); go('/profiles') }}>{t('Switch profile')}</Button>
        <Button kind="secondary" onClick={async () => {
          const cur = session.current
          if (!cur) return
          await Jellyfin.logout()
          removeProfile(cur)
          onChange()
          go('/profiles')
        }}>{t('Remove this profile from this browser')}</Button>
      </div>
      {msg && <div className="toast">{msg}</div>}
      <p className="settings-version">Couchside · {location.host}</p>
      <p className="settings-credits">{t('Avatars: “Fun Emoji” by Davis Uche and “Big Smile” by Ashley Seo (CC BY 4.0), via DiceBear.')}</p>
    </div>
  )
}

/** Push notifications on this phone / computer. */
function PushSettings() {
  const [on, setOn] = useState<boolean | null>(null)
  const [msg, setMsg] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  useEffect(() => { currentSubscription().then(s => setOn(!!s)).catch(() => setOn(false)) }, [])
  const iosBlocked = isIos() && !standalone()
  return (
    <>
      <h3 className="settings-label">{t('Notifications on this device')}</h3>
      {!pushSupported() || iosBlocked ? (
        <p className="settings-note">{iosBlocked
          ? t('On iPhone: first add Couchside to the home screen (Share → “Add to Home Screen”), open it from there, then come back here.')
          : !window.isSecureContext ? t('Open Couchside through its https address (not the local network one) to turn notifications on.')
          : t('This browser does not support notifications')}</p>
      ) : (
        <div className="settings-push">
          {on ? <>
            <Button kind="secondary" icon="check" disabled={busy} onClick={() => {
              setBusy(true); disablePush().then(() => { setOn(false); setMsg(t('Notifications turned off')) }).catch(e => setMsg(friendly(e))).finally(() => setBusy(false))
            }}>{t('On — turn off')}</Button>
            <Button kind="secondary" icon="bell" disabled={busy} onClick={() => Api.pushTest().then(r => setMsg(r.sent ? t('Test notification sent') : t('No subscribed device'))).catch(e => setMsg(friendly(e)))}>{t('Test')}</Button>
          </> : (
            <Button icon="bell" disabled={busy || on === null} onClick={() => {
              setBusy(true); enablePush().then(() => { setOn(true); setMsg(t('Notifications on for this device')) }).catch(e => setMsg(friendly(e))).finally(() => setBusy(false))
            }}>{t('Turn notifications on')}</Button>
          )}
        </div>
      )}
      <p className="settings-note">{t('When one of your requests is ready to watch, and when a new episode of a show you follow arrives.')}</p>
      {msg && <div className="toast">{msg}</div>}
    </>
  )
}

/** Letterboxd: the export for everything, the username for what is logged afterwards (its public feed, read every
 *  6 hours). Then Movies has a "Letterboxd" filter. */
function LetterboxdSettings() {
  const [st, setSt] = useState<LetterboxdStatus | null>(null)
  const [name, setName] = useState('')
  const [msg, setMsg] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const file = useRef<HTMLInputElement>(null)
  const load = () => Api.letterboxd.status().then(s => { setSt(s); setName(n => n || s.username || '') })
    .catch(e => { setMsg(friendly(e)); setSt(s => s?.running ? { ...s } : s) })   // an import runs: ask again shortly
  useEffect(() => { load() }, [])   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {          // an import runs in the background: follow it
    if (!st?.running) return
    const t = setTimeout(load, 1500)
    return () => clearTimeout(t)
  }, [st])   // eslint-disable-line react-hooks/exhaustive-deps
  const run = (p: Promise<LetterboxdStatus>, done: string) => {
    setBusy(true); setMsg(null)
    p.then(s => { setSt(s); if (!s.running) setMsg(done) }).catch(e => setMsg(friendly(e))).finally(() => setBusy(false))
  }
  const c = st?.counts
  const date = (at: number | null) => at ? new Date(at * 1000).toLocaleString(locale(), { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : null
  return (
    <>
      <h3 className="settings-label">Letterboxd</h3>
      {st && c && (c.films > 0
        ? <p className="settings-note">{t('{w} films seen · {r} rated, {f} with 5 stars · {l} ♥ · {wl} in your watchlist', { w: c.watched, r: c.rated, f: c.fiveStars, l: c.liked, wl: c.watchlist })}
            {st.importedAt ? ' · ' + t('export imported on {date}', { date: date(st.importedAt) }) : ''}{st.syncedAt ? ' · ' + t('diary read on {date}', { date: date(st.syncedAt) }) : ''}</p>
        : <p className="settings-note">{t('Not linked yet: import your export, and give your username for what comes next.')}</p>)}
      {st?.running && <p className="settings-note">{t('Importing… {a} / {b} films recognised', { a: st.progress[0], b: st.progress[1] })}</p>}
      {st?.error && <p className="settings-note warn">{st.error}</p>}
      <div className="lb-settings">
        <Button disabled={busy || !!st?.running} icon="download" onClick={() => file.current?.click()}>{t('Import the export (.zip)')}</Button>
        <input ref={file} className="lb-file" type="file" accept=".zip,application/zip" onChange={e => {
          const f = e.target.files?.[0]
          e.target.value = ''
          if (f) run(Api.letterboxd.importZip(f), t('Import done'))
        }} />
      </div>
      <p className="settings-note">{t('On')} <a href="https://letterboxd.com/settings/data/" target="_blank" rel="noreferrer">letterboxd.com → Settings → Data</a>{' '}
        {t('“Export your data”, then pick the .zip file you got, as it is. Your whole history: ratings, ♥, watchlist. Do it again now and then for the watchlist.')}</p>
      <div className="lb-settings">
        <input className="field" placeholder={t('Your Letterboxd username')} value={name} maxLength={40}
          onChange={e => setName(e.target.value.trim())} />
        <Button kind="secondary" disabled={busy || !name || name === st?.username}
          onClick={() => run(Api.letterboxd.setUsername(name), t('Letterboxd diary linked'))}>{t('Save')}</Button>
      </div>
      <p className="settings-note">{t('The films you add to your diary come here by themselves (every 6 hours).')}</p>
      {!!st?.unmatched.length && (
        <details className="lb-missing"><summary>{tn(st.unmatched.length, '{n} film of the export not found', '{n} films of the export not found')}</summary>
          <ul>{st.unmatched.map(u => <li key={u}>{u}</li>)}</ul></details>
      )}
      {c && c.films > 0 && <div className="lb-settings" style={{ marginTop: 10 }}>
        <Button kind="secondary" disabled={busy} onClick={() => {
          if (!confirm(t('Forget everything that came from Letterboxd?'))) return
          setBusy(true)
          Api.letterboxd.forget().then(() => { setName(''); return load() }).then(() => setMsg(t('Letterboxd forgotten'))).catch(e => setMsg(friendly(e))).finally(() => setBusy(false))
        }}>{t('Forget Letterboxd')}</Button>
      </div>}
      {msg && <div className="toast">{msg}</div>}
    </>
  )
}
