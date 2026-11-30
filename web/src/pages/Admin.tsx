// Administration (admin profiles only): who watches what, problems reported from the player, everyone's requests,
// what fills the disk, accounts, and the settings (the setup wizard again).
import { useEffect, useState } from 'react'
import { Api, avatarUrl, displayName, friendly, gigabytes, image, multiVersion, session, versionLabel } from '../api'
import type { Account, AdminRequest, Issue, LiveSession, PartySummary, StorageItem, Storage } from '../types'
import { Avatar, Button, Chip, ErrorBox, LangTag, Loading, Progress, StorageWidget } from '../components/ui'
import { Icon } from '../components/icons'
import { go } from '../router'
import { StatsOverviewPane } from './Stats'
import { clock } from '../labels'
import { ago } from './News'
import { decimal, getLang, t } from '../i18n'

const kindLabel = (k: string) => ({ video: t('Picture'), audio: t('Sound'), subtitles: t('Subtitles'), other: t('Other') } as Record<string, string>)[k] ?? k

type Tab = 'live' | 'issues' | 'requests' | 'storage' | 'accounts' | 'stats'

export function AdminPage() {
  const [tab, setTab] = useState<Tab>(() => new URLSearchParams(location.hash.split('?')[1] ?? '').get('tab') === 'stats' ? 'stats' : 'live')
  const tabs: [Tab, string][] = [['live', t('Live')], ['issues', t('Reported problems')], ['requests', t('Everyone’s requests')],
    ['storage', t('Storage')], ['accounts', t('Accounts')], ['stats', t('Stats')]]
  return (
    <div className="page admin">
      <h1 className="page-title">{t('Administration')}</h1>
      <div className="chips admin-tabs">
        {tabs.map(([id, label]) => <Chip key={id} on={tab === id} onClick={() => setTab(id)}>{label}</Chip>)}
        <Chip onClick={() => go('/setup')}>{t('Settings')} →</Chip>
      </div>
      {tab === 'live' && <Live />}
      {tab === 'issues' && <Issues />}
      {tab === 'requests' && <Requests />}
      {tab === 'storage' && <StoragePane />}
      {tab === 'accounts' && <AccountsPane />}
      {tab === 'stats' && <StatsOverviewPane />}
    </div>
  )
}

const whereLabel = (where: string) => (where === 'maison' || where === 'home' ? t('at home') : t('over the Internet'))

/** Who is watching what right now (refreshed every 5 s), and who was around in the last 24 hours. */
function Live() {
  const [data, setData] = useState<{ playing: LiveSession[]; recent: LiveSession[]; parties?: PartySummary[] } | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    let alive = true
    const load = () => Api.admin.live().then(d => { if (alive) { setData(d); setError(null) } }).catch(e => alive && setError(friendly(e)))
    load()
    const timer = setInterval(load, 5000)
    return () => { alive = false; clearInterval(timer) }
  }, [])
  if (error && !data) return <ErrorBox message={error} />
  if (!data) return <Loading />
  return (
    <>
      <h2 className="admin-h2"><span className={`live-dot ${data.playing.length ? 'on' : ''}`} />
        {data.playing.length ? t('Watching now ({n})', { n: data.playing.length }) : t('Nobody is watching right now')}</h2>
      <div className="live-grid">
        {data.playing.map((s, i) => (
          <div key={i} className="live-card">
            <div className="live-art">
              {s.image && <img src={image(s.image)} alt="" />}
              <span className={`live-state ${s.paused ? 'paused' : ''}`}>{s.paused ? `❚❚ ${t('Paused')}` : `▶ ${t('Playing')}`}</span>
            </div>
            <div className="live-body">
              <div className="live-who">
                <Avatar name={s.user} color={1} size="28px" img={avatarUrl(s.avatar)} />
                <b>{displayName(s.user)}</b><span className="muted">· {s.device} · {whereLabel(s.where)}</span>
              </div>
              <div className="live-title">{s.title}{s.year && !s.episode ? ` (${s.year})` : ''}</div>
              {s.episode && <div className="live-ep">{s.episode}</div>}
              <Progress className="live-progress" value={s.runtimeMs ? (s.positionMs ?? 0) / s.runtimeMs : 0} />
              <div className="live-time">{clock(s.positionMs ?? 0)} / {clock(s.runtimeMs ?? 0)}</div>
              <div className="live-tech">{s.method ? t(s.method) : ''}{s.resolution ? ` · ${s.resolution}` : ''}{s.bitrate ? ` · ${decimal(s.bitrate / 1e6)} Mb/s` : ''}</div>
              <div className="live-client muted">{s.client}</div>
            </div>
          </div>
        ))}
      </div>
      {(data.parties?.length ?? 0) > 0 && <>
        <h2 className="admin-h2">{t('Watch parties going on')}</h2>
        <div className="list">
          {data.parties!.map(p => (
            <div key={p.code} className="list-row admin-row live-row">
              <div className="list-text">
                <div className="list-title"><span>{p.title}{p.episode ? ` · ${p.episode}` : ''}</span></div>
                <div className="list-status">{t('by {host}', { host: displayName(p.host) })} · {p.playing ? t('playing') : t('paused')} · {clock(p.positionMs)} / {clock(p.runtimeMs)}</div>
                <div className="admin-by">{p.members.map(m => `${m.name}${m.online ? '' : ` (${t('left')})`}`).join(', ')}</div>
              </div>
              <span className="live-ago">{p.code}</span>
            </div>
          ))}
        </div>
      </>}
      <h2 className="admin-h2">{t('Online in the last 24 h')}</h2>
      <div className="list">
        {data.recent.map((s, i) => (
          <div key={i} className="list-row admin-row live-row">
            <Avatar name={s.user} color={1} size="calc(40 * var(--dp))" img={avatarUrl(s.avatar)} />
            <div className="list-text">
              <div className="list-title"><span>{displayName(s.user)}</span></div>
              <div className="list-status">{s.device} · {s.client} · {whereLabel(s.where)}</div>
            </div>
            <span className="live-ago">{ago(s.lastActivity)}</span>
          </div>
        ))}
      </div>
    </>
  )
}

