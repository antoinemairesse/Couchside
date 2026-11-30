"""Home rows, details, search, calendar, random pick, storage."""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import random
import re
from typing import Any

from fastapi import HTTPException

from .i18n import LANG, t
from . import catalog, frtext, history, imdb, letterboxd, library, movielens, people, quality, reco, requests, store, studios, tmdb, trakt, users
from . import seasons as seasons_mod
from .cache import cache
from .clients import Clients, Upstream
from .config import Settings
from .library import Index
from .users import User

ISO2_TO_3 = {"fr": "fre", "en": "eng", "ja": "jpn", "es": "spa", "de": "ger", "it": "ita", "ko": "kor",
             "zh": "chi", "pt": "por", "ru": "rus", "nl": "dut", "sv": "swe", "da": "dan", "no": "nor",
             "pl": "pol", "tr": "tur", "hi": "hin", "ar": "ara", "he": "heb", "fi": "fin", "cn": "chi"}


async def _prefetch(coros: list, limit: int = 8) -> None:
    """Warm the caches concurrently (bounded); errors are ignored here and surface later if needed."""
    sem = asyncio.Semaphore(limit)

    async def one(c: Any) -> None:
        async with sem:
            try:
                await c
            except Exception:
                pass

    await asyncio.gather(*(one(c) for c in coros))


async def _gather(*aws: Any) -> list[Any]:
    """Run concurrently; a failing source yields None instead of breaking the whole page."""
    results = await asyncio.gather(*aws, return_exceptions=True)
    return [None if isinstance(r, Exception) else r for r in results]


# ---------- storage ----------

def storage(settings: Settings) -> dict:
    """Free space where the media is (optional read-only mount at COUCHSIDE_MEDIA_PATH)."""
    try:
        st = os.statvfs(settings.media_path)
        if not os.listdir(settings.media_path):
            raise OSError("empty mount point")
    except OSError:
        return {"freeBytes": None, "totalBytes": None, "freeRatio": None}
    total, free = st.f_blocks * st.f_frsize, st.f_bavail * st.f_frsize
    return {"freeBytes": free, "totalBytes": total, "freeRatio": round(free / total, 3) if total else 0}


# ---------- playback language ----------

def playback_langs(user: User, original_language: str | None, version_lang: str) -> dict:
    """Which audio and subtitle language the player should pick (ISO 639-2, as Jellyfin reports).
    Original-audio version: the original audio, subtitles in the profile's language when that is another one.
    Dubbed version: the dub's language, subtitles only when the file has no such audio track."""
    original = ISO2_TO_3.get((original_language or "").lower(), original_language)
    home = ISO2_TO_3.get(users.ui_lang(user), "eng")
    dub = users.VERSION_AUDIO.get(user.prefs.lang, "original")
    wanted = user.prefs.vo_subtitles or users.ui_lang(user)
    if dub == "original":
        audio = original or home
        subs = None if (wanted == "none" or original == ISO2_TO_3.get(wanted)) else ISO2_TO_3.get(wanted)
    else:
        audio = ISO2_TO_3.get(dub, dub)
        subs = audio  # only used if the file has no track in the dub's language
    return {"audio": audio, "subtitles": subs, "subtitlesOnlyIfAudioMissing": dub != "original",
            "originalLanguage": original, "version": version_lang}


# ---------- new seasons for this person ----------

def _history_in_tmdb(h: history.SeriesHistory, lay: seasons_mod.Layout) -> history.SeriesHistory:
    """Watched episodes renumbered the way TMDB cuts the seasons."""
    out = history.SeriesHistory(h.series_key, last_played=h.last_played)
    for season, eps in h.episodes.items():
        for e in eps:
            m = lay.tmdb(season, e)
            if m and m[1] is not None and m[1] not in out.episodes.setdefault(m[0], set()):
                out.episodes[m[0]].add(m[1])
                out.seasons[m[0]] += 1
    return out


async def _history_tmdb(clients: Clients, settings: Settings, user: User, idx: Index) -> dict[int, history.SeriesHistory]:
    return await cache.swr(("series-history", user.id), 300, lambda: _history_tmdb_load(clients, settings, user, idx))


async def _history_tmdb_load(clients: Clients, settings: Settings, user: User, idx: Index) -> dict[int, history.SeriesHistory]:
    raw = await history.series_history(settings.jellyfin_db, user.id, clients, user.token)
    mapping = dict(idx.by_provider)
    unknown = [k for k in raw if k not in mapping]
    # Series no longer in the library (deleted): resolve through Seerr, results are persisted (only new ones cost a call).
    for key in sorted(unknown, key=lambda k: raw[k].last_played, reverse=True):
        tmdb_id = await tmdb.tmdb_for_external(clients, key)
        if tmdb_id:
            mapping[key] = tmdb_id
    return history._merge_aliases(raw, mapping)


async def new_seasons(clients: Clients, settings: Settings, user: User, idx: Index) -> list[dict]:
    """"Nouvelles saisons de tes séries", from everything this person watched in Jellyfin (deleted series included):
    - the next season is on the server ("Saison 7 disponible");
    - one or more seasons came out and are not on the server ("Saisons 4 à 6 sorties — à demander");
    - they stopped in the middle of a season whose next episode is no longer on the server ("Suite de la saison 4");
    - the next season has a date within 6 months ("Saison 5 le 12/03").
    A series counts when they watched at least half of the last season they started (or its last episode), or, for a
    season they are in the middle of, a few episodes in the last 9 months."""
    async def compute() -> list[dict]:
        hist = await _history_tmdb(clients, settings, user, idx)
        today = dt.date.today()
        horizon = (today - dt.timedelta(days=3 * 365)).isoformat()
        cards: list[dict] = []
        recent = [t for t, h in hist.items() if h.last_played[:10] >= horizon]
        await _prefetch([tmdb.details(clients, "tv", t) for t in recent])
        for tmdb_id, h in sorted(hist.items(), key=lambda kv: kv[1].last_played, reverse=True):
            if h.last_played[:10] < horizon or not h.seasons:
                continue
            try:
                d = await tmdb.details(clients, "tv", tmdb_id)
            except Upstream:
                continue
            seasons = {s["seasonNumber"]: s for s in d.get("seasons", []) if s["seasonNumber"] > 0}
            entry = idx.by_key.get(f"tv:{tmdb_id}")
            jf_item = entry.pick(user.prefs.lang)[1] if entry else None
            # Watch history and files follow TheTVDB's seasons, this list TMDB's (JUJUTSU KAISEN… see seasons.py).
            lay = await seasons_mod.layout(clients, tmdb_id, d, user=user, series_jf_id=jf_item["Id"] if jf_item else None)
            if lay:
                h = _history_in_tmdb(h, lay)
                if not h.seasons:
                    continue
            last = max(h.seasons)
            total = seasons.get(last, {}).get("episodeCount") or 0
            seen = h.episodes.get(last, set())
            # Stopping one episode before the end usually means the credits rolled before Jellyfin marked it seen.
            done = bool(total) and (total in seen or h.seasons[last] >= total or (seen and max(seen) >= total - 1))
            followed = bool(total) and (h.seasons[last] * 2 >= total or done)
            engaged = sum(h.seasons.values()) >= 6       # several episodes of this series: it matters to them
            have: dict[int, set[int]] = {}
            if jf_item:
                have = await requests.library_episodes(clients, user, jf_item["Id"])
                if lay:
                    have = lay.tmdb_numbers(have)
            info = d.get("mediaInfo") or {}
            season_status = {s["seasonNumber"]: s["status"] for s in info.get("seasons", [])}
            asked = library.requested_for(user, "tv", tmdb_id, info)
            base = {**d, "mediaType": "tv"}

            def aired(n: int) -> bool:
                air = (seasons.get(n) or {}).get("airDate") or ""
                return bool(air) and air <= tmdb.today()

            # In the middle of a season whose next episode (already broadcast) is not on the server any more.
            if total and not done:
                nxt = max(seen) + 1 if seen else 1
                on_air = d.get("lastEpisodeToAir") or {}
                broadcast = aired(last) and not (on_air.get("seasonNumber") == last and (on_air.get("episodeNumber") or 0) < nxt)
                active = h.last_played[:10] >= (today - dt.timedelta(days=270 if engaged else 180)).isoformat()
                enough = h.seasons[last] >= (1 if engaged else 2 if total <= 8 else 3)
                if nxt not in have.get(last, set()):
                    if active and enough and nxt <= total and broadcast \
                            and not (season_status.get(last) in (2, 3) and asked):
                        card = library.card_from_tmdb(base, idx, user, subtitle=t("Rest of season {n} — request it", n=last),
                                                      reason="season_rest", season=last)
                        card["status"] = "missing"
                        cards.append(card)
                    continue
            if not followed:
                continue
            later = [n for n in sorted(seasons) if n > last]
            if not later:
                continue
            n = later[0]
            if have.get(n):
                cards.append(library.card_from_tmdb(base, idx, user, subtitle=t("Season {n} available", n=n),
                                                    reason="next_available", season=n))
                continue
            out = [k for k in later if aired(k) and not have.get(k)]
            out = [k for k in out if not (season_status.get(k) in (2, 3) and asked)]
            if out and out[0] == n:
                run = [k for i, k in enumerate(out) if k == n + i]       # consecutive seasons from the next one
                text = t("Season {n} out", n=n) if len(run) == 1 else t("Seasons {n} to {m} out", n=n, m=run[-1])
                card = library.card_from_tmdb(base, idx, user, subtitle=t("{text} — request it", text=text), reason="next_aired",
                                              season=n, airDate=(seasons[n].get("airDate") or "")[:10])
                card["status"] = "missing"
                cards.append(card)
                continue
            air = (seasons.get(n) or {}).get("airDate") or ""
            if air and tmdb.today() < air <= (today + dt.timedelta(days=183)).isoformat():
                card = library.card_from_tmdb(base, idx, user, subtitle=t("Season {n} on {date}", n=n, date=short_date(air)),
                                              reason="next_upcoming", season=n, airDate=air[:10])
                card["status"] = "upcoming"
                cards.append(card)
        order = {"next_available": 0, "next_aired": 1, "season_rest": 2, "next_upcoming": 3}
        cards.sort(key=lambda c: order.get(c.get("reason"), 9))      # stable: most recently watched first within
        return cards

    ml = users.meta_lang(user)       # titles in French or English: not the same cards
    return await cache.swr(("new-seasons", user.id, user.prefs.lang, ml), 900, compute,
                           persist=(f"new-seasons:{user.id}:{user.prefs.lang}:{ml}", lambda v: v, lambda v: v))


