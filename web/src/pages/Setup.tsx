// Setup wizard (first run) and Admin → Settings: Jellyfin, Seerr, the Sonarr / Radarr found through Seerr, versions.
// Everything is tested by the API before it is saved (api/couchside/setup.py).
import { useEffect, useMemo, useRef, useState } from 'react'
import { api, friendly, initConfig, session } from '../api'
import { Chip, Logo } from '../components/ui'
import { getLang, setLang, t } from '../i18n'
import { go } from '../router'

interface ArrConf { url: string; key: string }
interface VersionConf {
  id: string; label: string; audio: string
  sonarr: ArrConf | null; radarr: ArrConf | null; bazarr: ArrConf | null
  seerr_radarr: number | null; seerr_sonarr: number | null; libraries: string[]
}
interface Conf {
  language: string
  jellyfin: { url: string; public_url: string; lan_url: string }
  seerr: { url: string; key: string }
  public_url: string; lan_url: string; trakt_client_id: string
  versions: VersionConf[]
}
interface Server { kind: 'radarr' | 'sonarr'; id: number; name: string; url: string; key: string; is4k: boolean; isDefault: boolean }
interface Library { name: string; kind: string; paths: string[] }
type Status = { ok: boolean; text: string } | null

const EMPTY: Conf = {
  language: getLang(), jellyfin: { url: 'http://jellyfin:8096', public_url: '', lan_url: '' }, seerr: { url: 'http://seerr:5055', key: '' },
  public_url: '', lan_url: '', trakt_client_id: '', versions: [],
}
const CODE_KEY = 'couchside.setup-code'
const DRAFT_KEY = 'couchside.setup-draft'     // survives a language switch (the whole app is redrawn)
// Admin → Settings keeps no draft (it starts from what is saved): what was typed is handed over to the page redrawn by
// a language switch only, or the switch threw it away.
const RELANG_KEY = 'couchside.setup-relang'
const relangConf = (): Conf | null => { try { return JSON.parse(sessionStorage.getItem(RELANG_KEY) || 'null') } catch { return null } }

function draft<T>(k: string, fallback: T): T {
  try { const d = JSON.parse(sessionStorage.getItem(DRAFT_KEY) || '{}'); return k in d ? d[k] as T : fallback } catch { return fallback }
}

/** An address a browser can open: not a container name ("http://jellyfin:8096") nor localhost from the server. */
const browserReachable = (url: string) => {
  try {
    const h = new URL(url).hostname
    return h.includes('.') || h === location.hostname
  } catch { return false }
}

const slug = (label: string, taken: string[]) => {
  const base = label.toLowerCase().normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 20) || 'version'
  let id = base
  for (let i = 2; taken.includes(id); i++) id = `${base}-${i}`
  return id
}

/** Versions proposed from Seerr's servers: one per (Radarr, Sonarr) pair, Seerr's default ones first. */
function propose(servers: Server[], libraries: Library[]): VersionConf[] {
  const usable = servers.filter(s => !s.is4k)
  const radarrs = usable.filter(s => s.kind === 'radarr').sort((a, b) => Number(b.isDefault) - Number(a.isDefault))
  const sonarrs = usable.filter(s => s.kind === 'sonarr').sort((a, b) => Number(b.isDefault) - Number(a.isDefault))
  const n = Math.max(radarrs.length, sonarrs.length, 1)
  const out: VersionConf[] = []
  for (let i = 0; i < n; i++) {
    const r = radarrs[i], s = sonarrs[i]
    out.push({
      id: n === 1 ? 'main' : slug(r?.name || s?.name || `v${i + 1}`, out.map(v => v.id)),
      label: n === 1 ? '' : (r?.name || s?.name || `Version ${i + 1}`), audio: 'original',
      radarr: r ? { url: r.url, key: r.key } : null, sonarr: s ? { url: s.url, key: s.key } : null, bazarr: null,
      seerr_radarr: r?.id ?? null, seerr_sonarr: s?.id ?? null,
      libraries: n === 1 ? libraries.map(l => l.name) : [],
    })
  }
  return out
}