function Issues() {
  const [items, setItems] = useState<Issue[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const load = () => Api.admin.issues().then(setItems).catch(e => setError(friendly(e)))
  useEffect(() => { load() }, [])
  if (error) return <ErrorBox message={error} />
  if (!items) return <Loading />
  if (!items.length) return <p className="page-empty">{t('No problem reported. In the player, the flag (top right) reports one.')}</p>
  return (
    <div className="list">
      {items.map(i => (
        <div key={i.id} className={`list-row admin-row ${i.resolved ? 'done' : ''}`}>
          <div className="list-text">
            <div className="list-title"><span>{i.title || i.key || t('Unknown title')}</span><span className="admin-kind">{kindLabel(i.kind)}</span></div>
            <div className="list-status">
              {i.user} · {ago(i.created)}{i.positionMs ? ` · ${t('at {time}', { time: clock(i.positionMs) })}` : ''}{i.seerrId ? ` · ${t('also in Seerr')}` : ''}
            </div>
            {i.message && <div className="admin-msg">“{i.message}”</div>}
          </div>
          <div className="admin-actions">
            {i.key && <Button kind="secondary" onClick={() => go('/title/' + i.key + (i.season ? `?s=${i.season}` : ''))}>{t('View')}</Button>}
            <Button kind={i.resolved ? 'secondary' : 'primary'} icon={i.resolved ? 'replay' : 'check'}
              onClick={() => Api.admin.resolve(i.id, !i.resolved).then(load).catch(e => alert(friendly(e)))}>
              {i.resolved ? t('Reopen') : t('Resolved')}</Button>
          </div>
        </div>
      ))}
    </div>
  )
}

function Requests() {
  const [items, setItems] = useState<AdminRequest[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => { Api.admin.requests().then(setItems).catch(e => setError(friendly(e))) }, [])
  if (error) return <ErrorBox message={error} />
  if (!items) return <Loading />
  const color = (s: string) => s === 'available' ? 'var(--green)' : s === 'downloading' ? 'var(--blue)'
    : ['not_found', 'failed', 'declined'].includes(s) ? 'var(--amber)' : 'var(--dim)'
  return (
    <div className="list">
      {items.map((r, n) => (
        <button key={`${n}-${r.key}`} className="list-row" onClick={() => go('/title/' + r.key)}>
          {r.poster ? <img className="list-poster" src={image(r.poster)} alt="" loading="lazy" /> : <div className="list-poster" />}
          <div className="list-text">
            <div className="list-title"><span>{r.title}</span><LangTag lang={r.server} /></div>
            <div className="list-status" style={{ color: color(r.requestState) }}>
              {r.seasons.length ? `S${r.seasons.join(', S')} · ` : ''}{r.requestText}</div>
            <div className="admin-by">{t('by {host}', { host: r.requestedBy })}{r.requestedAt ? ` · ${ago(r.requestedAt)}` : ''}</div>
            {r.progress != null && r.requestState === 'downloading' && <Progress className="list-progress" value={r.progress} color="var(--blue)" />}
          </div>
        </button>
      ))}
    </div>
  )
}

function StoragePane() {
  const [data, setData] = useState<{ storage: Storage; items: StorageItem[]; count: number } | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => { Api.admin.storage().then(setData).catch(e => setError(friendly(e))) }, [])
  if (error) return <ErrorBox message={error} />
  if (!data) return <Loading />
  return (
    <>
      <div className="admin-storage"><StorageWidget s={data.storage} /></div>
      <p className="admin-sub">{data.items.length < data.count ? t('The {n} biggest titles of {total}', { n: data.items.length, total: data.count })
        : t('{n} titles', { n: data.count })}, {t('from the biggest to the smallest (Radarr and Sonarr)')}</p>
      <div className="list">
        {data.items.map(i => (
          <div key={`${i.arr}-${i.lang}-${i.arrId}`} className="list-row admin-row">
            {i.poster ? <img className="list-poster" src={i.poster} alt="" loading="lazy" /> : <div className="list-poster" />}
            <div className="list-text">
              <div className="list-title"><span>{i.title}{i.year ? ` (${i.year})` : ''}</span><LangTag lang={i.lang} /></div>
              <div className="list-status">{i.arr === 'radarr' ? t('Movie') : t('Show')} · {gigabytes(i.sizeBytes)}{i.added ? ` · ${t('added {when}', { when: ago(i.added) })}` : ''}</div>
            </div>
            {i.key && <div className="admin-actions"><Button kind="secondary" onClick={() => go('/title/' + i.key)}>{t('View')}</Button></div>}
          </div>
        ))}
      </div>
    </>
  )
}