# ---------- recommendations ----------

async def _home_ready(clients: Clients, user: User, idx: Index) -> list[dict]:
    """Requests that became available in the last 30 days and were not watched yet (refreshed in the background)."""
    async def compute() -> list[dict]:
        cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=30)
        cards = []
        for card in await requests.my_requests(clients, user, limit=30):
            req = card.get("request") or {}
            created = requests._parse(req.get("createdAt"))
            if req.get("status") == "available" and created and created >= cutoff and not card.get("played"):
                cards.append(card)
        return cards

    ml = users.meta_lang(user)
    return await cache.swr(("home-ready", user.id, user.prefs.lang, ml), 120, compute,
                           persist=(f"home-ready:{user.id}:{user.prefs.lang}:{ml}", lambda v: v, lambda v: v))


async def _filter_tmdb(clients: Clients, user: User, idx: Index, results: list[dict], limit: int,
                       seen: set[str]) -> list[dict]:
    """Drop what is already in the library or seen elsewhere on the page, and cinema-only movies."""
    await _prefetch([tmdb.movie_release_state(clients, r["id"], r.get("releaseDate"))
                     for r in results[: limit * 2] if r.get("mediaType") == "movie"])
    out = []
    for r in results:
        media_type = r.get("mediaType")
        key = f"{media_type}:{r.get('id')}"
        if media_type not in ("movie", "tv") or key in seen or key in idx.by_key:
            continue
        if media_type == "movie":
            rel = await tmdb.movie_release_state(clients, r["id"], r.get("releaseDate"))
            if rel["state"] != "released":
                continue
        seen.add(key)
        out.append(library.card_from_tmdb(r, idx, user))
        if len(out) >= limit:
            break
    return out


async def _mixed_cards(clients: Clients, user: User, idx: Index, results: list[dict], limit: int,
                       seen: set[str]) -> list[dict]:
    """TMDB results in ranking order: library titles become library cards, the rest must be out (not cinema-only)."""
    await _prefetch([tmdb.movie_release_state(clients, r["id"], r.get("releaseDate"))
                     for r in results[: limit * 2] if r.get("mediaType") == "movie"
                     and f"movie:{r['id']}" not in idx.by_key])
    out: list[dict] = []
    for r in results:
        key = f"{r.get('mediaType')}:{r.get('id')}"
        if key in seen:
            continue
        if key in idx.by_key:
            out.append(library.card_from_entry(idx.by_key[key], user))
        else:
            if r.get("mediaType") == "movie":
                rel = await tmdb.movie_release_state(clients, r["id"], r.get("releaseDate"))
                if rel["state"] != "released":
                    continue
            out.append(library.card_from_tmdb(r, idx, user))
        seen.add(key)
        if len(out) >= limit:
            break
    return out


async def _taste(clients: Clients, settings: Settings, user: User, idx: Index) -> "reco.Taste | None":
    """This profile's taste (cached with its recommendations), or None when Seerr is down."""
    try:
        taste, _ = await reco.for_user(clients, settings, user, idx, lambda: _history_tmdb(clients, settings, user, idx))
        return taste
    except Upstream:
        return None


async def personal_rows(clients: Clients, settings: Settings, user: User, idx: Index, seen: set[str]) -> list[dict]:
    """Rows built from this profile's own history (see reco.py)."""
    _, p = await reco.for_user(clients, settings, user, idx, lambda: _history_tmdb(clients, settings, user, idx))
    rows: list[dict] = []
    on_server = [c for c in p.on_server if c["key"] not in seen][:20]
    seen.update(c["key"] for c in on_server)
    if len(on_server) >= 3:
        rows.append({"id": "for-you-server", "title": t("For you, already on the server"), "items": on_server})
    to_request = await _mixed_cards(clients, user, idx, p.to_request, 20, seen)
    if to_request:
        rows.append({"id": "for-you", "title": t("Recommended for you"), "items": to_request})
    for seed, results in p.because:
        cards = await _mixed_cards(clients, user, idx, results, 15, seen)
        if len(cards) >= 4:
            rows.append({"id": f"reco-{seed.media_type}-{seed.tmdb_id}", "title": t("Because you watched {title}", title=seed.title),
                         "items": cards})
    return rows


async def because_you_watched(clients: Clients, user: User, idx: Index, seen: set[str]) -> list[dict]:
    recent = await clients.jf_get(user.token, "/Items", userId=user.id, recursive="true",
                                  includeItemTypes="Movie,Episode", isPlayed="true", sortBy="DatePlayed",
                                  sortOrder="Descending", limit=30, fields="ProviderIds")
    picked: list[tuple[str, int, str]] = []
    for item in recent.get("Items", []):
        entry = idx.by_jf.get(item.get("SeriesId") or item["Id"])
        if not entry or not entry.tmdb or any(p[1] == entry.tmdb for p in picked):
            continue
        picked.append((entry.media_type, entry.tmdb, item.get("SeriesName") or item.get("Name")))
        if len(picked) == 2:
            break
    await _prefetch([tmdb.recommendations(clients, m, t) for m, t, _ in picked])
    rows = []
    for media_type, tmdb_id, title in picked:
        try:
            recos = await tmdb.recommendations(clients, media_type, tmdb_id)
        except Upstream:
            continue
        cards = await _filter_tmdb(clients, user, idx, [r for r in ({**r, "mediaType": r.get("mediaType", media_type)}
                                                                    for r in recos) if reco.acceptable(r)], 15, seen)
        if cards:
            rows.append({"id": f"reco-{media_type}-{tmdb_id}", "title": t("Because you watched {title}", title=title),
                         "items": cards})
    return rows


async def my_list(clients: Clients, user: User) -> list[dict]:
    """"Ma liste": library titles as library cards, the others from TMDB (to request), newest first."""
    idx = await library.index(clients, user)

    async def card(key: str) -> dict | None:
        if key in idx.by_key:
            return library.card_from_entry(idx.by_key[key], user)
        media_type, _, tmdb_id = key.partition(":")
        if media_type not in ("movie", "tv") or not tmdb_id.isdigit():
            return None
        try:
            d = await tmdb.details(clients, media_type, int(tmdb_id))
        except Upstream:
            return None
        return library.card_from_tmdb({**d, "mediaType": media_type}, idx, user)

    return await mark_release(clients, [c for c in await _gather(*(card(k) for k in store.mylist_keys(user.id))) if c])


