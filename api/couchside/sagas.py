"""Film sagas (TMDB collections: Le Seigneur des anneaux 1-2-3…): which part a film is, and what to watch first.

The detail page gets {name, index, total, parts, before} (before = earlier parts this person has not seen yet). Cards
get "saga": {"n": 2, "t": 3} from a small map kept in the store, filled in the background for the library's films (and
for any film whose title page was opened).
"""
from __future__ import annotations

import asyncio
import logging
import re
import time

from .i18n import t
from . import library, store, tmdb
from .cache import cache
from .clients import Clients, Upstream
from .users import User

log = logging.getLogger("couchside.sagas")
BLOB = "sagas-v1"
REFRESH = 14 * 86400
_map: dict[str, dict] | None = None        # "movie:121" -> {"c": 119, "n": 2, "t": 3, "name": "…", "u": ts}  ({"u": ts} = none)
_pending: set[int] = set()
_task: asyncio.Task | None = None
CLIENTS: Clients | None = None


def _load() -> dict[str, dict]:
    global _map
    if _map is None:
        b = store.get_blob(BLOB)
        _map = dict(b) if isinstance(b, dict) else {}
    return _map


def badge(key: str) -> dict | None:
    m = _load().get(key)
    return {"n": m["n"], "t": m["t"]} if m and m.get("c") and m.get("t", 0) > 1 else None


def clean_name(name: str | None) -> str:
    """"Le Seigneur des anneaux - Saga" / "The Matrix Collection" -> "Le Seigneur des anneaux" / "The Matrix"."""
    n = re.sub(r"\s*[-–:]?\s*(saga|collection|la collection|trilogie|trilogy)\s*$", "", name or "", flags=re.I).strip()
    return re.sub(r"^(la |the )?(saga|collection)\s+", "", n, flags=re.I).strip() or (name or "")


async def collection(clients: Clients, cid: int, lang: str | None = None) -> dict:
    lang = lang or tmdb.LANG     # read at call time (set by main.boot() after import)
    async def load() -> dict:
        return await clients.seerr("GET", f"/collection/{cid}", params={"language": lang})

    return await cache.get(("tmdb-collection", cid, lang), 6 * 3600, load)


def ordered_parts(col: dict) -> list[dict]:
    """Films of the saga in release order (unreleased ones last, undated at the end)."""
    parts = [p for p in col.get("parts") or [] if (p.get("mediaType") or "movie") == "movie"]
    return sorted(parts, key=lambda p: (p.get("releaseDate") or "9999", p.get("id") or 0))


def _remember(col: dict) -> None:
    m = _load()
    parts = [p for p in ordered_parts(col) if (p.get("releaseDate") or "9999") <= tmdb.today()]
    now = time.time()
    for i, p in enumerate(parts, 1):
        m[f"movie:{p['id']}"] = {"c": col.get("id"), "n": i, "t": len(parts), "name": clean_name(col.get("name")), "u": now}


async def for_detail(clients: Clients, user: User, d: dict, key: str) -> dict | None:
    """The "saga" block of a film's title page."""
    info = d.get("collection") or d.get("belongsToCollection")
    if not info or not info.get("id"):
        return None
    try:
        col = await collection(clients, info["id"])
    except Upstream:
        return None
    _remember(col)
    store.put_blob(BLOB, _load())
    idx = await library.index(clients, user)
    parts = [p for p in ordered_parts(col) if (p.get("releaseDate") or "9999") <= tmdb.today()]
    if len(parts) < 2:
        return None
    here = next((i for i, p in enumerate(parts) if f"movie:{p['id']}" == key), None)
    cards: list[dict] = []
    for i, p in enumerate(parts, 1):
        c = library.card_from_tmdb({**p, "mediaType": "movie"}, idx, user)
        entry = idx.by_key.get(c["key"])
        watched = bool(entry and (entry.pick(user.prefs.lang)[1].get("UserData") or {}).get("Played"))
        cards.append({**c, "saga": {"n": i, "t": len(parts)}, "played": watched or c.get("played", False),
                      "subtitle": t("Film {i}", i=i) + (t(" · seen") if watched else "")})
    from .features import mark_release
    await mark_release(clients, cards)
    before = [{"key": c["key"], "title": c["title"], "n": c["saga"]["n"]} for c in cards[: here or 0] if not c["played"]]
    from .users import meta_lang
    name = info.get("name") or col.get("name")
    if meta_lang(user) == "en":
        try:
            name = (await collection(clients, info["id"], "en")).get("name") or name
        except Upstream:
            pass
    return {"name": clean_name(name), "index": (here + 1) if here is not None else None,
            "total": len(parts), "parts": cards, "before": before}


# ---------- background: the library's films ----------

def ensure(clients: Clients | None, movies: list[tuple[str, int]]) -> None:
    """movies: (key, tmdb id) of library films whose saga is unknown or stale."""
    global _task
    clients = clients or CLIENTS
    if clients is None:
        return
    m = _load()
    now = time.time()
    for key, tmdb_id in movies:
        known = m.get(key)
        if not known or now - known.get("u", 0) > REFRESH:
            _pending.add(tmdb_id)
    if _pending and (_task is None or _task.done()):
        _task = asyncio.create_task(_fill(clients))


async def _fill(clients: Clients) -> None:
    sem = asyncio.Semaphore(4)
    m = _load()
    done_collections: set[int] = set()

    async def one(tmdb_id: int) -> None:
        async with sem:
            try:
                d = await tmdb.details(clients, "movie", tmdb_id)
                info = d.get("collection") or {}
                if info.get("id") and info["id"] not in done_collections:
                    done_collections.add(info["id"])
                    _remember(await collection(clients, info["id"]))
                elif not info.get("id"):
                    m[f"movie:{tmdb_id}"] = {"u": time.time()}
            except Exception as exc:  # noqa: BLE001 - a bonus, never break the API
                log.info("saga of %s: %s", tmdb_id, exc)
            finally:
                _pending.discard(tmdb_id)

    while _pending:
        batch = list(_pending)[:30]
        await asyncio.gather(*(one(t) for t in batch))
        store.put_blob(BLOB, m)
