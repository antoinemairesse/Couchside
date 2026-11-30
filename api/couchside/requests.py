"""Requests: create them (Seerr, or straight in a version's Radarr/Sonarr when Seerr cannot), list and follow them."""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import time
from typing import Any

from fastapi import HTTPException

from .i18n import t
from . import library, store, tmdb
from . import seasons as season_map
from .cache import cache
from .clients import Clients, Upstream
from .config import Arr, Settings
from .users import User

NOT_FOUND_AFTER = dt.timedelta(hours=24)

# Seerr enums.
REQ_PENDING, REQ_APPROVED, REQ_DECLINED, REQ_FAILED, REQ_COMPLETED = 1, 2, 3, 4, 5
MEDIA_AVAILABLE, MEDIA_PARTIAL = 5, 4


def parse_time(ts: str | None) -> dt.datetime | None:
    if not ts:
        return None
    try:
        return dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


async def library_episodes(clients: Clients, user: User, series_jf_id: str) -> dict[int, set[int]]:
    """Season number -> numbers of the episodes with a file, for one Jellyfin series."""
    async def load() -> dict[int, set[int]]:
        data = await clients.jf_get(user.token, f"/Shows/{series_jf_id}/Episodes", userId=user.id,
                                    isMissing="false", fields="")
        out: dict[int, set[int]] = {}
        for ep in data.get("Items", []):
            if ep.get("LocationType") == "Virtual":
                continue
            s = ep.get("ParentIndexNumber") or 0
            if s > 0:
                first = ep.get("IndexNumber") or 0
                out.setdefault(s, set()).update(range(first, (ep.get("IndexNumberEnd") or first) + 1))
        return out

    return await cache.get(("season-eps", user.token, series_jf_id), 120, load)


async def library_seasons(clients: Clients, user: User, series_jf_id: str) -> dict[int, int]:
    """Season number -> episodes with a file, for one Jellyfin series."""
    return {s: len(eps) for s, eps in (await library_episodes(clients, user, series_jf_id)).items()}


# Download progress comes from Radarr / Sonarr themselves: Seerr follows downloads only on servers with "sync" on
# (often off) and never sees the requests sent straight to Radarr/Sonarr — "My requests" stayed on
# "Searching" for the whole download.
ARR_KINDS = {"movie": "radarr", "tv": "sonarr"}


async def arr_snapshot(clients: Clients) -> dict[str, Any]:
    """Every Radarr/Sonarr queue by (media type, version, TMDB id), and what each one already has on disk."""
    async def one(media_type: str, lang: str) -> tuple[str, str, list, list]:
        kind = ARR_KINDS[media_type]
        extra = {"includeMovie": "true"} if kind == "radarr" else {"includeSeries": "true", "includeEpisode": "true"}
        queue, library = await asyncio.gather(clients.arr(kind, lang, "/queue", pageSize=500, **extra),
                                              clients.arr(kind, lang, "/movie" if kind == "radarr" else "/series"))
        return media_type, lang, queue.get("records") or [], library or []

    async def load() -> dict[str, Any]:
        queues: dict[tuple[str, str, int], list[dict]] = {}
        on_disk: dict[tuple[str, str, int], dict] = {}
        pairs = [(mt, lang) for mt in ARR_KINDS for lang in (clients.s.radarr if mt == "movie" else clients.s.sonarr)]
        results = await asyncio.gather(*(one(mt, lang) for mt, lang in pairs), return_exceptions=True)
        for res in results:
            if isinstance(res, BaseException):     # one instance down: the others still count
                continue
            media_type, lang, records, library = res
            for r in records:
                tmdb_id = (r.get("movie") or r.get("series") or {}).get("tmdbId")
                if tmdb_id:
                    queues.setdefault((media_type, lang, tmdb_id), []).append(r)
            for m in library:
                if m.get("tmdbId"):
                    on_disk[(media_type, lang, m["tmdbId"])] = m
        return {"queues": queues, "on_disk": on_disk}

    return await cache.get(("arr-snapshot",), 10, load)


# Finished, but Radarr/Sonarr will not import it on their own (an anime pack whose files say "- 01" for season 2
# reads as season 1): it waits for a manual import — it is not "being added to the library".
IMPORT_STUCK = {"importBlocked", "importFailed"}


