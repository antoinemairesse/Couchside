"""TMDB data through Seerr: details, recommendations, release state, external id lookup."""
from __future__ import annotations

import datetime as dt
from typing import Any

from . import store
from .cache import cache
from .clients import Clients, Upstream

LANG = "en"         # the instance's language, set by main.boot()

# TMDB release types: 1 premiere, 2 limited theatrical, 3 theatrical, 4 digital, 5 physical, 6 TV.
THEATRICAL, HOME = {1, 2, 3}, {4, 5, 6}


def today() -> str:
    return dt.date.today().isoformat()


async def details(clients: Clients, media_type: str, tmdb_id: int, lang: str | None = None) -> dict:
    lang = lang or LANG      # read at call time: main.boot() sets LANG after this module is imported
    async def load() -> dict:
        return await clients.seerr("GET", f"/{media_type}/{tmdb_id}", params={"language": lang})

    return await cache.get(("tmdb", media_type, tmdb_id) + ((lang,) if lang != LANG else ()), 3 * 3600, load)


async def season(clients: Clients, tmdb_id: int, number: int, lang: str | None = None) -> dict:
    lang = lang or LANG
    async def load() -> dict:
        return await clients.seerr("GET", f"/tv/{tmdb_id}/season/{number}", params={"language": lang})

    return await cache.get(("tmdb-season", tmdb_id, number, lang), 3 * 3600, load)


async def recommendations(clients: Clients, media_type: str, tmdb_id: int, pages: int = 3) -> list[dict]:
    """TMDB's suggestions for a title. Page 1 alone is often obscure (The Office -> WKRP...); the well-known ones
    (Brooklyn Nine-Nine, Community) sit on pages 2-4, so callers re-rank a few pages by fame and rating."""
    import asyncio

    async def page(n: int) -> list[dict]:
        try:
            data = await clients.seerr("GET", f"/{media_type}/{tmdb_id}/recommendations",
                                       params={"language": LANG, "page": n})
            return data.get("results", [])
        except Upstream:
            if n == 1:
                raise
            return []

    async def load() -> list[dict]:
        out: list[dict] = []
        for results in await asyncio.gather(*(page(n) for n in range(1, pages + 1))):
            out.extend(results)
        return out

    return await cache.get(("tmdb-reco", media_type, tmdb_id, pages), 6 * 3600, load)


async def discover(clients: Clients, what: str, pages: int = 1, language: str | None = "") -> list[dict]:
    """Seerr's discover lists. For /discover/movies and /discover/tv, `language` FILTERS on the original language
    (fr = French productions only): pass None to get what is popular everywhere ("" = the instance's language)."""
    import asyncio
    if language == "":
        language = LANG

    async def page(n: int) -> list[dict]:
        try:
            params: dict = {"page": n}
            if language:
                params["language"] = language
            data = await clients.seerr("GET", f"/discover/{what}", params=params)
            return data.get("results", [])
        except Upstream:
            if n == 1:
                raise
            return []

    async def load() -> list[dict]:
        out: list[dict] = []
        for results in await asyncio.gather(*(page(n) for n in range(1, pages + 1))):
            out.extend(results)
        return out

    return await cache.get(("tmdb-discover", what, pages, language), 3600, load)


async def search(clients: Clients, query: str) -> list[dict]:
    return (await search_page(clients, query, 1))[0]


async def search_raw(clients: Clients, query: str, page: int) -> tuple[list[dict], int]:
    """One page of Seerr's full-text search (films, series and people) and its number of pages."""
    from urllib.parse import quote

    async def load() -> tuple[list[dict], int]:
        # Seerr wants the query percent-encoded itself (it rejects raw spaces / accents).
        data = await clients.seerr("GET", f"/search?query={quote(query)}&page={page}&language={LANG}")
        return data.get("results", []), int(data.get("totalPages") or 1)

    return await cache.get(("tmdb-search", query.lower(), page), 600, load)


def titles_only(results: list[dict]) -> list[dict]:
    return [r for r in results if r.get("mediaType") in ("movie", "tv")]


async def search_page(clients: Clients, query: str, page: int) -> tuple[list[dict], int]:
    """One page of Seerr's full-text search (films and series only) and its number of pages."""
    results, pages = await search_raw(clients, query, page)
    return titles_only(results), pages


async def tmdb_for_external(clients: Clients, key: str) -> int | None:
    """'tvdb:73762' or 'imdb:tt0413573' -> TMDB TV id, persisted (Seerr search supports these prefixes)."""
    known = store.get_external([key])
    if key in known:
        return known[key]
    try:
        results = await search(clients, key)
    except Upstream:
        return None
    tmdb = next((r["id"] for r in results if r.get("mediaType") == "tv"), None)
    store.put_external(key, tmdb)
    return tmdb


def release_state(movie: dict) -> dict[str, Any]:
    """Is the movie watchable at home yet?

    'released' (digital/physical/TV release passed, or old movie), 'cinema' (in theaters only),
    'upcoming' (not out anywhere yet). homeDate = first known home release date, if any.
    """
    now = today()
    theatrical: list[str] = []
    home: list[str] = []
    for country in (movie.get("releases") or {}).get("results", []):
        for rel in country.get("release_dates", []):
            date = (rel.get("release_date") or "")[:10]
            if not date:
                continue
            if rel.get("type") in THEATRICAL:
                theatrical.append(date)
            elif rel.get("type") in HOME:
                home.append(date)
    first_home = min(home) if home else None
    if first_home and first_home <= now:
        return {"state": "released", "homeDate": first_home}
    released = (movie.get("releaseDate") or "")[:10]
    first_theatrical = min(theatrical) if theatrical else released or None
    if first_theatrical and first_theatrical <= now:
        # No home release known: after ~6 months assume it is out (TMDB data is often incomplete).
        old = (dt.date.fromisoformat(first_theatrical) + dt.timedelta(days=180)).isoformat() <= now
        if old and not first_home:
            return {"state": "released", "homeDate": None}
        return {"state": "cinema", "homeDate": first_home, "cinemaDate": first_theatrical}
    return {"state": "upcoming", "homeDate": first_home, "cinemaDate": first_theatrical}


async def movie_release_state(clients: Clients, tmdb_id: int, release_date: str | None) -> dict:
    """Cheap path: anything first released more than a year ago is released, without a details call."""
    if release_date and release_date[:10] < (dt.date.today() - dt.timedelta(days=365)).isoformat():
        return {"state": "released", "homeDate": None}
    try:
        return release_state(await details(clients, "movie", tmdb_id))
    except Upstream:
        return {"state": "released", "homeDate": None}
