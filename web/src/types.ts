// Shapes returned by the Couchside API (see api/couchside).

export type Status = 'available' | 'partial' | 'missing' | 'requested' | 'downloading' | 'upcoming' | 'cinema'

export interface Download { progress: number; eta?: string | null; items?: number; state?: string | null }

export interface RequestState {
  status: string
  lang: string
  seasons: number[]
  createdAt?: string
  download?: Download | null
}

export interface Card {
  key: string
  mediaType: 'movie' | 'tv'
  tmdbId?: number | null
  title?: string | null
  subtitle?: string | null
  year?: number | null
  poster?: string | null
  thumb?: string | null
  backdrop?: string | null
  logo?: string | null
  still?: string | null
  overview?: string | null
  genres?: string[] | null
  officialRating?: string | null
  imdbRating?: number | null
  saga?: { n: number; t: number } | null        // part n of t in a film saga
  jellyfinId?: string | null
  versions?: Record<string, string>
  lang?: string | null
  status: Status
  played?: boolean
  playedPct?: number
  rating?: number | null
  badge?: string | null
  kind?: string | null
  reason?: string | null
  season?: number | null
  request?: RequestState | null
}

export interface Row { id: string; title: string; items: Card[] }
export interface Storage { freeBytes: number | null; totalBytes: number | null; freeRatio: number | null }
export interface Home { storage: Storage; rows: Row[]; myList?: string[]; partial?: boolean }   // partial: ?part=fast (personal rows follow)

export interface PlaybackLangs {
  audio?: string | null
  subtitles?: string | null
  subtitlesOnlyIfAudioMissing?: boolean
  originalLanguage?: string | null
  version?: string | null
}

export interface Playback extends PlaybackLangs { itemId: string }

export interface SeasonInfo {
  number: number
  name?: string | null
  episodes: number
  inLibrary: number
  airDate?: string | null
  status: Status
  poster?: string | null
}

export interface EpisodeRef {
  jellyfinId: string
  season?: number
  episode?: number
  title?: string
  playedPct: number
  positionTicks: number
  resume: boolean
}

export interface Details extends Omit<Card, 'genres' | 'saga'> {
  imdb?: { id: string; rating: number; votes: number } | null
  redirect?: string
  overview?: string | null
  tagline?: string | null
  genres: string[]
  runtime?: number | null
  originalLanguage?: string | null
  cast: { name: string; character?: string; photo?: string }[]
  requestLangs: string[]
  defaultRequestLang?: string
  release?: { state: string; homeDate?: string | null }
  releaseNote?: string | null
  playback?: Playback | null
  positionTicks?: number
  seriesJellyfinId?: string | null
  playbackLangs?: PlaybackLangs | null
  nextUp?: EpisodeRef | null
  seasons: SeasonInfo[]
  nextEpisode?: { season: number; episode: number; airDate: string } | null
  download?: Download | null
  inMyList?: boolean
  trailer?: { key: string; name?: string; site: string } | null
  saga?: Saga | null
  directors?: string[]      // films
  creators?: string[]       // series
  studios?: string[]        // "Studio Ghibli", "HBO": each one links to the search
  letterboxd?: LetterboxdFilm | null   // profiles linked to Letterboxd: what they logged there
  myRating?: -1 | 1 | 2 | null
  seenElsewhere?: boolean
}

/** Picture, sound and file of a version on the server, as texts from the API. */
export interface Quality {
  lang: string; current: boolean; badge: string; video?: string | null; audio?: string | null; file?: string | null
}

export interface Saga {
  name: string; index?: number | null; total: number; parts: Card[]; before: { key: string; title?: string; n: number }[]
}

export interface Episode {
  jellyfinId: string | null          // null: not on the server (TMDB's list)
  status?: 'missing' | 'upcoming' | null
  season?: number
  episode?: number
  episodeEnd?: number | null
  title?: string | null
  overview?: string | null
  thumb?: string | null
  runtimeTicks?: number | null
  airDate?: string | null
  quality?: string | null            // "1080p · HEVC 10 bits · 260 Mo"
  played: boolean
  playedPct: number
  available: boolean
}

export interface Me {
  id: string
  name: string
  isAdmin: boolean
  langs: string[]
  hasSeerr: boolean
  prefs: Prefs
  avatar?: string
  letterboxd?: boolean      // this profile can link Letterboxd
  canSubtitles?: boolean    // may download subtitles in the player (Administration → Accounts)
}

/** Administration → Accounts (GET /api/admin/accounts). */
export interface Account {
  id: string; name: string; isAdmin: boolean; disabled: boolean; hasPassword: boolean
  langs: string[]; subtitles: boolean; lastActivity: string | null; seerr: boolean; autoApprove: boolean
  lang: string; avatar: string
}

/** Player → "More subtitles" (GET /api/subtitles/{itemId}). */
export interface SubtitleResult {
  id: string; name: string; provider: string; score: number | null
  match: 'exact' | 'close' | null; matchText: string | null; fpsWarning: string | null
  hearingImpaired: boolean; forced: boolean; machine: boolean; downloads: number | null; uploader: string | null
}
export interface SubtitleSearch {
  engine: 'bazarr' | 'jellyfin'; file: string | null; notice: string | null; results: SubtitleResult[]
  existing: { index: number; language: string | null; title: string | null; external: boolean; canSync: boolean; canDelete: boolean }[]
}