def _queue_info(records: list[dict], seasons: list[int] | None) -> dict | None:
    if seasons:
        records = [r for r in records if (r.get("seasonNumber") or (r.get("episode") or {}).get("seasonNumber")) in seasons] or records
    # A season pack is one record per episode, each carrying the whole download's size: count each download once.
    downloads = list({r.get("downloadId") or r.get("id"): r for r in records}.values())
    if not downloads:
        return None
    size = sum(r.get("size") or 0 for r in downloads)
    left = sum(r.get("sizeleft") or 0 for r in downloads)
    etas = [r["estimatedCompletionTime"] for r in downloads if r.get("estimatedCompletionTime") and (r.get("sizeleft") or 0) > 0]
    states = {(r.get("status") or "").lower() for r in downloads}
    tracked = {r.get("trackedDownloadState") for r in downloads}
    if tracked & IMPORT_STUCK and "downloading" not in states:
        state = "blocked"
    elif tracked <= {"importPending", "importing", "imported"} or (size and not left):
        state = "importing"
    elif any(r.get("trackedDownloadStatus") in ("warning", "error") for r in downloads) and "downloading" not in states:
        state = "warning"
    elif "downloading" in states:
        state = "downloading"
    elif states <= {"paused"}:
        state = "paused"
    else:
        state = "queued"
    return {
        "progress": round(1 - left / size, 3) if size else 0.0,
        "eta": max(etas) if etas else None,
        "items": len(downloads),
        "state": state,
    }


async def arr_download(clients: Clients, media_type: str, lang: str, tmdb_id: int,
                       seasons: list[int] | None = None) -> dict | None:
    """What Radarr/Sonarr (that language) are downloading for this title, or None."""
    try:
        snap = await arr_snapshot(clients)
    except Upstream:
        return None
    return _queue_info(snap["queues"].get((media_type, lang, tmdb_id)) or [], seasons)


async def _arr_item(clients: Clients, media_type: str, lang: str, tmdb_id: int) -> dict | None:
    """The Radarr movie / Sonarr series (that language) for this title, or None."""
    try:
        return (await arr_snapshot(clients))["on_disk"].get((media_type, lang, tmdb_id))
    except Upstream:
        return None


def _season_stats(series: dict) -> dict[int, dict]:
    return {s.get("seasonNumber"): s.get("statistics") or {} for s in series.get("seasons") or []}


def tvdb_seasons(series: dict | None, seasons: list[int]) -> list[int]:
    """Seerr asks for TMDB season numbers, Sonarr and the library count TheTVDB's. Anime differ: Tokyo Ghoul has
    4 seasons on TMDB but 3 on TheTVDB (:re is one 24-episode season 3), so "S4" could never arrive and the
    request stayed unfinished forever. Seasons Sonarr does not know are dropped."""
    if not series or not seasons:
        return seasons
    known = {n for n, st in _season_stats(series).items() if n and (st.get("totalEpisodeCount") or 0) > 0}
    return [n for n in seasons if n in known] or seasons


def _missing_episodes(series: dict | None, seasons: list[int]) -> int:
    """Monitored, already aired episodes of these seasons that Sonarr still has no file for."""
    if not series:
        return 0
    stats = _season_stats(series)
    wanted = seasons or [n for n in stats if n]
    return sum(max(0, (stats.get(n, {}).get("episodeCount") or 0) - (stats.get(n, {}).get("episodeFileCount") or 0))
               for n in wanted)


def _has_files(m: dict | None, media_type: str, seasons: list[int] | None) -> bool:
    """Imported by Radarr/Sonarr (Jellyfin lists it within a minute or two)."""
    if not m:
        return False
    if media_type == "movie":
        return bool(m.get("hasFile"))
    files = {n: st.get("episodeFileCount") or 0 for n, st in _season_stats(m).items()}
    wanted = seasons or [n for n in files if n]
    return bool(wanted) and all(files.get(n, 0) > 0 for n in wanted)


