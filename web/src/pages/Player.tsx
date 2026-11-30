// Video player: tracks, subtitles, skip intro, next episode, trickplay, speed; keyboard shortcuts on computers.
// Computers: icons, pop-ups above them, title in the middle, keyboard shortcuts.
// Phones: big −10 / play / +10 in the middle, labelled buttons at the bottom, full-screen panels.
import { useCallback, useEffect, useRef, useState, type PointerEvent as RPointerEvent, type ReactNode } from 'react'
import type Hls from 'hls.js'
import type { HlsConfig } from 'hls.js'
import { Api, currentHeader, friendly, image, jf, session } from '../api'
import { goBack, replace } from '../router'
import { Icon, Seek10, type IconName } from '../components/icons'
import { audioLabel, clock, lang2, runtimeLabel, textLabel } from '../labels'
import { Chip, Progress, TitleLogo, resumePct } from '../components/ui'
import { isPhone, leaveImmersive, loadHls, playCard } from '../play'
import { useMedia } from '../hooks'
import type { AfterPick, Episode, SubtitleSearch } from '../types'
import { decimal, locale, t } from '../i18n'

const TICKS = 10_000 // per millisecond

/** The last "stopped" report: the home page waits for it (≤ 3 s) before asking for "Continue watching", or it could show
 *  the position from before this playback. */
let lastStop: Promise<unknown> = Promise.resolve()
export const stopReported = () => Promise.race([lastStop, new Promise(r => setTimeout(r, 3000))])

/** Subtitles a little above the bottom edge (5 %; 10 % read as too high)
 *  instead of the browser's default right at the bottom; styles.css lifts them more while the controls show.
 *  Cues that place themselves (positioned styling) are left alone. */
function liftCue(c: TextTrackCue) {
  const cue = c as VTTCue
  if (cue.line === 'auto') { cue.snapToLines = false; cue.line = 95; cue.lineAlign = 'end' }
}

/** hls.js draws the subtitles carried in the stream itself (native text tracks) and never sends CUES_PARSED then:
 *  lift each piece's cues as soon as hls.js has added them, before they show (they arrive ahead of the picture). */
export function liftHlsCues(h: Hls, video: HTMLVideoElement, events: typeof Hls.Events) {
  const all = () => { for (const t of Array.from(video.textTracks)) for (const c of Array.from(t.cues ?? [])) liftCue(c) }
  h.on(events.SUBTITLE_FRAG_PROCESSED, all)
  h.on(events.SUBTITLE_TRACK_SWITCH, () => setTimeout(all, 0))
  h.on(events.CUES_PARSED, (_, data) => { for (const c of data.cues ?? []) liftCue(c) })
}

export function liftCues(t: HTMLTrackElement) {
  t.addEventListener('load', () => { for (const c of Array.from(t.track.cues ?? [])) liftCue(c) })
}

/** Subtitles inside Jellyfin's stream ("Hls" delivery): each piece carries the picture's own timestamps
 *  (X-TIMESTAMP-MAP), so they stay on the picture whatever happens. A separate file followed the player's clock,
 *  which is off by the gap to the nearest key frame after each seek in a remuxed film (2.4 s measured). TV: same. */
const live = (method?: string) => method === 'External' || method === 'Hls'     // switched without a new stream

interface Stream { Index: number; Type: string; Codec?: string; Language?: string; Title?: string; DisplayTitle?: string; Channels?: number
  IsTextSubtitleStream?: boolean; IsExternal?: boolean; Path?: string
  IsDefault?: boolean; IsForced?: boolean; DeliveryMethod?: string; DeliveryUrl?: string }
interface Source { Id: string; TranscodingUrl?: string; MediaStreams: Stream[]; DefaultAudioStreamIndex?: number }
interface Info { MediaSources: Source[]; PlaySessionId?: string }
interface Segment { Type: string; StartTicks: number; EndTicks: number }
interface Trick { Width: number; Height: number; TileWidth: number; TileHeight: number; ThumbnailCount: number; Interval: number }
interface Item { Id: string; SeriesId?: string; SeasonId?: string; Name?: string; SeriesName?: string; ParentIndexNumber?: number; IndexNumber?: number
  Overview?: string; ProductionYear?: number; RunTimeTicks?: number; LocationType?: string
  Trickplay?: Record<string, Record<string, Trick>>; UserData?: { PlaybackPositionTicks?: number; PlayedPercentage?: number; Played?: boolean } }

// Browsers cannot play MKV: always HLS. Jellyfin copies the video when the browser can decode it (cheap remux).
// Over the Internet keep it reasonable; on the LAN (page served over http) allow more.
const MAX_BITRATE = location.protocol === 'http:' ? 60_000_000 : 20_000_000

/** HEVC the browser decodes in hardware (Chrome, Edge, Safari on a recent graphics chip), probed once. Chrome has no
 *  software HEVC decoder: "supported + power efficient" means the graphics chip does it. */
interface Hevc { width: number; height: number; tenBit: boolean; hdr: boolean }
async function probeHevc(): Promise<Hevc | null> {
  const mse = (window as unknown as { ManagedMediaSource?: typeof MediaSource }).ManagedMediaSource ?? window.MediaSource
  if (!mse) return null      // Safari's own HLS (old iPhones): no hls.js to fix the subtitles of an fMP4 stream
  const decodes = async (codec: string, width: number, height: number) => {
    const type = `video/mp4; codecs="${codec}"`
    if (!mse.isTypeSupported(type)) return false
    try {
      const r = await navigator.mediaCapabilities.decodingInfo({ type: 'media-source',
        video: { contentType: type, width, height, bitrate: MAX_BITRATE, framerate: 24 } })
      return r.supported && r.powerEfficient
    } catch { return true }      // no MediaCapabilities: the type check said yes
  }
  // Phones: 1080p at most (4K on a small screen over mobile data is only a bigger bill).
  const sizes = [[3840, 2160, 'L153'], [1920, 1080, 'L120']] as const
  try {
    for (const [width, height, level] of isPhone() ? sizes.slice(1) : sizes) {
      const tenBit = await decodes(`hvc1.2.4.${level}.B0`, width, height)
      if (tenBit || await decodes(`hvc1.1.6.${level}.B0`, width, height))
        return { width, height, tenBit, hdr: matchMedia('(dynamic-range: high)').matches }
    }
  } catch { /* old browser */ }
  return null
}

function buildProfile(hevc: Hevc | null, capped = true) {
  const cond = (Property: string, Value: string, Condition = 'LessThanEqual') => ({ Condition, Property, Value, IsRequired: false })
  return {
    MaxStreamingBitrate: MAX_BITRATE,
    DirectPlayProfiles: [],
    // HEVC: fMP4 pieces (MPEG-TS cannot carry it to a browser). "h264" first = what Jellyfin encodes to when it must.
    TranscodingProfiles: [{ Container: hevc ? 'mp4' : 'ts', Type: 'Video', VideoCodec: hevc ? 'h264,hevc' : 'h264',
      AudioCodec: 'aac,mp3', Protocol: 'hls', Context: 'Streaming', MaxAudioChannels: '2', MinSegments: 1, BreakOnNonKeyFrames: true }],
    CodecProfiles: [
      // Converted pictures: 1080p at most (a 4K film converted to 4K H.264 took 3-4 s
      // before the first picture after each jump, 4x heavier pieces over the Internet). 1080p H.264 files are copied.
      // Jellyfin also applies these limits to a copied picture (a 4K HEVC came out as 1080p H.264): see FULL below.
      { Type: 'Video', Codec: 'h264', Conditions: capped || !hevc ? [cond('Width', '1920'), cond('Height', '1080')]
        : [cond('Width', String(hevc.width)), cond('Height', String(hevc.height))] },
      // HEVC copied as it is, up to what the graphics chip decodes. HDR only on an HDR screen; Dolby Vision never
      // (wrong colours in a browser): those are converted, with tone mapping, like before.
      ...(hevc ? [{ Type: 'Video', Codec: 'hevc', Conditions: [cond('Width', String(hevc.width)), cond('Height', String(hevc.height)),
        ...(hevc.tenBit ? [] : [cond('VideoBitDepth', '8')]),
        cond('VideoRangeType', hevc.hdr ? 'SDR|HDR10|HDR10Plus|HLG' : 'SDR', 'EqualsAny')] }] : []),
    ],
    ContainerProfiles: [], ResponseProfiles: [],
    SubtitleProfiles: [{ Format: 'vtt', Method: 'Hls' }, { Format: 'vtt', Method: 'External' }, { Format: 'pgssub', Method: 'Encode' },
      { Format: 'dvdsub', Method: 'Encode' }],
  }
}
let PROFILE = buildProfile(null)
/** Asked first when the browser decodes HEVC: no 1080p limit, so a 4K HEVC file is copied as it is. */
let FULL: ReturnType<typeof buildProfile> | null = null
const profileReady = probeHevc().then(h => { PROFILE = buildProfile(h); FULL = h && buildProfile(h, false) }, () => undefined)

