"""Dead requests: the files are gone and Radarr/Sonarr no longer look for them, but the request still says "approved".

Seerr never closes the requests of servers whose libraries it does not scan (a second version's), and keeps a request
"approved" after its files are deleted or lost. Such a request blocks the title: the app shows "Requested" with no
button, and Seerr refuses a new request (409 for a film, 202 "no seasons" for a series): a film deleted to get it
again in 4K, or a season lost with a dead disk, could not be asked again.

A request is dead when, in its own language, the title is gone from Radarr/Sonarr, or it has an aired episode or
the film without a file that is not monitored any more, and nothing it covers is still wanted (monitored without a
file, or downloading). Dead requests are removed from Seerr (a decline would notify the requester), and the matching
rows from direct_requests. This runs right after an admin delete, and every hour for files removed elsewhere.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import time

from . import store
from . import seasons as season_map
from .cache import cache
from .clients import Clients, Upstream
from .config import Settings

log = logging.getLogger("couchside.stale")

MIN_AGE = 2 * 3600          # Seerr adds a request to Radarr/Sonarr within seconds: a younger one is never judged
LIVE, DONE, DEAD = "live", "done", "dead"


def _created(ts: str | None) -> float:
    try:
        return dt.datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return time.time()


async def _arrs(clients: Clients) -> dict[tuple[str, str], tuple[dict[int, dict], set[int]]]:
    """(kind, lang) -> (library by TMDB id, TMDB ids in the queue). Raises if one instance does not answer: a missing
    library must never read as "removed from Radarr"."""
    async def one(kind: str, lang: str):
        extra = {"includeMovie": "true"} if kind == "radarr" else {"includeSeries": "true"}
        items, queue = await asyncio.gather(clients.arr(kind, lang, "/movie" if kind == "radarr" else "/series"),
                                            clients.arr(kind, lang, "/queue", pageSize=1000, **extra))
        lib = {m["tmdbId"]: m for m in items or [] if m.get("tmdbId")}
        queued = {(r.get("movie") or r.get("series") or {}).get("tmdbId") for r in (queue or {}).get("records") or []}
        return (kind, lang), (lib, queued)

    pairs = [("radarr", lang) for lang in clients.s.radarr] + [("sonarr", lang) for lang in clients.s.sonarr]
    return dict(await asyncio.gather(*(one(k, lang) for k, lang in pairs)))


async def _state(clients: Clients, arrs: dict, media_type: str, lang: str, tmdb_id: int, seasons: list[int]) -> str:
    lib, queued = arrs[("radarr" if media_type == "movie" else "sonarr", lang)]
    item = lib.get(tmdb_id)
    if item is None:
        return DEAD
    if tmdb_id in queued:
        return LIVE
    if media_type == "movie":
        if item.get("hasFile"):
            return DONE
        return LIVE if item.get("monitored") else DEAD
    lay = await season_map.layout(clients, tmdb_id)
    tvdb = set(lay.tvdb_seasons(seasons) if lay else seasons) if seasons else None
    now = dt.datetime.now(dt.timezone.utc)
    dead = False
    for e in await clients.arr("sonarr", lang, "/episode", seriesId=item["id"]):
        if e.get("hasFile") or e.get("seasonNumber", 0) == 0 or (tvdb is not None and e["seasonNumber"] not in tvdb):
            continue
        if item.get("monitored") and e.get("monitored"):
            return LIVE                       # still looked for (aired or not)
        aired = e.get("airDateUtc")
        if aired and _created(aired) <= now.timestamp():
            dead = True
    return DEAD if dead else DONE


async def reap(clients: Clients, settings: Settings, only: set[tuple[str, int, str]] | None = None,
               dry_run: bool = False) -> list[str]:
    """Remove the dead requests. `only` ((media type, TMDB id, lang)) = just these titles, whatever their age
    (right after an admin delete). Returns what was (or would be) removed."""
    arrs = await _arrs(clients)
    now = time.time()
    done: list[str] = []
    touched: set[int] = set()

    skip = 0
    while True:
        page = await clients.seerr("GET", "/request", params={"take": 100, "skip": skip, "filter": "all", "sort": "added"})
        results = page.get("results") or []
        for r in results:
            media = r.get("media") or {}
            media_type, tmdb_id = r.get("type"), media.get("tmdbId")
            if r.get("status") != 2 or r.get("is4k") or not tmdb_id or media_type not in ("movie", "tv"):
                continue
            lang = settings.version_of(media_type, r.get("serverId"))
            if not settings.manages(media_type, r.get("serverId")):
                continue     # a Seerr server no version declares: its titles are not in our Radarr/Sonarr
            if lang not in (settings.radarr if media_type == "movie" else settings.sonarr):
                continue
            if only is not None:
                if (media_type, tmdb_id, lang) not in only:
                    continue
            elif now - _created(r.get("createdAt")) < MIN_AGE:
                continue
            seasons = [s["seasonNumber"] for s in r.get("seasons") or []]
            try:
                if await _state(clients, arrs, media_type, lang, tmdb_id, seasons) != DEAD:
                    continue
                if not dry_run:
                    await clients.seerr("DELETE", f"/request/{r['id']}")
            except Upstream as exc:
                log.warning("stale request %s: %s", r.get("id"), exc)
                continue
            who = (r.get("requestedBy") or {}).get("displayName") or "?"
            done.append(f"seerr #{r['id']} {media_type}:{tmdb_id} {lang} {seasons or ''} ({who}, {str(r.get('createdAt'))[:10]})")
            touched.add(tmdb_id)
        skip += len(results)
        if len(results) < 100:
            break

    for media_type, tmdb_id, lang, seasons_json, created in store.query(
            "SELECT media_type, tmdb_id, lang, seasons, created FROM direct_requests"):
        if only is not None:
            if (media_type, tmdb_id, lang) not in only:
                continue
        elif now - created < MIN_AGE:
            continue
        try:
            if await _state(clients, arrs, media_type, lang, tmdb_id, json.loads(seasons_json or "[]")) != DEAD:
                continue
        except Upstream as exc:
            log.warning("stale direct request %s:%s: %s", media_type, tmdb_id, exc)
            continue
        if not dry_run:
            store.execute("DELETE FROM direct_requests WHERE media_type=? AND tmdb_id=? AND lang=?", (media_type, tmdb_id, lang))
        done.append(f"direct {media_type}:{tmdb_id} {lang}")
        touched.add(tmdb_id)

    if touched and not dry_run:
        cache.invalidate(lambda k: k == ("arr-snapshot",) or (k[:1] in (("tmdb",), ("seasons",)) and any(t in k for t in touched)))
        log.warning("stale requests removed: %s", done)
    return done


async def loop(clients: Clients, settings: Settings) -> None:
    await asyncio.sleep(300)
    while True:
        try:
            await reap(clients, settings)
        except Exception:                      # never let the loop die
            log.exception("stale request sweep failed")
        await asyncio.sleep(3600)