async def library_progress(clients: Clients, user: User, idx: library.Index, media_type: str, lang: str,
                           tmdb_id: int, seasons: list[int]) -> tuple[str | None, dict | None, list[int]]:
    """Where a request stands in the library and Radarr/Sonarr of its language:
    ("available" | "downloading" | "partial" | None, download, the requested seasons as asked, in TMDB numbering)."""
    item = await _arr_item(clients, media_type, lang, tmdb_id)
    entry = idx.by_key.get(f"{media_type}:{tmdb_id}")
    jf = entry.versions[lang] if entry and lang in entry.versions else None
    in_all = in_any = bool(jf)          # every requested season / at least one of them in the library
    tv_seasons = seasons
    if media_type == "tv":
        lay = await season_map.layout(clients, tmdb_id, user=user, series_jf_id=jf["Id"] if jf else None)
        # Seerr asks for TMDB seasons, Sonarr and the files count TheTVDB's (see seasons.py).
        tv_seasons = (lay.tvdb_seasons(seasons) or seasons) if lay and seasons else tvdb_seasons(item, seasons)
        if jf:
            have = await library_episodes(clients, user, jf["Id"])
            got, wanted = (lay.by_tmdb(have), seasons) if lay else (have, tv_seasons)
            if wanted:
                in_all, in_any = all(got.get(n) for n in wanted), any(got.get(n) for n in wanted)
            else:
                in_all = in_any = bool(have)
    missing = _missing_episodes(item, tv_seasons) if media_type == "tv" else 0
    if in_all and not missing:
        return "available", None, seasons
    if dl := await arr_download(clients, media_type, lang, tmdb_id, tv_seasons):
        return "downloading", dl, seasons
    if not missing and _has_files(item, media_type, tv_seasons):
        return "downloading", IMPORTED, seasons        # all on disk, Jellyfin has not listed everything yet
    return ("partial" if in_any else None), None, seasons


# Downloaded and imported, Jellyfin has not listed it yet: a full bar (clients colour "downloading" blue).
IMPORTED = {"progress": 1.0, "eta": None, "items": 0, "state": "importing"}


def download_text(dl: dict) -> str:
    return t(DOWNLOAD_TEXT.get(dl.get("state") or "", STATUS_TEXT["downloading"]))


def download_info(media: dict) -> dict | None:
    items = media.get("downloadStatus") or []
    if not items:
        return None
    size = sum(i.get("size") or 0 for i in items)
    left = sum(i.get("sizeLeft") or 0 for i in items)
    etas = [i.get("estimatedCompletionTime") for i in items if i.get("estimatedCompletionTime")]
    return {
        "progress": round(1 - left / size, 3) if size else 0.0,
        "eta": max(etas) if etas else None,
        "items": len(items),
        "state": items[0].get("status"),            # downloading / paused / queued / warning ...
    }


async def request_status(clients: Clients, user: User, idx: library.Index, req: dict) -> dict[str, Any]:
    media = req.get("media") or {}
    media_type = req.get("type") or media.get("mediaType")
    tmdb_id = media.get("tmdbId")
    seasons = [s["seasonNumber"] for s in req.get("seasons") or []]
    lang = clients.s.version_of(media_type, req.get("serverId"))
    created = parse_time(req.get("createdAt"))
    out: dict[str, Any] = {"lang": lang, "seasons": seasons, "requestId": req.get("id"),
                           "createdAt": req.get("createdAt")}

    progress, dl, out["seasons"] = await library_progress(clients, user, idx, media_type, lang, tmdb_id, seasons)
    if req.get("status") == REQ_PENDING:
        out["status"] = "pending"
    elif req.get("status") == REQ_DECLINED:
        out["status"] = "declined"
    elif progress == "available" or (media.get("status") == MEDIA_AVAILABLE and progress != "partial"
                                     and lang == clients.s.default_version):   # Seerr's availability: its default servers
        out["status"] = "available"
    elif dl is not None or (dl := download_info(media)) is not None:
        out["status"], out["download"] = "downloading", dl
    elif progress == "partial" or media.get("status") == MEDIA_PARTIAL:
        out["status"] = "partial"
    elif req.get("status") == REQ_FAILED:
        out["status"] = "failed"
    elif created and dt.datetime.now(dt.timezone.utc) - created < NOT_FOUND_AFTER:
        out["status"] = "searching"
    else:
        out["status"] = "not_found"
    return out


