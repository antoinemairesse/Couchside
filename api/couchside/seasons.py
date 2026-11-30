"""TMDB and TheTVDB do not always cut a series into the same seasons, anime above all:
  - JUJUTSU KAISEN: TMDB has ONE 59-episode season, TheTVDB four. Asking for "Saison 1" got TheTVDB's S1 (24 episodes)
    and nothing in the app could ask for the rest;
  - Tokyo Ghoul: TMDB counts :re as seasons 3 and 4, TheTVDB as one 24-episode season 3. "Saison 4" never looked
    downloaded, and a request for it asked Sonarr for a season it does not have.
The app shows TMDB's seasons (titles, pictures, synopses) while Seerr, Sonarr, the files and Jellyfin follow TheTVDB.
`layout()` aligns both episode lists on their air dates; it returns None when both sides use the same seasons (nearly
every series), so nothing changes for them. `sync_request()` makes Sonarr monitor the TheTVDB seasons that hold the
requested TMDB ones (Seerr passes TMDB season numbers to Sonarr unchanged)."""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import time
from dataclasses import dataclass
from typing import Any

from . import store, tmdb
from .cache import cache
from .clients import Clients, Upstream

log = logging.getLogger("couchside.seasons")
ONE_DAY = dt.timedelta(days=1)


@dataclass
class Layout:
    to_tmdb: dict[tuple[int, int], tuple[int, int | None]]   # TheTVDB (season, episode) -> TMDB (season, episode)

    def tmdb(self, season: int | None, episode: int | None) -> tuple[int, int | None] | None:
        """TMDB (season, episode) of a TheTVDB episode; episode None when TMDB has no matching one."""
        if season is None or episode is None:
            return None
        hit = self.to_tmdb.get((season, episode))
        if hit:
            return hit
        before = [(e, v) for (s, e), v in self.to_tmdb.items() if s == season and e <= episode]
        return (max(before)[1][0], None) if before else None

    def tvdb_seasons(self, tmdb_seasons: list[int]) -> list[int]:
        """TheTVDB seasons holding episodes of these TMDB seasons."""
        wanted = set(tmdb_seasons)
        return sorted({s for (s, _), (ts, _) in self.to_tmdb.items() if ts in wanted})

    def by_tmdb(self, have: dict[int, set[int]]) -> dict[int, set[tuple[int, int]]]:
        """Library episodes (TheTVDB season -> numbers) grouped by TMDB season."""
        out: dict[int, set[tuple[int, int]]] = {}
        for s, eps in have.items():
            for e in eps:
                m = self.tmdb(s, e)
                if m:
                    out.setdefault(m[0], set()).add((s, e))
        return out

    def tmdb_numbers(self, have: dict[int, set[int]]) -> dict[int, set[int]]:
        """Same, as TMDB episode numbers (episodes TMDB does not list are left out)."""
        out: dict[int, set[int]] = {}
        for s, eps in have.items():
            for e in eps:
                m = self.tmdb(s, e)
                if m and m[1] is not None:
                    out.setdefault(m[0], set()).add(m[1])
        return out


def _day(s: str | None) -> dt.date | None:
    try:
        return dt.date.fromisoformat((s or "")[:10])
    except ValueError:
        return None


def align(tv_eps: list[tuple[int, int, str | None]], tm_eps: list[tuple[int, int, str | None]]) -> Layout | None:
    """(season, episode, air date) on both sides -> Layout, or None when every episode stays in its own season.
    Both lists are walked in order: same air date (± 1 day, time zones) = same episode. Two TheTVDB episodes on one
    TMDB episode (a double) or episodes without a date follow their neighbour's season."""
    tv = sorted((s, e, _day(a)) for s, e, a in tv_eps if s and s > 0 and e is not None)
    tm = [x for x in sorted((s, e, _day(a)) for s, e, a in tm_eps if s and s > 0 and e) if x[2]]
    out: dict[tuple[int, int], tuple[int, int | None]] = {}
    j = 0
    for s, e, d in tv:
        if d is None:
            continue
        while j < len(tm) and tm[j][2] < d - ONE_DAY:
            j += 1
        if j < len(tm) and abs((tm[j][2] - d).days) <= 1:
            out[(s, e)] = (tm[j][0], tm[j][1])
            j += 1
    if not out:
        return None
    first = next(out[(s, e)][0] for s, e, _ in tv if (s, e) in out)
    prev = None
    for s, e, _ in tv:
        if (s, e) in out:
            prev = out[(s, e)][0]
        else:
            out[(s, e)] = (prev if prev is not None else first, None)
    if all(ts == s for (s, _), (ts, _) in out.items()):
        return None
    return Layout(out)


