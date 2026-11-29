"""Films that the same people liked (MovieLens 32M co-likes, data/movielens.db built once by tools/movielens.sh).

TMDB's recommendations (what reco.py started from) mix keywords, genres and lists; MovieLens says what 200,000 real
people who loved a film also loved — the "people who watched this also watched" signal recommendations are built on. Films
only, and only up to 2023 (the dataset's end); TMDB still covers newer films and series. The file also maps TMDB ids
to IMDb ids for 87,000 films, which lets reco.py use IMDb ratings (millions of votes) without asking TMDB.
"""
from __future__ import annotations

import logging
import os
import sqlite3

log = logging.getLogger("couchside.movielens")
_conn: sqlite3.Connection | None = None


def start(data_dir: str) -> None:
    global _conn
    path = os.path.join(data_dir, "movielens.db")
    if os.path.exists(path):
        _conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False)
        log.info("MovieLens similarities loaded")
    else:
        log.info("no %s (tools/movielens.sh builds it): TMDB recommendations only", path)


def available() -> bool:
    return _conn is not None


def similar(tmdb_id: int, limit: int = 40) -> list[tuple[int, float]]:
    """[(tmdb id, similarity)] best first; similarity is relative to the closest film (1.0)."""
    if not _conn:
        return []
    try:
        rows = _conn.execute(
            "SELECT f2.tmdb, n.sim FROM films f JOIN neighbors n ON n.ml = f.ml JOIN films f2 ON f2.ml = n.other "
            "WHERE f.tmdb = ? AND f2.tmdb IS NOT NULL ORDER BY n.rank LIMIT ?", (tmdb_id, limit)).fetchall()
    except sqlite3.Error:
        return []
    if not rows:
        return []
    top = rows[0][1] or 1.0
    return [(int(t), s / top) for t, s in rows]


def imdb_id(tmdb_id: int) -> str | None:
    if not _conn:
        return None
    try:
        row = _conn.execute("SELECT imdb FROM links WHERE tmdb = ?", (tmdb_id,)).fetchone()
    except sqlite3.Error:
        return None
    return row[0] if row else None
