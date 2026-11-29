"""IMDb ratings, from IMDb's own public dataset (https://datasets.imdbws.com/title.ratings.tsv.gz).

The file (~9 MB, ~1.6 M titles) is refreshed daily by IMDb; we pull it weekly into its own SQLite file
(data/imdb.db) and look titles up by IMDb id (tt…), which Jellyfin and TMDB both know.
"""
from __future__ import annotations

import asyncio
import gzip
import logging
import os
import sqlite3
import time

import httpx

log = logging.getLogger("couchside.imdb")

URL = "https://datasets.imdbws.com/title.ratings.tsv.gz"
REFRESH_SECONDS = 7 * 24 * 3600

_path = ""
_conn: sqlite3.Connection | None = None
_task: asyncio.Task | None = None


def _open() -> None:
    global _conn
    if os.path.exists(_path):
        _conn = sqlite3.connect(f"file:{_path}?mode=ro", uri=True, check_same_thread=False)


def _build(gz_path: str, db_path: str) -> int:
    tmp = db_path + ".new"
    if os.path.exists(tmp):
        os.remove(tmp)
    conn = sqlite3.connect(tmp)
    conn.execute("CREATE TABLE ratings (tconst TEXT PRIMARY KEY, rating REAL NOT NULL, votes INTEGER NOT NULL) WITHOUT ROWID")
    count = 0
    batch: list[tuple[str, float, int]] = []
    with gzip.open(gz_path, "rt", encoding="utf-8") as f:
        next(f)   # header: tconst averageRating numVotes
        for line in f:
            tconst, rating, votes = line.rstrip("\n").split("\t")
            batch.append((tconst, float(rating), int(votes)))
            if len(batch) >= 50_000:
                conn.executemany("INSERT INTO ratings VALUES (?,?,?)", batch)
                count += len(batch)
                batch.clear()
    conn.executemany("INSERT INTO ratings VALUES (?,?,?)", batch)
    count += len(batch)
    conn.commit()
    conn.close()
    os.replace(tmp, db_path)
    return count


async def _refresh() -> None:
    global _conn
    gz = _path + ".tsv.gz"
    async with httpx.AsyncClient(timeout=120, follow_redirects=True, headers={"User-Agent": "Couchside/0.1"}) as http:
        async with http.stream("GET", URL) as r:
            r.raise_for_status()
            with open(gz, "wb") as f:
                async for chunk in r.aiter_bytes():
                    f.write(chunk)
    count = await asyncio.to_thread(_build, gz, _path)
    os.remove(gz)
    if _conn:
        _conn.close()
    _open()
    log.warning("imdb: %d ratings loaded", count)


async def _loop() -> None:
    while True:
        age = time.time() - os.path.getmtime(_path) if os.path.exists(_path) else REFRESH_SECONDS + 1
        if age > REFRESH_SECONDS:
            try:
                await _refresh()
            except Exception:
                log.exception("imdb ratings refresh failed")
        await asyncio.sleep(6 * 3600)


def start(data_dir: str) -> None:
    global _path, _task
    _path = os.path.join(data_dir, "imdb.db")
    _open()
    if _task is None:
        _task = asyncio.get_running_loop().create_task(_loop())


def rating(imdb_id: str | None) -> dict | None:
    """{"id": "tt0386676", "rating": 9.0, "votes": 812345} or None."""
    if not imdb_id or not _conn:
        return None
    try:
        row = _conn.execute("SELECT rating, votes FROM ratings WHERE tconst=?", (imdb_id,)).fetchone()
    except sqlite3.Error:
        return None
    return {"id": imdb_id, "rating": row[0], "votes": row[1]} if row else None