def may_differ(tm: dict[int, int], tv: dict[int, int]) -> bool:
    """Cheap test before fetching every season: a TheTVDB season TMDB does not have (JUJUTSU KAISEN), or one much
    longer than TMDB's season of the same number (Tokyo Ghoul S3: 24 vs 12). Double episodes (The Office 26 vs 24)
    do not count: they stay in their season and season_episodes() already pairs them by air date."""
    tm = {n: c for n, c in tm.items() if n and c}
    tv = {n: c for n, c in tv.items() if n and c}
    if not tm or not tv:
        return False
    if set(tv) - set(tm):
        return True
    return any(c >= tm.get(n, 0) * 1.5 and c - tm.get(n, 0) >= 4 for n, c in tv.items())


async def _sonarr_series(clients: Clients, tmdb_id: int) -> tuple[str, dict] | None:
    from . import requests                                     # requests imports this module
    snap = await requests.arr_snapshot(clients)
    for lang in reversed(list(clients.s.sonarr)):
        if s := snap["on_disk"].get(("tv", lang, tmdb_id)):
            return lang, s
    return None


async def layout(clients: Clients, tmdb_id: int, d: dict | None = None, *, user: Any = None,
                 series_jf_id: str | None = None) -> Layout | None:
    """How this series' TheTVDB episodes (Sonarr, else the user's library) fall into TMDB's seasons; None = same
    seasons on both sides, or nothing to compare. Never raises."""
    try:
        if d is None:
            d = await tmdb.details(clients, "tv", tmdb_id)
        tm = {s["seasonNumber"]: s.get("episodeCount") or 0 for s in d.get("seasons") or [] if s.get("seasonNumber")}
        found = await _sonarr_series(clients, tmdb_id)
        if found:
            tv = {s["seasonNumber"]: (s.get("statistics") or {}).get("totalEpisodeCount") or 0
                  for s in found[1].get("seasons") or [] if s.get("seasonNumber")}
        elif user is not None and series_jf_id:
            from . import requests
            tv = await requests.library_seasons(clients, user, series_jf_id)
        else:
            return None
        if not may_differ(tm, tv):
            return None

        async def load() -> Layout | None:
            if found:
                lang, series = found
                raw = await clients.arr("sonarr", lang, "/episode", seriesId=series["id"])
                tv_eps = [(e["seasonNumber"], e["episodeNumber"], e.get("airDate")) for e in raw]
            else:
                data = await clients.jf_get(user.token, f"/Shows/{series_jf_id}/Episodes", userId=user.id, fields="")
                tv_eps = [(e.get("ParentIndexNumber") or 0, e.get("IndexNumber"), e.get("PremiereDate"))
                          for e in data.get("Items", [])]
            numbers = sorted(tm)
            seasons = await asyncio.gather(*(tmdb.season(clients, tmdb_id, n) for n in numbers))
            tm_eps = [(n, e.get("episodeNumber"), e.get("airDate"))
                      for n, s in zip(numbers, seasons) for e in s.get("episodes") or []]
            return align(tv_eps, tm_eps)

        return await cache.get(("season-layout", tmdb_id), 3600, load)
    except Upstream as exc:
        log.warning("season layout tv:%s unavailable: %s", tmdb_id, exc)
        return None


# ---------- Sonarr follows the TMDB seasons people asked for ----------

async def _sonarr(clients: Clients, lang: str, method: str, path: str, **kw: Any) -> Any:
    arr = clients.s.sonarr.get(lang)
    if arr is None:
        return None
    return await clients._send(f"sonarr_{lang}", method, f"{arr.url}/api/v3{path}", headers={"X-Api-Key": arr.key}, **kw)


