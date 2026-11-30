"""Viewing statistics (stats.py) read from temporary copies of Jellyfin's SQLite files, and the server load level."""
from __future__ import annotations

import datetime as dt
import sqlite3

from conftest import USER_ID, async_value
from couchside import jellyfin_db, library, load, stats

NOW = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def _reporting_db(path, rows) -> str:
    """playback_reporting.db with the Playback Reporting plugin's table."""
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE PlaybackActivity (DateCreated TEXT, UserId TEXT, ItemId TEXT, ItemType TEXT, "
                 "ItemName TEXT, ClientName TEXT, DeviceName TEXT, PlayDuration INTEGER)")
    conn.executemany("INSERT INTO PlaybackActivity VALUES (?,?,?,?,?,?,?,?)", rows)
    conn.commit()
    conn.close()
    return str(path)


def _when(days_ago: float) -> str:
    return (NOW - dt.timedelta(days=days_ago)).strftime("%Y-%m-%d %H:%M:%S.1234567")


def _play(days_ago, user="ABCDEF", item="ITEM1", kind="Movie", name="Film", app="Jellyfin Web", device="Chrome", secs=3600):
    return (_when(days_ago), user, item, kind, name, app, device, secs)


# ---------- _app ----------

def test_app_kinds_english():
    """Apps and devices are grouped as TV, phone, computer, else the app's own name."""
    assert stats._app("Jellyfin Android TV", "Living room") == "TV"
    assert stats._app("Couchside", "Fire TV Stick") == "TV"
    assert stats._app("Jellyfin Mobile (iOS)", "iPhone") == "Phone"
    assert stats._app("Jellyfin Web", "Chrome") == "Computer"
    assert stats._app("Infuse", "Mac") == "Infuse"
    assert stats._app("", "") == "Other"


def test_app_kinds_french(fr):
    """The same groups, in French."""
    assert stats._app("Jellyfin Mobile", "Pixel Android") == "Téléphone"
    assert stats._app("Jellyfin Web", "Firefox") == "Ordinateur"
    assert stats._app("", "") == "Autre"


# ---------- _plays ----------

def test_plays_period_and_order(tmp_path):
    """Only plays since the period's start, oldest first, user and item ids lower-cased."""
    db = _reporting_db(tmp_path / "playback_reporting.db", [_play(1, item="NEW"), _play(100, item="OLD")])
    recent = stats._plays(db, NOW - dt.timedelta(days=30))
    assert [r[2] for r in recent] == ["new"]
    assert recent[0][1] == "abcdef"
    assert [r[2] for r in stats._plays(db, None)] == ["old", "new"]


def test_plays_skip_emulator_and_empty(tmp_path):
    """The Android TV emulator ("sdk_…" devices) and zero-length plays are not counted."""
    db = _reporting_db(tmp_path / "p.db", [_play(1, device="sdk_gphone64_x86_64"), _play(1, secs=0), _play(1, item="KEPT")])
    assert [r[2] for r in stats._plays(db, None)] == ["kept"]


def test_plays_without_plugin(tmp_path):
    """No playback_reporting.db (plugin not installed): no rows, no error."""
    assert stats._plays(str(tmp_path / "missing.db"), None) == []


async def test_for_user_only_counts_that_profile(tmp_path, settings, user, monkeypatch):
    """"My stats" counts the asked profile's plays only."""
    other = "f" * 32
    (tmp_path / "jellyfin").mkdir()     # settings.jellyfin_db's folder: the plugin's file sits next to jellyfin.db
    _reporting_db(tmp_path / "jellyfin" / "playback_reporting.db",
                  [_play(1, user=USER_ID.upper()), _play(2, user=USER_ID), _play(1, user=other)])
    monkeypatch.setattr(library, "index", async_value(library.Index({}, {}, {})))
    monkeypatch.setattr(stats, "seerr_users", async_value({}))
    out = await stats.for_user(None, settings, user, USER_ID, "30")
    assert out["totals"]["sessions"] == 2
    assert out["available"] is True
    assert out["requests"] == {"count": 0, "available": 0, "gigabytes": 0.0}


# ---------- _summary ----------

def _row(item, kind="Movie", name="Film", secs=3600, days_ago=1, app="Jellyfin Web", device="Chrome"):
    return (NOW - dt.timedelta(days=days_ago), USER_ID, item, kind, name, app, device, secs)


def test_summary_caps_long_sessions():
    """A player left open counts at most runtime + 15 min; unknown items 3 h (film) / 1 h 30 (episode)."""
    items = {"m1": {"type": "Movie", "name": "Known", "runtime": 6000, "genres": []}}
    assert stats._summary([_row("m1", secs=100000)], items, None, None)["totals"]["hours"] == round(6900 / 3600, 1)
    assert stats._summary([_row("x", secs=100000)], {}, None, None)["totals"]["hours"] == 3.0
    assert stats._summary([_row("e", kind="Episode", name="Show - s01e01 - Pilot", secs=100000)], {}, None, None)[
        "totals"]["hours"] == 1.5


