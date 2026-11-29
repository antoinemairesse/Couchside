"""Trakt (https://trakt.tv, free API, needs a client id: MTV_TRAKT_CLIENT_ID): "related" titles computed from what
Trakt's millions of users watch and list together. It is the second source for SERIES (MovieLens only knows films),
and a third voice for films. Without a client id the module stays silent and the recommendations work as before.

Lookups are kept in the store (blobs) for a week: a title's related list barely moves, and Trakt allows 1,000 calls
per 5 minutes per app.
"""
from __future__ import annotations

import asyncio
import logging
import time

import httpx

from . import store

log = logging.getLogger("couchside.trakt")
API = "https://api.trakt.tv"
TTL = 7 * 24 * 3600
_client_id = ""
_http: httpx.AsyncClient | None = None
_sem = asyncio.Semaphore(4)
_down_until = 0.0


def start(client_id: str) -> None:
    global _client_id, _http
    _client_id = client_id.strip()
    if _client_id:
        _http = httpx.AsyncClient(base_url=API, timeout=httpx.Timeout(10.0, connect=5.0), headers={
            "Content-Type": "application/json", "trakt-api-version": "2", "trakt-api-key": _client_id,
            "User-Agent": "Couchside/0.1"})
        log.info("Trakt enabled")


def enabled() -> bool:
    return bool(_client_id) and time.time() >= _down_until


async def _get(path: str, **params) -> list | dict | None:
    global _down_until
    if not _http or not enabled():
        return None
    async with _sem:
        try:
            r = await _http.get(path, params=params)
        except httpx.HTTPError as exc:
            log.warning("Trakt %s: %s", path, exc)
            _down_until = time.time() + 300
            return None
    if r.status_code == 429:
        _down_until = time.time() + float(r.headers.get("Retry-After") or 60)
        return None
    if r.status_code in (401, 403):
        log.warning("Trakt refused the client id (%s): disabled for an hour", r.status_code)
        _down_until = time.time() + 3600
        return None
    if r.status_code >= 400:
        return None
    return r.json()


async def related(media_type: str, tmdb_id: int, limit: int = 30) -> list[tuple[int, float]]:
    """[(tmdb id, closeness 1.0 → ~0.3)] best first, for a film ("movie") or a series ("tv")."""
    if not enabled():
        return []
    key = f"trakt-related:{media_type}:{tmdb_id}"
    cached = store.get_blob(key)
    if isinstance(cached, dict) and time.time() - cached.get("at", 0) < TTL:
        ids = cached.get("ids") or []
    else:
        kind = "show" if media_type == "tv" else "movie"
        found = await _get(f"/search/tmdb/{tmdb_id}", type=kind)
        trakt_id = next(((x.get(kind) or {}).get("ids", {}).get("trakt") for x in found or [] if x.get("type") == kind), None)
        ids = []
        if trakt_id:
            rel = await _get(f"/{kind}s/{trakt_id}/related", limit=limit)
            ids = [t for t in ((x.get("ids") or {}).get("tmdb") for x in rel or []) if t]
            if rel is None:
                return []          # Trakt down: try again next time, do not cache an empty list
        elif found is None:
            return []
        store.put_blob(key, {"at": time.time(), "ids": ids})
    return [(int(t), 1.0 / (1 + i * 0.07)) for i, t in enumerate(ids[:limit])]