async def home(clients: Clients, settings: Settings, user: User, fast: bool = False) -> dict:
    """The home rows. fast=True: only what comes straight from Jellyfin and the store (Reprendre, Ma liste, Prêt à
    regarder, La suite de tes séries, the latest additions) so the apps show the page at once, then ask for the full
    page and add the personal rows (recommendations, popular, trending) when they arrive."""
    idx = await library.index(clients, user)
    resume, nextup, latest_movies, latest_series, ready, seasons, trending = await _gather(
        clients.jf_get(user.token, "/UserItems/Resume", userId=user.id, mediaTypes="Video", limit=20,
                       fields="ProviderIds", enableUserData="true"),
        clients.jf_get(user.token, "/Shows/NextUp", userId=user.id, limit=20, fields="ProviderIds",
                       enableResumable="false"),
        _latest(clients, user, "movies"),
        _latest(clients, user, "tvshows"),
        _home_ready(clients, user, idx),
        new_seasons(clients, settings, user, idx),
        tmdb.discover(clients, "trending", 3) if not fast else asyncio.sleep(0),
    )
    rows: list[dict] = []
    seen: set[str] = set()

    def add(row_id: str, title: str, items: list[dict] | None) -> None:
        if items:
            rows.append({"id": row_id, "title": title, "items": items})

    # Continue watching: resume points first, then next episodes of series in progress.
    cont: list[dict] = []
    used: set[str] = set()
    from . import extras
    for item in await extras.filter_continue(clients, user, (resume or {}).get("Items", []) + (nextup or {}).get("Items", []), idx):
        series_or_item = item.get("SeriesId") or item["Id"]
        if series_or_item in used or (user.lang_only and series_or_item not in idx.by_jf):   # the other version's
            continue
        used.add(series_or_item)
        cont.append(library.card_from_jf_item(item, idx, user))
    add("continue", t("Continue watching"), cont[:20])
    mine = await my_list(clients, user)
    add("my-list", t("My list"), mine)
    add("ready", t("Ready to watch"), ready)
    add("new-seasons", t("Your shows continue"), seasons)
    for row_id, title, items in _letterboxd_rows(user, idx):       # Letterboxd (its users only)
        add(row_id, title, items)
        seen.update(c["key"] for c in items)
    seen.update(c["key"] for c in cont + mine + (ready or []) + (seasons or []))
    if fast:
        add("latest-movies", t("Recently added movies"), latest_movies)
        add("latest-series", t("Updated shows"), latest_series)
        return {"storage": storage(settings), "rows": _apply_feedback(user, rows), "myList": store.mylist_keys(user.id),
                "partial": True}
    try:
        rows.extend(await personal_rows(clients, settings, user, idx, seen))
    except Upstream:      # recommendations are a bonus: the home page must load without Seerr
        rows.extend(await because_you_watched(clients, user, idx, seen))
    # Always: what is popular right now, films then series (on the server or to request), under "Recommandé pour toi".
    # Popular AND good: TMDB's popularity alone brings talk shows, soaps, cartoons and films nobody rated.
    taste = await _taste(clients, settings, user, idx)
    popular: list[dict] = []
    try:
        pop_movies, pop_tv = await _gather(tmdb.discover(clients, "movies", 5, None), tmdb.discover(clients, "tv", 4, None))
        for row_id, title, results, media_type in (("popular-movies", t("Popular movies"), pop_movies, "movie"),
                                                    ("popular-tv", t("Popular shows"), pop_tv, "tv")):
            good = [r for r in ({**r, "mediaType": r.get("mediaType", media_type)} for r in results or [])
                    if reco.acceptable(r, taste)]
            cards = await _mixed_cards(clients, user, idx, good, 20, set())
            if len(cards) >= 4:
                popular.append({"id": row_id, "title": title, "items": cards})
    except Upstream:
        pass
    at = next((i + 1 for i, r in enumerate(rows) if r["id"] == "for-you"),
              next((i + 1 for i, r in enumerate(rows) if r["id"] == "for-you-server"), len(rows)))
    rows[at:at] = popular
    add("latest-movies", t("Recently added movies"), latest_movies)
    add("latest-series", t("Updated shows"), latest_series)
    if trending:
        add("trending", t("Trending"), await _filter_tmdb(clients, user, idx,
                                                        [r for r in trending if reco.acceptable(r, taste)], 20, seen))
    return {"storage": storage(settings), "rows": _apply_feedback(user, rows), "myList": store.mylist_keys(user.id)}


RECO_ROWS = {"for-you", "for-you-server", "popular-movies", "popular-tv", "trending"}


def _apply_feedback(user: User, rows: list[dict]) -> list[dict]:
    """"Pas pour moi" leaves every suggestion row (and the new seasons); J'aime / J'adore / Déjà vu leave the
    suggestions (they have seen it); "Retirer" leaves "La suite de tes séries" until a later season."""
    from .extras import hidden_seasons, season_hidden
    fb = store.feedback(user.id)
    hidden = hidden_seasons(user.id)
    lb_seen = {f"movie:{t}" for t, f in letterboxd.films(user).items() if f.watched}    # seen on Letterboxd
    if not fb and not hidden and not lb_seen:
        return rows
    disliked = {k for k, (r, _) in fb.items() if r == -1}
    known = {k for k, (r, sn) in fb.items() if r in (1, 2) or sn} | lb_seen
    for row in rows:
        if row["id"] in RECO_ROWS or row["id"].startswith("reco-"):
            row["items"] = [c for c in row["items"] if c["key"] not in disliked and c["key"] not in known]
        elif row["id"] == "new-seasons":
            row["items"] = [c for c in row["items"] if c["key"] not in disliked and not season_hidden(hidden, c)]
    return [r for r in rows if r["items"]]


async def _latest(clients: Clients, user: User, kind: str) -> list[dict]:
    idx = await library.index(clients, user)
    out: list[dict] = []
    keys: set[str] = set()
    libs = [lib for lib in user.visible_libraries if lib.kind == kind]
    # Preferred language first so the merged card points at the version the person will watch.
    libs.sort(key=lambda lib: lib.lang != user.prefs.lang)
    for lib in libs:
        items = await clients.jf_get(user.token, "/Items/Latest", userId=user.id, parentId=lib.id, limit=20,
                                     fields="ProviderIds", groupItems="true")
        for item in items or []:
            entry = idx.by_jf.get(item.get("SeriesId") or item["Id"])
            if not entry or entry.key in keys:
                continue
            keys.add(entry.key)
            out.append(library.card_from_entry(entry, user))
    return out[:20]


# ---------- "à découvrir" under Films / Séries (infinite) ----------

# Genre chips come from the library (French names); TMDB needs its own ids, which differ for films and series.
TMDB_GENRE_IDS = {
    "movie": {"Action": 28, "Aventure": 12, "Action & Aventure": 28, "Animation": 16, "Comédie": 35, "Crime": 80,
              "Documentaire": 99, "Drame": 18, "Familial": 10751, "Enfants": 10751, "Fantastique": 14, "Histoire": 36,
              "Horreur": 27, "Musique": 10402, "Mystère": 9648, "Romance": 10749, "Science-Fiction": 878,
              "Science-Fiction & Fantastique": 878, "SF & Fantastique": 878, "Téléfilm": 10770, "Thriller": 53, "Guerre": 10752,
              "Guerre & Politique": 10752, "Western": 37},
    "tv": {"Action & Aventure": 10759, "Action": 10759, "Aventure": 10759, "Animation": 16, "Comédie": 35, "Crime": 80,
           "Documentaire": 99, "Drame": 18, "Familial": 10751, "Enfants": 10762, "Mystère": 9648, "Thriller": 9648,
           "Horreur": 9648, "Actualités": 10763, "Téléréalité": 10764, "Science-Fiction & Fantastique": 10765,
           "Science-Fiction": 10765, "Fantastique": 10765, "SF & Fantastique": 10765, "Feuilleton": 10766, "Talk-show": 10767,
           "Guerre & Politique": 10768, "Guerre": 10768, "Western": 37},
}


