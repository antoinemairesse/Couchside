<p align="center"><img src="docs/logo/couchside-logo.svg" alt="Couchside" height="56"></p>

<p align="center"><b>Watch and request in one place.</b><br>
A streaming-service-style front end for your <b>Jellyfin</b> + <b>Seerr</b> + <b>Sonarr</b> / <b>Radarr</b> server — in English and French.</p>

<p align="center"><img src="docs/screenshots/home.jpg" alt="Couchside home page" width="900"></p>

---

Couchside sits on top of the server you already run. Your family opens one site, picks a profile, and finds
everything there: what is on the server, ready to play, and what is not yet, ready to request — no second app, no
"is it on Jellyfin or should I ask in Jellyseerr?".

## Features

- **Home like a streaming service** — continue watching, "your shows continue" (new seasons of what you watched),
  recommendations from your own history, popular and trending titles, recently added.
- **Request from the same page** — titles not on the server have a *Request* button (through Seerr, with its
  approval rules); requests show live download progress.
- **Search by studio or channel** — "Ghibli", "Pixar", "Disney", "Netflix", "HBO" list their movies and shows; title pages
  say who made them (a link to that search).
- **My list** — its own page with filters (movies / shows, genre, on the server or to request, watched or not, sort).
- **Viewing stats** — hours watched, favourite genres, most watched shows and movies, which day / time / screen, what
  each profile's requests weigh on disk; the admin sees every profile. Needs Jellyfin's *Playback Reporting* plugin
  and the `jellyfin.db` mount below.
- **A real player in the browser** — audio and subtitle tracks, skip intro / recap (Intro Skipper), next episode (never
  started by itself: falling asleep does not run the whole season),
  trickplay thumbnails, playback speed. HEVC / 4K files are played **as they are** when the browser's graphics chip
  decodes them (no conversion on the server); otherwise converted to 1080p.
- **More subtitles** — search, download and re-time subtitles from the player (Bazarr or Jellyfin's OpenSubtitles).
- **Watch parties** — watch the same title in sync with friends who join by a link, no account needed.
- **Profiles** — Jellyfin accounts, each with its language, avatar, subtitle style; Quick Connect sign-in.
- **Administration** — who is watching what, reported problems, everyone's requests, what fills the disk, accounts.
- **Optional extras** — Letterboxd import, Trakt "related" titles, MovieLens co-likes, web push notifications.
- **Two versions side by side (optional)** — e.g. dubbed (VF) and original (VO) libraries, each with its own Sonarr and
  Radarr: profiles pick their version and the catalogue merges both.

## Screenshots

| | |
|---|---|
| ![Title page](docs/screenshots/title.jpg) | ![Episodes](docs/screenshots/episodes.jpg) |
| **Title pages** — what is on the server, picture and sound of the file, play or request | **Episodes** — every season, watched ones ticked, the ones not on the server greyed out |
| ![Card preview](docs/screenshots/preview.jpg) | ![Search](docs/screenshots/search.jpg) |
| **Card preview** on hover, rows built from your own history | **Search** by title, actor or director — on the server, or to request |
| ![Request](docs/screenshots/request.jpg) | ![Movies](docs/screenshots/movies.jpg) |
| **Request** what is not there yet, follow its download | **Movies / Shows** with genre, rating and sort filters |
| ![French](docs/screenshots/home-fr.jpg) | ![Setup wizard](docs/screenshots/setup-versions.jpg) |
| **English and French**, per profile — titles and synopses too | **Setup wizard** — Sonarr and Radarr found through Seerr, each one tested |

<p align="center">
  <img src="docs/screenshots/phone-home.jpg" alt="Phone home" width="260">&nbsp;&nbsp;
  <img src="docs/screenshots/phone-title.jpg" alt="Phone title page" width="260"><br>
  <sub>On phones: its own layout, and it installs like an app.</sub>
</p>

## Requirements

- **Jellyfin** (10.9+; 10.11+ for the full watch history)
- **Jellyseerr / Seerr**, set up with your Sonarr and Radarr
- **Sonarr** and/or **Radarr**; **Bazarr** optional
- Docker

## Install

```bash
git clone <this repository> couchside && cd couchside
docker compose up -d --build
docker compose logs couchside      # shows the setup code
```

Open `http://<your server>:8484` and follow the wizard:

1. **Setup code** — printed in the logs, so only whoever runs the server can set it up.
2. **Jellyfin** — its address as Couchside reaches it, its address for browsers, and an administrator
   (password or API key) to read the libraries. Nothing is kept.
3. **Seerr** — address and API key. Couchside **finds your Sonarr and Radarr in Seerr's settings** (addresses and
   keys) and tests each one.