/** fMP4 pieces keep the file's own clock (a piece at 594.6 s starts at 594.7 s), MPEG-TS ones start 10 s later, and
 *  Jellyfin's WebVTT pieces always say MPEGTS:900000 (those 10 s): in fMP4 every subtitle came 10 s late.
 *  The subtitle pieces of an fMP4 stream get MPEGTS:0 instead. */
function fmp4Subtitles(Base: typeof Hls.DefaultConfig.loader) {
  return class extends Base {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    load(context: any, config: any, callbacks: any) {
      if (context.frag?.type === 'subtitle') {
        const done = callbacks.onSuccess
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        callbacks = { ...callbacks, onSuccess: (response: any, ...rest: unknown[]) => {
          const fix = (t: string) => t.replace(/X-TIMESTAMP-MAP=MPEGTS:\d+/, 'X-TIMESTAMP-MAP=MPEGTS:0')
          if (typeof response.data === 'string') response.data = fix(response.data)
          else if (response.data instanceof ArrayBuffer)
            response.data = new TextEncoder().encode(fix(new TextDecoder().decode(response.data))).buffer
          done(response, ...rest)
        } }
      }
      super.load(context, config, callbacks)
    }
  }
}

/** Does the stream Jellyfin prepared keep the picture as it is? Its master playlist states the outcome (its
 *  TranscodeReasons do not: an HDR film for an SDR screen lists none and is still converted). HEVC is never
 *  encoded (AllowHevcEncoding off), so "hvc1" = copied; anything else above 1080p = a 4K conversion, refused. */
async function keepsPicture(url: string) {
  const r = await fetch(url, { headers: { Authorization: currentHeader() } })
  const inf = (await r.text()).split('\n').find(l => l.startsWith('#EXT-X-STREAM-INF')) ?? ''
  const [w, h] = (/RESOLUTION=(\d+)x(\d+)/.exec(inf)?.slice(1) ?? ['0', '0']).map(Number)
  return /CODECS="(hvc1|hev1)/.test(inf) || (w <= 1920 && h <= 1080)
}
/** The file's tracks as Jellyfin sees them, without starting a stream. */
const probe = (itemId: string) => jf<Info>(`/Items/${itemId}/PlaybackInfo`, { method: 'POST',
  body: JSON.stringify({ UserId: session.current!.userId, DeviceProfile: PROFILE, EnableDirectPlay: false }) })
/** The first text subtitle, or -1 (see textCarrier in PlayerPage). */
const firstTextSub = (streams: Stream[]) => streams.find(x => x.Type === 'Subtitle' && x.IsTextSubtitleStream)?.Index ?? -1

const SPEEDS = [0.5, 0.75, 1, 1.25, 1.5]
const speedLabel = (s: number) => (s === 1 ? t('1x (normal)') : `${decimal(s, s % 0.5 ? 2 : 1).replace(/[.,]0$/, '')}x`)

const store = {
  get: (k: string) => { try { return localStorage.getItem(k) } catch { return null } },
  set: (k: string, v: string) => { try { localStorage.setItem(k, v) } catch { /* private mode */ } },
}

// ---------- seek previews (Jellyfin trickplay sprite sheets, fetched with the auth header) ----------
const sheets = new Map<string, { url: string; w: number; h: number } | 'loading'>()
function loadSheet(url: string, done: () => void) {
  if (sheets.has(url)) return
  sheets.set(url, 'loading')
  fetch(url, { headers: { Authorization: currentHeader() } }).then(r => r.ok ? r.blob() : Promise.reject(r.status)).then(b => {
    const obj = URL.createObjectURL(b)
    const img = new Image()
    img.onload = () => { sheets.set(url, { url: obj, w: img.naturalWidth, h: img.naturalHeight }); done() }
    img.src = obj
  }).catch(() => sheets.delete(url))
}

/** Where the thumbnail at `ms` sits in Jellyfin's trickplay sprite sheets, scaled to `width` px (player and party). */
export function trickCell(tp: Trick, ms: number, width: number) {
  const per = Math.max(1, tp.TileWidth * tp.TileHeight)
  const index = Math.min(Math.max(0, Math.floor(ms / Math.max(1, tp.Interval))), Math.max(0, tp.ThumbnailCount - 1))
  const inSheet = index % per
  const k = width / tp.Width
  return { sheet: Math.floor(index / per), k, height: tp.Height * k,
    position: `-${(inSheet % tp.TileWidth) * tp.Width * k}px -${Math.floor(inSheet / tp.TileWidth) * tp.Height * k}px` }
}

function TrickThumb({ itemId, sourceId, tp, ms, width }: { itemId: string; sourceId: string; tp: Trick; ms: number; width: number }) {
  const [, bump] = useState(0)
  const { sheet, k, height, position } = trickCell(tp, ms, width)
  const url = `${session.jellyfin}/Videos/${itemId}/Trickplay/${tp.Width}/${sheet}.jpg?mediaSourceId=${sourceId}`
  useEffect(() => loadSheet(url, () => bump(x => x + 1)), [url])
  const s = sheets.get(url)
  return (
    <div className="trick" style={{
      width, height,
      ...(s && s !== 'loading' ? { backgroundImage: `url(${s.url})`, backgroundSize: `${s.w * k}px ${s.h * k}px`, backgroundPosition: position } : {}),
    }} />
  )
}

export function SeekBar({ pos, dur, buffered, onSeek, onScrub, preview }: {
  pos: number; dur: number; buffered: number; onSeek: (ms: number) => void; onScrub: (dragging: boolean) => void
  preview: (ms: number) => ReactNode
}) {
  const ref = useRef<HTMLDivElement>(null)
  const [hover, setHover] = useState<number | null>(null)
  const [drag, setDrag] = useState(false)
  const at = (e: RPointerEvent) => {
    const r = ref.current!.getBoundingClientRect()
    return Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)) * dur
  }
  const shown = hover ?? pos
  const frac = (ms: number) => (dur > 0 ? Math.min(1, Math.max(0, ms / dur)) : 0)
  const played = frac(drag && hover != null ? hover : pos)
  return (
    <div className={`pbar ${drag ? 'drag' : ''}`} ref={ref} role="slider" aria-label={t('Position')} aria-valuemin={0} aria-valuemax={Math.round(dur / 1000)}
      aria-valuenow={Math.round(pos / 1000)}
      onPointerDown={e => { if (!dur) return; ref.current!.setPointerCapture(e.pointerId); setDrag(true); onScrub(true); setHover(at(e)) }}
      onPointerMove={e => { if (drag || e.pointerType === 'mouse') setHover(at(e)) }}
      onPointerUp={e => { if (drag) { onSeek(at(e)); setDrag(false); onScrub(false) } if (e.pointerType !== 'mouse') setHover(null) }}
      onPointerCancel={() => { setDrag(false); onScrub(false); setHover(null) }}
      onPointerLeave={e => { if (!drag && e.pointerType === 'mouse') setHover(null) }}>
      <div className="pbar-track">
        <div className="pbar-buf" style={{ width: `${frac(buffered) * 100}%` }} />
        <div className="pbar-played" style={{ width: `${played * 100}%` }} />
        {hover != null && !drag && <div className="pbar-hover" style={{ width: `${frac(hover) * 100}%` }} />}
      </div>
      <div className="pbar-thumb" style={{ left: `${played * 100}%` }} />
      {hover != null && (
        <div className="pbar-preview" style={{ left: `clamp(var(--pv-half), ${frac(shown) * 100}%, calc(100% - var(--pv-half)))` }}>
          {preview(shown)}
          <div className="pbar-time">{clock(shown)}</div>
        </div>
      )}
    </div>
  )
}

interface Choice { label: string; selected: boolean; apply: () => void }

function ChoiceList({ items, empty }: { items: Choice[]; empty?: string }) {
  return (
    <div className="plist">
      {items.length === 0 && <p className="muted">{empty ?? t('No other track')}</p>}
      {items.map((c, i) => (
        <button key={i} className={`plist-item ${c.selected ? 'on' : ''}`} onClick={() => c.apply()}>
          <span className="plist-check">{c.selected && <Icon name="check" size="1.2em" />}</span><span>{c.label}</span>
        </button>
      ))}
    </div>
  )
}

/** "Audio and subtitles": two columns, the current choice ticked. */
function TracksBody({ audio, text, onMore }: { audio: Choice[]; text: Choice[]; onMore?: () => void }) {
  return (
    <div className="tracks-cols">
      <div className="tracks-col"><h3>{t('Audio')}</h3><ChoiceList items={audio} /></div>
      <div className="tracks-col"><h3>{t('Subtitles')}</h3><ChoiceList items={text} />
        {onMore && <button className="tracks-more" onClick={onMore}><Icon name="add" size="1.2em" />{t('More subtitles…')}</button>}
      </div>
    </div>
  )
}

const LANG_NAMES: Record<string, string> = { fr: 'French', en: 'English' }
const langName = (code: string) => (LANG_NAMES[code] ? t(LANG_NAMES[code]) : null)

/** "More subtitles": search the subtitle sites for this very file, download one, re-time one on the sound (Bazarr),
 *  delete one (admin). The player reloads on the new subtitle by itself. */
