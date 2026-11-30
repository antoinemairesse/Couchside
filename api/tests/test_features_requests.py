"""Title-page and catalogue behaviour (features.after / browse), requests and the admin's home / internet split."""
from __future__ import annotations

import sqlite3

import pytest
from fastapi import HTTPException

from conftest import SEERR, async_value, make_settings, make_user
from couchside import extras, features, jellyfin_db, library, requests, sagas, tmdb
from couchside.config import Arr, Version

# ---------- features.after ("Continue with…") ----------

SAGA = {"name": "The Matrix", "index": 1, "parts": [
    {"key": "movie:603", "status": "available", "played": True},
    {"key": "movie:604", "status": "available", "played": False}]}


async def test_after_next_saga_part(monkeypatch, user):
    """After a film, the next part of its saga on the server comes first."""
    monkeypatch.setattr(tmdb, "details", async_value({"id": 603}))
    monkeypatch.setattr(sagas, "for_detail", async_value(SAGA))
    monkeypatch.setattr(features, "similar", async_value([{"key": "movie:9", "status": "available"}]))
    out = await features.after(None, user, "movie", 603)
    assert out == {"card": SAGA["parts"][1], "reason": "Next in The Matrix"}


async def test_after_next_saga_part_french(monkeypatch, user, fr):
    """The reason is written in the profile's language."""
    monkeypatch.setattr(tmdb, "details", async_value({"id": 603}))
    monkeypatch.setattr(sagas, "for_detail", async_value(SAGA))
    assert (await features.after(None, user, "movie", 603))["reason"] == "La suite : The Matrix"


async def test_after_falls_back_to_similar(monkeypatch, user):
    """No playable next part: the first similar title on the server, not watched, not the title itself."""
    saga = {**SAGA, "parts": [SAGA["parts"][0], {"key": "movie:604", "status": "requested"}]}
    monkeypatch.setattr(tmdb, "details", async_value({"id": 603}))
    monkeypatch.setattr(sagas, "for_detail", async_value(saga))
    monkeypatch.setattr(features, "similar", async_value([
        {"key": "movie:603", "status": "available"}, {"key": "movie:7", "status": "requested"},
        {"key": "movie:8", "status": "available", "played": True}, {"key": "movie:9", "status": "available"}]))
    out = await features.after(None, user, "movie", 603)
    assert out == {"card": {"key": "movie:9", "status": "available"}, "reason": "In the same spirit"}


async def test_after_nothing(monkeypatch, user):
    """Nothing to suggest: card is None (the player then shows nothing)."""
    async def no_details(*a, **k):
        raise AssertionError("a series has no saga lookup")
    monkeypatch.setattr(tmdb, "details", no_details)
    monkeypatch.setattr(features, "similar", async_value([]))
    assert await features.after(None, user, "tv", 1396) == {"card": None}


# ---------- features.browse ----------

def _entry(n: int, media_type: str = "movie", **item) -> library.Entry:
    jf = {"Id": f"{n:x}" * 32, "Name": f"Title {n}", "Genres": ["Drama"],
          "DateCreated": f"2024-01-{n:02d}", **item}
    return library.Entry(f"{media_type}:{n}", media_type, n, {"main": jf})


@pytest.fixture
def fake_index(monkeypatch):
    entries = [_entry(1, RunTimeTicks=30), _entry(2, RunTimeTicks=10), _entry(3), _entry(4, "tv", RunTimeTicks=1)]
    idx = library.Index({e.key: e for e in entries}, {e.versions["main"]["Id"]: e for e in entries}, {})
    monkeypatch.setattr(library, "index", async_value(idx))
    return idx


async def test_browse_runtime_sort_shortest_first(fake_index, user, settings):
    """"Shortest" sort: shortest first, unknown lengths last; only the asked media type."""
    out = await features.browse(None, user, "movie", "runtime", None, 0, 60, settings=settings)
    assert [c["key"] for c in out["items"]] == ["movie:2", "movie:1", "movie:3"]
    assert out["total"] == 3


async def test_browse_added_sort_and_paging(fake_index, user, settings):
    """Default sort is newest first; start / limit page through it."""
    out = await features.browse(None, user, "movie", "added", None, 1, 1, settings=settings)
    assert [c["key"] for c in out["items"]] == ["movie:2"]
    assert out["total"] == 3


