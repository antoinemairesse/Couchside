// Watch parties — watch together, in sync (api/couchside/party.py). Friends join by link with a nickname, no account.
// Anyone can pause / play / seek; everyone follows the shared clock. The video comes through the API's proxy.
import { useCallback, useEffect, useRef, useState } from 'react'
import type Hls from 'hls.js'
import { Api, displayName, friendly, session } from '../api'
import type { PartyInfo, PartyState } from '../types'
import { Icon, Seek10, type IconName } from '../components/icons'
import { Logo } from '../components/ui'
import { liftCues, liftHlsCues, SeekBar } from './Player'
import { clock, textLabel } from '../labels'
import { go } from '../router'
import { loadHls } from '../play'
import { t, tn } from '../i18n'

const REACTIONS = ['😂', '😮', '❤️', '👏', '😱', '🔥', '😴', '🍿']
const tokenKey = (code: string) => `couchside.party.${code}`
const store = {
  get: (k: string) => { try { return sessionStorage.getItem(k) ?? localStorage.getItem(k) } catch { return null } },
  set: (k: string, v: string) => { try { sessionStorage.setItem(k, v); localStorage.setItem(k, v) } catch { /* private mode */ } },
}

/** "/#/party/CODE": the invitation (nickname), then the synchronised player. */
export function PartyPage({ code }: { code: string }) {
  const [info, setInfo] = useState<PartyInfo | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [member, setMember] = useState<string | null>(() => store.get(tokenKey(code)))
  const [name, setName] = useState(() => store.get('couchside.party.name') ?? displayName(session.current?.name) ?? '')
  const [busy, setBusy] = useState(false)
  const [left, setLeft] = useState<'left' | 'ended' | null>(null)

  useEffect(() => { Api.party.get(code).then(setInfo).catch(e => setError(friendly(e))) }, [code])

  if (left) return (
    <div className="party-join">
      <div className="party-join-box">
        <Logo height={30} />
        <h1>{left === 'ended' ? t('The party is over') : t('You left the party')}</h1>
        <p className="muted">{left === 'ended' ? t('Thanks for coming!') : t('You can come back while the party goes on.')}</p>
        {left === 'left' && <button className="btn btn-primary" onClick={() => setLeft(null)}><Icon name="play" size="1.3em" /><span>{t('Back to the party')}</span></button>}
        {session.current && <button className="btn btn-secondary" onClick={() => go('/')}><span>{t('Back to home')}</span></button>}
      </div>
    </div>
  )

  if (error) return (
    <div className="party-join">
      <Logo height={34} />
      <h1>{t('Party not found')}</h1>
      <p className="muted">{error}</p>
      {session.current && <button className="btn btn-primary" onClick={() => go('/')}><span>{t('Back to home')}</span></button>}
    </div>
  )
  if (!info) return <div className="loading">{t('Loading…')}</div>
  if (member) return <PartyPlayer info={info} member={member} onLeave={why => setLeft(why)}
    onBadMember={() => { setMember(null) }} />

  const join = () => {
    setBusy(true)
    Api.party.join(code, name).then(r => {
      store.set(tokenKey(code), r.member); store.set('couchside.party.name', name.trim())
      setMember(r.member)
    }).catch(e => { setError(null); alert(friendly(e)) }).finally(() => setBusy(false))
  }
  const art = info.image ? `/api/party/${code}/jf${info.image}` : null
  return (
    <div className="party-join">
      {art && <div className="party-join-bg" style={{ backgroundImage: `url("${art}")` }} />}
      <div className="party-join-box">
        <Logo height={30} />
        <p className="party-kicker">{t('{host} invites you to a watch party', { host: displayName(info.host) })}</p>
        <h1>{info.title}</h1>
        {info.episode && <p className="party-ep">{info.episode}</p>}
        {info.overview && <p className="party-ov">{info.overview}</p>}
        <p className="party-who">{tn(info.state.members.filter(m => m.online).length, '{n} person already here', '{n} people already here')}
          {info.state.members.length ? ` : ${info.state.members.map(m => m.name).join(', ')}` : ''}</p>
        <form onSubmit={e => { e.preventDefault(); if (name.trim()) join() }}>
          <input className="field" placeholder={t('Your nickname')} value={name} maxLength={24} autoFocus onChange={e => setName(e.target.value)} />
          <button className="btn btn-primary" disabled={busy || !name.trim()}><Icon name="play" size="1.3em" /><span>{t('Join the party')}</span></button>
        </form>
        <p className="muted party-note">{t('No account needed. Get on a voice call next to it: here, the picture is in sync for everyone, and anyone can pause.')}</p>
      </div>
    </div>
  )
}