def test_summary_counts_titles_and_short_plays():
    """Plays under a minute count in hours but not as watched; episodes are grouped by series."""
    items = {"e1": {"type": "Episode", "series": "s1", "seriesName": "Show", "runtime": 1800, "genres": []},
             "e2": {"type": "Episode", "series": "s1", "seriesName": "Show", "runtime": 1800, "genres": []},
             "s1": {"type": "Series", "name": "Show", "genres": ["Drama"]}}
    rows = [_row("e1", kind="Episode"), _row("e2", kind="Episode"), _row("m1", secs=30)]
    totals = stats._summary(rows, items, None, None)["totals"]
    assert (totals["episodes"], totals["series"], totals["movies"], totals["sessions"]) == (2, 1, 0, 3)


def test_summary_genres_english():
    """Genres come out in the profile's language (English)."""
    items = {"m1": {"type": "Movie", "name": "A", "runtime": 7200, "genres": ["Drama", "Comedy"]}}
    genres = stats._summary([_row("m1")], items, None, None)["genres"]
    assert [g["name"] for g in genres] == ["Drama", "Comedy"]
    assert genres[0]["hours"] == 1.0


def test_summary_genres_french(fr):
    """… and in French."""
    items = {"m1": {"type": "Movie", "name": "A", "runtime": 7200, "genres": ["Drama", "Comedy"]}}
    assert [g["name"] for g in stats._summary([_row("m1")], items, None, None)["genres"]] == ["Drame", "Comédie"]


# ---------- _sizes ----------

def _jellyfin_db(path) -> str:
    """A minimal jellyfin.db: two libraries holding the same film, a series with two seasons."""
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE BaseItems (Id TEXT, Type TEXT, Name TEXT, Size INTEGER, SeriesId TEXT, ParentIndexNumber INTEGER);
        CREATE TABLE BaseItemProviders (ItemId TEXT, ProviderId TEXT, ProviderValue TEXT);
        CREATE TABLE AncestorIds (ItemId TEXT, ParentItemId TEXT);
    """)
    folder = "MediaBrowser.Controller.Entities.CollectionFolder"
    conn.executemany("INSERT INTO BaseItems VALUES (?,?,?,?,?,?)", [
        ("LIB-VF", folder, "Films VF", None, None, None), ("LIB-VO", folder, "Movies", None, None, None),
        ("LIB-TV", folder, "Shows", None, None, None),
        ("M-VF", "MediaBrowser.Controller.Entities.Movies.Movie", "Matrix", 1000, None, None),
        ("M-VO", "MediaBrowser.Controller.Entities.Movies.Movie", "Matrix", 2000, None, None),
        ("S", "MediaBrowser.Controller.Entities.TV.Series", "Show", None, None, None),
        ("E1", "MediaBrowser.Controller.Entities.TV.Episode", "Pilot", 10, "S", 1),
        ("E2", "MediaBrowser.Controller.Entities.TV.Episode", "Next", 20, "S", 2),
    ])
    conn.executemany("INSERT INTO BaseItemProviders VALUES (?,?,?)",
                     [("M-VF", "Tmdb", "603"), ("M-VO", "Tmdb", "603"), ("S", "Tmdb", "1396")])
    conn.executemany("INSERT INTO AncestorIds VALUES (?,?)", [("M-VF", "LIB-VF"), ("M-VO", "LIB-VO"), ("S", "LIB-TV")])
    conn.commit()
    conn.close()
    return str(path)


def test_sizes_by_language_and_seasons(tmp_path):
    """A request's size is its version's file (library_lang), or the requested seasons' episodes; unknown = 0."""
    db = _jellyfin_db(tmp_path / "jellyfin.db")
    library_lang = {"Films VF": "vf", "Movies": "vo", "Shows": "vo"}
    wants = [("movie", 603, "vo", None), ("movie", 603, "vf", None), ("tv", 1396, "vo", [1]),
             ("tv", 1396, "vo", None), ("movie", 42, "vo", None)]
    assert stats._sizes(db, wants, library_lang) == [2000, 1000, 10, 30, 0]


def test_jellyfin_ids_round_trip():
    """API ids (32 hex) and jellyfin.db GUIDs convert both ways."""
    dashed = jellyfin_db.dashed("0123456789abcdef0123456789abcdef")
    assert dashed == "01234567-89AB-CDEF-0123-456789ABCDEF"
    assert jellyfin_db.plain(dashed) == "0123456789abcdef0123456789abcdef"


# ---------- server load ----------

def test_rates_between_two_readings():
    """Processor and busiest whole disk as fractions of the time between two readings."""
    a = (0.0, (100, 1000), {"sda": 0})
    b = (1.0, (600, 2000), {"sda": 500, "sdb": 900})        # sdb was not there before: ignored
    assert load._rates(a, b) == (0.5, 0.5)


def test_rates_are_clamped():
    """Counters that did not move or overflowed stay within 0..1."""
    a = (0.0, (100, 1000), {"sda": 0})
    assert load._rates(a, (0.5, (100, 1000), {"sda": 10_000})) == (0.0, 1.0)


def test_level_thresholds():
    """"ok" below 60 %, "busy" from 60 %, "high" from 85 %; memory only counts above 80 %."""
    assert load.level(0.1, 0.5, 0.1) == "ok"
    assert load.level(0.7, 0.5, 0.1) == "busy"
    assert load.level(0.1, 0.5, 0.9) == "high"
    assert load.level(0.0, 0.75, 0.0) == "ok"
    assert load.level(0.0, 0.85, 0.0) == "busy"
    assert load.level(0.0, 0.97, 0.0) == "high"