async def discover(clients: Clients, settings: Settings, user: User, media_type: str, page: int,
                   genre: str | None, min_rating: float | None = None, lb: str | None = None) -> dict:
    """Titles not on the server, to keep scrolling after the library: this profile's recommendations first
    (page 1), then what is popular on TMDB, page after page. Same genre filter as the chips. With a Letterboxd
    filter: the Letterboxd films that match it and are not on the server, to request."""
    idx = await library.index(clients, user)
    genre = library.genre_key(genre) if genre else None
    genre_id = TMDB_GENRE_IDS[media_type].get(genre) if genre else None
    if genre and genre_id is None:
        return {"items": [], "page": page, "hasMore": False}
    lb_on = media_type == "movie" and letterboxd.allowed(user)
    if lb and lb_on and lb != "unwatched":
        return await _letterboxd_discover(clients, user, idx, lb, page, genre_id, min_rating)
    # Films already seen on Letterboxd are not suggestions.
    lb_seen = {f"movie:{t}" for t, f in letterboxd.films(user).items() if f.watched} if lb_on else set()
    results: list[dict] = []
    if page == 1:
        try:
            _, p = await reco.for_user(clients, settings, user, idx, lambda: _history_tmdb(clients, settings, user, idx))
            mine = [r for r in p.to_request if r.get("mediaType") == media_type]
            if genre_id:
                mine = [r for r in mine if genre_id in (r.get("genreIds") or [])]
            if min_rating:
                mine = [r for r in mine if (r.get("voteAverage") or 0) >= min_rating]
            results.extend(mine[:24])
        except Upstream:
            pass
    kind = "movies" if media_type == "movie" else "tv"
    taste = await _taste(clients, settings, user, idx)

    async def load(n: int) -> dict:
        params: dict[str, Any] = {"page": n, "sortBy": "popularity.desc", "voteCountGte": 150}
        if genre_id:
            params["genre"] = genre_id
        if min_rating:
            params["voteAverageGte"] = min_rating
        return await cache.get(("discover-page", kind, n, genre_id, min_rating), 3600,
                               lambda: clients.seerr("GET", f"/discover/{kind}", params=params))

    # Good titles only (see reco.acceptable): a page can lose most of its results, so read on until there is
    # enough to show (the app asks for the page after the last one read).
    last, pages = page, 1
    while True:
        data = await load(last)
        pages = min(data.get("totalPages") or 1, 200)
        results.extend({**r, "mediaType": media_type} for r in data.get("results", []))
        cards = await _filter_tmdb(clients, user, idx, [r for r in results if reco.acceptable(r, taste)
                                                        and f"{media_type}:{r.get('id')}" not in lb_seen], 60, set())
        if len(cards) >= 12 or last >= pages or last - page >= 3:
            break
        last += 1
    return {"items": cards, "page": last, "hasMore": last < pages}


# ---------- library browsing ----------

GENRE_FR = library.GENRE_FR


# One genre list: series genres ("Action & Aventure", "Science-Fiction & Fantastique") and film genres
# ("Action", "Aventure", "Science-Fiction", "Fantastique") used to be listed side by side — one entry per family now,
# which matches all its members. A single name (older TV apps) still filters on just that name.
GENRE_GROUPS = {
    "Action & Aventure": {"Action", "Aventure", "Action & Aventure"},
    "SF & Fantastique": {"Science-Fiction", "Fantastique", "Science-Fiction & Fantastique"},
    "Guerre": {"Guerre", "Guerre & Politique"},
    "Familial": {"Familial", "Enfants"},
}
GROUP_OF = {member: group for group, members in GENRE_GROUPS.items() for member in members}
USUAL_GENRES = {"Action & Aventure", "Animation", "Comédie", "Crime", "Documentaire", "Drame", "Familial", "Horreur",
                "Romance", "SF & Fantastique", "Thriller", "Mystère", "Guerre", "Histoire", "Western"}


def genre_members(genre: str) -> set[str]:
    return GENRE_GROUPS.get(genre, {genre})


def genres_fr(item: dict) -> set[str]:
    return {GENRE_FR.get(g, g) for g in (item.get("Genres") or [])}

async def browse(clients: Clients, user: User, media_type: str, sort: str, genre: str | None,
                 start: int, limit: int, min_rating: float | None = None, lb: str | None = None,
                 uhd: bool = False, settings: Settings | None = None) -> dict:
    idx = await library.index(clients, user)
    entries = [e for e in idx.by_key.values() if e.media_type == media_type]
    if uhd and settings:       # "4K" filter: the version this profile plays is in 4K
        ids = await uhd_ids(settings)
        entries = [e for e in entries if e.pick(user.prefs.lang)[1].get("Id") in ids]
    lbf = letterboxd.films(user) if media_type == "movie" else {}     # Letterboxd has films only
    if lb and letterboxd.allowed(user) and media_type == "movie":
        entries = [e for e in entries if letterboxd.keep(lbf.get(e.tmdb) if e.tmdb else None, lb)]
    if min_rating:
        entries = [e for e in entries if (library.rating_of(e.pick(user.prefs.lang)[1]) or 0) >= min_rating]
    if genre:
        genre = library.genre_key(genre)
        members = genre_members(genre)
        entries = [e for e in entries if any(members & genres_fr(v) for v in e.versions.values())]

    def item(e: library.Entry) -> dict:
        return e.pick(user.prefs.lang)[1]

    if sort == "lb" and lbf:   # their Letterboxd stars, then the most recently watched
        def stars(e: library.Entry) -> tuple:
            f = lbf.get(e.tmdb) if e.tmdb else None
            return (f.rating or 0, f.date or "") if f else (-1, "")
        entries.sort(key=stars, reverse=True)
    elif sort == "rating":     # best rated first
        entries.sort(key=lambda e: library.rating_of(item(e)) or 0, reverse=True)
    elif sort == "title":
        entries.sort(key=lambda e: (item(e).get("SortName") or item(e).get("Name") or "").lower())
    elif sort == "year":
        entries.sort(key=lambda e: item(e).get("ProductionYear") or 0, reverse=True)
    elif sort == "runtime":    # shortest first (a show: its episodes' length); unknown lengths last
        entries.sort(key=lambda e: item(e).get("RunTimeTicks") or 10**15)
    else:  # added
        entries.sort(key=lambda e: max(v.get("DateCreated") or "" for v in e.versions.values()), reverse=True)
    # The library's genres plus the usual ones (a genre with nothing on the server still has "À découvrir").
    genres = sorted({GROUP_OF.get(g, g) for e in idx.by_key.values() if e.media_type == media_type
                     for v in e.versions.values() for g in genres_fr(v)} - {"Téléfilm"} | USUAL_GENRES, key=catalog.norm)
    page = entries[start : start + limit]
    return {"total": len(entries), "genres": [library.genre_label(g) for g in genres],
            "items": [library.card_from_entry(e, user) for e in page]}


def _uhd_ids(db_path: str) -> set[str]:
    """Jellyfin ids of the films in 4K and of the series with at least one episode in 4K (jellyfin.db, read-only)."""
    import sqlite3
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10)
    try:
        rows = conn.execute("SELECT Id FROM BaseItems WHERE Type LIKE '%.Movie' AND Width >= 3200 "
                            "UNION SELECT DISTINCT SeriesId FROM BaseItems WHERE Type LIKE '%.Episode' AND Width >= 3200 "
                            "AND SeriesId IS NOT NULL").fetchall()
    finally:
        conn.close()
    return {r[0].replace("-", "").lower() for r in rows}


async def uhd_ids(settings: Settings) -> set[str]:
    async def load() -> set[str]:
        return await asyncio.to_thread(_uhd_ids, settings.jellyfin_db)
    try:
        return await cache.get(("uhd-ids",), 600, load)
    except Exception:          # no jellyfin.db mount: the filter keeps nothing rather than failing the page
        return set()


async def _letterboxd_discover(clients: Clients, user: User, idx: Index, lb: str, page: int, genre_id: int | None,
                               min_rating: float | None) -> dict:
    """Films with a Letterboxd filter, after the server's: the matching Letterboxd films not on the server (best
    rated, then most recently watched first), to request."""
    films = [f for f in letterboxd.films(user).values() if letterboxd.keep(f, lb) and f"movie:{f.tmdb}" not in idx.by_key]
    films.sort(key=lambda f: (f.rating or 0, f.date or ""), reverse=True)
    size = 24
    chunk = films[(page - 1) * size : page * size]
    await _prefetch([tmdb.details(clients, "movie", f.tmdb) for f in chunk])
    cards = []
    for f in chunk:
        try:
            d = await tmdb.details(clients, "movie", f.tmdb)
        except Upstream:
            continue
        if genre_id and genre_id not in [g.get("id") for g in d.get("genres") or []]:
            continue
        if min_rating and (d.get("voteAverage") or 0) < min_rating:
            continue
        cards.append(library.card_from_tmdb({**d, "mediaType": "movie"}, idx, user))
    return {"items": cards, "page": page, "hasMore": page * size < len(films)}