STATUS_TEXT = {
    "pending": "Waiting for approval",
    "declined": "Declined",
    "available": "Ready to watch",
    "downloading": "Downloading",
    "failed": "Could not be sent to download",
    "partial": "Partly available — the rest is still searched for",
    "importing": "Downloaded — adding to the library…",
    "searching": "Searching",
    "not_found": "Not found yet — new try every 6 h",
}
# While "downloading": what the download itself is doing.
DOWNLOAD_TEXT = {
    "downloading": "Downloading",
    "queued": "Download queued",
    "paused": "Download paused",
    "warning": "Download slowed down — restarted by itself if it stays stuck",
    "importing": "Downloaded — adding to the library…",
    "blocked": "Downloaded — waiting for a manual check",
}


async def my_requests(clients: Clients, user: User, limit: int = 40) -> list[dict]:
    if user.seerr_id is None:
        return []
    idx = await library.index(clients, user)
    data = await clients.seerr("GET", f"/user/{user.seerr_id}/requests", params={"take": limit, "skip": 0})
    cards = []
    for req in data.get("results", []):
        media = req.get("media") or {}
        media_type, tmdb_id = req.get("type"), media.get("tmdbId")
        if not tmdb_id:
            continue
        try:
            d = await tmdb.details(clients, media_type, tmdb_id)
        except Upstream:
            continue
        st = await request_status(clients, user, idx, req)
        card = library.card_from_tmdb({**d, "mediaType": media_type}, idx, user)
        card["request"] = st
        card["status"] = {"available": "available", "downloading": "downloading"}.get(st["status"], "requested")
        label = download_text(st["download"]) if st.get("download") else t(STATUS_TEXT[st["status"]])
        if st["seasons"]:
            label = f"{'S' + ', S'.join(map(str, st['seasons']))} · {label}"
        card["subtitle"] = label
        cards.append(card)
    # Requests that went straight to Radarr/Sonarr.
    for media_type, tmdb_id, lang, seasons_json, created in store.query(
            "SELECT media_type, tmdb_id, lang, seasons, created FROM direct_requests WHERE user_id=? ORDER BY created DESC", (user.id,)):
        if any(c["key"] == f"{media_type}:{tmdb_id}" and (c.get("request") or {}).get("lang") == lang for c in cards):
            continue
        try:
            d = await tmdb.details(clients, media_type, tmdb_id)
        except Upstream:
            continue
        progress, dl, seasons = await library_progress(clients, user, idx, media_type, lang, tmdb_id, json.loads(seasons_json))
        when = dt.datetime.fromtimestamp(created, dt.timezone.utc)
        status = progress or ("searching" if dt.datetime.now(dt.timezone.utc) - when < NOT_FOUND_AFTER else "not_found")
        available = status == "available"
        card = library.card_from_tmdb({**d, "mediaType": media_type}, idx, user)
        card["request"] = {"status": status, "lang": lang, "seasons": seasons, "createdAt": when.isoformat(), "download": dl}
        card["status"] = "available" if available else "downloading" if dl else "requested"
        label = download_text(dl) if dl else t(STATUS_TEXT[status])
        card["subtitle"] = (f"{'S' + ', S'.join(map(str, seasons))} · " if seasons else "") + label
        cards.append(card)
    cards.sort(key=lambda c: (c.get("request") or {}).get("createdAt") or "", reverse=True)
    return cards


# ---------- creation ----------