async def sync_request(clients: Clients, lang: str, tmdb_id: int, tmdb_seasons: list[int]) -> bool:
    """Make Sonarr (that language) monitor — and search — the TheTVDB seasons holding the requested TMDB seasons.
    Each season is handled once (a season unmonitored by hand later stays so). False = Sonarr does not have the
    series yet, try again later."""
    from . import requests
    if not tmdb_seasons:
        return True
    series = (await requests.arr_snapshot(clients))["on_disk"].get(("tv", lang, tmdb_id))
    if not series:
        return False
    lay = await layout(clients, tmdb_id)
    if not lay:
        return True
    done = {r[0] for r in store.query("SELECT tvdb_season FROM season_sync WHERE lang=? AND tmdb_id=?", (lang, tmdb_id))}
    todo = [n for n in lay.tvdb_seasons(tmdb_seasons) if n not in done]
    if not todo:
        return True
    full = await _sonarr(clients, lang, "GET", f"/series/{series['id']}")
    changed = [s["seasonNumber"] for s in full.get("seasons") or [] if s["seasonNumber"] in todo and not s.get("monitored")]
    if changed:
        for s in full["seasons"]:
            if s["seasonNumber"] in changed:
                s["monitored"] = True
        full["monitored"] = True
        await _sonarr(clients, lang, "PUT", f"/series/{full['id']}", json=full)
        for n in changed:
            await _sonarr(clients, lang, "POST", "/command", json={"name": "SeasonSearch", "seriesId": full["id"], "seasonNumber": n})
        log.info("tv:%s %s: TMDB seasons %s = TheTVDB %s, now monitoring + searching %s",
                 tmdb_id, lang, tmdb_seasons, lay.tvdb_seasons(tmdb_seasons), changed)
    store.batch([("INSERT OR IGNORE INTO season_sync(lang, tmdb_id, tvdb_season, at) VALUES(?,?,?,?)",
                  [(lang, tmdb_id, n, time.time()) for n in todo])])
    cache.invalidate(lambda k: k[:1] == ("arr-snapshot",))
    return True


_tasks: set[asyncio.Task] = set()


def after_request(clients: Clients, lang: str, tmdb_id: int, tmdb_seasons: list[int]) -> None:
    """Right after a request: Seerr adds the series to Sonarr within seconds, then the seasons are fixed."""
    async def run() -> None:
        for _ in range(12):
            await asyncio.sleep(20)
            try:
                if await sync_request(clients, lang, tmdb_id, tmdb_seasons):
                    return
            except Upstream as exc:
                log.warning("season sync tv:%s: %s", tmdb_id, exc)
    task = asyncio.create_task(run())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def sync_all(clients: Clients) -> None:
    """Every TV request of the last 60 days (Seerr, and those sent straight to Sonarr)."""
    since = time.time() - 60 * 86400
    wanted: dict[tuple[str, int], set[int]] = {}
    data = await clients.seerr("GET", "/request", params={"take": 100, "skip": 0, "sort": "added", "filter": "all"})
    for r in data.get("results") or []:
        media = r.get("media") or {}
        created = _day(r.get("createdAt"))
        if r.get("type") != "tv" or r.get("status") not in (2, 5) or not media.get("tmdbId") \
                or not created or time.mktime(created.timetuple()) < since:
            continue
        if not clients.s.manages("tv", r.get("serverId")):
            continue     # a Sonarr no version declares: never touch the default version's for it
        lang = clients.s.version_of("tv", r.get("serverId"))
        wanted.setdefault((lang, media["tmdbId"]), set()).update(s["seasonNumber"] for s in r.get("seasons") or [])
    for tmdb_id, lang, seasons_json in store.query(
            "SELECT tmdb_id, lang, seasons FROM direct_requests WHERE media_type='tv' AND created>=?", (since,)):
        wanted.setdefault((lang, tmdb_id), set()).update(json.loads(seasons_json))
    for (lang, tmdb_id), seasons in wanted.items():
        try:
            await sync_request(clients, lang, tmdb_id, sorted(seasons))
        except Upstream as exc:
            log.warning("season sync tv:%s: %s", tmdb_id, exc)


async def loop(clients: Clients) -> None:
    await asyncio.sleep(90)
    while True:
        try:
            await sync_all(clients)
        except Exception:                      # never let the loop die
            log.exception("season sync failed")
        await asyncio.sleep(900)
