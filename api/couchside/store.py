"""Small SQLite store: per-user preferences, the TVDB/IMDb -> TMDB id map and a few JSON blobs."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from dataclasses import dataclass

_lock = threading.Lock()
_conn: sqlite3.Connection | None = None


def init(data_dir: str) -> None:
    global _conn
    os.makedirs(data_dir, exist_ok=True)
    _conn = sqlite3.connect(os.path.join(data_dir, "couchside.db"), check_same_thread=False)
    _conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS prefs (
            user_id TEXT PRIMARY KEY,
            lang TEXT NOT NULL,
            vo_subtitles TEXT NOT NULL DEFAULT 'fr'
        );
        CREATE TABLE IF NOT EXISTS blobs (
            key TEXT PRIMARY KEY,      -- e.g. 'catalog-v1' (search index)
            value TEXT NOT NULL,       -- JSON
            updated REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS feedback (   -- 👎 / 👍 / 👍👍 and "Seen elsewhere" per profile and title (recommendations)
            user_id TEXT NOT NULL,
            key TEXT NOT NULL,          -- "movie:603", "tv:1396"
            rating INTEGER,             -- -1 pas pour moi, 1 j'aime, 2 j'adore, NULL none
            seen INTEGER NOT NULL DEFAULT 0,   -- seen elsewhere (not in Jellyfin)
            updated REAL NOT NULL,
            PRIMARY KEY (user_id, key)
        );
        CREATE TABLE IF NOT EXISTS mylist (     -- "My list", per profile
            user_id TEXT NOT NULL,
            key TEXT NOT NULL,          -- "movie:603", "tv:1416", "jf:<id>"
            added REAL NOT NULL,
            PRIMARY KEY (user_id, key)
        );
        CREATE TABLE IF NOT EXISTS hidden_continue (   -- "Remove from Continue watching" (until it is played again)
            user_id TEXT NOT NULL,
            key TEXT NOT NULL,
            hidden_at REAL NOT NULL,
            PRIMARY KEY (user_id, key)
        );
        CREATE TABLE IF NOT EXISTS lb_films (      -- Letterboxd (letterboxd.py): one row per profile and film
            user_id TEXT NOT NULL,
            tmdb INTEGER NOT NULL,
            name TEXT, year INTEGER,
            rating REAL,                -- 0.5 to 5 stars, NULL not rated
            liked INTEGER NOT NULL DEFAULT 0,
            watched INTEGER NOT NULL DEFAULT 0,
            watchlist INTEGER NOT NULL DEFAULT 0,
            date TEXT,                  -- last watched or rated
            PRIMARY KEY (user_id, tmdb)
        );
        CREATE TABLE IF NOT EXISTS lb_match (      -- Letterboxd "name (year)" -> TMDB id, so a new import does not search again
            name TEXT NOT NULL, year INTEGER NOT NULL, tmdb INTEGER,
            PRIMARY KEY (name, year)
        );
        CREATE TABLE IF NOT EXISTS lb_account (
            user_id TEXT PRIMARY KEY,
            username TEXT,              -- for the RSS feed
            imported_at REAL, synced_at REAL,
            unmatched TEXT              -- titles of the export not found on TMDB, one per line
        );
        CREATE TABLE IF NOT EXISTS hidden_seasons (    -- "Remove from “Your shows continue”" (until a later season)
            user_id TEXT NOT NULL,
            key TEXT NOT NULL,          -- "tv:1396"
            season INTEGER NOT NULL,    -- the season the card was about
            hidden_at REAL NOT NULL,
            PRIMARY KEY (user_id, key)
        );
        CREATE TABLE IF NOT EXISTS issues (            -- "Report a problem" (player), read on the admin page
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            user_name TEXT NOT NULL,
            key TEXT,                   -- title key ("tv:2316")
            title TEXT,
            item_id TEXT,               -- Jellyfin item played
            season INTEGER,
            episode INTEGER,
            position_ms INTEGER,
            kind TEXT NOT NULL,         -- video | audio | subtitles | other
            message TEXT,
            created REAL NOT NULL,
            resolved REAL,
            seerr_id INTEGER
        );
        CREATE TABLE IF NOT EXISTS push_subs (         -- web push subscriptions (phones, PCs)
            endpoint TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            token TEXT NOT NULL,        -- the profile's Jellyfin token, to look for news on its behalf
            sub TEXT NOT NULL,          -- PushSubscription JSON
            created REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS news (              -- notifications: "X est prêt", "nouvel épisode de Y"
            user_id TEXT NOT NULL,
            ref TEXT NOT NULL,          -- what it is about, e.g. "ready:movie:603" or "ep:<jellyfin id>"
            created REAL NOT NULL,
            payload TEXT NOT NULL,      -- JSON: title, body, key, image
            PRIMARY KEY (user_id, ref)
        );
        CREATE TABLE IF NOT EXISTS news_seen (
            user_id TEXT PRIMARY KEY,
            seen REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS direct_requests (   -- requests sent straight to Radarr/Sonarr (Seerr refused them)
            user_id TEXT NOT NULL,
            media_type TEXT NOT NULL,
            tmdb_id INTEGER NOT NULL,
            lang TEXT NOT NULL,
            seasons TEXT NOT NULL,      -- JSON list
            created REAL NOT NULL,
            PRIMARY KEY (user_id, media_type, tmdb_id, lang)
        );
        CREATE TABLE IF NOT EXISTS season_sync (       -- TheTVDB seasons Sonarr was told to monitor for a TMDB request (seasons.py)
            lang TEXT NOT NULL,
            tmdb_id INTEGER NOT NULL,
            tvdb_season INTEGER NOT NULL,
            at REAL NOT NULL,
            PRIMARY KEY (lang, tmdb_id, tvdb_season)
        );
        CREATE TABLE IF NOT EXISTS external_ids (
            key TEXT PRIMARY KEY,      -- 'tvdb:73762' or 'imdb:tt0413573'
            tmdb_id INTEGER            -- NULL = looked up, not found
        );
        """
    )
    # Web push: which news already went to the phones (older rows count as sent).
    if "pushed" not in {r[1] for r in _conn.execute("PRAGMA table_info(news)")}:
        _conn.execute("ALTER TABLE news ADD COLUMN pushed INTEGER NOT NULL DEFAULT 0")
        _conn.execute("UPDATE news SET pushed=1")
    cols = {r[1] for r in _conn.execute("PRAGMA table_info(prefs)")}
    for col in ("meta_lang", "avatar", "sub_size", "sub_bg", "lang_only", "ui_lang", "skip_intro"):
        if col not in cols:
            _conn.execute(f"ALTER TABLE prefs ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
    _conn.commit()


@dataclass
class Prefs:
    lang: str                # version id (config.Version)
    vo_subtitles: str        # subtitles when the audio is not the profile's language: "en" | "fr" | "none" | "" (= ui_lang)
    meta_lang: str = ""      # titles and synopses: "en" | "fr" ("" = ui_lang)
    avatar: str = ""         # avatar id ("" = the default one for this user)
    sub_size: str = ""       # subtitles: "small" | "normal" | "large" ("" = normal)
    sub_bg: str = ""         # "1" = subtitles on a dark box
    lang_only: str = ""      # "1" = only the titles that exist in `lang`; "" = every version's
    ui_lang: str = ""        # interface: "en" | "fr" ("" = the instance's language)
    skip_intro: str = ""     # "1" = intros and recaps are skipped by themselves (the button still shows a moment)


def get_prefs(user_id: str, default_lang: str) -> Prefs:
    assert _conn
    with _lock:
        row = _conn.execute("SELECT lang, vo_subtitles, meta_lang, avatar, sub_size, sub_bg, lang_only, ui_lang, skip_intro FROM prefs WHERE user_id=?",
                            (user_id,)).fetchone()
    return Prefs(*row) if row else Prefs(default_lang, "")


def set_prefs(user_id: str, prefs: Prefs) -> None:
    assert _conn
    with _lock:
        _conn.execute(
            "INSERT INTO prefs(user_id, lang, vo_subtitles, meta_lang, avatar, sub_size, sub_bg, lang_only, ui_lang, skip_intro) "
            "VALUES(?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET lang=excluded.lang, vo_subtitles=excluded.vo_subtitles, "
            "meta_lang=excluded.meta_lang, avatar=excluded.avatar, sub_size=excluded.sub_size, sub_bg=excluded.sub_bg, "
            "lang_only=excluded.lang_only, ui_lang=excluded.ui_lang, skip_intro=excluded.skip_intro",
            (user_id, prefs.lang, prefs.vo_subtitles, prefs.meta_lang, prefs.avatar, prefs.sub_size, prefs.sub_bg,
             prefs.lang_only, prefs.ui_lang, prefs.skip_intro),
        )
        _conn.commit()


def get_external(keys: list[str]) -> dict[str, int | None]:
    """Known mappings only; a key absent from the result was never looked up."""
    assert _conn
    if not keys:
        return {}
    out: dict[str, int | None] = {}
    with _lock:
        for i in range(0, len(keys), 500):
            chunk = keys[i : i + 500]
            q = f"SELECT key, tmdb_id FROM external_ids WHERE key IN ({','.join('?' * len(chunk))})"
            out.update(dict(_conn.execute(q, chunk).fetchall()))
    return out


def put_external(key: str, tmdb_id: int | None) -> None:
    assert _conn
    with _lock:
        _conn.execute("INSERT OR REPLACE INTO external_ids(key, tmdb_id) VALUES(?,?)", (key, tmdb_id))
        _conn.commit()


def get_blob(key: str) -> object | None:
    assert _conn
    with _lock:
        row = _conn.execute("SELECT value FROM blobs WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else None


def get_blob_dated(key: str) -> tuple[object, float] | None:
    """(value, time it was stored) or None."""
    assert _conn
    with _lock:
        row = _conn.execute("SELECT value, updated FROM blobs WHERE key=?", (key,)).fetchone()
    return (json.loads(row[0]), row[1]) if row else None


def put_blob(key: str, value: object) -> None:
    assert _conn
    data = json.dumps(value, separators=(",", ":"))
    with _lock:
        _conn.execute("INSERT INTO blobs(key, value, updated) VALUES(?,?,?) "
                      "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated=excluded.updated",
                      (key, data, time.time()))
        _conn.commit()


# ---------- "My list" ----------

def mylist_keys(user_id: str) -> list[str]:
    assert _conn
    with _lock:
        return [r[0] for r in _conn.execute("SELECT key FROM mylist WHERE user_id=? ORDER BY added DESC", (user_id,))]


def mylist_set(user_id: str, key: str, present: bool) -> None:
    assert _conn
    with _lock:
        if present:
            _conn.execute("INSERT OR IGNORE INTO mylist(user_id, key, added) VALUES(?,?,?)", (user_id, key, time.time()))
        else:
            _conn.execute("DELETE FROM mylist WHERE user_id=? AND key=?", (user_id, key))
        _conn.commit()


def feedback(user_id: str) -> dict[str, tuple[int | None, bool]]:
    """key -> (rating, seen elsewhere) for one profile."""
    assert _conn
    with _lock:
        return {k: (r, bool(sn)) for k, r, sn in _conn.execute("SELECT key, rating, seen FROM feedback WHERE user_id=?", (user_id,))}


def feedback_set(user_id: str, key: str, rating: int | None, seen: bool) -> None:
    assert _conn
    with _lock:
        if rating is None and not seen:
            _conn.execute("DELETE FROM feedback WHERE user_id=? AND key=?", (user_id, key))
        else:
            _conn.execute("INSERT OR REPLACE INTO feedback(user_id, key, rating, seen, updated) VALUES(?,?,?,?,?)",
                          (user_id, key, rating, int(seen), time.time()))
        _conn.commit()


# ---------- small helpers for the tables above ----------

def execute(sql: str, args: tuple = ()) -> int:
    """Write; returns lastrowid."""
    assert _conn
    with _lock:
        cur = _conn.execute(sql, args)
        _conn.commit()
        return cur.lastrowid or 0


def execute_count(sql: str, args: tuple = ()) -> int:
    """Write; returns how many rows it changed."""
    assert _conn
    with _lock:
        cur = _conn.execute(sql, args)
        _conn.commit()
        return cur.rowcount


def batch(ops: list[tuple[str, list[tuple]]]) -> None:
    """Several writes (each SQL with its rows) in one transaction."""
    assert _conn
    with _lock:
        try:
            for sql, rows in ops:
                _conn.executemany(sql, rows)
            _conn.commit()
        except Exception:
            _conn.rollback()
            raise


def query(sql: str, args: tuple = ()) -> list[tuple]:
    assert _conn
    with _lock:
        return _conn.execute(sql, args).fetchall()
