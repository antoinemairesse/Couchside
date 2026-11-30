import { useEffect, useState } from 'react'
import { Api, HttpError, Jellyfin, addProfile, avatarUrl, displayName, friendly, jf, jfHeader, newDeviceId, profileFromAuth, rememberMe, removeProfile, selectProfile, session } from '../api'
import type { AuthResult, Profile } from '../api'
import { Avatar, Logo } from '../components/ui'
import { go } from '../router'
import { t } from '../i18n'

export function Profiles({ onPick }: { onPick: () => void }) {
  const [error, setError] = useState<string | null>(null)
  const [, force] = useState(0)
  const pick = async (p: Profile) => {
    selectProfile(p)
    try { rememberMe(await Api.me()); onPick() } catch (e) { selectProfile(null); setError(friendly(e)) }
  }
  // "Who's watching?": big square tiles, white frame + zoom on focus.
  return (
    <div className="profiles">
      <a href="#/" className="profiles-logo"><Logo height="calc(36 * var(--dp))" /></a>
      <h1 className="profiles-title">{t("Who's watching?")}</h1>
      <div className="profile-list">
        {session.profiles.map(p => (
          <div key={p.userId} className="profile-cell">
            <button className="profile-tile" onClick={() => pick(p)}>
              <Avatar name={p.name} color={p.color} size="var(--tile)"
                img={avatarUrl(p.avatar) ?? (p.imageTag ? `/Users/${p.userId}/Images/Primary?fillHeight=300&tag=${p.imageTag}` : null)} />
            </button>
            <div className="profile-name">{displayName(p.name)}</div>
            <button className="profile-remove" onClick={() => {
              // Its token is revoked on the server too (as in Settings), not just forgotten here.
              jf('/Sessions/Logout', { method: 'POST' }, jfHeader(p.deviceId, p.token)).catch(() => undefined)
              removeProfile(p); force(x => x + 1)
            }}>{t('remove')}</button>
          </div>
        ))}
        <div className="profile-cell">
          <button className="profile-tile add" onClick={() => go('/add-profile')}>+</button>
          <div className="profile-name">{t('Add')}</div>
        </div>
      </div>
      <p className="profiles-hint">{error ?? t('Hover a profile and choose “remove” to take it off this browser')}</p>
    </div>
  )
}

export function AddProfile({ onDone }: { onDone: () => void }) {
  const [deviceId] = useState(newDeviceId)
  const [mode, setMode] = useState<'password' | 'code'>('password')
  const [user, setUser] = useState('')
  const [pw, setPw] = useState('')
  const [code, setCode] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const finish = async (auth: AuthResult) => {
    const p = profileFromAuth(auth, deviceId)
    addProfile(p)
    selectProfile(session.profiles.find(x => x.userId === p.userId) ?? p)
    try { rememberMe(await Api.me()) } catch { /* shown later */ }
    onDone()
  }

  useEffect(() => {
    if (mode !== 'code') return
    let alive = true
    setError(null)
    Jellyfin.quickConnectInitiate(deviceId).then(async qc => {
      if (!alive) return
      setCode(qc.Code)
      while (alive) {
        await new Promise(r => setTimeout(r, 3000))
        if (!alive) return
        const st = await Jellyfin.quickConnectState(deviceId, qc.Secret).catch(() => null)
        // Left meanwhile (password mode, another page): signing in now would pull the user back to the home page.
        if (alive && st?.Authenticated) {
          try { await finish(await Jellyfin.quickConnectAuth(deviceId, qc.Secret)) } catch (e) { setError(friendly(e)) }
          return
        }
      }
    }).catch(e => setError(friendly(e)))
    return () => { alive = false }
  }, [mode])

  const login = async (e: React.FormEvent) => {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try { await finish(await Jellyfin.login(deviceId, user.trim(), pw)) }
    catch (err) { setError(err instanceof HttpError && err.code === 401 ? t('Wrong username or password') : friendly(err)) }
    setBusy(false)
  }

  return (
    <div className="profiles">
      <a href="#/" className="profiles-logo"><Logo height="calc(36 * var(--dp))" /></a>
      <div className="add-profile">
        <h1 className="add-title">{t('Add a profile')}</h1>
        {mode === 'password' ? (
          <form onSubmit={login} className="add-form">
            <input className="field" placeholder={t('Jellyfin username')} value={user} onChange={e => setUser(e.target.value)}
              autoFocus autoCapitalize="off" autoCorrect="off" />
            <input className="field" placeholder={t('Password (empty if none)')} type="password" value={pw} onChange={e => setPw(e.target.value)} />
            <button className="btn btn-primary add-submit" disabled={busy}><span>{busy ? t('Signing in…') : t('Sign in')}</span></button>
          </form>
        ) : (
          <div className="add-code">
            <p>{t('On your phone or computer, open Jellyfin')}<br />{t('then Settings → Quick Connect, and enter this code:')}</p>
            <div className="code">{code ? code.replace(/(\d{3})(\d{3})/, '$1 $2') : '…'}</div>
          </div>
        )}
        <div className="add-links">
          <button className="btn btn-secondary" onClick={() => setMode(mode === 'password' ? 'code' : 'password')}>
            <span>{mode === 'password' ? t('Use a Quick Connect code') : t('Use a password instead')}</span></button>
          {session.profiles.length > 0 && <button className="btn btn-secondary" onClick={() => go('/profiles')}><span>{t('Back to profiles')}</span></button>}
        </div>
        {error && <div className="error">{error}</div>}
      </div>
    </div>
  )
}