// ---------- Accounts ----------

const WORDS: Record<string, string[]> = {
  en: ['moon', 'tiger', 'apple', 'cactus', 'cloud', 'piano', 'zebra', 'olive', 'rocket', 'koala', 'mango', 'tulip',
    'river', 'maple', 'wave', 'lemon', 'dragon', 'waffle', 'owl', 'igloo', 'jungle', 'rabbit', 'pepper', 'comet'],
  fr: ['lune', 'tigre', 'pomme', 'cactus', 'nuage', 'piano', 'zebre', 'olive', 'fusee', 'koala', 'mangue', 'phare',
    'radis', 'sapin', 'tulipe', 'vague', 'citron', 'dragon', 'gaufre', 'hibou', 'igloo', 'jungle', 'lapin', 'navet'],
}
/** Easy to read out and type on a TV remote: "tiger-moon-42". */
export function newPassword() {
  const words = WORDS[getLang()] ?? WORDS.en
  const r = new Uint32Array(3)
  crypto.getRandomValues(r)
  return `${words[r[0] % words.length]}-${words[r[1] % words.length]}-${10 + (r[2] % 90)}`
}

/** What to send to the new person (copied in one click). */
function shareText(name: string, password: string) {
  return t('Couchside\nSite: {url}\nName: {name}\nPassword: {pw}\n\nOn a computer or a phone: open the site, then “Add a profile”. On iPhone, “Share → Add to Home Screen” to have it like an app.',
    { url: session.publicUrl || location.origin, name, pw: password })
}

function CopyBox({ text }: { text: string }) {
  const [copied, setCopied] = useState(false)
  return (
    <div className="acc-share">
      <pre>{text}</pre>
      <Button kind="secondary" icon={copied ? 'check' : 'copy'} onClick={() => navigator.clipboard?.writeText(text)
        .then(() => { setCopied(true); setTimeout(() => setCopied(false), 2000) }).catch(() => alert(t('Cannot copy: select the text')))}>
        {copied ? t('Copied') : t('Copy the message')}</Button>
    </div>
  )
}

/** Version choices for an account: each version alone, or all of them. */
const accessChoices = (): { id: string; label: string }[] => [
  ...session.versions.map(v => ({ id: v.id, label: v.label || v.id.toUpperCase() })),
  { id: 'all', label: session.versions.map(v => v.label || v.id.toUpperCase()).join(' + ') },
]
const accessOf = (langs: string[]) => (langs.length > 1 || !multiVersion() ? 'all' : langs[0] ?? 'all')
const accessLabel = (langs: string[]) => accessChoices().find(c => c.id === accessOf(langs))?.label ?? ''

