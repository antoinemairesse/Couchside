"""Viewing statistics ("My stats"; the admin sees everyone's): hours watched, favourite genres, series and films,
when and on what, and the gigabytes downloaded for the titles each profile asked for.

Sources, read-only (the optional jellyfin.db mount, see config.jellyfin_db):
- Jellyfin's Playback Reporting plugin (playback_reporting.db, next to jellyfin.db): one row per playback with its
  duration, user, item, app and device. Dates are UTC. History starts the day the plugin was installed, so "All
  time" means "since then". Without the plugin, `available` is false and the page says how to get it.
- jellyfin.db (BaseItems): an episode's series, the genres, file sizes.
- Seerr: each profile's requests (what they asked for), sized with the files on the server.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import os
import re
import sqlite3
from collections import Counter, defaultdict
from typing import Any
from zoneinfo import ZoneInfo

from . import library
from .i18n import t
from .cache import cache
from .clients import Clients, Upstream
from .config import Settings
from .users import User, seerr_users

LOCAL = ZoneInfo(os.environ.get("TZ") or "UTC")   # hours of the day and days are the server's local ones
PERIODS = {"30": 30, "365": 365, "all": None}
MIN_SESSION = 60            # s: shorter playbacks (a peek, a wrong click) count in hours but not as "watched"
EPISODE_NAME = re.compile(r"^(?P<series>.+?) - s\d+e\d+", re.I)   # Playback Reporting's "The Office - s07e03 - …"


def _jf_id(db_id: str) -> str:
    return db_id.replace("-", "").lower()


def _dashed(uid: str) -> str:
    u = uid.replace("-", "").upper()
    return f"{u[:8]}-{u[8:12]}-{u[12:16]}-{u[16:20]}-{u[20:]}"


def _ro(path: str) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)


def reporting_db(settings: Settings) -> str:
    return os.path.join(os.path.dirname(settings.jellyfin_db), "playback_reporting.db")


def _plays(db_dir: str, since: dt.datetime | None) -> list[tuple]:
    """(utc datetime, user id, item id, item type, item name, app, device, seconds), oldest first."""
    path = os.path.join(db_dir, "playback_reporting.db")
    if not os.path.exists(path):
        return []
    conn = _ro(path)
    try:
        sql = ("SELECT DateCreated, UserId, ItemId, ItemType, ItemName, ClientName, DeviceName, PlayDuration "
               "FROM PlaybackActivity WHERE PlayDuration > 0")
        args: tuple = ()
        if since:
            sql += " AND DateCreated >= ?"
            args = (since.strftime("%Y-%m-%d %H:%M:%S"),)
        rows = conn.execute(sql + " ORDER BY DateCreated", args).fetchall()
    finally:
        conn.close()
    out = []
    for date, uid, item, kind, name, app, device, secs in rows:
        if (device or "").startswith("sdk_"):
            continue                    # the Android TV emulator (tests)
        try:
            when = dt.datetime.fromisoformat(date[:19]).replace(tzinfo=dt.timezone.utc)
        except ValueError:
            continue
        out.append((when, (uid or "").lower(), (item or "").lower(), kind or "", name or "", app or "", device or "", int(secs)))
    return out


def _items(db_path: str, ids: set[str]) -> dict[str, dict]:
    """Jellyfin's rows for these items and, for episodes, their series: {jf id: {type, name, series, genres}}."""
    if not ids:
        return {}
    conn = _ro(db_path)
    try:
        out: dict[str, dict] = {}
        want = [_dashed(i) for i in ids]
        for chunk in range(0, len(want), 500):
            part = want[chunk:chunk + 500]
            for db_id, kind, name, series_id, series_name, genres, ticks, tmdb in conn.execute(
                    f"SELECT Id, Type, Name, SeriesId, SeriesName, Genres, RunTimeTicks, {_TMDB} FROM BaseItems "
                    f"WHERE Id IN ({','.join('?' * len(part))})", part):
                out[_jf_id(db_id)] = {"type": (kind or "").rsplit(".", 1)[-1], "name": name, "series": _jf_id(series_id) if series_id else None,
                                      "seriesName": series_name, "genres": [g for g in (genres or "").split("|") if g],
                                      "runtime": (ticks or 0) // 10_000_000, "tmdb": tmdb}
        return out
    finally:
        conn.close()


_TMDB = "(SELECT ProviderValue FROM BaseItemProviders WHERE ItemId = BaseItems.Id AND ProviderId = 'Tmdb')"


def _by_name(db_path: str, names: set[str]) -> dict[str, dict]:
    """Genres and TMDB id of films / series still in Jellyfin under this name (the file played then was replaced)."""
    if not names:
        return {}
    conn = _ro(db_path)
    try:
        out: dict[str, dict] = {}
        want = list(names)
        for chunk in range(0, len(want), 500):
            part = want[chunk:chunk + 500]
            for name, genres, tmdb in conn.execute(
                    f"SELECT Name, Genres, {_TMDB} FROM BaseItems WHERE (Type LIKE '%.Series' OR Type LIKE '%.Movie') "
                    f"AND Name IN ({','.join('?' * len(part))})", part):
                cur = out.setdefault(name, {"genres": [], "tmdb": None})
                cur["genres"] = cur["genres"] or [g for g in (genres or "").split("|") if g]
                cur["tmdb"] = cur["tmdb"] or tmdb
        return out
    finally:
        conn.close()


def _sizes(db_path: str, wants: list[tuple[str, int, str, list[int] | None]], library_lang: dict[str, str]) -> list[int]:
    """Bytes on disk for each request (kind, TMDB id, language, seasons): the film's file, or the series' episodes of
    those seasons. Found by TMDB id in Jellyfin's own tables, in a library of the request's language."""
    conn = _ro(db_path)
    try:
        out = []
        for kind, tmdb_id, lang, seasons in wants:
            rows = conn.execute(
                "SELECT b.Id, (SELECT f.Name FROM AncestorIds a JOIN BaseItems f ON f.Id = a.ParentItemId "
                "WHERE a.ItemId = b.Id AND f.Type LIKE '%.CollectionFolder' LIMIT 1) "
                "FROM BaseItemProviders p JOIN BaseItems b ON b.Id = p.ItemId "
                "WHERE p.ProviderId = 'Tmdb' AND p.ProviderValue = ? AND b.Type LIKE ?",
                (str(tmdb_id), "%.Movie" if kind == "movie" else "%.Series")).fetchall()
            if not rows:
                out.append(0)
                continue
            same = [r for r in rows if library_lang.get(r[1] or "") == lang]
            item_id = (same or rows)[0][0]
            if kind == "movie":
                row = conn.execute("SELECT Size FROM BaseItems WHERE Id=?", (item_id,)).fetchone()
            else:
                sql = "SELECT SUM(Size) FROM BaseItems WHERE SeriesId=? AND Type LIKE '%.Episode'"
                args: list = [item_id]
                if seasons:
                    sql += f" AND ParentIndexNumber IN ({','.join('?' * len(seasons))})"
                    args += seasons
                row = conn.execute(sql, args).fetchone()
            out.append(int(row[0] or 0) if row else 0)
        return out
    finally:
        conn.close()


async def _requests(clients: Clients, settings: Settings, uid: str) -> dict:
    """What this profile asked for and how much of it is on the server (gigabytes)."""
    su = (await seerr_users(clients)).get(uid)
    if not su:
        return {"count": 0, "available": 0, "gigabytes": 0.0}

    async def load() -> list[dict]:
        data = await clients.seerr("GET", f"/user/{su['id']}/requests", params={"take": 1000, "skip": 0})
        return data.get("results") or []

    try:
        reqs = await cache.get(("stats-requests", su["id"]), 600, load)
    except Upstream:
        return {"count": 0, "available": 0, "gigabytes": 0.0}
    wants = []
    for r in reqs:
        tmdb_id = (r.get("media") or {}).get("tmdbId")
        if not tmdb_id:
            continue
        seasons = [x["seasonNumber"] for x in r.get("seasons") or [] if x.get("seasonNumber") is not None] or None
        wants.append(("movie" if r.get("type") == "movie" else "tv", tmdb_id, library.version_of(r.get("type"), r.get("serverId")), seasons))
    sizes = (await asyncio.to_thread(_sizes, settings.jellyfin_db, wants, settings.library_lang)
             if wants and os.path.exists(settings.jellyfin_db) else [])
    return {"count": len(reqs), "available": sum(1 for x in sizes if x), "gigabytes": round(sum(sizes) / 1e9, 1)}


async def _load_items(settings: Settings, rows: list[tuple]) -> dict[str, dict]:
    """Jellyfin's rows for the items played, their series, and genres found by name for the ones gone since
    (stored under "name:<title>")."""
    db = settings.jellyfin_db
    if not rows or not os.path.exists(db):
        return {}
    items = await asyncio.to_thread(_items, db, {r[2] for r in rows})
    series_ids = {i["series"] for i in items.values() if i.get("series")}
    items |= await asyncio.to_thread(_items, db, series_ids - set(items))
    missing = set()
    for _, _, item, kind, name, *_ in rows:
        info = items.get(item)
        if kind == "Episode":
            if not info or not (items.get(info.get("series") or "") or {}).get("genres"):
                m = EPISODE_NAME.match(name)
                missing.add((info or {}).get("seriesName") or (m.group("series") if m else name))
        elif not info:
            missing.add(name)
    for name, found in (await asyncio.to_thread(_by_name, db, missing)).items():
        items[f"name:{name}"] = found
    return items


def _since(period: str) -> dt.datetime | None:
    days = PERIODS.get(period)
    return dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days) if days else None