4. **Libraries** — which Jellyfin libraries belong to which version (everything, with a single version).

That's it: sign in with a Jellyfin account. Settings can be changed later in *Administration → Settings*.

Prefer files? Every setting can come from the environment instead — see [`.env.example`](.env.example).

### Networking

- Couchside talks to Jellyfin, Seerr, Sonarr, Radarr and Bazarr with the addresses you give: on a shared Docker
  network, container names work (`http://jellyfin:8096`).
- **Browsers talk to Jellyfin directly** for sign-in and video, so Jellyfin must be reachable from where people watch
  (its public address, behind your reverse proxy).
- Put Couchside behind the same reverse proxy (HTTPS is needed for notifications and the "install as an app" prompt).

### Optional mounts

| Mount | Gives |
|---|---|
| your media folder, read-only, **at the same path as in Jellyfin** | free disk space; "More subtitles" sees new files at once |
| Jellyfin's `data` folder (with `jellyfin.db`), read-only, at `/jellyfin-data` | the full watch history, series deleted from the server included; viewing stats (with the *Playback Reporting* plugin's `playback_reporting.db`) |

## Development

```bash
# API (Python 3.12, FastAPI)
cd api && pip install -r requirements.txt
COUCHSIDE_DATA_DIR=../data uvicorn couchside.main:app --port 8140 --reload
# Web (React + Vite), proxies /api to :8140
cd web && npm install && npm run dev
```

- Interface texts: English in the code (`t('...')`), French in `web/src/locales/fr.json`; texts written by the API in
  `api/couchside/i18n.py`. New languages are welcome.
- `tools/brand.sh` regenerates the logo and icons; `tools/movielens.sh` builds the optional MovieLens data.

### Tests

The API has a fast, offline test suite in `api/tests` (pytest): Jellyfin, Seerr and the arrs are faked, Jellyfin's
databases are temporary SQLite files. Run it with `tools/test.sh` (in Docker, `python:3.12-slim` by default; set
`COUCHSIDE_TEST_IMAGE` to use another image, extra arguments go to pytest), or directly with
`pip install -r api/requirements.txt -r api/requirements-dev.txt && python -m pytest api/tests`. It also checks that
every `t('...')` text of the API and of the web app has its French translation. GitHub Actions runs it on every push.

## Credits

- Avatars: "Fun Emoji" by Davis Uche and "Big Smile" by Ashley Seo (CC BY 4.0), via [DiceBear](https://www.dicebear.com).
- Logo font: Bebas Neue by Ryoichi Tsunekawa (SIL Open Font License).
- Ratings: IMDb's public dataset. Film data: TMDB (through Seerr). Optional: MovieLens (GroupLens), Trakt, Letterboxd.
- Playback: [hls.js](https://github.com/video-dev/hls.js).

Couchside is not affiliated with Jellyfin, Seerr, Sonarr, Radarr or any streaming service.

## License

[MIT](LICENSE)

---

### En français

Couchside est une interface façon plateforme de streaming pour un serveur **Jellyfin + Seerr + Sonarr / Radarr** :
regarder et demander au même endroit, en français ou en anglais. Installation : `docker compose up -d`, puis ouvrir
`http://<serveur>:8484` et suivre l'assistant (le code d'installation est dans `docker compose logs couchside`).
Couchside trouve tout seul vos Sonarr et Radarr dans les réglages de Seerr. Il gère aussi deux versions côte à côte
(VF et VO, chacune avec ses Sonarr, Radarr et bibliothèques).
