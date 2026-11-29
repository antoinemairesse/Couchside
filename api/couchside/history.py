"""Watch history read straight from Jellyfin's database (read-only, optional mount), else from its API.

Why not the HTTP API: Jellyfin keeps UserData keyed by CustomDataKey after a file is deleted
(Maintainerr, dead disk...), but the API only returns items that still exist. The key of an episode is
'<series tvdb id or imdb id><season:000><episode:000>', which is enough to know which series someone
followed and how far they got.
"""
from __future__ import annotations

import asyncio
import os
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass, field

# An episode's key: its series' IMDb id (tt + 7 or 8 digits) or TVDB id (4+ digits), then season and episode on 3
# digits each. Films have keys too (IMDb "tt0062622", TMDB "1339713"): too short to be read as episodes.
EPISODE_KEY = re.compile(r"^(tt\d{7,8}|\d{4,})(\d{3})(\d{3})$")


@dataclass
class SeriesHistory:
    series_key: str                                       # "tvdb:73762" or "imdb:tt0413573"
    seasons: Counter = field(default_factory=Counter)     # season -> episodes watched
    episodes: dict[int, set] = field(default_factory=dict)
    last_played: str = ""


def _dashed(uid: str) -> str:
    u = uid.replace("-", "").upper()
    return f"{u[:8]}-{u[8:12]}-{u[12:16]}-{u[16:20]}-{u[20:]}"


def _read(db_path: str, user_id: str) -> dict[str, SeriesHistory]:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10)
    try:
        rows = conn.execute(
            "SELECT CustomDataKey, LastPlayedDate FROM UserData WHERE Played=1 AND UserId=?",
            (_dashed(user_id),),
        ).fetchall()
    finally:
        conn.close()
    out: dict[str, SeriesHistory] = {}
    for key, last in rows:
        m = EPISODE_KEY.match(key or "")
        if not m:
            continue
        raw, season, episode = m.group(1), int(m.group(2)), int(m.group(3))
        if season == 0:
            continue
        skey = f"imdb:{raw}" if raw.startswith("tt") else f"tvdb:{raw}"
        h = out.setdefault(skey, SeriesHistory(skey))
        eps = h.episodes.setdefault(season, set())
        if episode not in eps:
            eps.add(episode)
            h.seasons[season] += 1
        h.last_played = max(h.last_played, last or "")
    return out


def _merge_aliases(hist: dict[str, SeriesHistory], provider_to_tmdb: dict[str, int]) -> dict[int, SeriesHistory]:
    """Each episode is stored under both its TVDB and IMDb key; merge them per TMDB id."""
    merged: dict[int, SeriesHistory] = {}
    for skey, h in hist.items():
        tmdb = provider_to_tmdb.get(skey)
        if tmdb is None:
            continue
        m = merged.setdefault(tmdb, SeriesHistory(skey))
        for season, eps in h.episodes.items():
            before = m.episodes.setdefault(season, set())
            before |= eps
            m.seasons[season] = len(before)
        m.last_played = max(m.last_played, h.last_played)
    return merged


def db_available(db_path: str) -> bool:
    """Jellyfin 10.11+'s jellyfin.db mounted read-only (COUCHSIDE_JELLYFIN_DB)."""
    if not os.path.isfile(db_path):
        return False
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
        try:
            conn.execute("SELECT CustomDataKey, LastPlayedDate, Played, UserId FROM UserData LIMIT 1").fetchall()
        finally:
            conn.close()
        return True
    except sqlite3.Error:
        return False


async def _from_api(clients, token: str, user_id: str) -> dict[str, SeriesHistory]:
    """Without the database: the played episodes Jellyfin still has (a deleted series is forgotten)."""
    eps = await clients.jf_get(token, "/Items", userId=user_id, recursive="true", includeItemTypes="Episode",
                               isPlayed="true", fields="ProviderIds", enableImages="false", enableUserData="true")
    series = await clients.jf_get(token, "/Items", userId=user_id, recursive="true", includeItemTypes="Series",
                                  fields="ProviderIds", enableImages="false")
    keys: dict[str, str] = {}
    for sr in series.get("Items", []):
        ids = {k.lower(): v for k, v in (sr.get("ProviderIds") or {}).items()}
        if ids.get("tvdb"):
            keys[sr["Id"]] = f"tvdb:{ids['tvdb']}"
        elif ids.get("imdb"):
            keys[sr["Id"]] = f"imdb:{ids['imdb']}"
    out: dict[str, SeriesHistory] = {}
    for e in eps.get("Items", []):
        skey, season, episode = keys.get(e.get("SeriesId") or ""), e.get("ParentIndexNumber"), e.get("IndexNumber")
        if not skey or not season or episode is None:
            continue
        h = out.setdefault(skey, SeriesHistory(skey))
        got = h.episodes.setdefault(season, set())
        if episode not in got:
            got.add(episode)
            h.seasons[season] += 1
        h.last_played = max(h.last_played, (e.get("UserData") or {}).get("LastPlayedDate") or "")
    return out


async def series_history(db_path: str, user_id: str, clients=None, token: str | None = None) -> dict[str, SeriesHistory]:
    if await asyncio.to_thread(db_available, db_path):
        return await asyncio.to_thread(_read, db_path, user_id)
    if clients is None or not token:
        return {}
    return await _from_api(clients, token, user_id)


async def by_tmdb(db_path: str, user_id: str, provider_to_tmdb: dict[str, int]) -> dict[int, SeriesHistory]:
    return _merge_aliases(await series_history(db_path, user_id), provider_to_tmdb)