async def create(clients: Clients, settings: Settings, user: User, media_type: str, tmdb_id: int,
                 seasons: list[int] | None, lang: str) -> dict:
    if lang not in user.langs:
        raise HTTPException(403, t("This version is not available to this profile"))
    if user.seerr_id is None:
        raise HTTPException(403, t("This profile has no Seerr account"))
    if media_type == "tv" and not seasons:
        raise HTTPException(400, t("Pick at least one season"))
    body: dict[str, Any] = {"mediaType": media_type, "mediaId": tmdb_id, "is4k": False}
    if media_type == "tv":
        body["seasons"] = seasons
    default_lang = settings.default_version
    try:
        if lang == default_lang:
            # As the person: Seerr applies their own approval rules and quotas.
            result = await clients.seerr("POST", "/request", as_user=user.seerr_id, json=body)
        else:
            # Seerr ignores serverId from non-admins: send as admin on their behalf. Only people allowed
            # to auto-approve may do this, so it never skips an approval they would have needed.
            if not user.can_auto_approve(media_type):
                raise HTTPException(403, t("Requests in this version are for profiles without approval"))
            server_id = settings.server_id(lang, media_type)
            if server_id is None:
                # Seerr does not know this version's Radarr / Sonarr: without a serverId it would use its default
                # one, the other version's. Straight to this version's own instead (below).
                raise Upstream("seerr", 400, "no Seerr server for this version")
            body |= {"serverId": server_id, "userId": user.seerr_id}
            result = await clients.seerr("POST", "/request", json=body)
        if not (result or {}).get("id"):
            # 202 "No seasons available to request": Seerr created nothing, because an older request still covers
            # these seasons, even after their files were lost (a request for S13 blocked by an older S11-S14 one
            # that stayed "approved" after a disk failure), and the app
            # still answered OK.
            raise Upstream("seerr", 202, str((result or {}).get("message") or "no request created"))
        via = "seerr"
    except Upstream as exc:
        # Seerr keeps one standard version per title: once one language is requested it refuses the other (a VO
        # request blocked the dubbed one). Then straight to that language's Radarr/Sonarr, for people Seerr
        # would auto-approve anyway, and remembered here so it shows as requested and in "My requests".
        allowed = (202, 409) if lang == default_lang else (202, 400, 403, 409, 500)   # default version: only "already requested"
        if exc.status not in allowed or not user.can_auto_approve(media_type):
            if exc.status == 202:
                raise HTTPException(409, t("Already requested, waiting for approval")) from exc
            raise HTTPException(502, t("Seerr refused the request ({status})", status=exc.status)) from exc
        if exc.status == 202 and media_type == "tv":
            seasons = await missing_seasons(clients, lang, tmdb_id, seasons or [])
            if not seasons:
                raise HTTPException(409, t("Already on the server: it shows in the app within a few minutes")) from exc
        result = await add_to_arr_directly(clients, settings, media_type, tmdb_id, seasons or [], lang)
        store.execute("INSERT OR REPLACE INTO direct_requests(user_id, media_type, tmdb_id, lang, seasons, created) VALUES(?,?,?,?,?,?)",
                      (user.id, media_type, tmdb_id, lang, json.dumps(sorted(seasons or [])), time.time()))
        via = "arr"
    cache.invalidate(lambda k: k[:1] in (("tmdb",), ("seasons",)) and tmdb_id in k)
    if media_type == "tv":
        season_map.after_request(clients, lang, tmdb_id, seasons or [])
    return {"ok": True, "via": via, "requestId": (result or {}).get("id")}


async def missing_seasons(clients: Clients, lang: str, tmdb_id: int, seasons: list[int]) -> list[int]:
    """The requested TMDB seasons with at least one aired episode missing in Sonarr (that language).
    Season statistics cannot tell: an unmonitored season with no file counts 0 of 0."""
    series = (await arr_snapshot(clients))["on_disk"].get(("tv", lang, tmdb_id))
    if not series:
        return list(seasons)
    lay = await season_map.layout(clients, tmdb_id)
    now = dt.datetime.now(dt.timezone.utc)
    episodes = await clients.arr("sonarr", lang, "/episode", seriesId=series["id"])
    missing = {e["seasonNumber"] for e in episodes
               if not e.get("hasFile") and (aired := parse_time(e.get("airDateUtc"))) and aired <= now}
    out = []
    for n in seasons:
        tvdb = set(lay.tvdb_seasons([n]) if lay else [n])
        if not tvdb or tvdb & missing:      # unknown on the TheTVDB side: let Sonarr decide
            out.append(n)
    return out


async def _arr_call(clients: Clients, kind: str, arr: Arr, method: str, path: str, **kw: Any) -> Any:
    """One Radarr/Sonarr API call (errors name the service as "radarr" / "sonarr")."""
    return await clients._send(kind, method, f"{arr.url}/api/v3{path}", headers={"X-Api-Key": arr.key}, **kw)