function SubtitlesBody({ itemId, current, currentLang, onChanged }: {
  itemId: string; current: number | null; currentLang: string | null
  onChanged: (change: { added?: number; synced?: number; deleted?: number }) => Promise<void>
}) {
  // The language of the subtitles on screen, else the profile's subtitle language.
  const [lang, setLang] = useState<'fr' | 'en'>(() =>
    currentLang === 'en' || currentLang === 'fr' ? currentLang : session.me?.prefs.voSubtitles === 'en' ? 'en' : 'fr')
  const [data, setData] = useState<SubtitleSearch | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)       // result id, or "sync-<index>" / "del-<index>"
  const [note, setNote] = useState<string | null>(null)
  useEffect(() => {
    let alive = true
    setData(null); setError(null)
    Api.subtitles.search(itemId, lang).then(d => alive && setData(d)).catch(e => alive && setError(friendly(e)))
    return () => { alive = false }
  }, [itemId, lang])
  const run = (key: string, job: () => Promise<void>) => {
    setBusy(key); setError(null); setNote(null)
    job().catch(e => setError(friendly(e))).finally(() => setBusy(null))
  }
  const download = (id: string) => run(id, async () => {
    const r = await Api.subtitles.download(itemId, id)
    if (r.index != null) await onChanged({ added: r.index })
    else setNote(r.message ? t(r.message) : t('Downloaded'))
  })
  const mine = data?.existing.filter(e => e.canSync || e.canDelete) ?? []
  return (
    <div className="psubs">
      <h3>{t('More subtitles')}</h3>
      <div className="chips psubs-langs">
        {(['fr', 'en'] as const).map(l => <Chip key={l} on={lang === l} onClick={() => busy || setLang(l)}>{langName(l)}</Chip>)}
      </div>
      {data?.file && <div className="psubs-file" title={data.file}>{t('For the file: {f}', { f: data.file })}</div>}
      {mine.length > 0 && (
        <div className="psubs-mine">
          {mine.map(e => (
            <div key={e.index} className="psubs-mine-row">
              <span className="psubs-mine-name">{e.index === current && <Icon name="check" size="1.1em" />}
                {langName(e.language ?? '') ?? e.title ?? t('Subtitles')}{e.title && /(malentendants|sdh)/i.test(e.title) ? ` · ${t('hearing impaired')}` : ''}</span>
              {e.canSync && <button className="psubs-act" disabled={!!busy} title={t('Out of sync? Re-time it on the voices automatically (about 1 min)')}
                onClick={() => run(`sync-${e.index}`, async () => { await Api.subtitles.sync(itemId, e.index); await onChanged({ synced: e.index }) })}>
                <Icon name="sync" size="1.1em" />{busy === `sync-${e.index}` ? t('Re-timing… (about 1 min)') : t('Re-time on the voices')}</button>}
              {e.canDelete && <button className="psubs-act danger" disabled={!!busy}
                onClick={() => confirm(t('Delete this subtitle file?')) && run(`del-${e.index}`, async () => {
                  await Api.subtitles.remove(itemId, e.index); await onChanged({ deleted: e.index }) })}>
                <Icon name="delete" size="1.1em" />{busy === `del-${e.index}` ? t('Deleting…') : t('Delete')}</button>}
            </div>
          ))}
        </div>
      )}
      {data?.notice && <p className="psubs-warn">{data.notice}</p>}
      {error && <p className="psubs-error">{error}</p>}
      {note && <p className="psubs-note">{note}</p>}
      {!data && !error && <p className="psubs-wait"><span className="psubs-spin" />
        {t('Searching the subtitle sites… (up to 20 s)')}</p>}
      {data && !data.results.length && <p className="psubs-wait">{t('Nothing found in {lang} for this file.', { lang: (langName(lang) ?? lang).toLowerCase() })}</p>}
      {data && data.results.length > 0 && (
        <div className="psubs-list">
          {data.results.map(r => (
            <button key={r.id} className={`psubs-item ${busy === r.id ? 'busy' : ''}`} disabled={!!busy} onClick={() => download(r.id)}>
              <span className="psubs-name">{busy === r.id ? (data?.engine === 'bazarr' ? t('Downloading and re-timing on the voices…') : t('Downloading…')) : r.name}</span>
              <span className="psubs-tags">
                {r.matchText && <span className={`psubs-tag ${r.match === 'exact' ? 'good' : 'ok'}`}>{r.matchText}</span>}
                {r.machine && <span className="psubs-tag warn">{t('Machine translation')}</span>}
                {r.fpsWarning && <span className="psubs-tag warn" title={r.fpsWarning}>{t('Other frame rate')}</span>}
                {r.forced && <span className="psubs-tag">{t('Forced')}</span>}
                {r.hearingImpaired && <span className="psubs-tag">{t('Hearing impaired')}</span>}
                <span className="psubs-meta">{r.provider}{r.score != null ? ` · ${r.score} %` : ''}
                  {r.downloads ? ' · ' + t('{n} downloads', { n: r.downloads.toLocaleString(locale()) }) : ''}</span>
              </span>
            </button>
          ))}
        </div>
      )}
      <p className="psubs-foot">{data?.engine === 'bazarr'
        ? t('Searched on the subtitle sites Bazarr uses, the best fit for this file at the top. Each downloaded subtitle is re-timed on the voices by itself.')
        : t('Searched on OpenSubtitles (20 downloads a day for the whole server). The best fit for this file at the top.')}</p>
    </div>
  )
}

/** "Playback speed": five stops on a line. */
function SpeedBody({ speed, onPick }: { speed: number; onPick: (s: number) => void }) {
  return (
    <div className="speed">
      <h3>{t('Playback speed')}</h3>
      <div className="speed-line">
        {SPEEDS.map(s => (
          <button key={s} className={`speed-stop ${s === speed ? 'on' : ''}`} onClick={() => onPick(s)}>
            <span className="speed-dot" /><span className="speed-label">{speedLabel(s)}</span>
          </button>
        ))}
      </div>
    </div>
  )
}

/** The series' episodes, season by season; the one playing is marked. */
function EpisodesBody({ seriesId, seasons, current, onPlay }: {
  seriesId: string; seasons: { number: number; name: string }[]; current: Item; onPlay: (ep: Episode) => void
}) {
  const [season, setSeason] = useState(current.ParentIndexNumber ?? seasons[0]?.number ?? 1)
  const [eps, setEps] = useState<Episode[] | null>(null)
  const list = useRef<HTMLDivElement>(null)
  useEffect(() => {
    let alive = true          // a quick season change: only the last season's episodes
    setEps(null)
    Api.episodes(seriesId, season).then(e => alive && setEps(e)).catch(() => alive && setEps([]))
    return () => { alive = false }
  }, [seriesId, season])
  useEffect(() => { list.current?.querySelector('.pep.now')?.scrollIntoView({ block: 'center' }) }, [eps])
  return (
    <div className="peps">
      <div className="peps-head">
        <h3>{t('Episodes')}</h3>
        {seasons.length > 1 && (
          <div className="peps-seasons">
            {seasons.map(s => <button key={s.number} className={`peps-season ${s.number === season ? 'on' : ''}`} onClick={() => setSeason(s.number)}>
              {s.name}</button>)}
          </div>
        )}
      </div>
      <div className="peps-list" ref={list}>
        {!eps && <p className="muted">{t('Loading…')}</p>}
        {eps?.map(ep => {
          const now = ep.jellyfinId === current.Id
          const pct = resumePct(ep)
          return (
            <button key={ep.jellyfinId} className={`pep ${now ? 'now' : ''}`} disabled={!ep.available || now} onClick={() => onPlay(ep)}>
              <span className="pep-num">{ep.episode}</span>
              <span className="pep-thumb">
                {ep.thumb && <img src={image(ep.thumb)} alt="" loading="lazy" />}
                {(pct > 0 || ep.played) && <Progress className="pep-progress" value={ep.played ? 1 : pct} />}
              </span>
              <span className="pep-text">
                <span className="pep-title">{ep.title}{now && <span className="pep-now">{t('Playing')}</span>}</span>
                {ep.overview && <span className="pep-ov">{ep.overview}</span>}
              </span>
              <span className="pep-dur">{ep.runtimeTicks ? `${Math.round(ep.runtimeTicks / 600_000_000)} min` : ''}</span>
            </button>
          )
        })}
      </div>
    </div>
  )
}

/** A computer's icon with its pop-up above it: opens on hover or click, closes when the mouse leaves. */
function Pop({ id, open, setOpen, icon, title, children, wide }: {
  id: string; open: string | null; setOpen: (v: string | null) => void; icon: ReactNode; title: string; children: ReactNode; wide?: boolean
}) {
  const t = useRef<ReturnType<typeof setTimeout>>()
  const isOpen = open === id
  return (
    <div className="pop-wrap" onMouseEnter={() => { clearTimeout(t.current); setOpen(id) }}
      onMouseLeave={() => { t.current = setTimeout(() => setOpen(null), 280) }}>
      <button className={`icon-btn pc-icon ${isOpen ? 'on' : ''}`} aria-label={title} title={isOpen ? undefined : title}
        onClick={() => setOpen(isOpen ? null : id)}>{icon}</button>
      {isOpen && <div className={`pop ${wide ? 'wide' : ''}`} onClick={e => e.stopPropagation()}>{children}</div>}
    </div>
  )
}