async def _rows(settings: Settings, period: str) -> list[tuple]:
    db_dir = os.path.dirname(settings.jellyfin_db)
    return await asyncio.to_thread(_plays, db_dir, _since(period))


async def overview(clients: Clients, settings: Settings, viewer: User, period: str) -> dict:
    """Admin: one line per profile (hours, titles, favourite genre, last playback, requests)."""
    rows = await _rows(settings, period)
    try:
        people = {u["Id"].lower(): u["Name"] for u in await clients.jf_get(viewer.token, "/Users")}
    except Upstream:
        people = {}
    by_user: dict[str, list[tuple]] = defaultdict(list)
    for r in rows:
        by_user[r[1]].append(r)
    items = await _load_items(settings, rows)
    out = []
    for uid in set(people) | set(by_user):
        mine = by_user.get(uid, [])
        s = _summary(mine, items, None, None)
        out.append({"id": uid, "name": people.get(uid, t("Deleted profile")), "hours": s["totals"]["hours"],
                    "movies": s["totals"]["movies"], "episodes": s["totals"]["episodes"],
                    "topGenre": s["genres"][0]["name"] if s["genres"] else None,
                    "lastPlayed": mine[-1][0].isoformat() if mine else None})
    reqs = await asyncio.gather(*(_requests(clients, settings, u["id"]) for u in out))
    for u, r in zip(out, reqs):
        u["requests"], u["gigabytes"] = r["count"], r["gigabytes"]
    out.sort(key=lambda u: u["hours"], reverse=True)
    return {"period": period, "since": rows[0][0].isoformat() if rows else None, "users": out,
            "available": os.path.exists(reporting_db(settings)),
            "totalHours": round(sum(u["hours"] for u in out), 1)}