/** Settings → Letterboxd (GET /api/letterboxd). */
export interface LetterboxdStatus {
  username: string | null; importedAt: number | null; syncedAt: number | null
  counts: { films: number; watched: number; rated: number; fiveStars: number; liked: number; watchlist: number }
  unmatched: string[]; running: boolean; progress: [number, number]; error: string | null
  filters: Record<string, string>
}

export interface LetterboxdFilm { rating: number | null; liked: boolean; watched: boolean; watchlist: boolean; date: string | null }

export interface Prefs {
  lang: string; langOnly?: boolean; voSubtitles: string; metaLang?: string; avatar?: string
  subSize?: 'small' | 'normal' | 'large'; subBackground?: boolean; uiLang?: 'en' | 'fr'
  skipIntro?: boolean       // intros and recaps skipped by themselves
}

export interface News {
  ref: string; kind: 'ready' | 'episode' | 'season' | 'test'; title: string; body: string; key?: string; season?: number
  image?: string | null; name?: string; at: string; new: boolean
}

export interface Issue {
  id: number; user: string; key?: string; title?: string; itemId?: string; season?: number; episode?: number
  positionMs?: number; kind: 'video' | 'audio' | 'subtitles' | 'other'; message?: string; created: number
  resolved?: number | null; seerrId?: number | null
}

export interface AdminRequest extends Card {
  requestedBy: string; requestedAt?: string; requestState: string; requestText: string; seasons: number[]
  server: string; progress?: number | null
}

export interface LiveSession {
  user: string; userId: string; avatar: string; device?: string; client: string; where: string; lastActivity: number
  title?: string; episode?: string | null; year?: number; image?: string | null; positionMs?: number; runtimeMs?: number
  paused?: boolean; method?: string; bitrate?: number | null; resolution?: string | null
}

export interface StorageItem {
  arr: 'radarr' | 'sonarr'; lang: 'vf' | 'vo'; arrId: number; title: string; year?: number; key?: string | null
  sizeBytes: number; added?: string; poster?: string | null
}

export interface CalendarEntry {
  key: string
  title?: string
  season?: number
  episode?: number
  episodeTitle?: string
  airDateUtc?: string
  hasFile?: boolean
  poster?: string
}

export interface LibraryPage { total: number; genres: string[]; items: Card[] }
export interface SearchPerson { id: number; name: string; photo?: string }
// people: the actors / directors the query names (their titles are mixed into library and requestable)
export interface SearchResult { library: Card[]; requestable: Card[]; page?: number; hasMore?: boolean; people?: SearchPerson[]
  studios?: { name: string }[] }   // the studio / channel the query names ("ghibli", "netflix")

export interface PartyState {
  playing: boolean; position: number; serverNow: number; by?: string | null
  members: { name: string; host: boolean; online: boolean }[]
}

export interface PartyInfo {
  code: string; title?: string; episode?: string | null; year?: number; overview?: string; runtime: number; image?: string | null
  sourceId?: string; host: string; defaultSubtitle?: string | null; streamUrl: string; state: PartyState
  subtitles: { index: number; lang?: string | null; title?: string | null; language?: string | null; forced: boolean
    url?: string | null }[]       // no url: inside the stream (hls.js)
  trickplay?: { Width: number; Height: number; TileWidth: number; TileHeight: number; ThumbnailCount: number; Interval: number } | null
  segments: { type: string; start: number; end: number }[]
}

export interface PartySummary {
  code: string; title?: string; episode?: string | null; host: string; image?: string | null; playing: boolean
  positionMs: number; runtimeMs: number; members: { name: string; host: boolean; online: boolean }[]
}

// Viewing statistics (api/couchside/stats.py). available: false without Jellyfin's Playback Reporting plugin.
export type StatsPeriod = '30' | '365' | 'all'
export interface StatsTitle { key?: string | null; title: string; poster?: string | null; mediaType: 'movie' | 'tv'; hours: number; episodes?: number }
export interface Stats {
  period: StatsPeriod; since: string | null; available: boolean
  totals: { hours: number; sessions: number; movies: number; episodes: number; series: number; days: number }
  byDay: { date: string; hours: number }[]
  weekdays: number[]                  // hours, Monday first
  hours: number[]
  genres: { name: string; hours: number }[]
  apps: { name: string; hours: number }[]
  topSeries: StatsTitle[]; topMovies: StatsTitle[]
  bestDay: { date: string; hours: number } | null
  requests: { count: number; available: number; gigabytes: number }
}
export interface StatsUser { id: string; name: string; hours: number; movies: number; episodes: number; topGenre: string | null
  lastPlayed: string | null; requests: number; gigabytes: number }
export interface StatsOverview { period: StatsPeriod; since: string | null; users: StatsUser[]; totalHours: number; available: boolean }

/** /api/server: how hard the server works, 0..1 each (api/couchside/load.py). */
export interface ServerLoadInfo { cpu: number; ram: number; disk: number; load: number; cores: number; level: 'ok' | 'busy' | 'high' }

/** "Continue with…": what to watch next at the end of a movie / show, never started by itself. */
export interface AfterPick { card: Card | null; reason?: string }