def _uhd_db(path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE BaseItems (Id TEXT, Type TEXT, Width INTEGER, SeriesId TEXT)")
    conn.executemany("INSERT INTO BaseItems VALUES (?,?,?,?)", [
        (jellyfin_db.dashed("1" * 32), "MediaBrowser.Controller.Entities.Movies.Movie", 3840, None),
        (jellyfin_db.dashed("2" * 32), "MediaBrowser.Controller.Entities.Movies.Movie", 1920, None),
        ("E", "MediaBrowser.Controller.Entities.TV.Episode", 3840, jellyfin_db.dashed("4" * 32))])
    conn.commit()
    conn.close()


async def test_browse_4k_filter(fake_index, user, settings):
    """The 4K filter keeps the films whose file is 4K wide (jellyfin.db) and the series with a 4K episode."""
    from pathlib import Path
    _uhd_db(Path(settings.jellyfin_db))
    movies = await features.browse(None, user, "movie", "added", None, 0, 60, uhd=True, settings=settings)
    assert [c["key"] for c in movies["items"]] == ["movie:1"]
    shows = await features.browse(None, user, "tv", "added", None, 0, 60, uhd=True, settings=settings)
    assert [c["key"] for c in shows["items"]] == ["tv:4"]


async def test_browse_4k_without_jellyfin_db(fake_index, user, settings):
    """No jellyfin.db mount: the 4K filter shows nothing instead of failing the page."""
    out = await features.browse(None, user, "movie", "added", None, 0, 60, uhd=True, settings=settings)
    assert out["items"] == [] and out["total"] == 0


# ---------- requests ----------

async def test_direct_request_seerr_without_sonarr_is_400(clients, upstream, settings):
    """Seerr knows no Sonarr: a clean 400, not an IndexError (500)."""
    upstream.on("GET", SEERR + "/api/v1/settings/sonarr", [])
    with pytest.raises(HTTPException) as err:
        await requests.add_to_arr_directly(clients, settings, "tv", 1396, [1], "main")
    assert err.value.status_code == 400
    assert err.value.detail == "Seerr has no Sonarr"


async def test_direct_request_seerr_without_radarr_is_400(clients, upstream, settings):
    """Seerr knows no Radarr: a clean 400 too."""
    upstream.on("GET", SEERR + "/api/v1/settings/radarr", [])
    with pytest.raises(HTTPException) as err:
        await requests.add_to_arr_directly(clients, settings, "movie", 603, [], "main")
    assert (err.value.status_code, err.value.detail) == (400, "Seerr has no Radarr")


async def test_direct_request_version_without_radarr(tmp_path):
    """A version with no Radarr refuses film requests before asking anyone."""
    s = make_settings(tmp_path, main=Version("main", sonarr=Arr("http://sonarr.test", "k")))
    with pytest.raises(HTTPException) as err:
        await requests.add_to_arr_directly(None, s, "movie", 603, [], "main")
    assert (err.value.status_code, err.value.detail) == (400, "This version has no Radarr")


async def test_create_seerr_created_nothing_is_not_ok(clients, upstream, settings):
    """Seerr answering without a request id (202 "No seasons available") is not reported as a success."""
    upstream.on("POST", SEERR + "/api/v1/request", {"message": "No seasons available to request"})
    asker = make_user(seerr_permissions=0)        # may not go around Seerr
    with pytest.raises(HTTPException) as err:
        await requests.create(clients, settings, asker, "tv", 1396, [13], "main")
    assert err.value.status_code == 409


async def test_create_tv_needs_seasons(clients, settings, user):
    """A series request without seasons is refused."""
    with pytest.raises(HTTPException) as err:
        await requests.create(clients, settings, user, "tv", 1396, [], "main")
    assert err.value.status_code == 400


def test_queue_info_counts_a_season_pack_once():
    """A season pack (one record per episode, same download) counts once, with its real progress."""
    pack = [{"downloadId": "x", "size": 100, "sizeleft": 40, "status": "downloading", "seasonNumber": 1}] * 10
    assert requests._queue_info(pack, None) == {"progress": 0.6, "eta": None, "items": 1, "state": "downloading"}


def test_queue_info_states():
    """Import blocked, finished (importing) and paused downloads are told apart."""
    blocked = [{"id": 1, "size": 10, "sizeleft": 0, "status": "completed", "trackedDownloadState": "importBlocked"}]
    assert requests._queue_info(blocked, None)["state"] == "blocked"
    done = [{"id": 1, "size": 10, "sizeleft": 0, "status": "completed", "trackedDownloadState": "importPending"}]
    assert requests._queue_info(done, None)["state"] == "importing"
    paused = [{"id": 1, "size": 10, "sizeleft": 5, "status": "paused", "trackedDownloadState": "downloading"}]
    assert requests._queue_info(paused, None)["state"] == "paused"
    assert requests._queue_info([], None) is None


def test_tvdb_seasons_drops_unknown():
    """TMDB seasons Sonarr does not have are dropped (Tokyo Ghoul S4), unless none is known."""
    series = {"seasons": [{"seasonNumber": n, "statistics": {"totalEpisodeCount": 12}} for n in (1, 2, 3)]}
    assert requests.tvdb_seasons(series, [3, 4]) == [3]
    assert requests.tvdb_seasons(series, [9]) == [9]
    assert requests.tvdb_seasons(None, [4]) == [4]


# ---------- extras._on_lan ----------

LAN_CASES = [
    ("192.168.1.20", True), ("10.8.0.3", True), ("172.18.0.5", True),      # home network, VPN, Docker
    ("127.0.0.1", True), ("::1", True), ("fe80::1%eth0", True), ("fd12:3456::1", True),
    ("::ffff:192.168.1.5", True),                                          # IPv4 seen through an IPv6 socket
    ("172.217.16.142", False), ("8.8.8.8", False), ("2a00:1450:4007::64", False), ("::ffff:8.8.8.8", False),
    ("", False), ("not-an-ip", False),
]


def test_on_lan():
    """Private, loopback and link-local addresses are "home"; public ones (172.217.x is Google) are internet."""
    wrong = [(ip, home) for ip, home in LAN_CASES if extras._on_lan(ip) is not home]
    assert not wrong, f"misclassified (address, expected home): {wrong}"