def _letterboxd_rows(user: User, idx: Index) -> list[tuple[str, str, list[dict]]]:
    """Home: the Letterboxd watchlist films that are on the server (most recently added first), and the films they
    gave 5 stars to, to watch again (another order each day)."""
    films = letterboxd.films(user)
    if not films:
        return []
    on = [(f, idx.by_key[f"movie:{t}"]) for t, f in films.items() if f"movie:{t}" in idx.by_key]
    watch = sorted((x for x in on if x[0].watchlist), key=lambda x: x[0].date or "", reverse=True)
    five = sorted((x for x in on if (x[0].rating or 0) >= 5), key=lambda x: x[0].tmdb)
    random.Random(f"{user.id}:{dt.date.today()}").shuffle(five)
    return [("lb-watchlist", t("Your Letterboxd watchlist"), [library.card_from_entry(e, user) for _, e in watch[:30]]),
            ("lb-five", t("Watch your 5 stars again"), [library.card_from_entry(e, user) for _, e in five[:30]])]


# ---------- details ----------

async def details(clients: Clients, settings: Settings, user: User, media_type: str, tmdb_id: int) -> dict:
    idx = await library.index(clients, user)
    try:
        d = await tmdb.details(clients, media_type, tmdb_id)
    except Upstream as exc:
        raise HTTPException(404, t("Not found on TMDB")) from exc
    entry = idx.by_key.get(f"{media_type}:{tmdb_id}")
    card = library.card_from_tmdb({**d, "mediaType": media_type}, idx, user)
    out: dict[str, Any] = {
        **card,
        "overview": d.get("overview"),
        "tagline": d.get("tagline"),
        "genres": [library.genre_label(library.GENRE_FR.get(g["name"], g["name"])) for g in d.get("genres", [])],
        "rating": d.get("voteAverage"),
        "runtime": d.get("runtime") or (d.get("episodeRunTime") or [None])[0],
        "originalLanguage": d.get("originalLanguage"),
        "originalTitle": d.get("originalTitle") or d.get("originalName"),
        "backdrop": card.get("backdrop") or library.tmdb_image(d.get("backdropPath"), "w1280"),
        "cast": [{"name": c["name"], "character": c.get("character"),
                  "photo": library.tmdb_image(c.get("profilePath"), "w185")}
                 for c in (d.get("credits") or {}).get("cast", [])[:12]],
        "requestLangs": user.langs,
        "defaultRequestLang": user.prefs.lang,
    }
    # IMDb rating (IMDb's public dataset): the id comes from Jellyfin when we have the title, else from TMDB.
    imdb_id = d.get("imdbId") or (d.get("externalIds") or {}).get("imdbId")
    if entry and not imdb_id:
        for item in entry.versions.values():
            imdb_id = imdb_id or (item.get("ProviderIds") or {}).get("Imdb")
    out["imdb"] = imdb.rating(imdb_id)
    from . import extras
    out["trailer"] = await _trailer(clients, media_type, tmdb_id, d, user.prefs.lang)
    if users.meta_lang(user, d.get("originalLanguage")) == "en":      # English for this profile (French originals: no)
        try:
            den = await tmdb.details(clients, media_type, tmdb_id, "en")
            out["overview"] = den.get("overview") or out["overview"]
            out["tagline"] = den.get("tagline") or out["tagline"]
            if not entry:
                out["title"] = den.get("title") or den.get("name") or out["title"]
        except Upstream:
            pass
    if entry:
        _, base = entry.pick(user.prefs.lang)
        out["logo"] = library.pictures(entry.key, user).get("logo") or library.jf_image(base, "Logo")
        out["officialRating"] = base.get("OfficialRating")
    out["seasons"] = []          # films: always present, the clients can rely on it
    out["inMyList"] = out["key"] in store.mylist_keys(user.id)
    rating, seen_elsewhere = store.feedback(user.id).get(out["key"], (None, False))
    out["myRating"], out["seenElsewhere"] = rating, seen_elsewhere
    # Who made it ("Director" for a film, "Created by" for a series).
    if media_type == "movie":
        crew = (d.get("credits") or {}).get("crew") or []
        out["directors"] = list(dict.fromkeys(c["name"] for c in crew if c.get("job") == "Director" and c.get("name")))[:3]
        if letterboxd.allowed(user):
            out["letterboxd"] = letterboxd.info(letterboxd.films(user).get(tmdb_id))
    else:
        out["creators"] = [c["name"] for c in d.get("createdBy") or [] if c.get("name")][:3]
    out["studios"] = studios.for_details(d, media_type)       # "Studio Ghibli", "HBO" (search link on the page)
    info = d.get("mediaInfo") or {}
    dl = None
    if card["status"] != "available" and library.requested_for(user, media_type, tmdb_id, info):
        dl = await requests.arr_download(clients, media_type, user.prefs.lang, tmdb_id) or requests.download_info(info)
    if dl:
        out["status"], out["download"] = "downloading", dl
    if media_type == "movie":
        from . import sagas
        try:
            out["saga"] = await sagas.for_detail(clients, user, d, out["key"])
        except Upstream:
            out["saga"] = None
        rel = tmdb.release_state(d)
        out["release"] = rel
        if rel["state"] != "released" and out["status"] in ("missing", "requested"):
            out["releaseNote"] = release_texts(rel, out["status"] == "requested")[2]
            if out["status"] == "missing":
                out["status"] = "cinema" if rel["state"] == "cinema" else "upcoming"
        if entry:
            lang, item = entry.pick(user.prefs.lang)
            out["playback"] = {"itemId": item["Id"], **playback_langs(user, d.get("originalLanguage"), lang)}
            out["resumePct"] = card.get("playedPct")
            out["positionTicks"] = (item.get("UserData") or {}).get("PlaybackPositionTicks") or 0
    else:
        have: dict[int, int] = {}
        if entry:
            lang, item = entry.pick(user.prefs.lang)
            have = await requests.library_seasons(clients, user, item["Id"])
            out["seriesJellyfinId"] = item["Id"]
            out["playbackLangs"] = playback_langs(user, d.get("originalLanguage"), lang)
            out["nextUp"] = await next_up(clients, user, item["Id"])
            # TMDB's seasons on screen, TheTVDB's in the files (JUJUTSU KAISEN, Tokyo Ghoul… see seasons.py).
            lay = await seasons_mod.layout(clients, tmdb_id, d, user=user, series_jf_id=item["Id"])
            if lay:
                have = {n: len(eps) for n, eps in lay.by_tmdb(await requests.library_episodes(clients, user, item["Id"])).items()}
                nu = out["nextUp"]
                if nu and (m := lay.tmdb(nu.get("season"), nu.get("episode"))):
                    out["nextUp"] = {**nu, "season": m[0], "episode": m[1] if m[1] is not None else nu.get("episode")}
        # Seasons requested in this person's language only (a VO request is not one for a VF-only profile).
        mine = library.requested_for(user, "tv", tmdb_id, info)
        season_status = {s["seasonNumber"]: s for s in info.get("seasons", [])} if mine else {}
        for r in info.get("requests") or []:
            if r.get("status") in (1, 2) and library.version_of("tv", r.get("serverId")) == user.prefs.lang:
                for rs in r.get("seasons") or []:
                    season_status.setdefault(rs.get("seasonNumber"), {"status": 2})
        for row in store.query("SELECT seasons FROM direct_requests WHERE media_type='tv' AND tmdb_id=? AND lang=?",
                               (tmdb_id, user.prefs.lang)):
            for n in json.loads(row[0]):
                season_status[n] = {"status": 2}
        today = tmdb.today()
        seasons = []
        for s in d.get("seasons", []):
            n = s["seasonNumber"]
            if n == 0:
                continue
            total = s.get("episodeCount") or 0
            got = have.get(n, 0)
            air = s.get("airDate") or ""
            if got and got >= total:
                st = "available"
            elif got:
                st = "partial"
            elif season_status.get(n, {}).get("status") in (2, 3):
                st = "requested"
            elif not air or air > today:
                st = "upcoming"
            else:
                st = "missing"
            seasons.append({"number": n, "name": s.get("name"), "episodes": total, "inLibrary": got,
                            "airDate": air or None, "status": st,
                            "poster": library.tmdb_image(s.get("posterPath"))})
        out["seasons"] = seasons
        nxt = d.get("nextEpisodeToAir")
        if nxt:
            out["nextEpisode"] = {"season": nxt.get("seasonNumber"), "episode": nxt.get("episodeNumber"),
                                  "airDate": nxt.get("airDate")}
    return out