export function SetupPage() {
  const editing = session.configured
  const [code, setCode] = useState(() => { try { return sessionStorage.getItem(CODE_KEY) ?? '' } catch { return '' } })
  // A code already accepted in this tab (kept until the save): a language switch redraws the page, and it asked for
  // the code again, hiding everything typed until then.
  const [codeOk, setCodeOk] = useState(() => editing || !!code)
  const [relang] = useState(() => (editing ? relangConf() : null))
  const [conf, setConf] = useState<Conf>(() => (editing ? relang ?? EMPTY : draft('conf', EMPTY)))
  const [loaded, setLoaded] = useState(!editing || !!relang)
  const [jfStatus, setJfStatus] = useState<Status>(null)
  const [admin, setAdmin] = useState({ user: '', pw: '', key: '' })
  const [useKey, setUseKey] = useState(false)
  const [jfToken, setJfToken] = useState<string | null>(() => draft('jfToken', null))
  const [libraries, setLibraries] = useState<Library[] | null>(() => (editing ? null : draft('libraries', null)))
  const [seerrStatus, setSeerrStatus] = useState<Status>(null)
  const [servers, setServers] = useState<Server[] | null>(() => draft('servers', null))
  const [tests, setTests] = useState<Record<string, Status>>({})
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [done, setDone] = useState(false)

  useEffect(() => {
    if (editing) return
    try { sessionStorage.setItem(DRAFT_KEY, JSON.stringify({ conf, libraries, servers, jfToken })) } catch { /* storage blocked */ }
  }, [editing, conf, libraries, servers, jfToken])

  const headers = useMemo((): Record<string, string> => (editing ? {} : { 'X-Setup-Code': code.trim().toUpperCase() }), [editing, code])
  const call = <T,>(path: string, body?: unknown, method = 'POST') =>
    api<T>('/api/setup' + path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) })

  const step = async <T,>(name: string, f: () => Promise<T>): Promise<T | null> => {
    setBusy(name); setError(null)
    try { return await f() } catch (e) { setError(friendly(e)); return null } finally { setBusy(null) }
  }

  // Admin → Settings: start from what is saved (or from what was typed before a language switch).
  useEffect(() => {
    if (!editing) return
    try { sessionStorage.removeItem(RELANG_KEY) } catch { /* storage blocked */ }
    if (relang) {
      call<Library[]>('/libraries', { url: relang.jellyfin.url }).then(setLibraries).catch(() => setLibraries([]))
      return
    }
    call<Conf>('', undefined, 'GET').then(c => {
      setConf({ ...EMPTY, ...c, versions: c.versions ?? [] })
      setLoaded(true)
      call<Library[]>('/libraries', { url: c.jellyfin.url }).then(setLibraries).catch(() => setLibraries([]))
    }).catch(e => setError(friendly(e)))
  }, [])   // eslint-disable-line react-hooks/exhaustive-deps

  const set = (f: (c: Conf) => Conf) => setConf(c => f(structuredClone(c)))
  const setVersion = (i: number, f: (v: VersionConf) => void) => set(c => { f(c.versions[i]); return c })

  const checkCode = () => step('code', async () => {
    await call('/code', {})
    try { sessionStorage.setItem(CODE_KEY, code.trim().toUpperCase()) } catch { /* storage blocked */ }
    setCodeOk(true)
  })

  const testJellyfin = () => step('jellyfin', async () => {
    const info = await call<{ name: string; version: string }>('/jellyfin', { url: conf.jellyfin.url })
    setJfStatus({ ok: true, text: t('{name} — Jellyfin {version}', info) })
    if (!conf.jellyfin.public_url && browserReachable(conf.jellyfin.url)) set(c => { c.jellyfin.public_url = c.jellyfin.url; return c })
  })

  const loginJellyfin = () => step('login', async () => {
    const r = await call<{ token: string; user: string; libraries: Library[] }>('/jellyfin/login', useKey
      ? { url: conf.jellyfin.url, apiKey: admin.key.trim() } : { url: conf.jellyfin.url, username: admin.user.trim(), password: admin.pw })
    setJfToken(r.token)
    setLibraries(r.libraries)
    setJfStatus({ ok: true, text: useKey ? t('API key accepted, {n} libraries found', { n: r.libraries.length })
      : t('Signed in as {user}, {n} libraries found', { user: r.user, n: r.libraries.length }) })
  })

  const discover = () => step('seerr', async () => {
    const r = await call<{ version: string; radarr: Server[]; sonarr: Server[] }>('/seerr', conf.seerr)
    const found = [...r.radarr, ...r.sonarr]
    setServers(found)
    setSeerrStatus({ ok: true, text: t('Seerr {version}: {r} Radarr, {s} Sonarr found', { version: r.version, r: r.radarr.length, s: r.sonarr.length }) })
    if (!editing || !conf.versions.length) set(c => { c.versions = propose(found, libraries ?? []); return c })
  })

  const test = (key: string, kind: 'sonarr' | 'radarr' | 'bazarr', a: ArrConf) => step(key, async () => {
    try {
      const r = await call<{ version: string }>('/test', { kind, url: a.url, key: a.key })
      setTests(x => ({ ...x, [key]: { ok: true, text: t('OK — version {version}', r) } }))
    } catch (e) {
      setTests(x => ({ ...x, [key]: { ok: false, text: friendly(e) } }))
    }
  })

  const saving = useRef(false)      // one save at a time (another step ending meanwhile re-enabled the button)
  const save = () => !saving.current && step('save', async () => {
    saving.current = true
    try { await call('', { ...conf, language: getLang() }, 'PUT') } catch (e) { saving.current = false; throw e }
    try { sessionStorage.removeItem(CODE_KEY); sessionStorage.removeItem(DRAFT_KEY) } catch { /* storage blocked */ }
    await initConfig()
    setDone(true)
  })

  const usedLibraries = (except: number) => new Set(conf.versions.flatMap((v, i) => (i === except ? [] : v.libraries)))
  const canSave = !!conf.jellyfin.url && !!conf.seerr.key && conf.versions.length > 0 &&
    conf.versions.every(v => (v.sonarr || v.radarr) && v.libraries.length && (conf.versions.length === 1 || v.label.trim()))

  const status = (s: Status) => s && <div className={s.ok ? 'setup-ok' : 'error'}>{s.ok ? '✓ ' : ''}{s.text}</div>

  if (done) {
    return (
      <div className="profiles setup">
        <Logo height="calc(36 * var(--dp))" />
        <h1 className="add-title">{t('Couchside is ready')}</h1>
        <p className="muted">{editing ? t('The new settings are in use.') : t('Sign in with your Jellyfin account to start.')}</p>
        <button className="btn btn-primary" onClick={() => { go(editing ? '/admin' : '/add-profile'); location.reload() }}>
          <span>{editing ? t('Back to administration') : t('Sign in')}</span></button>
      </div>
    )
  }

  return (
    <div className="setup-page">
      <header className="setup-head">
        <Logo height="calc(30 * var(--dp))" />
        <div className="setup-langs">
          {(['en', 'fr'] as const).map(l => <Chip key={l} on={getLang() === l} onClick={() => {
            if (editing && loaded && l !== getLang()) try { sessionStorage.setItem(RELANG_KEY, JSON.stringify(conf)) } catch { /* storage blocked */ }
            setLang(l)
          }}>{l === 'en' ? 'English' : 'Français'}</Chip>)}
        </div>
      </header>
      <h1 className="setup-title">{editing ? t('Settings') : t('Welcome to Couchside')}</h1>
      {!editing && <p className="muted setup-lead">{t('Couchside sits on top of your Jellyfin and Seerr. A few minutes and it is ready: each address and key is tested as you go.')}</p>}

      {!codeOk && (
        <section className="setup-card">
          <h2>{t('Setup code')}</h2>
          <p className="muted">{t('Shown in the server logs: run {cmd} and look for “Setup code”.', { cmd: 'docker logs couchside' })}</p>
          <div className="setup-row">
            <input className="field" placeholder="XXXX-XXXX-XXXX" value={code} onChange={e => setCode(e.target.value)} autoFocus
              onKeyDown={e => e.key === 'Enter' && checkCode()} />
            <button className="btn btn-primary" disabled={!code.trim() || busy === 'code'} onClick={checkCode}><span>{t('Continue')}</span></button>
          </div>
          {error && <div className="error">{error}</div>}
        </section>
      )}

      {codeOk && loaded && (<>
        <section className="setup-card">
          <h2>1. Jellyfin</h2>
          <label className="setup-label">{t('Address of Jellyfin, as Couchside reaches it')}</label>
          <div className="setup-row">
            <input className="field" value={conf.jellyfin.url} onChange={e => set(c => { c.jellyfin.url = e.target.value.trim(); return c })}
              placeholder="http://jellyfin:8096" />
            <button className="btn btn-secondary" disabled={busy === 'jellyfin'} onClick={testJellyfin}><span>{t('Test')}</span></button>
          </div>
          <label className="setup-label">{t('Address of Jellyfin for browsers (what you type to open Jellyfin)')}</label>
          <input className="field" value={conf.jellyfin.public_url} placeholder="https://jellyfin.example.com"
            onChange={e => set(c => { c.jellyfin.public_url = e.target.value.trim(); return c })} />
          <p className="muted setup-hint">{t('Videos and sign-in go straight from the browser to Jellyfin: it must be reachable from where people watch.')}</p>
          {!editing && (<>
            <label className="setup-label">{t('A Jellyfin administrator (to read the libraries; nothing is kept)')}</label>
            <div className="setup-row">
              {useKey
                ? <input className="field" placeholder={t('Jellyfin API key (Dashboard → API Keys)')} value={admin.key}
                    onChange={e => setAdmin(a => ({ ...a, key: e.target.value }))} onKeyDown={e => e.key === 'Enter' && loginJellyfin()} />
                : <>
                  <input className="field" placeholder={t('Username')} value={admin.user} autoCapitalize="off"
                    onChange={e => setAdmin(a => ({ ...a, user: e.target.value }))} />
                  <input className="field" placeholder={t('Password')} type="password" value={admin.pw}
                    onChange={e => setAdmin(a => ({ ...a, pw: e.target.value }))} onKeyDown={e => e.key === 'Enter' && loginJellyfin()} />
                </>}
              <button className="btn btn-secondary" disabled={(useKey ? !admin.key.trim() : !admin.user.trim()) || busy === 'login'} onClick={loginJellyfin}>
                <span>{useKey ? t('Check') : t('Sign in')}</span></button>
            </div>
            <button className="setup-link" onClick={() => setUseKey(k => !k)}>{useKey ? t('Use a username and password instead') : t('Use a Jellyfin API key instead')}</button>
          </>)}
          {status(jfStatus)}
        </section>

        <section className="setup-card">
          <h2>2. Seerr</h2>
          <p className="muted">{t('Jellyseerr or Seerr: requests go through it, and Couchside finds your Sonarr and Radarr in its settings.')}</p>
          <label className="setup-label">{t('Address')}</label>
          <input className="field" value={conf.seerr.url} placeholder="http://seerr:5055" onChange={e => set(c => { c.seerr.url = e.target.value.trim(); return c })} />
          <label className="setup-label">{t('API key (Seerr → Settings → General)')}</label>
          <div className="setup-row">
            <input className="field" value={conf.seerr.key} onChange={e => set(c => { c.seerr.key = e.target.value.trim(); return c })} />
            <button className="btn btn-secondary" disabled={!conf.seerr.key || busy === 'seerr' || (!editing && !libraries)} onClick={discover}>
              <span>{t('Find Sonarr and Radarr')}</span></button>
          </div>
          {!editing && !libraries && <p className="muted setup-hint">{t('Sign in to Jellyfin first (step 1).')}</p>}
          {status(seerrStatus)}
        </section>

        {(conf.versions.length > 0 || servers) && (
          <section className="setup-card">
            <h2>3. {t('Sonarr, Radarr and libraries')}</h2>
            <p className="muted">{t('Most setups have one version. Some keep two: dubbed next to the original version (VF / VO), each with its own Sonarr, Radarr and libraries.')}</p>
            {conf.versions.map((v, i) => (
              <div key={i} className="setup-version">
                {conf.versions.length > 1 && (
                  <div className="setup-row">
                    <input className="field" placeholder={t('Name (for example VF)')} value={v.label}
                      onChange={e => setVersion(i, x => { x.label = e.target.value })} />
                    <select className="field" value={v.audio} onChange={e => setVersion(i, x => { x.audio = e.target.value })}>
                      <option value="original">{t('Original audio')}</option>
                      <option value="fr">{t('Dubbed in French')}</option>
                      <option value="en">{t('Dubbed in English')}</option>
                    </select>
                    <button className="btn btn-secondary" onClick={() => {
                      set(c => { c.versions.splice(i, 1); return c })
                      setTests({})     // keyed by position: the results would move to the next version
                    }}><span>{t('Remove')}</span></button>
                  </div>
                )}
                {(['radarr', 'sonarr', 'bazarr'] as const).map(kind => {
                  const a = v[kind]
                  const key = `${i}-${kind}`
                  const options = (servers ?? []).filter(s => s.kind === kind && !s.is4k)
                  return (
                    <div key={kind} className="setup-arr">
                      <label className="setup-label">{kind === 'radarr' ? 'Radarr' : kind === 'sonarr' ? 'Sonarr' : t('Bazarr (optional: more subtitles in the player)')}</label>
                      {kind !== 'bazarr' && options.length > 0 && (
                        <select className="field" value={(kind === 'radarr' ? v.seerr_radarr : v.seerr_sonarr) ?? ''}
                          onChange={e => setVersion(i, x => {
                            const s = options.find(o => String(o.id) === e.target.value)
                            if (kind === 'radarr') x.seerr_radarr = s ? s.id : null; else x.seerr_sonarr = s ? s.id : null
                            x[kind] = s ? { url: s.url, key: s.key } : null
                          })}>
                          <option value="">{t('None')}</option>
                          {options.map(s => <option key={s.id} value={s.id}>{s.name}{s.isDefault ? ` (${t('default')})` : ''}</option>)}
                        </select>
                      )}
                      {(a || kind === 'bazarr' || !options.length) && (
                        <div className="setup-row">
                          <input className="field" placeholder={t('Address')} value={a?.url ?? ''}
                            onChange={e => setVersion(i, x => { x[kind] = e.target.value ? { url: e.target.value.trim(), key: x[kind]?.key ?? '' } : null })} />
                          <input className="field" placeholder={t('API key')} value={a?.key ?? ''}
                            onChange={e => setVersion(i, x => { x[kind] = { url: x[kind]?.url ?? '', key: e.target.value.trim() } })} />
                          <button className="btn btn-secondary" disabled={!a?.url || busy === key} onClick={() => a && test(key, kind, a)}><span>{t('Test')}</span></button>
                        </div>
                      )}
                      {status(tests[key] ?? null)}
                    </div>
                  )
                })}
                <label className="setup-label">{t('Jellyfin libraries of this version')}</label>
                <div className="chips">
                  {(libraries ?? []).map(l => {
                    const mine = v.libraries.includes(l.name)
                    const elsewhere = usedLibraries(i).has(l.name)
                    return <Chip key={l.name} on={mine} onClick={() => elsewhere || setVersion(i, x => {
                      x.libraries = mine ? x.libraries.filter(n => n !== l.name) : [...x.libraries, l.name]
                    })}>{l.name}{elsewhere ? ' ·' : ''}</Chip>
                  })}
                  {libraries && !libraries.length && <span className="muted">{t('No movie or show library found in Jellyfin.')}</span>}
                </div>
              </div>
            ))}
            <button className="btn btn-secondary" onClick={() => set(c => {
              c.versions.push({ id: slug(`v${c.versions.length + 1}`, c.versions.map(v => v.id)), label: '', audio: 'original',
                sonarr: null, radarr: null, bazarr: null, seerr_radarr: null, seerr_sonarr: null, libraries: [] })
              if (c.versions.length === 2 && c.versions[0].id === 'main') c.versions[0].label = c.versions[0].label || 'Original'
              return c
            })}><span>{t('Add a version')}</span></button>
          </section>
        )}

        <section className="setup-card">
          <h2>4. {t('Options')}</h2>
          <label className="setup-label">{t('Public address of Couchside (watch-party invitations)')}</label>
          <input className="field" value={conf.public_url} placeholder={location.origin}
            onChange={e => set(c => { c.public_url = e.target.value.trim(); return c })} />
          <label className="setup-label">{t('Trakt client id (optional: better “related” titles, free at trakt.tv/oauth/applications)')}</label>
          <input className="field" value={conf.trakt_client_id} onChange={e => set(c => { c.trakt_client_id = e.target.value.trim(); return c })} />
          <p className="muted setup-hint">{t('Default language of new profiles: the one chosen at the top of this page.')}</p>
        </section>

        <div className="setup-save">
          <button className="btn btn-primary" disabled={!canSave || busy !== null} onClick={save}>
            <span>{busy === 'save' ? t('Testing everything…') : t('Save and start')}</span></button>
          {editing && <button className="btn btn-secondary" onClick={() => go('/admin')}><span>{t('Cancel')}</span></button>}
          {jfToken === null && !editing && <span className="muted">{t('Sign in to Jellyfin first (step 1).')}</span>}
        </div>
        {error && <div className="error setup-error">{error}</div>}
      </>)}
    </div>
  )
}