async def add_to_arr_directly(clients: Clients, settings: Settings, media_type: str, tmdb_id: int,
                              seasons: list[int], lang: str) -> dict:
    """Do what Seerr would do, straight in Radarr/Sonarr for that language."""
    if (settings.radarr if media_type == "movie" else settings.sonarr).get(lang) is None:
        raise HTTPException(400, t("This version has no Radarr") if media_type == "movie" else t("This version has no Sonarr"))
    seerr_settings = await clients.seerr("GET", f"/settings/{'radarr' if media_type == 'movie' else 'sonarr'}")
    if not seerr_settings:     # a 500 (IndexError) before: Seerr knows no Radarr / Sonarr server
        raise HTTPException(400, t("Seerr has no Radarr") if media_type == "movie" else t("Seerr has no Sonarr"))
    sid = settings.server_id(lang, media_type)
    server = next((s for s in seerr_settings if s["id"] == sid), None) or next(
        (s for s in seerr_settings if s.get("isDefault") and not s.get("is4k")), seerr_settings[0])
    if media_type == "movie":
        arr = settings.radarr[lang]
        existing = await _arr_call(clients, "radarr", arr, "GET", "/movie", params={"tmdbId": tmdb_id})
        if existing:
            movie = existing[0]
            if not movie.get("hasFile") and not movie.get("monitored"):
                # Its file was deleted (and the film unmonitored): watched again, with today's profile, as Seerr
                # does (asked again in 4K after deleting the 1080p).
                movie |= {"monitored": True, "qualityProfileId": server["activeProfileId"]}
                await _arr_call(clients, "radarr", arr, "PUT", f"/movie/{movie['id']}", json=movie)
            await _arr_call(clients, "radarr", arr, "POST", "/command", json={"name": "MoviesSearch", "movieIds": [movie["id"]]})
            return {"id": movie["id"]}
        movie = await _arr_call(clients, "radarr", arr, "GET", "/movie/lookup/tmdb", params={"tmdbId": tmdb_id})
        movie |= {
            "qualityProfileId": server["activeProfileId"],
            "rootFolderPath": server["activeDirectory"],
            "monitored": True,
            "minimumAvailability": server.get("minimumAvailability") or "released",
            "addOptions": {"searchForMovie": True},
        }
        return await _arr_call(clients, "radarr", arr, "POST", "/movie", json=movie)

    arr = settings.sonarr[lang]
    d = await tmdb.details(clients, "tv", tmdb_id)
    tvdb = (d.get("externalIds") or {}).get("tvdbId")
    if not tvdb:
        raise HTTPException(404, t("Show unknown to TheTVDB, it cannot be added"))
    existing = await _arr_call(clients, "sonarr", arr, "GET", "/series", params={"tvdbId": tvdb})
    if existing:
        series = existing[0]
        for s in series["seasons"]:
            if s["seasonNumber"] in seasons:
                s["monitored"] = True
        series["monitored"] = True
        await _arr_call(clients, "sonarr", arr, "PUT", f"/series/{series['id']}", json=series)
        for n in seasons:
            await _arr_call(clients, "sonarr", arr, "POST", "/command", json={"name": "SeasonSearch", "seriesId": series["id"], "seasonNumber": n})
        return {"id": series["id"]}
    lookup = await _arr_call(clients, "sonarr", arr, "GET", "/series/lookup", params={"term": f"tvdb:{tvdb}"})
    if not lookup:
        raise HTTPException(404, t("Show not found in Sonarr"))
    series = lookup[0]
    is_anime = any(k.get("name") == "anime" for k in (d.get("keywords") or []))
    series |= {
        "qualityProfileId": (server.get("activeAnimeProfileId") if is_anime else None) or server["activeProfileId"],
        "rootFolderPath": (server.get("activeAnimeDirectory") if is_anime else None) or server["activeDirectory"],
        "seriesType": "anime" if is_anime else "standard",
        "seasonFolder": True,
        "monitored": True,
        "monitorNewItems": "none",
        "tags": (server.get("animeTags") if is_anime else server.get("tags")) or [],
        "seasons": [{"seasonNumber": s["seasonNumber"], "monitored": s["seasonNumber"] in seasons}
                    for s in series.get("seasons", [])],
        # Same options as Seerr: season flags decide what is monitored.
        "addOptions": {"searchForMissingEpisodes": True, "ignoreEpisodesWithFiles": True},
    }
    return await _arr_call(clients, "sonarr", arr, "POST", "/series", json=series)
