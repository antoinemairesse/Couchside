"""Tiny async TTL cache: one in-flight computation per key, results kept for `ttl` seconds.

`swr` (stale-while-revalidate) is for the slow, personal parts of the home page (recommendations, new seasons…): an
expired value is still served at once while a fresh one is computed in the background, and with `persist` the value
is also kept in the store, so the first home page after an API restart is fast too."""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Awaitable, Callable

log = logging.getLogger("couchside.cache")


class TTLCache:
    def __init__(self, max_items: int = 5000) -> None:
        self._data: dict[Any, tuple[float, Any]] = {}
        self._locks: dict[Any, asyncio.Lock] = {}
        self._refreshing: set = set()
        self._from_disk: set = set()       # keys whose saved copy was already read (once per process)
        self._generation = 0               # bumped by invalidate/expire: older background refreshes do not write
        self._tasks: set = set()
        self._max = max_items

    async def get(self, key: Any, ttl: float, compute: Callable[[], Awaitable[Any]]) -> Any:
        hit = self._data.get(key)
        if hit and hit[0] > time.monotonic():
            return hit[1]
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            hit = self._data.get(key)
            if hit and hit[0] > time.monotonic():
                return hit[1]
            value = await compute()
            if len(self._data) >= self._max:
                self._evict()
            self._data[key] = (time.monotonic() + ttl, value)
            return value

    async def swr(self, key: Any, ttl: float, compute: Callable[[], Awaitable[Any]],
                  persist: tuple[str, Callable[[Any], Any], Callable[[Any], Any]] | None = None) -> Any:
        """Like get(), but an expired value is returned at once and refreshed in the background.
        persist = (store key, to_json, from_json): also kept on disk and read back after a restart."""
        from . import store
        hit = self._data.get(key)
        # The saved copy is for the first page after a restart only: shown at once, recomputed straight away (read
        # again after an invalidate, it brought back what was just deleted or changed).
        if hit is None and persist and key not in self._from_disk:
            self._from_disk.add(key)
            try:
                saved = store.get_blob_dated(persist[0])
            except Exception:  # noqa: BLE001 - a bad saved value is just recomputed
                saved = None
            if saved:
                try:
                    value = persist[2](saved[0])
                    hit = self._data[key] = (0.0, value)
                except Exception:  # noqa: BLE001
                    log.warning("cache: unreadable saved value for %s", persist[0])
        if hit is None:
            self._from_disk.add(key)
            value = await self.get(key, ttl, compute)
            if persist:
                self._save(persist, value)
            return value
        if hit[0] <= time.monotonic() and key not in self._refreshing:
            self._refreshing.add(key)
            generation = self._generation

            async def refresh() -> None:
                try:
                    value = await compute()
                    if generation != self._generation:      # invalidated meanwhile: computed from old data
                        self._data[key] = (0.0, value)
                        return
                    self._data[key] = (time.monotonic() + ttl, value)
                    if persist:
                        self._save(persist, value)
                except Exception as exc:  # noqa: BLE001 - keep serving the old value
                    log.warning("cache: background refresh of %s failed: %s", key[:2] if isinstance(key, tuple) else key, exc)
                finally:
                    self._refreshing.discard(key)
            task = asyncio.get_running_loop().create_task(refresh())
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        return hit[1]

    @staticmethod
    def _save(persist: tuple[str, Callable[[Any], Any], Callable[[Any], Any]], value: Any) -> None:
        from . import store
        try:
            store.put_blob(persist[0], persist[1](value))
        except Exception as exc:  # noqa: BLE001
            log.warning("cache: could not save %s: %s", persist[0], exc)

    def expire(self, predicate: Callable[[Any], bool]) -> None:
        """Mark as expired (served once more while recomputed) instead of dropping."""
        self._generation += 1
        for key in [k for k in self._data if predicate(k)]:
            self._data[key] = (0.0, self._data[key][1])

    def invalidate(self, predicate: Callable[[Any], bool]) -> None:
        self._generation += 1
        for key in [k for k in self._data if predicate(k)]:
            self._data.pop(key, None)
            self._locks.pop(key, None)

    def _evict(self) -> None:
        now = time.monotonic()
        for key in [k for k, (exp, _) in self._data.items() if exp <= now]:
            self._data.pop(key, None)
            self._locks.pop(key, None)
        if len(self._data) >= self._max:
            for key in sorted(self._data, key=lambda k: self._data[k][0])[: self._max // 4]:
                self._data.pop(key, None)
                self._locks.pop(key, None)


cache = TTLCache()


async def prefetch(coros: list, limit: int = 8) -> None:
    """Warm the caches concurrently (bounded); errors are ignored here and surface later if needed."""
    sem = asyncio.Semaphore(limit)

    async def one(c: Any) -> None:
        async with sem:
            try:
                await c
            except Exception:  # noqa: BLE001 - the caller asks again and gets the error then
                pass

    await asyncio.gather(*(one(c) for c in coros))
