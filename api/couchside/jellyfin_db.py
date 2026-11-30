"""Read-only access to Jellyfin's own SQLite files (the optional mount, see config.Settings.jellyfin_db).

Jellyfin keeps writing to them: they are only ever opened read-only, with a busy timeout instead of failing at once
while Jellyfin holds a write lock."""
from __future__ import annotations

import sqlite3


def connect(path: str, timeout: float = 10) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=timeout)


def dashed(uid: str) -> str:
    """An API id (32 hex) as jellyfin.db stores it: an upper-case, dashed GUID."""
    u = uid.replace("-", "").upper()
    return f"{u[:8]}-{u[8:12]}-{u[12:16]}-{u[16:20]}-{u[20:]}"


def plain(db_id: str) -> str:
    """A jellyfin.db GUID as the API writes it: 32 lower-case hex, no dashes."""
    return db_id.replace("-", "").lower()