/** Jellyfin accounts: create one for someone, change a password, versions, requests, subtitles, on / off. */
function AccountsPane() {
  const [list, setList] = useState<Account[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [creating, setCreating] = useState(false)
  const [created, setCreated] = useState<{ name: string; password: string; problem: string | null } | null>(null)
  const [pwFor, setPwFor] = useState<Account | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const load = () => Api.admin.accounts().then(setList).catch(e => setError(friendly(e)))
  useEffect(() => { load() }, [])
  const change = (a: Account, body: Parameters<typeof Api.admin.updateAccount>[1]) => {
    setBusy(a.id)
    Api.admin.updateAccount(a.id, body).then(r => { if (r.problem) alert(t(r.problem)); return load() })
      .catch(e => alert(friendly(e))).finally(() => setBusy(null))
  }
  if (error) return <ErrorBox message={error} />
  if (!list) return <Loading />
  return (
    <>
      <p className="admin-sub">{t('An account = a Jellyfin profile for Couchside, its requests in Seerr and its settings.')}</p>
      {created ? (
        <div className="acc-created">
          <h2 className="admin-h2"><Icon name="check" size={24} />{t('Account “{name}” created', { name: created.name })}</h2>
          {created.problem && <p className="dialog-note">{t(created.problem)}</p>}
          <p className="admin-sub">{t('Send them this message (the password is not shown again):')}</p>
          <CopyBox text={shareText(created.name, created.password)} />
          <Button kind="secondary" onClick={() => setCreated(null)}>{t('Close')}</Button>
        </div>
      ) : creating ? (
        <NewAccount onCancel={() => setCreating(false)} onDone={c => { setCreating(false); setCreated(c); load() }} />
      ) : (
        <Button icon="personAdd" onClick={() => setCreating(true)}>{t('Create an account')}</Button>
      )}

      <h2 className="admin-h2 acc-h2">{t('Accounts ({n})', { n: list.length })}</h2>
      <div className="list">
        {list.map(a => (
          <div key={a.id} className={`list-row admin-row acc-row ${a.disabled ? 'done' : ''}`}>
            <Avatar name={a.name} color={1} size="calc(48 * var(--dp))" img={avatarUrl(a.avatar)} />
            <div className="list-text">
              <div className="list-title"><span>{displayName(a.name)}</span>
                {a.isAdmin && <span className="admin-kind acc-admin">Admin</span>}
                {a.disabled && <span className="admin-kind">{t('Disabled')}</span>}</div>
              <div className="list-status">
                {multiVersion() && <>{accessLabel(a.langs)}{a.langs.length > 1 ? ` · ${t('starts in {v}', { v: versionLabel(a.lang) || a.lang })}` : ''} · </>}
                {a.lastActivity ? t('seen {when}', { when: ago(a.lastActivity) }) : t('never signed in')}
                {!a.hasPassword && ` · ${t('no password')}`}{!a.seerr && ` · ${t('not in Seerr')}`}
              </div>
              {!a.isAdmin && (
                <div className="chips acc-chips">
                  {multiVersion() && <>{accessChoices().map(x => (
                    <Chip key={x.id} on={accessOf(a.langs) === x.id} onClick={() => busy || accessOf(a.langs) === x.id || change(a, { access: x.id })}>{x.label}</Chip>
                  ))}<span className="chip-gap" /></>}
                  <Chip on={a.autoApprove} onClick={() => busy || change(a, { autoApprove: !a.autoApprove })}>{t('Requests without approval')}</Chip>
                  <Chip on={a.subtitles} onClick={() => busy || change(a, { subtitles: !a.subtitles })}>{t('Downloads subtitles')}</Chip>
                </div>
              )}
            </div>
            {!a.isAdmin && (
              <div className="admin-actions">
                <Button kind="secondary" icon="key" disabled={busy === a.id} onClick={() => setPwFor(a)}>{t('Password')}</Button>
                <Button kind="secondary" className={a.disabled ? '' : 'danger'} disabled={busy === a.id}
                  onClick={() => (a.disabled || confirm(t('Disable “{name}”? They will not be able to sign in (everything is kept, can be enabled again).', { name: displayName(a.name) })))
                    && change(a, { disabled: !a.disabled })}>{a.disabled ? t('Enable') : t('Disable')}</Button>
              </div>
            )}
          </div>
        ))}
      </div>
      <p className="admin-sub acc-foot">{t('Administrator accounts are managed in Jellyfin. “Requests without approval”: their requests start downloading right away, otherwise they wait for your approval in Seerr.')}</p>
      {pwFor && <PasswordDialog account={pwFor} onClose={() => setPwFor(null)} />}
    </>
  )
}

function NewAccount({ onCancel, onDone }: { onCancel: () => void; onDone: (c: { name: string; password: string; problem: string | null }) => void }) {
  const [name, setName] = useState('')
  const [password, setPassword] = useState(newPassword)
  const [access, setAccess] = useState('all')
  const [lang, setLang] = useState(session.versions[0]?.id ?? 'main')
  const [auto, setAuto] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const submit = (e: React.FormEvent) => {
    e.preventDefault()
    setBusy(true); setError(null)
    Api.admin.createAccount({ name: name.trim(), password, access, lang: access === 'all' ? lang : access, autoApprove: auto, uiLang: getLang() })
      .then(r => onDone({ name: r.name, password, problem: r.problem }))
      .catch(err => { setError(friendly(err)); setBusy(false) })
  }
  return (
    <form className="acc-form" onSubmit={submit}>
      <h2 className="admin-h2">{t('New account')}</h2>
      <label className="acc-label">{t('Name (what they will type to sign in)')}</label>
      <input className="field" value={name} onChange={e => setName(e.target.value)} placeholder={t('First name')} autoFocus maxLength={32}
        autoCapitalize="words" autoCorrect="off" />
      <label className="acc-label">{t('Password')}</label>
      <div className="acc-pw">
        <input className="field" value={password} onChange={e => setPassword(e.target.value)} minLength={4} maxLength={128}
          autoCapitalize="off" autoCorrect="off" spellCheck={false} />
        <Button kind="secondary" icon="replay" onClick={() => setPassword(newPassword())}>{t('Another')}</Button>
      </div>
      {multiVersion() && <>
        <label className="acc-label">{t('What they see')}</label>
        <div className="chips">
          {accessChoices().map(x => <Chip key={x.id} on={access === x.id} onClick={() => setAccess(x.id)}>{x.label}</Chip>)}
        </div>
        {access === 'all' && <>
          <label className="acc-label">{t('Starts in')}</label>
          <div className="chips">
            {session.versions.map(v => <Chip key={v.id} on={lang === v.id} onClick={() => setLang(v.id)}>{v.label || v.id}</Chip>)}
          </div>
        </>}
      </>}
      <label className="acc-label">{t('Their requests')}</label>
      <div className="chips">
        <Chip on={auto} onClick={() => setAuto(true)}>{t('Downloaded right away')}</Chip>
        <Chip on={!auto} onClick={() => setAuto(false)}>{t('Wait for your approval (Seerr)')}</Chip>
      </div>
      {error && <div className="error">{error}</div>}
      <div className="dialog-buttons">
        <button className="btn btn-primary" disabled={busy || !name.trim() || password.length < 4}><span>{busy ? t('Creating…') : t('Create the account')}</span></button>
        <Button kind="secondary" disabled={busy} onClick={onCancel}>{t('Cancel')}</Button>
      </div>
    </form>
  )
}

function PasswordDialog({ account, onClose }: { account: Account; onClose: () => void }) {
  const [password, setPassword] = useState(newPassword)
  const [state, setState] = useState<'idle' | 'busy' | 'done'>('idle')
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    const f = (e: KeyboardEvent) => { if (e.key === 'Escape' && state !== 'busy') onClose() }
    window.addEventListener('keydown', f)
    return () => window.removeEventListener('keydown', f)
  }, [state, onClose])
  const name = displayName(account.name)
  return (
    <div className="overlay" onClick={() => state !== 'busy' && onClose()}>
      <div className="dialog" onClick={e => e.stopPropagation()}>
        <h2>{t('New password for {name}', { name })}</h2>
        {state === 'done' ? <>
          <p className="admin-sub acc-dialog-sub">{t('Done. Their devices already signed in stay signed in. Message to send them:')}</p>
          <CopyBox text={shareText(account.name, password)} />
          <div className="dialog-buttons"><Button kind="secondary" onClick={onClose}>{t('Close')}</Button></div>
        </> : <>
          <div className="acc-pw acc-dialog-sub">
            <input className="field" value={password} onChange={e => setPassword(e.target.value)} autoFocus minLength={4}
              autoCapitalize="off" autoCorrect="off" spellCheck={false} />
            <Button kind="secondary" icon="replay" onClick={() => setPassword(newPassword())}>{t('Another')}</Button>
          </div>
          {error && <p className="dialog-error">{error}</p>}
          <div className="dialog-buttons">
            <Button disabled={state === 'busy' || password.length < 4} onClick={() => {
              setState('busy'); setError(null)
              Api.admin.updateAccount(account.id, { password }).then(() => setState('done'))
                .catch(e => { setError(friendly(e)); setState('idle') })
            }}>{state === 'busy' ? t('Saving…') : t('Change the password')}</Button>
            <Button kind="secondary" disabled={state === 'busy'} onClick={onClose}>{t('Cancel')}</Button>
          </div>
        </>}
      </div>
    </div>
  )
}
