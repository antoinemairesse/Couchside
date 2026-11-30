"""French titles and synopses for library titles. Jellyfin's metadata is in English; profiles reading French
(users.meta_lang) get TMDB's French title and overview, fetched once per title in the background and kept in the
store. Until it is there, the card falls back to Jellyfin's text."""
from __future__ import annotations

import asyncio
import logging

from . import store

log = logging.getLogger("couchside.frtext")
BLOB = "fr-texts-v2"
_texts: dict[str, dict] | None = None     # "movie:603" -> {"t": title, "o": overview} ("" = TMDB has none)
_pending: set[str] = set()
_task: asyncio.Task | None = None


def _load() -> dict[str, str]:
    global _texts
    if _texts is None:
        blob = store.get_blob(BLOB)
        _texts = dict(blob) if isinstance(blob, dict) else {}
    return _texts


def overview(key: str) -> str | None:
    return (_load().get(key) or {}).get("o") or None


def title(key: str) -> str | None:
    return (_load().get(key) or {}).get("t") or None


def original(key: str) -> str | None:
    """TMDB original language ("fr", "en"…) of a library title, once fetched."""
    return (_load().get(key) or {}).get("l") or None


def ensure(clients, keys: list[str]) -> None:
    """Fetch the missing ones in the background (never blocks the request that noticed them)."""
    global _task
    texts = _load()
    # Older entries have no original language ("l"): fetched again once.
    missing = [k for k in keys if "l" not in texts.get(k, {}) and k not in _pending and not k.startswith("jf:")]
    if not missing:
        return
    _pending.update(missing)
    if _task is None or _task.done():
        _task = asyncio.create_task(_fill(clients))


async def _fill(clients) -> None:
    from . import tmdb
    from .clients import Upstream
    texts = _load()
    sem = asyncio.Semaphore(4)

    async def one(key: str) -> None:
        media_type, _, tmdb_id = key.partition(":")
        async with sem:
            try:
                d = await tmdb.details(clients, media_type, int(tmdb_id), "fr")     # French, whatever the instance speaks
                texts[key] = {"t": (d.get("title") or d.get("name") or "").strip(), "o": (d.get("overview") or "").strip(),
                              "l": d.get("originalLanguage") or ""}
            except (Upstream, ValueError):
                pass
            except Exception:  # noqa: BLE001 - a background bonus must never crash the API
                log.exception("French overview for %s", key)
            finally:
                _pending.discard(key)

    while _pending:
        batch = list(_pending)[:40]
        await asyncio.gather(*(one(k) for k in batch))
        store.put_blob(BLOB, texts)