async def _trailer(clients: Clients, media_type: str, tmdb_id: int, d: dict, lang: str) -> dict | None:
    """The trailer in the version's language: the dub's for a dubbed version; else the original one (for Korean,
    Japanese… the English one first — usually subtitled — then the original). TMDB only returns the videos of the
    language asked, so each is a separate (cached) lookup; the other languages are the fallback."""
    from . import extras
    orig = d.get("originalLanguage") or "en"
    dub = users.VERSION_AUDIO.get(lang, "original")
    vo_langs = [orig] if orig in ("en", "fr") else ["en", orig]
    order = ([dub] + vo_langs) if dub != "original" else (vo_langs + [tmdb.LANG])
    for code in dict.fromkeys(order):
        try:
            details = d if code == tmdb.LANG else await tmdb.details(clients, media_type, tmdb_id, code)
        except Upstream:
            continue
        found = extras.pick_trailer(details, dub if dub != "original" and code == dub else None)
        if found:
            return found
    return None


async def after(clients: Clients, user: User, media_type: str, tmdb_id: int) -> dict:
    """"Continue with…" at the end of a movie or of a show's last episode: the next movie of its collection when it is
    on the server, else the first title like it that is on the server and not watched yet. Never started by itself."""
    key = f"{media_type}:{tmdb_id}"
    if media_type == "movie":
        try:
            d = await tmdb.details(clients, "movie", tmdb_id)
            from . import sagas
            saga = await sagas.for_detail(clients, user, d, key)
        except Upstream:
            saga = None
        if saga and saga.get("index"):
            nxt = next((c for c in saga["parts"][saga["index"]:] if c.get("status") == "available" and not c.get("played")), None)
            if nxt:
                return {"card": nxt, "reason": t("Next in {name}", name=saga["name"])}
    for c in await similar(clients, user, media_type, tmdb_id):
        if c.get("status") == "available" and not c.get("played") and c.get("key") != key:
            return {"card": c, "reason": t("In the same spirit")}
    return {"card": None}


async def similar(clients: Clients, user: User, media_type: str, tmdb_id: int) -> list[dict]:
    """"Titres similaires" on a title page ("More like this"): TMDB recommendations re-ranked by fame and
    rating (page 1 alone is obscure), library titles shown as playable, cinema-only films left out."""
    idx = await library.index(clients, user)
    try:
        recos = await tmdb.recommendations(clients, media_type, tmdb_id)
    except Upstream:
        return []
    try:
        src = await tmdb.details(clients, media_type, tmdb_id)
    except Upstream:
        src = {}
    lang = src.get("originalLanguage")
    own_title = (src.get("title") or src.get("name") or "").lower()
    # Films: crossed with MovieLens (what the same people liked), see reco.py.
    signals: dict[int, tuple[int | None, float | None]] = {}
    pool: dict[int, dict] = {}
    for i, r in enumerate(recos):
        if r.get("id") not in pool:
            pool[r["id"]] = {**r, "mediaType": r.get("mediaType", media_type)}
            signals[r["id"]] = (i, None)
    # Crossed with MovieLens (films) and Trakt (series and films): what the same people liked / watched.
    near = (movielens.similar(tmdb_id, 30) if media_type == "movie" else []) + await trakt.related(media_type, tmdb_id)
    await _prefetch([tmdb.details(clients, media_type, tid) for tid, _ in near if tid not in pool])
    for tid, sim in near:
        if tid not in pool:
            try:
                pool[tid] = reco.as_result(await tmdb.details(clients, media_type, tid), media_type)
            except Upstream:
                continue
        rank, before = signals.get(tid, (None, None))
        signals[tid] = (rank, max(before or 0.0, sim) + (0.25 * min(before, sim) if before else 0.0))
    ranked = sorted((r for r in pool.values() if reco.acceptable(r, None, also_lang=lang)
                     and (r.get("title") or r.get("name") or "").lower() != own_title),     # Whiplash's short film
                    key=lambda r: -reco.score_for_seed(r, *signals[r["id"]]))
    disliked = {k for k, (r, _) in store.feedback(user.id).items() if r == -1}
    ranked = [r for r in ranked if f"{r.get('mediaType') or media_type}:{r.get('id')}" not in disliked]
    return await _mixed_cards(clients, user, idx, ranked, 18, {f"{media_type}:{tmdb_id}"})


_PLACEHOLDER = re.compile(r"^(Épisode|Episode)\s+\d+$", re.I)


def _near_day(a: str, b: str) -> bool:
    """Same air date, give or take a day (time zones between TMDB, TheTVDB and Jellyfin)."""
    try:
        return abs((dt.date.fromisoformat(a[:10]) - dt.date.fromisoformat(b[:10])).days) <= 1
    except ValueError:
        return False


async def season_episodes(clients: Clients, user: User, tmdb_id: int, season: int) -> list[dict]:
    """A season's episodes, whether or not they are on the server: TMDB's list (title, still,
    synopsis, air date) merged with the library's (playable, progress). Missing ones are "available": false."""
    idx = await library.index(clients, user)
    lang = users.meta_lang(user, frtext.original(f"tv:{tmdb_id}"))
    try:
        tm_eps = (await tmdb.season(clients, tmdb_id, season, lang)).get("episodes") or []
    except Upstream:
        tm_eps = []
    entry = idx.by_key.get(f"tv:{tmdb_id}")
    lib: list[dict] = []
    if entry:
        _, item = entry.pick(user.prefs.lang)
        lay = await seasons_mod.layout(clients, tmdb_id, user=user, series_jf_id=item["Id"])
        if lay:
            # This TMDB season's files may sit in other TheTVDB seasons (JUJUTSU KAISEN S1 = TheTVDB S1-S4):
            # gather them, numbered as TMDB numbers them.
            for tv_season in lay.tvdb_seasons([season]):
                for ep in await episodes(clients, user, item["Id"], tv_season):
                    m = lay.tmdb(ep["season"], ep["episode"])
                    if ep["available"] and m and m[0] == season:
                        lib.append({**ep, "season": season, "episode": m[1], "episodeEnd": None})
        else:
            lib = [e for e in await episodes(clients, user, item["Id"], season) if e["available"]]
    by_num: dict[int, dict] = {}
    for ep in lib:
        if ep.get("episode") is not None:
            for n in range(ep["episode"], (ep.get("episodeEnd") or ep["episode"]) + 1):
                by_num[n] = ep
    # The files follow TheTVDB's numbering (Sonarr), TMDB sometimes counts a season differently: The Office S6 has the
    # two-part "Niagara" and "The Delivery" as one episode each on TMDB, so every number after them pointed at another
    # episode. When most same-number pairs aired on different days, match on the air date instead.
    pairs = [(e.get("airDate"), by_num[e["episodeNumber"]].get("airDate")) for e in tm_eps if e.get("episodeNumber") in by_num]
    pairs = [(a, b) for a, b in pairs if a and b]
    by_date = bool(pairs) and sum(1 for a, b in pairs if not _near_day(a, b)) > len(pairs) * 0.2
    today = tmdb.today()
    out: list[dict] = []
    used: set[str] = set()
    for e in tm_eps:
        n = e.get("episodeNumber")
        name = e.get("name") if e.get("name") and not _PLACEHOLDER.match(e["name"]) else None
        if by_date:
            same_day = [x for x in lib if e.get("airDate") and x.get("airDate") and _near_day(x["airDate"], e["airDate"])]
            same_day.sort(key=lambda x: (x["jellyfinId"] in used, abs((x.get("episode") or 0) - (n or 0))))
            ep = same_day[0] if same_day else None
        else:
            ep = by_num.get(n)
        if ep:
            if ep["jellyfinId"] in used:        # double episode, already listed
                continue
            used.add(ep["jellyfinId"])
            if lang == "fr":
                ep = {**ep, "title": name or ep["title"], "overview": e.get("overview") or ep["overview"]}
            out.append({**ep, "overview": ep["overview"] or e.get("overview")})
        else:
            air = e.get("airDate")
            out.append({
                "jellyfinId": None, "season": season, "episode": n, "episodeEnd": None, "title": name or t("Episode {n}", n=n),
                "overview": e.get("overview") or None, "thumb": library.tmdb_image(e.get("stillPath"), "w300"),
                "runtimeTicks": (e.get("runtime") or 0) * 600_000_000 or None, "airDate": air,
                "played": False, "playedPct": 0, "available": False,
                "status": "upcoming" if not air or air > today else "missing",
            })
    out.extend(ep for ep in lib if ep["jellyfinId"] not in used)    # numbering TMDB does not know
    out.sort(key=lambda x: (x.get("episode") is None, x.get("episode") or 0))
    return out