/** Phones: labelled buttons under the bar. */
function TouchAction({ icon, label, onClick }: { icon: IconName; label: string; onClick: () => void }) {
  return <button className="pt-action" onClick={onClick}><Icon name={icon} size={24} /><span>{label}</span></button>
}

/** "Report a problem": what is wrong, an optional word, sent to the admin page (and Seerr). */
const issueChoices = (): [string, string, string][] => [
  ['video', t('Picture'), t('Blurry, choppy, frozen, wrong format…')],
  ['audio', t('Sound'), t('Out of sync, missing, too quiet, wrong language…')],
  ['subtitles', t('Subtitles'), t('Missing, out of sync, wrong language…')],
  ['other', t('Other problem'), t('Wrong episode, cut, something else…')],
]

function ReportBody({ onSend }: { onSend: (kind: string, message: string) => Promise<void> }) {
  const [kind, setKind] = useState<string | null>(null)
  const [message, setMessage] = useState('')
  const [state, setState] = useState<'idle' | 'sending' | 'sent' | string>('idle')
  if (state === 'sent') return <div className="report"><h3>{t('Thank you!')}</h3><p className="report-done">{t('Reported, the administrator will have a look.')}</p></div>
  return (
    <div className="report">
      <h3>{t('Report a problem')}</h3>
      <div className="report-choices">
        {issueChoices().map(([k, label, hint]) => (
          <button key={k} className={`report-choice ${kind === k ? 'on' : ''}`} onClick={() => setKind(k)}>
            <span className="plist-check">{kind === k && <Icon name="check" size="1.2em" />}</span>
            <span><b>{label}</b><small>{hint}</small></span>
          </button>
        ))}
      </div>
      <textarea className="report-text" placeholder={t('Details (optional)')} value={message} maxLength={500}
        onChange={e => setMessage(e.target.value)} onKeyDown={e => e.stopPropagation()} />
      <div className="report-actions">
        <button className="btn btn-primary" disabled={!kind || state === 'sending'}
          onClick={() => { setState('sending'); onSend(kind!, message).then(() => setState('sent')).catch(e => setState(friendly(e))) }}>
          <span>{state === 'sending' ? t('Sending…') : t('Send')}</span></button>
        {state !== 'idle' && state !== 'sending' && <span className="error">{state}</span>}
      </div>
    </div>
  )
}

const SUB_SIZE: Record<string, string> = { small: 'clamp(14px, 3.2vh, 34px)', normal: 'clamp(17px, 4.2vh, 46px)', large: 'clamp(20px, 5.6vh, 62px)' }

