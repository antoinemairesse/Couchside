"""Pictures in the profile's language ("Titres et résumés": fr / en).

Jellyfin keeps one poster / logo / thumb per item, in whatever language it got them (13 Reasons Why's VF copy shows
"TREIZE RAISONS"). For each library title, Jellyfin's list of TMDB / TVDB pictures (with their language, through
Jellyfin's own TMDB access) is read once in the background and the best French and English ones are kept in the store.
Titles not on the server come from Seerr in French: for English profiles, TMDB's English poster and title are fetched
the same way. Until a picture is known, the card keeps Jellyfin's / Seerr's.
"""
from __future__ import annotations

import asyncio
import logging
import time

from . import store

log = logging.getLogger("couchside.art")
LIB_BLOB, TMDB_BLOB = "art-lib-v1", "art-tmdb-en-v2"
REFRESH = 30 * 86400
SIZES = {"Logo": "w500", "Primary": "w500", "Thumb": "w780"}
FIELDS = {"Logo": "logo", "Primary": "poster", "Thumb": "thumb"}

_lib: dict[str, dict] | None = None        # "tv:66788" -> {"t": ts, "fr": {"logo": url, ...}, "en": {...}}
_tm: dict[str, dict] | None = None         # "movie:603" -> {"poster": "/path.jpg", "title": "The Matrix", "overview": …}
_pending_lib: dict[str, tuple[str, str]] = {}   # key -> (jellyfin item id, token)
_pending_tm: set[str] = set()
_tasks: dict[str, asyncio.Task] = {}
CLIENTS = None                              # set at start-up (main.py): card builders have no clients at hand


def _load() -> None:
    global _lib, _tm
    if _lib is None:
        b = store.get_blob(LIB_BLOB)
        _lib = dict(b) if isinstance(b, dict) else {}
    if _tm is None:
        b = store.get_blob(TMDB_BLOB)
        _tm = dict(b) if isinstance(b, dict) else {}


def library_art(key: str, lang: str) -> dict:
    _load()
    return (_lib.get(key) or {}).get(lang) or {}


def tmdb_en(key: str) -> dict:
    _load()
    return _tm.get(key) or {}


def _spawn(name: str, coro_fn) -> None:
    t = _tasks.get(name)
    if t is None or t.done():
        _tasks[name] = asyncio.create_task(coro_fn())


# ---------- library titles: Jellyfin's remote pictures ----------

def ensure_library(clients, token: str, entries: list[tuple[str, str]]) -> None:
    """entries: (key, a Jellyfin item id of that title). Missing / stale ones are looked up in the background."""
    _load()
    now = time.time()
    for key, item_id in entries:
        if key.startswith("jf:") or key in _pending_lib:
            continue
        known = _lib.get(key)
        if known and now - known.get("t", 0) < REFRESH:
            continue
        _pending_lib[key] = (item_id, token)
    if _pending_lib:
        _spawn("lib", lambda: _fill_library(clients))


def _best(images: list[dict], kind: str, lang: str) -> str | None:
    cands = [i for i in images if i.get("Type") == kind and i.get("Language") == lang and i.get("Url")]
    if not cands:
        return None
    cands.sort(key=lambda i: (i.get("ProviderName") == "TheMovieDb", i.get("CommunityRating") or 0, i.get("VoteCount") or 0),
               reverse=True)
    url = cands[0]["Url"]
    return url.replace("/t/p/original/", f"/t/p/{SIZES[kind]}/") if "image.tmdb.org" in url else url


async def _fill_library(clients) -> None:
    from .clients import CLIENT_HEADER
    sem = asyncio.Semaphore(3)

    async def one(key: str, item_id: str, token: str) -> None:
        async with sem:
            try:
                data = await clients._send("jellyfin", "GET", f"{clients.s.jellyfin_url}/Items/{item_id}/RemoteImages",
                                           headers={"Authorization": f'{CLIENT_HEADER}, Token="{token}"'},
                                           params={"includeAllLanguages": "true", "limit": 400})
                images = data.get("Images") or []
                entry: dict = {"t": time.time()}
                for lang in ("fr", "en"):
                    entry[lang] = {FIELDS[k]: u for k in FIELDS if (u := _best(images, k, lang))}
                _lib[key] = entry
            except Exception as exc:  # noqa: BLE001 - a bonus: never break the API
                log.info("pictures for %s: %s", key, exc)
                _lib[key] = {"t": time.time() - REFRESH + 86400}     # try again tomorrow

    while _pending_lib:
        batch = list(_pending_lib.items())[:30]
        for k, _ in batch:
            _pending_lib.pop(k, None)
        await asyncio.gather(*(one(k, i, t) for k, (i, t) in batch))
        store.put_blob(LIB_BLOB, _lib)


# ---------- titles not on the server: TMDB in English ----------

def ensure_tmdb_en(clients, keys: list[str]) -> None:
    clients = clients or CLIENTS
    if clients is None:
        return
    _load()
    for k in keys:
        if k not in _tm and k not in _pending_tm and not k.startswith("jf:"):
            _pending_tm.add(k)
    if _pending_tm:
        _spawn("tmdb", lambda: _fill_tmdb(clients))


async def _fill_tmdb(clients) -> None:
    from . import tmdb
    sem = asyncio.Semaphore(4)

    async def one(key: str) -> None:
        media_type, _, tmdb_id = key.partition(":")
        async with sem:
            try:
                d = await tmdb.details(clients, media_type, int(tmdb_id), "en")
                _tm[key] = {"poster": d.get("posterPath"), "title": d.get("title") or d.get("name"),
                            "overview": (d.get("overview") or "").strip()}
            except Exception as exc:  # noqa: BLE001
                log.info("english poster for %s: %s", key, exc)
                _tm[key] = {}

    while _pending_tm:
        batch = list(_pending_tm)[:40]
        for k in batch:
            _pending_tm.discard(k)
        await asyncio.gather(*(one(k) for k in batch))
        store.put_blob(TMDB_BLOB, _tm)
