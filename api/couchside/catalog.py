"""Local index of well-known titles for search as you type: type "bre" and Breaking Bad comes first.

TMDB's search (through Seerr) only matches whole words and ranks by text relevance, so "bre" finds obscure
titles named "Bre". Here we keep the ~6,000 most-voted series and films (plus what is popular right now),
match every word of the query as a word *prefix* (accents and punctuation ignored), and rank by popularity.
Refreshed weekly in the background and kept in SQLite so a restart has it immediately.
"""
from __future__ import annotations

import asyncio
import logging
import math
import re
import time
import unicodedata

from . import store
from .clients import Clients

log = logging.getLogger("couchside.catalog")

PAGES = {"tv": 100, "movies": 200}   # by vote count: ~2,000 series, ~4,000 films (20 per page)
FRESH_PAGES = 10                     # + the most popular right now (recent titles have few votes yet)
REFRESH_SECONDS = 7 * 24 * 3600
STORE_KEY = "catalog-v1"

_items: list[dict] = []
_by_key: dict[str, dict] = {}
_built_at = 0.0
_task: asyncio.Task | None = None


def norm(text: str | None) -> str:
    """Lowercase, no accents, words separated by single spaces ("L'Été meurtrier" -> "l ete meurtrier")."""
    if not text:
        return ""
    t = unicodedata.normalize("NFKD", text.lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def _slim(r: dict) -> dict | None:
    media = r.get("mediaType") or ("tv" if "firstAirDate" in r or "name" in r else "movie")
    if media not in ("movie", "tv") or not r.get("id"):
        return None
    title = r.get("title") or r.get("name")
    original = r.get("originalTitle") or r.get("originalName")
    return {
        "id": r["id"], "mediaType": media, "title": title, "originalTitle": original,
        "releaseDate": r.get("releaseDate"), "firstAirDate": r.get("firstAirDate"),
        "posterPath": r.get("posterPath"), "backdropPath": r.get("backdropPath"),
        "voteAverage": r.get("voteAverage"), "voteCount": r.get("voteCount") or 0,
        "popularity": r.get("popularity") or 0, "genreIds": r.get("genreIds") or [],
        "originalLanguage": r.get("originalLanguage"),
    }


def _index(items: list[dict]) -> None:
    global _items, _by_key
    for it in items:
        it["_names"] = sorted({n for n in (norm(it.get("title")), norm(it.get("originalTitle"))) if n})
    _items = items
    _by_key = {f"{it['mediaType']}:{it['id']}": it for it in items}


async def _fetch(clients: Clients) -> list[dict]:
    jobs = [(kind, page, "vote_count.desc") for kind, pages in PAGES.items() for page in range(1, pages + 1)]
    jobs += [(kind, page, "popularity.desc") for kind in PAGES for page in range(1, FRESH_PAGES + 1)]
    sem = asyncio.Semaphore(4)

    async def one(kind: str, page: int, sort: str) -> list[dict]:
        async with sem:
            try:
                # No "language" parameter: Seerr would turn it into an original-language filter.
                data = await clients.seerr("GET", f"/discover/{kind}", params={"page": page, "sortBy": sort})
                return data.get("results", [])
            except Exception as e:   # one bad page must not lose the whole index
                log.warning("catalog page %s %s %s: %s", kind, sort, page, e)
                return []

    out: dict[str, dict] = {}
    for results in await asyncio.gather(*(one(*j) for j in jobs)):
        for r in results:
            s = _slim(r)
            if s:
                out.setdefault(f"{s['mediaType']}:{s['id']}", s)
    return list(out.values())


async def _refresh(clients: Clients) -> None:
    global _built_at
    started = time.time()
    items = await _fetch(clients)
    if len(items) < 500:     # Seerr down or rate-limited: keep what we have
        log.warning("catalog refresh got only %d titles, keeping the previous index", len(items))
        return
    store.put_blob(STORE_KEY, {"builtAt": started, "items": items})
    _index(items)
    _built_at = started
    log.info("catalog: %d titles indexed in %.0f s", len(items), time.time() - started)


async def _loop(clients: Clients) -> None:
    global _built_at
    saved = store.get_blob(STORE_KEY)
    if saved and saved.get("items"):
        _index(saved["items"])
        _built_at = saved.get("builtAt", 0)
        log.info("catalog: %d titles loaded from the store", len(_items))
    while True:
        if time.time() - _built_at > REFRESH_SECONDS:
            try:
                await _refresh(clients)
            except Exception:
                log.exception("catalog refresh failed")
        await asyncio.sleep(6 * 3600)


def start(clients: Clients) -> None:
    global _task
    if _task is None:
        _task = asyncio.get_running_loop().create_task(_loop(clients))


def all_items() -> list[dict]:
    """Every title of the index (films and series)."""
    return _items


def popularity(key: str) -> float:
    """0 for unknown titles; ~4-6 for very well-known ones (log scale of votes + current popularity)."""
    it = _by_key.get(key)
    return score_pop(it) if it else 0.0


def score_pop(it: dict) -> float:
    """Fame of a TMDB title: log scale of votes + current popularity (search ranking)."""
    return math.log10((it.get("voteCount") or 0) + 1) + 0.5 * math.log10((it.get("popularity") or 0) + 1)


def match_level(names: list[str], query: str) -> int:
    """3 = a name starts with the query, 2 = every query word starts a word of a name (or the query is its
    initials), 1 = substring, 0 = no."""
    if not query:
        return 0
    words_q = query.split()
    compact = query.replace(" ", "")
    best = 0
    for n in names:
        if n.startswith(query):
            return 3
        words = n.split()
        initials = "".join(w[0] for w in words)
        if all(any(w.startswith(q) for w in words) for q in words_q):
            best = max(best, 2)
        elif len(compact) >= 2 and (initials == compact or (len(compact) >= 3 and initials.startswith(compact))):
            best = max(best, 2)     # initials: "got" -> Game of Thrones
        elif len(query) >= 4 and query in n:
            best = max(best, 1)
    return best


MATCH_BONUS = {3: 1.5, 2: 0.8, 1: 0.0, 0: -1.0}


def rank_score(names: list[str], query: str, pop: float) -> float:
    """Popularity first, nudged by how well the text matches."""
    return pop + MATCH_BONUS[match_level(names, query)]


def search(query: str, limit: int = 40) -> list[tuple[float, dict]]:
    q = norm(query)
    if not q:
        return []
    hits = []
    for it in _items:
        level = match_level(it["_names"], q)
        if level >= 2 or (level == 1 and len(q) >= 4):
            hits.append((score_pop(it) + MATCH_BONUS[level], it))
    hits.sort(key=lambda h: h[0], reverse=True)
    return hits[:limit]


def names_of(result: dict) -> list[str]:
    return sorted({n for n in (norm(result.get("title") or result.get("name")),
                               norm(result.get("originalTitle") or result.get("originalName"))) if n})