def _episode_ref(ep: dict) -> dict:
    ud = ep.get("UserData") or {}
    return {"jellyfinId": ep["Id"], "season": ep.get("ParentIndexNumber"), "episode": ep.get("IndexNumber"),
            "title": ep.get("Name"), "playedPct": round((ud.get("PlayedPercentage") or 0) / 100, 3),
            "positionTicks": ud.get("PlaybackPositionTicks") or 0}


async def next_up(clients: Clients, user: User, series_jf_id: str) -> dict | None:
    """Episode the play button should start: in-progress/next one, else the first available episode."""
    data = await clients.jf_get(user.token, "/Shows/NextUp", userId=user.id, seriesId=series_jf_id, limit=1,
                                enableResumable="true", enableRewatching="false", enableUserData="true")
    items = data.get("Items", [])
    if items:
        return {**_episode_ref(items[0]), "resume": True}
    data = await clients.jf_get(user.token, f"/Shows/{series_jf_id}/Episodes", userId=user.id, isMissing="false",
                                limit=1, enableUserData="true")
    items = [e for e in data.get("Items", []) if e.get("LocationType") != "Virtual"]
    return {**_episode_ref(items[0]), "resume": False} if items else None


async def details_jf(clients: Clients, user: User, jf_id: str) -> dict:
    """Items without a TMDB id: straight from Jellyfin."""
    idx = await library.index(clients, user)
    entry = idx.by_jf.get(jf_id)
    if not entry:
        raise HTTPException(404, t("Not found"))
    if entry.tmdb:
        return {"redirect": entry.key}
    card = library.card_from_entry(entry, user)
    lang, item = entry.pick(user.prefs.lang)
    full = await clients.jf_get(user.token, f"/Items/{item['Id']}", userId=user.id)
    card |= {"inMyList": card["key"] in store.mylist_keys(user.id),
             "overview": full.get("Overview"), "genres": library.genre_labels(full),
             "originalLanguage": full.get("OriginalLanguage"), "requestLangs": []}
    if entry.media_type == "movie":
        card["playback"] = {"itemId": item["Id"], **playback_langs(user, full.get("OriginalLanguage"), lang)}
    else:
        card["seriesJellyfinId"] = item["Id"]
        card["playbackLangs"] = playback_langs(user, full.get("OriginalLanguage"), lang)
        card["nextUp"] = await next_up(clients, user, item["Id"])
        seasons = await requests.library_seasons(clients, user, item["Id"])
        card["seasons"] = [{"number": n, "name": t("Season {n}", n=n), "episodes": c, "inLibrary": c, "status": "available"}
                           for n, c in sorted(seasons.items())]
    return card


async def episodes(clients: Clients, user: User, series_jf_id: str, season: int) -> list[dict]:
    data = await clients.jf_get(user.token, f"/Shows/{series_jf_id}/Episodes", userId=user.id, season=season,
                                fields="Overview," + quality.FIELDS, enableUserData="true")
    out = []
    for ep in data.get("Items", []):
        ud = ep.get("UserData") or {}
        missing = ep.get("LocationType") == "Virtual"
        out.append({
            "jellyfinId": ep["Id"], "season": ep.get("ParentIndexNumber"), "episode": ep.get("IndexNumber"),
            "episodeEnd": ep.get("IndexNumberEnd"),          # double episodes: "4-5"
            "title": ep.get("Name"), "overview": ep.get("Overview"),
            "thumb": library.jf_image(ep, "Primary", 270), "runtimeTicks": ep.get("RunTimeTicks"),
            "airDate": (ep.get("PremiereDate") or "")[:10] or None,
            "played": bool(ud.get("Played")), "playedPct": round((ud.get("PlayedPercentage") or 0) / 100, 3),
            "available": not missing, "quality": None if missing else quality.episode(ep),
        })
    return out


# ---------- search ----------

def _entry_names(entry: library.Entry) -> list[str]:
    names = set()
    for item in entry.versions.values():
        names.add(catalog.norm(item.get("Name")))
        names.add(catalog.norm(item.get("OriginalTitle")))
    return sorted(n for n in names if n)


async def _requestable_card(clients: Clients, r: dict, idx, user: User) -> dict:
    return (await mark_release(clients, [library.card_from_tmdb(r, idx, user)]))[0]


# ---------- films still in cinemas ----------

_MONTHS = {"fr": ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre",
                  "novembre", "décembre"],
           "en": ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
                  "November", "December"]}


def fr_date(iso: str | None, year: bool = False) -> str:
    """"2026-09-04" -> "4 septembre" / "September 4" (or with the year), in the profile's language."""
    if not iso or len(iso) < 10:
        return ""
    d = dt.date.fromisoformat(iso[:10])
    if LANG.get() == "fr":
        return f"{d.day} {_MONTHS['fr'][d.month - 1]}" + (f" {d.year}" if year else "")
    return f"{_MONTHS['en'][d.month - 1]} {d.day}" + (f", {d.year}" if year else "")


def short_date(iso: str) -> str:
    """"2026-09-04" -> "04/09" (French) / "9/4" (English)."""
    d = dt.date.fromisoformat(iso[:10])
    return f"{d:%d/%m}" if LANG.get() == "fr" else f"{d.month}/{d.day}"


def release_texts(rel: dict, requested: bool = False) -> tuple[str, str, str]:
    """(card badge, card subtitle, title-page note) for a film not watchable at home yet."""
    home, cinema = rel.get("homeDate"), rel.get("cinemaDate")
    online = t("online release planned on {date}", date=fr_date(home, True)) if home else t("online release date not announced yet")
    then = (t("Requested: it will be downloaded by itself as soon as it is out online.")
            if requested else t("You can request it already: it will be downloaded by itself as soon as it is out online."))
    if rel["state"] == "cinema":
        since = t(" since {date}", date=fr_date(cinema)) if cinema else ""
        return (t("In cinemas"), t("In cinemas · online on {date}", date=fr_date(home)) if home else t("In cinemas · not online yet"),
                t("In cinemas{since}, not online yet ({online}). {then}", since=since, online=online, then=then))
    when = t("on {date}", date=fr_date(cinema, True)) if cinema else t("soon")
    return (t("Out on {date}", date=fr_date(cinema)) if cinema else t("Not out yet"),
            t("In cinemas {when}", when=when) if cinema else t("Not out yet"),
            t("Not out yet: in cinemas {when} ({online}). {then}", when=when, online=online, then=then))


async def mark_release(clients: Clients, cards: list[dict]) -> list[dict]:
    """Films only in cinemas (or not out yet), wherever they show up (search, Ma liste, Mes demandes, sagas…):
    a clear "Au cinéma" label and when they come out online, instead of a plain "À demander" / "Demandé"."""
    todo = [c for c in cards if c.get("mediaType") == "movie" and c.get("tmdbId")
            and c.get("status") in ("missing", "requested", "cinema", "upcoming")]
    states = await _gather(*(tmdb.movie_release_state(clients, c["tmdbId"], f"{c['year']}-12-31" if c.get("year") else None)
                             for c in todo))
    for c, rel in zip(todo, states):
        if not rel or rel["state"] == "released":
            continue
        badge, subtitle, _ = release_texts(rel, c["status"] == "requested")
        c["badge"] = badge
        if c["status"] == "requested":
            c["subtitle"] = subtitle.replace(t("In cinemas · "), t("In cinemas · requested, ")) if rel["state"] == "cinema" else subtitle
        else:
            c["status"] = rel["state"]
            c["subtitle"] = subtitle
    return cards