export function PlayerPage({ itemId, params }: { itemId: string; params: URLSearchParams }) {
  const touch = useMedia('(pointer: coarse)')
  const video = useRef<HTMLVideoElement>(null)
  const hls = useRef<Hls | null>(null)
  const [info, setInfo] = useState<Info | null>(null)
  const [audio, setAudio] = useState<number | undefined>()
  const [sub, setSub] = useState<number | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [pos, setPos] = useState(0)
  const [dur, setDur] = useState(0)
  const [buffered, setBuffered] = useState(0)
  const [paused, setPaused] = useState(false)
  const [waiting, setWaiting] = useState(true)
  const [controls, setControls] = useState(true)
  const [sheet, setSheet] = useState<null | 'tracks' | 'episodes' | 'speed' | 'report' | 'subs'>(null)   // full-screen panels
  const [pop, setPop] = useState<string | null>(null)                                 // computers: pop-ups
  const [volume, setVolume] = useState(() => Math.min(1, Math.max(0, Number(store.get('couchside.volume') ?? 1))))
  const [muted, setMuted] = useState(() => store.get('couchside.muted') === '1')
  const [speed, setSpeed] = useState(1)
  const [full, setFull] = useState(!!document.fullscreenElement)
  const [flash, setFlash] = useState<{ n: number; icon: 'play' | 'pause' | 'back' | 'fwd' | 'volume' } | null>(null)
  const [segments, setSegments] = useState<Segment[]>([])
  const [item, setItem] = useState<Item | null>(null)
  const [next, setNext] = useState<Item | null>(null)
  const [seasons, setSeasons] = useState<{ number: number; name: string }[]>([])
  const [ended, setEnded] = useState(false)
  const [creditsDismissed, setCreditsDismissed] = useState(false)
  const [scrubbing, setScrubbing] = useState(false)
  const playSession = useRef<string | undefined>()
  const hideTimer = useRef<ReturnType<typeof setTimeout>>()
  const lastTap = useRef<{ t: number; side: number }>({ t: 0, side: 0 })
  const tapTimer = useRef<ReturnType<typeof setTimeout>>()

  const audioPref = params.get('a'), subPref = params.get('s'), onlyIfMissing = params.get('m') !== '0'
  const start = Number(params.get('t') ?? 0)
  const title = params.get('title')
  const titleKey = params.get('k')
  const src = info?.MediaSources[0]

  // Until the video has really started, report the resume point we were asked to start from: leaving early
  // (slow start, error) used to report 0 ms and Jellyfin then wiped the resume point.
  const started = useRef(false)
  // Last known position: when the player closes, React has already detached the <video> before the "stopped"
  // report runs, so reading it there gave 0 — and Jellyfin then wiped the resume point.
  const lastSec = useRef(start / 1000 / TICKS)
  // While a new stream loads (audio / burned-in subtitles changed), the <video> sits at 0 until it reaches the position
  // asked for: that position is the real one meanwhile (reporting 0 wiped the resume point, → jumped to 0:10).
  const reloadingAt = useRef<number | null>(null)
  // The source being played, set by load(): the first "Playing" report runs before React has re-rendered.
  const srcRef = useRef<Source | undefined>()
  const speedRef = useRef(1)
  // A text subtitle asked for even with none shown: only then does Jellyfin put the subtitle tracks inside the stream
  // (all of them), so turning them on later is instant. Never a picture subtitle (it would be burned in).
  const textCarrier = useRef(-1)
  // Jellyfin applies AudioStreamIndex / SubtitleStreamIndex only when the request names the media source: without it,
  // it took the tracks remembered from the last playback (Saving Private Ryan kept its English picture subtitles
  // burned in whatever was chosen).
  const sourceId = useRef<string | undefined>()
  const position = () => {
    const v = video.current
    if (!v) return lastSec.current
    if (reloadingAt.current != null) {
      if (v.currentTime < reloadingAt.current - 1.5) return reloadingAt.current
      reloadingAt.current = null
    }
    return v.currentTime
  }
  const report = useCallback((kind: 'Playing' | 'Playing/Progress' | 'Playing/Stopped', keepalive = false) => {
    const source = srcRef.current ?? src
    if (!source) return
    if (video.current) lastSec.current = position()
    const ticks = started.current ? Math.round(lastSec.current * 1000 * TICKS) : start
    const body = JSON.stringify({ ItemId: itemId, MediaSourceId: source.Id, PlaySessionId: playSession.current, CanSeek: true,
      PositionTicks: ticks, IsPaused: !started.current || (video.current?.paused ?? false), PlayMethod: 'Transcode',
      AudioStreamIndex: audio, SubtitleStreamIndex: sub ?? -1, PlaybackRate: speed })
    const sent = fetch(session.jellyfin + '/Sessions/' + kind, { method: 'POST', body, keepalive,
      headers: { Authorization: currentHeader(), 'Content-Type': 'application/json' } }).catch(() => undefined)
    if (kind === 'Playing/Stopped') lastStop = sent
    if (started.current) keepInUrl(ticks, source.MediaStreams)
  }, [src, itemId, audio, sub, start, speed])   // eslint-disable-line react-hooks/exhaustive-deps

  // A reload (F5, Ctrl+F5, the phone dropping the tab) starts the page again from its URL: keep the position and the
  // chosen tracks in it. It used to start again where the film had been opened and report that position, which
  // overwrote the real progress after a reload.
  const keepInUrl = (ticks: number, streams: Stream[]) => {
    const [path, query = ''] = location.hash.slice(1).split('?')
    if (path !== `/watch/${itemId}`) return          // already left the player (the "stopped" report on the way out)
    const p = new URLSearchParams(query)
    p.set('t', String(Math.max(0, ticks)))
    const a = streams.find(x => x.Index === audio)?.Language
    if (a) p.set('a', a)
    const s = sub != null ? streams.find(x => x.Index === sub)?.Language : null
    if (sub == null) p.delete('s')
    else if (s) { p.set('s', s); p.set('m', '0') }
    const url = '#' + path + '?' + p
    if (url !== location.hash) {
      try { history.replaceState(history.state, '', url) } catch { /* Safari: too many calls */ }
    }
  }
  const reportRef = useRef(report)
  reportRef.current = report

  // The player is still open (cleared on leaving), and which load() is the latest: an older one that answers late (two
  // track changes in a row, a slow start) must not replace the newer stream, nor start one after the player closed —
  // that left a phantom "Playing" session in Jellyfin with no "stopped" ever sent.
  const mounted = useRef(true)
  const loadGen = useRef(0)
  // Load (or reload after an audio / burned-subtitle change) at a given position.
  const load = useCallback(async (audioIndex: number | undefined, subIndex: number | null, atMs: number) => {
    const gen = ++loadGen.current
    const stale = () => gen !== loadGen.current || !mounted.current
    setError(null)
    setWaiting(true)
    try {
      const ask = (profile: typeof PROFILE) => jf<Info>(`/Items/${itemId}/PlaybackInfo`, { method: 'POST', body: JSON.stringify({
        UserId: session.current!.userId, DeviceProfile: profile, MaxStreamingBitrate: MAX_BITRATE, StartTimeTicks: Math.round(atMs * TICKS),
        MediaSourceId: sourceId.current, AudioStreamIndex: audioIndex, SubtitleStreamIndex: subIndex ?? textCarrier.current,
        EnableDirectPlay: false, EnableDirectStream: false,
        EnableTranscoding: true, AllowVideoStreamCopy: true, AllowAudioStreamCopy: true, AutoOpenLiveStream: true }) })
      let pi = await ask(FULL ?? PROFILE)
      const first = pi.MediaSources[0]?.TranscodingUrl
      if (FULL && first && !(await keepsPicture(session.jellyfin + first).catch(() => false))) pi = await ask(PROFILE)
      const s = pi.MediaSources[0]
      if (!s?.TranscodingUrl) throw new Error(t('The server cannot play this video'))
      const HlsCtor = await loadHls()
      const v = video.current
      if (stale() || !v) return
      playSession.current = pi.PlaySessionId
      srcRef.current = s
      setInfo(pi)
      if (started.current) reloadingAt.current = atMs / 1000
      hls.current?.destroy()
      hls.current = null
      const url = session.jellyfin + s.TranscodingUrl
      if (HlsCtor.isSupported()) {
        // Jellyfin's HLS playlist covers the whole runtime: start where we left off.
        const h = new HlsCtor({ xhrSetup: x => x.setRequestHeader('Authorization', currentHeader()), maxBufferLength: 60, startPosition: atMs / 1000,
          ...(/[?&]SegmentContainer=mp4/i.test(url) ? { fLoader: fmp4Subtitles(HlsCtor.DefaultConfig.loader) as unknown as HlsConfig['fLoader'] } : {}) })
        hls.current = h
        h.loadSource(url)
        h.attachMedia(v)
        h.on(HlsCtor.Events.ERROR, (_, data) => { if (data.fatal) setError(t('Cannot play ({details})', { details: data.details })) })
        h.on(HlsCtor.Events.SUBTITLE_TRACKS_UPDATED, () => setSubTracks(x => x + 1))
        liftHlsCues(h, v, HlsCtor.Events)
      } else if (v.canPlayType('application/vnd.apple.mpegurl')) {
        // iPhones: Safari's own HLS (no custom headers, so the token rides in the URL).
        v.src = /[?&](api_key|ApiKey)=/.test(url) ? url : `${url}&api_key=${session.current!.token}`
        v.addEventListener('loadedmetadata', () => { v.currentTime = atMs / 1000 }, { once: true })
      } else {
        throw new Error(t('This browser cannot play the video'))
      }
      // A new stream starts at 1x: the chosen speed again once it plays.
      v.playbackRate = speedRef.current
      v.addEventListener('playing', () => { v.playbackRate = speedRef.current }, { once: true })
      v.play().catch(() => setPaused(true))
    } catch (e) { if (!stale()) setError(friendly(e)) }
  }, [itemId])   // eslint-disable-line react-hooks/exhaustive-deps

  // First load: pick audio/subtitles from the profile's language (same rules as the TV app).
  useEffect(() => {
    let alive = true
    ;(async () => {
      try {
        await profileReady
        const s = (await probe(itemId)).MediaSources[0]
        sourceId.current = s.Id
        textCarrier.current = firstTextSub(s.MediaStreams)
        const audios = s.MediaStreams.filter(x => x.Type === 'Audio')
        const want = lang2(audioPref)
        // No wanted language (null) must not match the tracks without a language tag (lang2 gives null for both): an
        // untagged audio track won over the file's default one, and an untagged subtitle was shown when none was wanted.
        const a = (want ? audios.find(x => lang2(x.Language) === want && x.IsDefault) ?? audios.find(x => lang2(x.Language) === want) : undefined)?.Index
          ?? s.DefaultAudioStreamIndex
        const hasAudio = audios.some(x => lang2(x.Language) === want)
        const subLang = subPref && (!onlyIfMissing || !hasAudio) ? lang2(subPref) : null
        const subs = subLang ? s.MediaStreams.filter(x => x.Type === 'Subtitle' && lang2(x.Language) === subLang) : []
        const sIdx = (subs.find(x => !x.IsForced) ?? subs[0])?.Index ?? null
        if (!alive) return
        setAudio(a)
        setSub(sIdx)
        await load(a, sIdx, start / TICKS)
        if (!alive || !srcRef.current) return      // left during the start: no "Playing" after the "stopped"
        reportRef.current('Playing')
        const it = await jf<Item>(`/Items/${itemId}?userId=${session.current!.userId}&fields=Trickplay,Overview`)
        if (!alive) return
        setItem(it)
        jf<{ Items: Segment[] }>(`/MediaSegments/${itemId}?includeSegmentTypes=Intro&includeSegmentTypes=Outro&includeSegmentTypes=Recap`)
          .then(r => alive && setSegments(r.Items)).catch(() => undefined)
        if (it.SeriesId) {
          const uid = session.current!.userId
          jf<{ Items: Item[] }>(`/Shows/${it.SeriesId}/Seasons?userId=${uid}`).then(r => alive && setSeasons(
            r.Items.filter(x => (x.IndexNumber ?? 0) > 0).map(x => ({ number: x.IndexNumber!, name: x.Name ?? t('Season {n}', { n: x.IndexNumber }) })))).catch(() => undefined)
          const eps = await jf<{ Items: Item[] }>(`/Shows/${it.SeriesId}/Episodes?userId=${uid}&startItemId=${itemId}&limit=2&fields=Overview`)
          const n = eps.Items[1]
          if (alive && n && n.LocationType !== 'Virtual') setNext(n)
        }
      } catch (e) { if (alive) setError(friendly(e)) }
    })()
    return () => { alive = false }
  }, [itemId])   // eslint-disable-line react-hooks/exhaustive-deps

  // External (text) subtitles: fetched with the auth header, attached as a <track>.
  useEffect(() => {
    const v = video.current
    if (!v || !src) return
    v.querySelectorAll('track').forEach(t => t.remove())
    const stream = src.MediaStreams.find(x => x.Index === sub)
    if (!stream?.DeliveryUrl || stream.DeliveryMethod !== 'External') return
    let url: string | null = null
    let track: HTMLTrackElement | null = null
    let cancelled = false        // another choice came before this file: it must not show too
    fetch(session.jellyfin + stream.DeliveryUrl, { headers: { Authorization: currentHeader() } }).then(r => r.text()).then(text => {
      if (cancelled) return
      url = URL.createObjectURL(new Blob([text], { type: 'text/vtt' }))
      const t = track = document.createElement('track')
      t.kind = 'subtitles'; t.src = url; t.srclang = lang2(stream.Language) ?? 'und'; t.default = true; t.id = 'couchside-ext'
      liftCues(t)
      v.appendChild(t)
      t.track.mode = 'showing'
    }).catch(() => undefined)
    return () => { cancelled = true; track?.remove(); if (url) URL.revokeObjectURL(url) }
  }, [src, sub])

  // Subtitles inside the stream: hls.js shows the chosen one (it would pick Jellyfin's "default" one by itself);
  // iPhones' own player has them as text tracks, in the same order.
  const [subTracks, setSubTracks] = useState(0)
  useEffect(() => {
    const v = video.current
    if (!v || !src) return
    const stream = src.MediaStreams.find(x => x.Index === sub)
    const wanted = stream?.DeliveryMethod === 'Hls' ? stream : null
    const h = hls.current
    if (h) {
      const i = wanted ? h.subtitleTracks.findIndex(t => new RegExp(`/subtitles/${wanted.Index}/subtitles\\.m3u8`, 'i').test(t.url)) : -1
      if (h.subtitleTrack !== i) h.subtitleTrack = i
      h.subtitleDisplay = i >= 0
      return
    }
    const order = wanted ? src.MediaStreams.filter(x => x.Type === 'Subtitle' && x.DeliveryMethod === 'Hls').indexOf(wanted) : -1
    const tracks = Array.from(v.textTracks).filter(t => (t.kind === 'subtitles' || t.kind === 'captions') && !t.id.startsWith('couchside-'))
    const lift = (e: Event) => { for (const c of Array.from((e.target as TextTrack).activeCues ?? [])) liftCue(c) }
    tracks.forEach((t, n) => {
      t.mode = n === order ? 'showing' : 'disabled'
      t.removeEventListener('cuechange', lift); if (n === order) t.addEventListener('cuechange', lift)
    })
    const added = () => setSubTracks(x => x + 1)
    v.textTracks.addEventListener('addtrack', added)
    return () => { v.textTracks.removeEventListener('addtrack', added); tracks.forEach(t => t.removeEventListener('cuechange', lift)) }
  }, [src, sub, subTracks])

  // Volume / speed follow the state (volume and mute are remembered across videos, speed is per video).
  useEffect(() => {
    const v = video.current
    if (!v) return
    v.volume = volume; v.muted = muted
    store.set('couchside.volume', String(volume)); store.set('couchside.muted', muted ? '1' : '0')
  }, [volume, muted])
  useEffect(() => { speedRef.current = speed; if (video.current) video.current.playbackRate = speed }, [speed])

  // Position, progress reports, cleanup.
  useEffect(() => {
    const t = setInterval(() => {
      const v = video.current
      if (!v) return
      lastSec.current = position()
      setPos(lastSec.current * 1000)
      if (v.buffered.length) setBuffered(v.buffered.end(v.buffered.length - 1) * 1000)
    }, 250)
    const r = setInterval(() => reportRef.current('Playing/Progress'), 10000)
    return () => { clearInterval(t); clearInterval(r) }
  }, [])
  // Leaving the player (unmount only): one "stopped" report, then free the stream. Closing the tab / the app too.
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false; reportRef.current('Playing/Stopped', true); hls.current?.destroy(); Api.refresh().catch(() => undefined) }
  }, [])
  useEffect(() => {
    const f = () => reportRef.current('Playing/Stopped', true)
    window.addEventListener('pagehide', f)
    return () => window.removeEventListener('pagehide', f)
  }, [])
  useEffect(() => {
    const f = () => setFull(!!document.fullscreenElement)
    document.addEventListener('fullscreenchange', f)
    return () => document.removeEventListener('fullscreenchange', f)
  }, [])

  // Controls: shown on any activity, hidden after 3 s of playback (they stay while paused or a panel is open).
  // Paused and left alone for a few seconds: the "You're watching" screen replaces them.
  const [idlePause, setIdlePause] = useState(false)
  const [activity, setActivity] = useState(0)
  const busy = !!sheet || !!pop || scrubbing
  const wake = useCallback(() => {
    setControls(true)
    setIdlePause(false)
    setActivity(a => a + 1)
  }, [])
  useEffect(() => {
    clearTimeout(hideTimer.current)
    if (paused || busy || !controls) return
    hideTimer.current = setTimeout(() => setControls(false), 3000)
    return () => clearTimeout(hideTimer.current)
  }, [paused, busy, controls, activity])
  useEffect(() => {
    if (!paused || ended || busy || !info || scrubbing) { setIdlePause(false); return }
    const t = setTimeout(() => setIdlePause(true), 10000)   // after ~10 s of pause
    return () => clearTimeout(t)
  }, [paused, ended, busy, info, activity, scrubbing])

  const posTicks = pos * TICKS
  const skippable = segments.find(s => (s.Type === 'Intro' || s.Type === 'Recap') && posTicks >= s.StartTicks && posTicks < s.EndTicks - 10_000_000)
  const outro = segments.find(s => s.Type === 'Outro' && s.StartTicks > 0)
  // The credits: Intro Skipper's "Outro" segment, else the last 25 s. Same rule as the TV.
  const inCredits = dur > 0 && ((outro && posTicks >= outro.StartTicks) || (!outro && dur - pos < 25000))
  // The next episode never starts by itself (someone may have fallen asleep): at the end the button waits.
  const postPlay = !!next && ((inCredits && !creditsDismissed) || ended)

  const seek = (ms: number) => {
    const v = video.current
    if (!v) return
    v.currentTime = Math.min(Math.max(0, ms / 1000), (dur || Infinity) / 1000 - 1)
    setPos(v.currentTime * 1000)
  }
  const bump = (icon: 'play' | 'pause' | 'back' | 'fwd' | 'volume') => setFlash(f => ({ n: (f?.n ?? 0) + 1, icon }))
  const toggle = () => {
    const v = video.current
    if (!v) return
    if (v.paused) { v.play(); bump('play') } else { v.pause(); bump('pause') }
  }
  const jump = (deltaMs: number) => { seek(pos + deltaMs); bump(deltaMs < 0 ? 'back' : 'fwd') }
  const toggleFull = () => document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen?.()
  // Another episode replaces this one in the history (Back leaves the player).
  const playEpisode = (id: string, startTicks = 0) => {
    const p = new URLSearchParams(params)
    p.delete('t')
    if (startTicks > 0) p.set('t', String(startTicks))
    replace(`/watch/${id}?${p}`)
  }
  const playNext = () => { if (next) playEpisode(next.Id) }
  const exit = () => { leaveImmersive(); goBack() }

  useEffect(() => {
    if (!flash) return
    const t = setTimeout(() => setFlash(null), 650)
    return () => clearTimeout(t)
  }, [flash])

  // "Skip automatically" (Settings): the button shows for a second and a half, then the intro / recap is skipped.
  // Once per segment: going back into it on purpose lets it play.
  const autoSkipped = useRef(new Set<number>())
  const autoSkip = !!session.me?.prefs?.skipIntro
  useEffect(() => {
    if (!autoSkip || !skippable || paused || autoSkipped.current.has(skippable.StartTicks)) return
    const seg = skippable
    const id = setTimeout(() => { autoSkipped.current.add(seg.StartTicks); seek(seg.EndTicks / TICKS) }, 1500)
    return () => clearTimeout(id)
  }, [autoSkip, skippable?.StartTicks, paused])   // eslint-disable-line react-hooks/exhaustive-deps

  const held = !!sheet || !!pop        // a panel is open over the player: nothing goes on by itself
  // "Continue with…": at the end of a movie or of a show's last episode, the next movie of its collection or a title
  // like it that is on the server — shown, never started by itself. Asked for during the credits.
  const [afterPick, setAfterPick] = useState<AfterPick | null>(null)
  const nearEnd = inCredits || ended || (dur > 0 && dur - pos < 120000)
  useEffect(() => {
    if (!nearEnd || next || afterPick || !titleKey) return
    Api.after(titleKey).then(setAfterPick).catch(() => setAfterPick({ card: null }))
  }, [nearEnd, next, titleKey])   // eslint-disable-line react-hooks/exhaustive-deps
  const showAfter = !next && !!afterPick?.card && (ended || (!!outro && posTicks >= outro.StartTicks))
  // The end with nothing to suggest (no next episode, no "Continue with…"): back to where we came from.
  useEffect(() => {
    if (!ended || held || next || (afterPick === null && titleKey) || afterPick?.card) return
    const t = setTimeout(exit, 2500)
    return () => clearTimeout(t)
  }, [ended, next, held, afterPick])   // eslint-disable-line react-hooks/exhaustive-deps

  const setVol = (v: number) => { setVolume(Math.min(1, Math.max(0, v))); if (v > 0) setMuted(false) }

  // Keyboard (computers): Space/K pause, ←/→ 10 s, ↑/↓ volume, F full screen, M mute, S skip intro, N next episode,
  // Escape closes a panel / leaves.
  useEffect(() => {
    const f = (e: KeyboardEvent) => {
      if (!video.current || e.ctrlKey || e.metaKey || e.altKey) return
      wake()
      const k = e.key.toLowerCase()
      if (e.key === ' ' || k === 'k') { e.preventDefault(); toggle() }
      else if (e.key === 'ArrowRight') { e.preventDefault(); jump(10000) }
      else if (e.key === 'ArrowLeft') { e.preventDefault(); jump(-10000) }
      else if (e.key === 'ArrowUp') { e.preventDefault(); setVol((muted ? 0 : volume) + 0.1); bump('volume') }
      else if (e.key === 'ArrowDown') { e.preventDefault(); setVol((muted ? 0 : volume) - 0.1); bump('volume') }
      else if (k === 'f') toggleFull()
      else if (k === 'm') setMuted(m => !m)
      else if (k === 's' && skippable) seek(skippable.EndTicks / TICKS)
      else if (k === 'n' && next) playNext()
      else if (e.key === 'Escape') { if (sheet || pop) { setSheet(null); setPop(null) } else if (!document.fullscreenElement) exit() }
    }
    window.addEventListener('keydown', f)
    return () => window.removeEventListener('keydown', f)
  })

  // Surface: mouse click = pause/play (double click = full screen); touch: tap shows/hides the controls,
  // double tap on the left/right third = −/+10 s.
  const onSurface = (e: RPointerEvent<HTMLDivElement>) => {
    if (pop) { setPop(null); return }
    if (e.pointerType === 'mouse') { toggle(); wake(); return }
    const w = e.currentTarget.clientWidth
    const side = e.clientX < w / 3 ? -1 : e.clientX > (2 * w) / 3 ? 1 : 0
    const now = Date.now()
    if (side !== 0 && now - lastTap.current.t < 320 && lastTap.current.side === side) {
      clearTimeout(tapTimer.current)
      jump(side * 10000)
      lastTap.current = { t: now, side }
      return
    }
    lastTap.current = { t: now, side }
    clearTimeout(tapTimer.current)
    tapTimer.current = setTimeout(() => { if (controls && !idlePause) setControls(false); else wake() }, side ? 260 : 0)
  }

  // ---- "Audio and subtitles" ----
  const audios = src?.MediaStreams.filter(x => x.Type === 'Audio') ?? []
  const subs = src?.MediaStreams.filter(x => x.Type === 'Subtitle') ?? []
  const audioChoices: Choice[] = audios.map(a => ({ label: audioLabel(a), selected: a.Index === audio,
    apply: () => { if (a.Index !== audio) { setAudio(a.Index); load(a.Index, sub, pos) } } }))
  const textChoices: Choice[] = [{ label: t('Off'), selected: sub == null, apply: () => {
    const was = subs.find(x => x.Index === sub)
    setSub(null)
    if (was && !live(was.DeliveryMethod)) load(audio, null, pos)   // burned-in subtitles need a new stream
  } }, ...subs.map(s => ({ label: textLabel(s), selected: s.Index === sub, apply: () => {
    if (s.Index === sub) return
    const was = subs.find(x => x.Index === sub)
    setSub(s.Index)
    if (!live(s.DeliveryMethod) || (was && !live(was.DeliveryMethod))) load(audio, s.Index, pos)
  } }))]

  // A subtitle file added / deleted renumbers the streams (external ones come first): ask again, keep the same audio
  // (its rank among the audio tracks) and the same subtitle (its file, or its rank among the embedded ones).
  const onSubsChanged = async (change: { added?: number; synced?: number; deleted?: number }) => {
    const at = position() * 1000
    if (change.synced != null) { await load(audio, sub, at); return }
    const oldAudio = audios.findIndex(a => a.Index === audio)
    const was = subs.find(x => x.Index === sub)
    const wasRank = was && !was.IsExternal ? subs.filter(x => !x.IsExternal).indexOf(was) : -1
    const source = (await probe(itemId)).MediaSources[0]
    const streams = source.MediaStreams
    const newAudios = streams.filter(x => x.Type === 'Audio')
    const newSubs = streams.filter(x => x.Type === 'Subtitle')
    const a = newAudios[oldAudio]?.Index ?? source.DefaultAudioStreamIndex
    let sIdx: number | null = null
    if (change.added != null) sIdx = change.added
    else if (was && change.deleted === sub) {   // the one on screen was deleted: another one in the same language
      sIdx = newSubs.find(x => !x.IsForced && x.Language === was.Language)?.Index ?? null
    } else if (was) {
      sIdx = (was.IsExternal ? newSubs.find(x => x.Path && x.Path === was.Path) : newSubs.filter(x => !x.IsExternal)[wasRank])?.Index ?? null
    }
    sourceId.current = source.Id
    textCarrier.current = firstTextSub(streams)
    setAudio(a); setSub(sIdx); setSheet(null)
    await load(a, sIdx, at)
  }
  const moreSubs = session.me?.canSubtitles ? () => { setPop(null); setSheet('subs') } : undefined

  const tp = item?.Trickplay && src ? Object.values(item.Trickplay[src.Id] ?? Object.values(item.Trickplay)[0] ?? {})
    .sort((x, y) => Math.abs(x.Width - 320) - Math.abs(y.Width - 320))[0] : undefined
  const heading = item?.SeriesName ?? item?.Name ?? title ?? ''
  const episodeCode = item?.SeriesName ? t('S{s}:E{e}', { s: item.ParentIndexNumber ?? 0, e: item.IndexNumber ?? 0 }) : null
  const shown = (controls || paused || busy) && !idlePause
  const pickEpisode = (ep: Episode) => {
    if (!ep.jellyfinId) return
    setSheet(null); setPop(null)
    playEpisode(ep.jellyfinId, resumePct(ep) && ep.runtimeTicks ? Math.round(ep.runtimeTicks * ep.playedPct) : 0)
  }
  const nextImg = next ? image(`/Items/${next.Id}/Images/Primary?fillHeight=270&quality=90`) : undefined
  const volIcon: IconName = muted || volume === 0 ? 'mute' : volume < 0.5 ? 'volumeLow' : 'volume'
  const skipLabel = skippable ? (skippable.Type === 'Recap' ? t('Skip recap') : t('Skip intro')) : null
  const sendReport = async (kind: string, message: string) => {
    await Api.report({ kind, key: titleKey, title: item?.SeriesName ? `${item.SeriesName} S${item.ParentIndexNumber}:E${item.IndexNumber}` : item?.Name ?? title,
      itemId, season: item?.ParentIndexNumber, episode: item?.IndexNumber, positionMs: Math.round(pos), message })
  }
  const prefs = session.me?.prefs
  const cueCss = `.player video::cue { font-size: ${SUB_SIZE[prefs?.subSize ?? 'normal'] ?? SUB_SIZE.normal};` +
    (prefs?.subBackground ? ' background: rgba(0,0,0,.75); text-shadow: none; }' : ' }')

  return (
    <div className={`player ${shown ? '' : 'idle'} ${touch ? 'touch' : 'mouse'}`} onPointerMove={e => { if (e.pointerType === 'mouse') wake() }}>
      <style>{cueCss}</style>
      <video ref={video} playsInline
        onPlay={() => setPaused(false)} onPause={() => setPaused(true)} onEnded={() => setEnded(true)}
        onWaiting={() => setWaiting(true)} onCanPlay={() => setWaiting(false)}
        onPlaying={() => { setWaiting(false); setEnded(false); if (!started.current) { started.current = true; reportRef.current('Playing/Progress') } }}
        onDurationChange={e => { const d = e.currentTarget.duration; if (Number.isFinite(d)) setDur(d * 1000) }} />
      <div className="surface" onPointerUp={onSurface} onDoubleClick={() => !touch && toggleFull()} />

      {(waiting || !info) && !error && (
        <div className="center-msg"><div className="spinner" />{!info && title && <div className="center-title">{title}</div>}</div>
      )}
      {flash && (
        <div key={flash.n} className="flash">
          {flash.icon === 'back' ? <Seek10 size={56} /> : flash.icon === 'fwd' ? <Seek10 forward size={56} />
            : flash.icon === 'volume' ? <div className="flash-vol"><Icon name={volIcon} size={40} /><span>{muted ? 0 : Math.round(volume * 100)} %</span></div>
            : <Icon name={flash.icon} size={64} />}
        </div>
      )}
      {error && <div className="center-msg"><div>{error}<br /><button className="btn btn-secondary" style={{ marginTop: 16 }} onClick={exit}>{t('Back')}</button></div></div>}

      <div className={`pc ${shown && !sheet ? 'on' : ''}`}>
        <div className="pc-top">
          <button className="icon-btn pc-back" onClick={exit} aria-label={t('Back')} title={t('Back')}><Icon name="back" size={touch ? 30 : 38} /></button>
          {touch ? <div className="pc-title"><b>{heading}</b>{episodeCode && <span> {episodeCode} “{item?.Name}”</span>}</div>
            : <span className="grow" />}
          {paused && <WallClock className="pc-clock" />}
          <button className="icon-btn pc-flag" onClick={() => { setPop(null); setSheet('report') }} aria-label={t('Report a problem')}
            title={t('Report a problem')}><Icon name="flag" size={touch ? 26 : 30} /></button>
        </div>
        {touch && (
          <div className="pc-center">
            <button className="icon-btn" aria-label={t('Back 10 s')} onClick={() => { jump(-10000); wake() }}><Seek10 size={50} /></button>
            <button className="icon-btn pc-big" aria-label={paused ? t('Play') : t('Pause')} onClick={() => { toggle(); wake() }}>
              <Icon name={paused ? 'play' : 'pause'} size={68} /></button>
            <button className="icon-btn" aria-label={t('Forward 10 s')} onClick={() => { jump(10000); wake() }}><Seek10 forward size={50} /></button>
          </div>
        )}
        <div className="pc-bottom">
          <div className="pc-barline">
            <SeekBar pos={pos} dur={dur} buffered={buffered} onSeek={ms => { seek(ms); wake() }} onScrub={setScrubbing}
              preview={ms => (tp && src ? <TrickThumb itemId={itemId} sourceId={src.Id} tp={tp} ms={ms} width={touch ? 168 : 256} /> : null)} />
            <span className="pc-remaining">{clock(dur - pos)}</span>
            {dur > 0 && <EndsAt leftMs={(dur - pos) / speed} />}
          </div>
          {touch ? (
            <div className="pt-actions">
              <TouchAction icon="speed" label={t('Speed ({s})', { s: speedLabel(speed) })} onClick={() => setSheet('speed')} />
              {item?.SeriesId && <TouchAction icon="episodes" label={t('Episodes')} onClick={() => setSheet('episodes')} />}
              <TouchAction icon="subtitles" label={t('Audio and subtitles')} onClick={() => setSheet('tracks')} />
              {next && <TouchAction icon="next" label={t('Next episode')} onClick={playNext} />}
            </div>
          ) : (
            /* Computers: playback on the left, what is playing in the middle, options on the right. */
            <div className="pc-buttons">
              <div className="pc-group">
                <button className="icon-btn pc-icon" onClick={toggle} aria-label={paused ? t('Play') : t('Pause')} title={paused ? t('Play (Space)') : t('Pause (Space)')}>
                  <Icon name={paused ? 'play' : 'pause'} size={40} /></button>
                <button className="icon-btn pc-icon" onClick={() => jump(-10000)} aria-label={t('Back 10 s')} title={t('Back 10 s (←)')}><Seek10 size={36} /></button>
                <button className="icon-btn pc-icon" onClick={() => jump(10000)} aria-label={t('Forward 10 s')} title={t('Forward 10 s (→)')}><Seek10 forward size={36} /></button>
                <Pop id="volume" open={pop} setOpen={setPop} title={t('Sound (M)')} icon={<Icon name={volIcon} size={34} />}>
                  <VolumeSlider value={muted ? 0 : volume} onChange={setVol} onMute={() => setMuted(m => !m)} muted={muted} />
                </Pop>
              </div>
              <div className="pc-now">
                <b>{heading}</b>
                {episodeCode && <span className="pc-now-code">{episodeCode.replace(':', ' ')}</span>}
                {item?.SeriesName && item.Name && <span className="pc-now-name">{item.Name}</span>}
              </div>
              <div className="pc-group">
                {next && (
                  <Pop id="next" open={pop} setOpen={setPop} title={t('Next episode (N)')} icon={<Icon name="next" size={36} />} wide>
                    <button className="pnext" onClick={playNext}>
                      <span className="pop-title">{t('Next episode')}</span>
                      <span className="pnext-body">
                        <span className="pnext-img">{nextImg && <img src={nextImg} alt="" />}<span className="pnext-play"><Icon name="play" size={34} /></span></span>
                        <span className="pnext-text">
                          <b>{next.IndexNumber}. {next.Name}</b>
                          {next.Overview && <span>{next.Overview}</span>}
                        </span>
                      </span>
                    </button>
                  </Pop>
                )}
                {item?.SeriesId && (
                  <Pop id="episodes" open={pop} setOpen={setPop} title={t('Episodes')} icon={<Icon name="episodes" size={32} />} wide>
                    <EpisodesBody seriesId={item.SeriesId} seasons={seasons} current={item} onPlay={pickEpisode} />
                  </Pop>
                )}
                <Pop id="tracks" open={pop} setOpen={setPop} title={t('Audio and subtitles')} icon={<Icon name="subtitles" size={32} />} wide>
                  <TracksBody audio={audioChoices} text={textChoices} onMore={moreSubs} />
                </Pop>
                <Pop id="speed" open={pop} setOpen={setPop} title={t('Playback speed')} icon={<Icon name="speed" size={32} />} wide>
                  <SpeedBody speed={speed} onPick={setSpeed} />
                </Pop>
                <button className="icon-btn pc-icon" onClick={toggleFull} aria-label={t('Full screen')} title={t('Full screen (F)')}>
                  <Icon name={full ? 'fullscreenExit' : 'fullscreen'} size={36} /></button>
              </div>
            </div>
          )}
        </div>
      </div>

      {/* Skip intro (also while the controls are hidden), bottom right, an outlined box. */}
      {skipLabel && !error && !sheet && (
        <button className={`skip ${shown ? 'raised' : ''}`} onClick={() => { seek(skippable!.EndTicks / TICKS); wake() }}>{skipLabel}</button>
      )}

      {/* Credits: watch them, or go to the next episode (never by itself). */}
      {postPlay && !error && !sheet && (
        <div className={`postplay ${shown ? 'raised' : ''}`}>
          {!ended && <button className="pp-credits" onClick={() => setCreditsDismissed(true)}>{t('Watch the credits')}</button>}
          <button className="pp-next" onClick={playNext}>
            <span className="pp-label"><Icon name="play" size={26} />{t('Next episode')}</span>
          </button>
        </div>
      )}

      {/* "Continue with…" (a movie's end, a show's finale). */}
      {showAfter && afterPick?.card && !error && !sheet && (
        <div className={`after ${shown ? 'raised' : ''}`}>
          <div className="after-art">{(afterPick.card.backdrop ?? afterPick.card.thumb ?? afterPick.card.poster)
            && <img src={image(afterPick.card.backdrop ?? afterPick.card.thumb ?? afterPick.card.poster)} alt="" />}</div>
          <div className="after-body">
            <div className="after-kicker">{afterPick.reason ?? t('Continue with')}</div>
            <div className="after-title">{afterPick.card.title}</div>
            <div className="after-buttons">
              <button className="pp-next" onClick={() => playCard(afterPick.card!, true)}><span className="pp-label"><Icon name="play" size={24} />{t('Play')}</span></button>
              <button className="pp-credits" onClick={exit}>{t('Back')}</button>
            </div>
          </div>
        </div>
      )}

      {/* Paused for a while: what you are watching. */}
      {idlePause && item && !sheet && (
        <div className="pw">
          <WallClock className="pw-clock" />
          <div className="pw-kicker">{t("You're watching")}</div>
          <TitleLogo className="pw-title" title={heading}
            logo={`/Items/${item.SeriesId ?? item.Id}/Images/Logo?maxWidth=640&maxHeight=260`} />
          {item.SeriesName ? (
            <>
              <div className="pw-ep">{t('Season {s}: Ep. {e}', { s: item.ParentIndexNumber ?? 0, e: item.IndexNumber ?? 0 })}</div>
              {item.Name && <div className="pw-name">{item.Name}</div>}
            </>
          ) : (
            <div className="pw-ep">{[item.ProductionYear, item.RunTimeTicks ? runtimeLabel(Math.round(item.RunTimeTicks / 600_000_000), true) : null]
              .filter(Boolean).join('  ·  ')}</div>
          )}
          {item.Overview && <p className="pw-overview">{item.Overview}</p>}
          <div className="pw-paused"><Icon name="pause" size={22} />{t('Paused')}</div>
        </div>
      )}

      {/* Phones: full-screen panels. */}
      {sheet && (
        <div className="sheet" onClick={() => setSheet(null)}>
          <div className="sheet-inner" onClick={e => e.stopPropagation()}>
            {sheet === 'tracks' && <TracksBody audio={audioChoices} text={textChoices} onMore={moreSubs} />}
            {sheet === 'subs' && <SubtitlesBody itemId={itemId} current={sub}
              currentLang={lang2(subs.find(x => x.Index === sub)?.Language)} onChanged={onSubsChanged} />}
            {sheet === 'speed' && <SpeedBody speed={speed} onPick={s => { setSpeed(s); setSheet(null) }} />}
            {sheet === 'episodes' && item?.SeriesId && <EpisodesBody seriesId={item.SeriesId} seasons={seasons} current={item} onPlay={pickEpisode} />}
            {sheet === 'report' && <ReportBody onSend={sendReport} />}
          </div>
          <button className="icon-btn sheet-close" onClick={() => setSheet(null)} aria-label={t('Close')}><Icon name="close" size={32} /></button>
        </div>
      )}
    </div>
  )
}