async def for_user(clients: Clients, settings: Settings, viewer: User, uid: str, period: str) -> dict:
    rows = [r for r in await _rows(settings, period) if r[1] == uid]
    items = await _load_items(settings, rows)
    idx = await library.index(clients, viewer)
    out = _summary(rows, items, idx, viewer)
    out["requests"] = await _requests(clients, settings, uid)
    out["period"] = period
    out["available"] = os.path.exists(reporting_db(settings))
    out["since"] = rows[0][0].isoformat() if rows else None
    return out


def _summary(rows: list[tuple], items: dict[str, dict], idx: Any, viewer: User | None) -> dict:
    secs = Counter[str]()                 # title key -> seconds
    eps: dict[str, set] = defaultdict(set)
    meta: dict[str, dict] = {}            # title key -> {title, kind, jf}
    genre_secs = Counter[str]()
    app_secs = Counter[str]()
    by_day = Counter[str]()
    weekday = [0.0] * 7
    hour = [0.0] * 24
    movies: set[str] = set()
    total = 0
    for when, _, item, kind, name, app, device, s in rows:
        info = items.get(item) or {}
        # A player left open counts a few hours too many (one film "watched" for 145 h): at most the item's length
        # plus a quarter of an hour, else 3 h for a film and 1 h 30 for an episode.
        runtime = info.get("runtime") or 0
        s = min(s, runtime + 900 if runtime else (5400 if kind == "Episode" else 10800))
        total += s
        local = when.astimezone(LOCAL)
        by_day[local.date().isoformat()] += s
        weekday[local.weekday()] += s
        hour[local.hour] += s
        app_secs[_app(app, device)] += s
        if kind == "Episode":
            sid = info.get("series")
            m = EPISODE_NAME.match(name)
            series_name = info.get("seriesName") or (m.group("series") if m else name)
            key = f"jf:{sid}" if sid else f"name:{series_name}"
            meta.setdefault(key, {"title": series_name, "kind": "tv", "jf": sid,
                                  "tmdb": (items.get(sid) or {}).get("tmdb") or (items.get(f"name:{series_name}") or {}).get("tmdb")})
            if s >= MIN_SESSION:
                eps[key].add(item)
            genres = ((items.get(sid) or {}).get("genres") or info.get("genres")
                      or (items.get(f"name:{series_name}") or {}).get("genres") or [])
        else:
            key = f"jf:{item}" if info else f"name:{name}"
            meta.setdefault(key, {"title": info.get("name") or name, "kind": "movie", "jf": item if info else None,
                                  "tmdb": info.get("tmdb") or (items.get(f"name:{name}") or {}).get("tmdb")})
            if s >= MIN_SESSION:
                movies.add(key)
            genres = info.get("genres") or (items.get(f"name:{name}") or {}).get("genres") or []
        secs[key] += s
        for g in genres[:3]:
            genre_secs[library.genre_label(library.GENRE_FR.get(g, g))] += s

    def card(key: str) -> dict:
        m = meta[key]
        key_tmdb = f"{m['kind']}:{m['tmdb']}" if m.get("tmdb") else None
        entry = (idx.by_jf.get(m["jf"]) if m["jf"] else None) or (idx.by_key.get(key_tmdb) if key_tmdb else None)
        c = library.card_from_entry(entry, viewer) if entry else {"key": key_tmdb, "title": m["title"], "mediaType": m["kind"]}
        return {"key": c.get("key"), "title": c.get("title") or m["title"], "poster": c.get("poster"),
                "mediaType": m["kind"], "hours": round(secs[key] / 3600, 2)}

    def top(kind: str, n: int) -> list[dict]:
        keys = [k for k, _ in secs.most_common() if meta[k]["kind"] == kind][:n]
        out = []
        for k in keys:
            c = card(k)
            if kind == "tv":
                c["episodes"] = len(eps.get(k, ()))
            out.append(c)
        return out

    best_day = max(by_day.items(), key=lambda kv: kv[1], default=None)
    return {
        "totals": {"hours": round(total / 3600, 1), "sessions": len(rows), "movies": len(movies),
                   "episodes": sum(len(v) for v in eps.values()), "series": sum(1 for v in eps.values() if v),
                   "days": len(by_day)},
        "byDay": [{"date": d, "hours": round(s / 3600, 2)} for d, s in sorted(by_day.items())],
        "weekdays": [round(weekday[i] / 3600, 1) for i in range(7)],      # Monday first
        "hours": [round(h / 3600, 1) for h in hour],
        "genres": [{"name": g, "hours": round(s / 3600, 1)} for g, s in genre_secs.most_common(8)],
        "apps": [{"name": a, "hours": round(s / 3600, 1)} for a, s in app_secs.most_common(6)],
        "topSeries": top("tv", 10) if idx is not None else [],
        "topMovies": top("movie", 10) if idx is not None else [],
        "bestDay": {"date": best_day[0], "hours": round(best_day[1] / 3600, 1)} if best_day else None,
    }


def _app(app: str, device: str) -> str:
    """Which kind of screen: a TV app, a phone (app or browser), a computer (browser), else the app's name."""
    a, d = app.lower(), device.lower()
    if re.search(r"android ?tv|fire ?tv|tizen|webos|roku|kodi|apple ?tv|tvos", a + " " + d):
        return t("TV")
    if "ios" in a or "android" in a or re.search(r"iphone|android|ipad", d):
        return t("Phone")
    if "web" in a:
        return t("Computer")
    return app or t("Other")