async def search(clients: Clients, user: User, query: str, page: int = 1) -> dict:
    """Word prefixes match ("bre" -> Breaking Bad), the best-known titles come first.

    Actor, director or series creator names work too ("tom hanks", "nolan"): their films and series join the
    results (people.py), and `people` says whose titles they are.

    Page 1: what is on the server, then the best titles to request. Pages 2+ (endless scrolling): more titles to
    request: the rest of the ranked list, then Seerr's next pages (the app drops the ones it already shows)."""
    idx = await library.index(clients, user)
    q = catalog.norm(query)
    lib_res, tmdb_first, studio_res = await _gather(
        clients.jf_get(user.token, "/Items", userId=user.id, searchTerm=query, recursive="true",
                       includeItemTypes="Movie,Series", limit=60, fields="ProviderIds") if page == 1 else _none(),
        tmdb.search_raw(clients, query, 1),
        studios.scored(clients, query),        # "ghibli", "disney", "netflix" -> their films and series
    )
    studio_found, studio_names, by_studio = studio_res or (None, [], {})
    tmdb_all, tmdb_pages = tmdb_first or ([], 1)
    tmdb_res = tmdb.titles_only(tmdb_all)
    # A company that is not a listed studio and merely has the query as its name ("dune" -> the company "Dùne"):
    # only when no title is called that ("tokuma shoten", from a title page's link).
    if studio_found and not studio_found.get("listed") and any(
            catalog.match_level(catalog.names_of(r), q) >= 2 for r in tmdb_res):
        studio_found, studio_names, by_studio = None, [], {}

    # To request: the popular-titles index, Seerr's full-text results and the named people's titles, ranked.
    pool: dict[str, tuple[float, dict]] = {}
    for score, it in catalog.search(query, 60):
        pool[f"{it['mediaType']}:{it['id']}"] = (score, it)
    for r in tmdb_res:
        key = f"{r['mediaType']}:{r['id']}"
        score = catalog.score_pop(r) + catalog.MATCH_BONUS[catalog.match_level(catalog.names_of(r), q)]
        prev = pool.get(key)
        pool[key] = (max(score, prev[0]) if prev else score, r)   # Seerr's copy knows if it was requested
    best_title = max((score for score, _ in pool.values()), default=0.0)
    people_found, by_person = await people.titles(clients, tmdb_all, query, best_title)
    for key, (score, c) in (by_person | by_studio).items():
        prev = pool.get(key)
        pool[key] = (max(score, prev[0]), prev[1]) if prev else (score, c)
    ranked = [r for key, (_, r) in sorted(pool.items(), key=lambda kv: kv[1][0], reverse=True)
              if key not in idx.by_key]

    if page > 1:
        start = PAGE_SIZE * (page - 1)
        more: list[dict] = ranked[start:start + PAGE_SIZE]
        if page <= tmdb_pages:
            try:
                more += (await tmdb.search_page(clients, query, page))[0]
            except Upstream:
                pass
        seen: set[str] = set()
        cards = [await _requestable_card(clients, r, idx, user) for r in more
                 if (k := f"{r['mediaType']}:{r['id']}") not in idx.by_key and k not in seen and not seen.add(k)]
        return {"library": [], "requestable": cards, "page": page,
                "hasMore": page < tmdb_pages or len(ranked) > start + PAGE_SIZE}

    # On the server: Jellyfin's matches, our own prefix scan of this person's libraries, the named people's titles.
    lib_scores: dict[str, float] = {}
    candidates = [idx.by_jf.get(i["Id"]) for i in (lib_res or {}).get("Items", [])] + list(idx.by_key.values())
    for entry in candidates:
        if not entry or entry.key in lib_scores:
            continue
        level = catalog.match_level(_entry_names(entry), q)
        if level >= 2 or (level == 1 and len(q) >= 4):
            lib_scores[entry.key] = (catalog.popularity(entry.key) or 1.0) + catalog.MATCH_BONUS[level]
    for key, (score, _) in (by_person | by_studio).items():
        if key in idx.by_key:
            lib_scores[key] = max(score, lib_scores.get(key, score))
    # The studio's titles on the server beyond its best-known ones: Jellyfin's "Studios" (TMDB's company names).
    if studio_found and studio_names:
        try:
            more = await clients.jf_get(user.token, "/Items", userId=user.id, studios="|".join(studio_names), recursive="true",
                                        includeItemTypes="Movie,Series", limit=200, fields="ProviderIds")
        except Upstream:
            more = None
        for item in (more or {}).get("Items", []):
            entry = idx.by_jf.get(item["Id"])
            if entry and entry.key not in lib_scores:
                lib_scores[entry.key] = (catalog.popularity(entry.key) or 1.0) + studios.BONUS_UNLISTED
    in_library = [library.card_from_entry(idx.by_key[k], user)
                  for k in sorted(lib_scores, key=lib_scores.get, reverse=True)[:200 if studio_found else 60]]

    requestable = [await _requestable_card(clients, r, idx, user) for r in ranked[:PAGE_SIZE]]
    return {"library": in_library, "requestable": requestable, "page": 1, "people": people_found,
            "studios": [{"name": studio_found["name"]}] if studio_found else [],
            "hasMore": tmdb_pages > 1 or len(ranked) > PAGE_SIZE}


PAGE_SIZE = 40      # titles to request per search page


async def _none() -> None:
    return None


# ---------- calendar ----------

async def calendar(clients: Clients, settings: Settings, user: User, days: int) -> list[dict]:
    idx = await library.index(clients, user)
    followed: set[int] = set(await _followed_series(clients, settings, user, idx))
    start = dt.date.today()
    end = start + dt.timedelta(days=days)
    sources = await _gather(*[
        clients.arr("sonarr", lang, "/calendar", start=start.isoformat(), end=end.isoformat(),
                    includeSeries="true", unmonitored="true")
        for lang in settings.sonarr
    ])
    seen: set[tuple] = set()
    out = []
    for lang, eps in zip(list(settings.sonarr), sources):
        for ep in eps or []:
            series = ep.get("series") or {}
            tmdb_id = series.get("tmdbId")
            k = (tmdb_id, ep.get("seasonNumber"), ep.get("episodeNumber"))
            if not tmdb_id or tmdb_id not in followed or k in seen:
                continue
            seen.add(k)
            poster = next((i.get("remoteUrl") for i in series.get("images", []) if i.get("coverType") == "poster"), None)
            out.append({
                "key": f"tv:{tmdb_id}", "tmdbId": tmdb_id, "title": series.get("title"),
                "season": ep.get("seasonNumber"), "episode": ep.get("episodeNumber"),
                "episodeTitle": ep.get("title"), "airDateUtc": ep.get("airDateUtc"),
                "hasFile": ep.get("hasFile"), "monitored": ep.get("monitored"), "poster": poster,
            })
    out.sort(key=lambda e: e["airDateUtc"] or "")
    return out


async def _followed_series(clients: Clients, settings: Settings, user: User, idx: Index) -> list[int]:
    async def compute() -> list[int]:
        hist = await _history_tmdb(clients, settings, user, idx)
        horizon = (dt.date.today() - dt.timedelta(days=2 * 365)).isoformat()
        ids = {t for t, h in hist.items() if h.last_played[:10] >= horizon}
        if user.seerr_id is not None:
            try:
                data = await clients.seerr("GET", f"/user/{user.seerr_id}/requests", params={"take": 100})
                ids |= {(r.get("media") or {}).get("tmdbId") for r in data.get("results", []) if r.get("type") == "tv"}
            except Upstream:
                pass
        return sorted(i for i in ids if i)

    return await cache.get(("followed", user.id), 900, compute)


# ---------- random ----------

async def random_pick(clients: Clients, user: User, media_type: str | None) -> dict:
    """An unwatched title from the person's own-language libraries (falls back to all)."""
    idx = await library.index(clients, user)
    pool = [e for e in idx.by_key.values()
            if (media_type is None or e.media_type == media_type)
            and user.prefs.lang in e.versions
            and not (e.versions[user.prefs.lang].get("UserData") or {}).get("Played")]
    if not pool:
        pool = [e for e in idx.by_key.values() if media_type is None or e.media_type == media_type]
    if not pool:
        raise HTTPException(404, t("Empty library"))
    return library.card_from_entry(random.choice(pool), user)