/** The time now, refreshed while nothing else redraws the player (paused). */
function useNow(): Date {
  const [now, setNow] = useState(() => new Date())
  useEffect(() => {
    const t = setInterval(() => setNow(new Date()), 5000)
    return () => clearInterval(t)
  }, [])
  return now
}

const hhmm = (d: Date) => d.toLocaleTimeString(locale(), { hour: '2-digit', minute: '2-digit' })

/** The current time, top right while paused (Jellyfin shows it too; TV: same). */
function WallClock({ className }: { className: string }) {
  return <span className={className}>{hhmm(useNow())}</span>
}

/** "Ends at 16:32" next to the time left: when this film / episode ends if it plays on now (at this speed). */
function EndsAt({ leftMs }: { leftMs: number }) {
  const now = useNow()
  return <span className="pc-ends">{t('Ends at {time}', { time: hhmm(new Date(now.getTime() + Math.max(0, leftMs))) })}</span>
}

/** Volume: a vertical bar in a small dark box above the speaker icon. */
function VolumeSlider({ value, onChange, onMute, muted }: { value: number; onChange: (v: number) => void; onMute: () => void; muted: boolean }) {
  const ref = useRef<HTMLDivElement>(null)
  const [drag, setDrag] = useState(false)
  const at = (e: RPointerEvent) => {
    const r = ref.current!.getBoundingClientRect()
    return 1 - Math.min(1, Math.max(0, (e.clientY - r.top) / r.height))
  }
  return (
    <div className="vol">
      <div className="vol-track" ref={ref} role="slider" aria-label={t('Volume')} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(value * 100)}
        onPointerDown={e => { ref.current!.setPointerCapture(e.pointerId); setDrag(true); onChange(at(e)) }}
        onPointerMove={e => { if (drag) onChange(at(e)) }}
        onPointerUp={() => setDrag(false)} onPointerCancel={() => setDrag(false)}
        onWheel={e => onChange(value - Math.sign(e.deltaY) * 0.05)}>
        <div className="vol-fill" style={{ height: `${value * 100}%` }} />
        <div className="vol-knob" style={{ bottom: `${value * 100}%` }} />
      </div>
      <button className="vol-mute" onClick={onMute}>{muted ? t('Unmute') : t('Mute')}</button>
    </div>
  )
}