type Flying = { id: number; emoji: string; name: string; left: number }

function PartyPlayer({ info, member, onLeave, onBadMember }: {
  info: PartyInfo; member: string; onLeave: (why: 'left' | 'ended') => void; onBadMember: () => void
}) {
  const code = info.code
  const video = useRef<HTMLVideoElement>(null)
  const hls = useRef<Hls | null>(null)
  const ws = useRef<WebSocket | null>(null)
  const offset = useRef(0)                 // server clock − local clock (s)
  const bestRtt = useRef(Infinity)
  const target = useRef<PartyState | null>(null)
  const applying = useRef(false)
  const [state, setState] = useState<PartyState>(info.state)
  const [pos, setPos] = useState(0)
  const [buffered, setBuffered] = useState(0)
  const [connected, setConnected] = useState(false)
  const [needTap, setNeedTap] = useState(false)
  const [toast, setToast] = useState<string | null>(null)
  const [flying, setFlying] = useState<Flying[]>([])
  const [controls, setControls] = useState(true)
  const isHost = store.get(tokenKey(code) + '.host') === member
  const me = useRef<string | null>(null)
  const [invite, setInvite] = useState(() => isHost && info.state.members.length <= 1)
  const [subsOpen, setSubsOpen] = useState(false)
  const [sub, setSub] = useState<number | null>(() => info.subtitles.find(s => s.lang === info.defaultSubtitle && !s.forced)?.index ?? null)
  const [volume, setVolume] = useState(() => Number(store.get('couchside.volume') ?? 1))
  const [muted, setMuted] = useState(false)
  const [full, setFull] = useState(!!document.fullscreenElement)
  const hideTimer = useRef<ReturnType<typeof setTimeout>>()
  const link = `${session.publicUrl || location.origin}/#/party/${code}`
  const media = (path: string) => `/api/party/${code}/jf${path}${path.includes('?') ? '&' : '?'}m=${encodeURIComponent(member)}`

  const serverNow = () => Date.now() / 1000 + offset.current
  const expected = (s: PartyState) => s.position + (s.playing ? serverNow() - s.serverNow : 0)

  // ---- video ----
  useEffect(() => {
    const v = video.current!
    let dead = false
    ;(async () => {
      const url = media(info.streamUrl.replace(`/api/party/${code}/jf`, ''))
      const start = expected(info.state)
      const HlsCtor = await loadHls()
      if (dead) return
      if (HlsCtor.isSupported()) {
        const h = new HlsCtor({ maxBufferLength: 30, startPosition: start })
        hls.current = h
        h.loadSource(url)
        h.attachMedia(v)
        h.on(HlsCtor.Events.ERROR, (_, data) => {
          if (data.fatal && data.response?.code === 403) onBadMember()
          else if (data.fatal) setToast(t('Playback problem, trying again…'))
          if (data.fatal && data.type === 'networkError') h.startLoad()
          else if (data.fatal && data.type === 'mediaError') h.recoverMediaError()
        })
        h.on(HlsCtor.Events.SUBTITLE_TRACKS_UPDATED, () => setSubTracks(x => x + 1))
        liftHlsCues(h, v, HlsCtor.Events)
      } else {
        v.src = url
        v.addEventListener('loadedmetadata', () => { v.currentTime = start }, { once: true })
      }
    })()
    return () => { dead = true; hls.current?.destroy() }
  }, [])   // eslint-disable-line react-hooks/exhaustive-deps

  /** Bring the local video to the shared state (without echoing it back). */
  const apply = useCallback((s: PartyState, hard = false) => {
    const v = video.current
    if (!v || !v.duration) return
    applying.current = true
    const want = Math.min(expected(s), v.duration - 0.5)
    const over = v.ended || expected(s) >= v.duration - 0.5     // the film is over: play() would start it again from 0
    if (!over && (hard || Math.abs(v.currentTime - want) > 1.2)) v.currentTime = want
    if (s.playing && v.paused && !over) v.play().then(() => setNeedTap(false)).catch(() => setNeedTap(true))
    if (!s.playing && !v.paused) v.pause()
    if (!s.playing) v.playbackRate = 1
    setTimeout(() => { applying.current = false }, 300)
  }, [])   // eslint-disable-line react-hooks/exhaustive-deps

  // ---- socket ----
  useEffect(() => {
    let closed = false, retry: ReturnType<typeof setTimeout>, pinger: ReturnType<typeof setInterval>
    const connect = () => {
      const proto = location.protocol === 'https:' ? 'wss' : 'ws'
      const sock = new WebSocket(`${proto}://${location.host}/api/party/${code}/ws?m=${encodeURIComponent(member)}`)
      ws.current = sock
      const ping = () => sock.readyState === 1 && sock.send(JSON.stringify({ type: 'ping', t: Date.now() / 1000 }))
      sock.onopen = () => { setConnected(true); ping(); pinger = setInterval(ping, 10000) }
      sock.onmessage = e => {
        const msg = JSON.parse(e.data)
        if (msg.type === 'pong') {
          const now = Date.now() / 1000, rtt = now - msg.t
          if (rtt < bestRtt.current + 0.05) { bestRtt.current = Math.min(rtt, bestRtt.current); offset.current = msg.serverNow - (msg.t + rtt / 2) }
        } else if (msg.type === 'state') {
          if (msg.you) me.current = msg.you
          if (bestRtt.current === Infinity) offset.current = msg.serverNow - Date.now() / 1000
          const s: PartyState = msg
          target.current = s
          setState(s)
          apply(s, msg.action === 'seek')
          if (msg.text && msg.by !== me.current) setToast(msg.text)
        } else if (msg.type === 'event') {
          setState(cur => ({ ...cur, members: msg.members }))
          setToast(msg.text)
        } else if (msg.type === 'reaction') {
          const id = Math.random()
          setFlying(f => [...f.slice(-20), { id, emoji: msg.emoji, name: msg.name, left: 10 + Math.random() * 75 }])
          setTimeout(() => setFlying(f => f.filter(x => x.id !== id)), 3500)
        } else if (msg.type === 'ended') {
          setToast(t('The host ended the party')); closed = true; setTimeout(() => onLeave('ended'), 2500)
        } else if (msg.type === 'error') {
          closed = true; onBadMember()
        }
      }
      sock.onclose = () => { setConnected(false); clearInterval(pinger); if (!closed) retry = setTimeout(connect, 2000) }
    }
    connect()
    return () => { closed = true; clearTimeout(retry); clearInterval(pinger); ws.current?.close() }
  }, [])   // eslint-disable-line react-hooks/exhaustive-deps

  // ---- drift correction (every second): small gaps by speeding up / slowing down, big ones by a jump ----
  useEffect(() => {
    const t = setInterval(() => {
      const v = video.current, s = target.current
      if (!v) return
      setPos(v.currentTime * 1000)
      if (v.buffered.length) setBuffered(v.buffered.end(v.buffered.length - 1) * 1000)
      if (!s || !v.duration || applying.current) return
      if (v.ended || expected(s) >= v.duration - 0.5) { v.playbackRate = 1; return }   // the end: stay there
      if (s.playing && v.paused && !needTap) v.play().catch(() => setNeedTap(true))
      if (!s.playing || v.paused || v.readyState < 3) { v.playbackRate = 1; return }
      const diff = expected(s) - v.currentTime
      if (Math.abs(diff) > 2) { applying.current = true; v.currentTime = expected(s); setTimeout(() => { applying.current = false }, 300) }
      else if (Math.abs(diff) > 0.25) v.playbackRate = 1 + Math.max(-0.08, Math.min(0.08, diff * 0.1))
      else v.playbackRate = 1
    }, 1000)
    return () => clearInterval(t)
  }, [needTap])   // eslint-disable-line react-hooks/exhaustive-deps

  const send = (type: 'play' | 'pause' | 'seek', position?: number) => {
    const v = video.current
    const at = position ?? v?.currentTime ?? 0
    ws.current?.readyState === 1 && ws.current.send(JSON.stringify({ type, position: at }))
    // Until the server echoes it, assume it is done (several quick jumps add up).
    if (target.current) target.current = { ...target.current, position: at, serverNow: serverNow(),
      playing: type === 'play' ? true : type === 'pause' ? false : target.current.playing }
  }
  /** Where the party is now (the shared clock), so quick repeated jumps add up. */
  const cur = () => (target.current ? expected(target.current) : video.current?.currentTime ?? 0)
  const toggle = () => { const playing = target.current?.playing ?? !video.current?.paused; send(playing ? 'pause' : 'play') }
  const seekTo = (sec: number) => send('seek', Math.max(0, Math.min(sec, (video.current?.duration || info.runtime) - 1)))
  const react = (emoji: string) => ws.current?.readyState === 1 && ws.current.send(JSON.stringify({ type: 'reaction', emoji }))

  // ---- subtitles: inside the stream (hls.js shows the chosen one; they keep to the picture), or a proxied file ----
  const [subTracks, setSubTracks] = useState(0)
  useEffect(() => {
    const h = hls.current, v = video.current
    const s = info.subtitles.find(x => x.index === sub && !x.url)
    if (h) {
      const i = s ? h.subtitleTracks.findIndex(t => new RegExp(`/subtitles/${s.index}/subtitles\\.m3u8`, 'i').test(t.url)) : -1
      if (h.subtitleTrack !== i) h.subtitleTrack = i
      h.subtitleDisplay = i >= 0
    } else if (v) {         // iPhones' own player: the stream's subtitles are its text tracks, in the same order
      const order = s ? info.subtitles.filter(x => !x.url).indexOf(s) : -1
      Array.from(v.textTracks).filter(tr => !tr.id.startsWith('couchside-')).forEach((tr, n) => { tr.mode = n === order ? 'showing' : 'disabled' })
      const added = () => setSubTracks(x => x + 1)
      v.textTracks.addEventListener('addtrack', added)
      return () => v.textTracks.removeEventListener('addtrack', added)
    }
  }, [sub, subTracks])   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    const v = video.current
    if (!v) return
    v.querySelectorAll('track').forEach(t => t.remove())
    const s = info.subtitles.find(x => x.index === sub)
    if (!s?.url) return
    let url: string | null = null
    fetch(media(s.url)).then(r => r.text()).then(text => {
      url = URL.createObjectURL(new Blob([text], { type: 'text/vtt' }))
      const t = document.createElement('track')
      t.kind = 'subtitles'; t.src = url; t.default = true; t.id = 'couchside-ext'
      liftCues(t)
      v.appendChild(t)
      t.track.mode = 'showing'
    }).catch(() => undefined)
    return () => { if (url) URL.revokeObjectURL(url) }
  }, [sub])   // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { const v = video.current; if (v) { v.volume = volume; v.muted = muted } }, [volume, muted])
  useEffect(() => { if (!toast) return; const t = setTimeout(() => setToast(null), 3000); return () => clearTimeout(t) }, [toast])
  useEffect(() => {
    const f = () => setFull(!!document.fullscreenElement)
    document.addEventListener('fullscreenchange', f)
    return () => document.removeEventListener('fullscreenchange', f)
  }, [])
  const wake = () => {
    setControls(true)
    clearTimeout(hideTimer.current)
    hideTimer.current = setTimeout(() => setControls(false), 3500)
  }
  useEffect(() => {
    const f = (e: KeyboardEvent) => {
      if ((e.target as HTMLElement)?.tagName === 'INPUT') return
      wake()
      if (e.key === ' ' || e.key.toLowerCase() === 'k') { e.preventDefault(); toggle() }
      else if (e.key === 'ArrowRight') seekTo(cur() + 10)
      else if (e.key === 'ArrowLeft') seekTo(cur() - 10)
      else if (e.key.toLowerCase() === 'f') toggleFull()
      else if (e.key.toLowerCase() === 'm') setMuted(m => !m)
    }
    window.addEventListener('keydown', f)
    return () => window.removeEventListener('keydown', f)
  })
  const toggleFull = () => document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen?.()
  const leave = (why: 'left' | 'ended' = 'left') => { if (document.fullscreenElement) document.exitFullscreen().catch(() => undefined); onLeave(why) }
  const copy = () => navigator.clipboard?.writeText(link).then(() => setToast(t('Link copied — paste it in your chat'))).catch(() => setToast(link))

  const playing = state.playing
  const online = state.members.filter(m => m.online)
  const tp = info.trickplay
  const shown = controls || !playing || subsOpen || invite

  return (
    <div className={`player party ${shown ? '' : 'idle'}`} onPointerMove={wake}>
      <video ref={video} playsInline onClick={() => { toggle(); wake() }} />
      {needTap && playing && (
        <button className="party-tap" onClick={() => { video.current?.play().then(() => setNeedTap(false)).catch(() => undefined) }}>
          <Icon name="play" size={48} /><span>{t('Tap to join the playback')}</span></button>
      )}

      <div className={`pc ${shown ? 'on' : ''}`}>
        <div className="pc-top party-top">
          <button className="icon-btn pc-back" onClick={() => leave()} title={t('Leave the party')}><Icon name="back" size={34} /></button>
          <div className="party-titles"><b>{info.title}</b>{info.episode && <span> · {info.episode}</span>}</div>
          <div className="party-people" title={online.map(m => m.name).join(', ')}>
            <span className={`party-dot ${connected ? 'on' : ''}`} />
            {online.slice(0, 6).map(m => <span key={m.name} className={`party-chip ${m.host ? 'host' : ''}`}>{m.name}</span>)}
            {online.length > 6 && <span className="party-chip">+{online.length - 6}</span>}
          </div>
          <button className="btn btn-secondary party-invite-btn" onClick={() => setInvite(true)}><Icon name="add" size="1.2em" /><span>{t('Invite')}</span></button>
        </div>
        <div className="pc-bottom">
          <div className="pc-barline">
            <SeekBar pos={pos} dur={(video.current?.duration || info.runtime) * 1000} buffered={buffered}
              onSeek={ms => { seekTo(ms / 1000); wake() }} onScrub={() => undefined}
              preview={ms => tp ? <PartyTrick code={code} member={member} info={info} ms={ms} /> : null} />
            <span className="pc-remaining">{clock(((video.current?.duration || info.runtime) * 1000) - pos)}</span>
          </div>
          <div className="pc-buttons">
            <div className="pc-group">
              <button className="icon-btn pc-icon" onClick={toggle} title={playing ? t('Pause (for everyone)') : t('Play (for everyone)')}>
                <Icon name={playing ? 'pause' : 'play'} size={40} /></button>
              <button className="icon-btn pc-icon" onClick={() => seekTo(cur() - 10)} title={t('Back 10 s')}><Seek10 size={36} /></button>
              <button className="icon-btn pc-icon" onClick={() => seekTo(cur() + 10)} title={t('Forward 10 s')}><Seek10 forward size={36} /></button>
              <button className="icon-btn pc-icon" onClick={() => setMuted(m => !m)} title={t('Sound')}><Icon name={muted ? 'mute' : 'volume'} size={32} /></button>
              <input className="party-vol" type="range" min={0} max={1} step={0.05} value={muted ? 0 : volume}
                onChange={e => { setVolume(Number(e.target.value)); setMuted(false); store.set('couchside.volume', e.target.value) }} />
            </div>
            <div className="party-reactions">
              {REACTIONS.map(r => <button key={r} onClick={() => react(r)} title={t('React')}>{r}</button>)}
            </div>
            <div className="pc-group">
              {info.subtitles.length > 0 && <button className="icon-btn pc-icon" onClick={() => setSubsOpen(o => !o)} title={t('Subtitles')}>
                <Icon name="subtitles" size={32} /></button>}
              <button className="icon-btn pc-icon" onClick={toggleFull} title={t('Full screen')}><Icon name={full ? 'fullscreenExit' : 'fullscreen'} size={34} /></button>
            </div>
          </div>
        </div>
      </div>

      {flying.map(f => <span key={f.id} className="party-fly" style={{ left: `${f.left}%` }}>{f.emoji}<small>{f.name}</small></span>)}
      {toast && <div className="party-toast">{toast}</div>}

      {subsOpen && (
        <div className="party-subs" onClick={() => setSubsOpen(false)}>
          <div className="party-subs-box" onClick={e => e.stopPropagation()}>
            <h3>{t('Subtitles')}</h3>
            {[{ index: null as number | null, label: t('Off') },
              ...info.subtitles.map(s => ({ index: s.index as number | null, label: textLabel({ Language: s.language, Title: s.title, IsForced: s.forced }) }))].map(o => (
              <button key={String(o.index)} className={`plist-item ${sub === o.index ? 'on' : ''}`} onClick={() => { setSub(o.index); setSubsOpen(false) }}>
                <span className="plist-check">{sub === o.index && <Icon name="check" size="1.2em" />}</span><span>{o.label}</span></button>
            ))}
          </div>
        </div>
      )}

      {invite && (
        <div className="party-subs" onClick={() => setInvite(false)}>
          <div className="party-subs-box party-invite" onClick={e => e.stopPropagation()}>
            <h3>{t('Invite your friends')}</h3>
            <p className="muted">{t('Send them this link (chat, text…). They pick a nickname, no account, and only see this title.')}</p>
            <div className="party-link"><code>{link}</code><button className="btn btn-primary" onClick={copy}><span>{t('Copy')}</span></button></div>
            <p className="muted">{t('When everyone is here, press Play: it starts for all at the same time.')}</p>
            <div className="party-invite-actions">
              <button className="btn btn-secondary" onClick={() => setInvite(false)}><span>OK</span></button>
              {isHost && <button className="btn btn-secondary danger" onClick={() => { if (confirm(t('End the party for everyone?'))) Api.party.end(code).then(() => leave('ended')).catch(e => alert(friendly(e))) }}>
                <span>{t('End the party')}</span></button>}
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

function PartyTrick({ code, member, info, ms }: { code: string; member: string; info: PartyInfo; ms: number }) {
  const tp = info.trickplay!
  const per = Math.max(1, tp.TileWidth * tp.TileHeight)
  const index = Math.min(Math.max(0, Math.floor(ms / Math.max(1, tp.Interval))), Math.max(0, tp.ThumbnailCount - 1))
  const sheet = Math.floor(index / per), inSheet = index % per
  const width = 256, k = width / tp.Width
  const url = `/api/party/${code}/jf/Videos/${info.streamUrl.split('/videos/')[1]?.split('/')[0]}/Trickplay/${tp.Width}/${sheet}.jpg?mediaSourceId=${info.sourceId}&m=${encodeURIComponent(member)}`
  return (
    <div className="trick" style={{
      width, height: tp.Height * k, backgroundImage: `url("${url}")`,
      backgroundSize: `${tp.TileWidth * tp.Width * k}px auto`,
      backgroundPosition: `-${(inSheet % tp.TileWidth) * tp.Width * k}px -${Math.floor(inSheet / tp.TileWidth) * tp.Height * k}px`,
    }} />
  )
}

/** "Watch party" button for a title page: creates the party and opens it. */
export async function startParty(itemId: string, key: string | null | undefined, audio?: string | null, subtitles?: string | null,
                                 subtitlesOnlyIfMissing = true) {
  const r = await Api.party.create({ itemId, key, audio, subtitles, subtitlesOnlyIfMissing })
  store.set(tokenKey(r.code), r.member)
  store.set(tokenKey(r.code) + '.host', r.member)
  go('/party/' + r.code)
}

export const partyIcon: IconName = 'group'
