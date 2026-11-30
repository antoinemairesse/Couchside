"""The paths Couchside calls on Sonarr, Radarr and Bazarr.

A refactor once turned every Sonarr / Bazarr "/series" call into "/shows": nothing failed loudly, requests simply
stopped progressing. These tests send the real calls through a fake server and check the exact paths."""
from __future__ import annotations

import datetime as dt
import time

import pytest

from conftest import BAZARR, RADARR, SEERR, SONARR, make_settings
from couchside import extras, requests, seasons, stale, store, subtitles
from couchside.clients import Clients, Upstream

SONARR_PATHS = ("/api/v3/series", "/api/v3/queue", "/api/v3/episode", "/api/v3/command")
RADARR_PATHS = ("/api/v3/movie", "/api/v3/queue", "/api/v3/command")


def assert_sonarr_paths(upstream) -> None:
    paths = upstream.paths(SONARR)
    assert paths, "no Sonarr call at all"
    assert all(p.startswith(SONARR_PATHS) for p in paths), paths
    assert not any("/shows" in p for p in paths), paths


def assert_radarr_paths(upstream) -> None:
    paths = upstream.paths(RADARR)
    assert paths, "no Radarr call at all"
    assert all(p.startswith(RADARR_PATHS) for p in paths), paths


def old(days: int = 30) -> str:
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)).isoformat().replace("+00:00", "Z")


async def test_arr_builds_v3_url_with_key(clients, upstream):
    """clients.arr() calls <arr>/api/v3<path> with the instance's API key."""
    upstream.on("GET", SONARR + "/api/v3/series", [])
    await clients.arr("sonarr", "main", "/series")
    call = upstream.calls[0]
    assert (call.base, call.path) == (SONARR, "/api/v3/series")


async def test_arr_unknown_version_is_503(clients):
    """A version without that arr is an Upstream 503, not a crash."""
    with pytest.raises(Upstream) as err:
        await clients.arr("sonarr", "nope", "/series")
    assert err.value.status == 503


async def test_snapshot_reads_series_movie_and_queues(clients, upstream):
    """arr_snapshot() lists Sonarr /series + /queue and Radarr /movie + /queue, keyed by TMDB id."""
    upstream.on("GET", SONARR + "/api/v3/series", [{"id": 3, "tmdbId": 1396}])
    upstream.on("GET", SONARR + "/api/v3/queue", {"records": [{"series": {"tmdbId": 1396}, "size": 10, "sizeleft": 5}]})
    upstream.on("GET", RADARR + "/api/v3/movie", [{"id": 4, "tmdbId": 603, "hasFile": True}])
    upstream.on("GET", RADARR + "/api/v3/queue", {"records": []})
    snap = await requests.arr_snapshot(clients)
    assert sorted(upstream.paths(SONARR)) == ["/api/v3/queue", "/api/v3/series"]
    assert sorted(upstream.paths(RADARR)) == ["/api/v3/movie", "/api/v3/queue"]
    assert snap["on_disk"][("tv", "main", 1396)]["id"] == 3
    assert snap["on_disk"][("movie", "main", 603)]["id"] == 4
    assert len(snap["queues"][("tv", "main", 1396)]) == 1


async def test_arr_download_reports_progress(clients, upstream):
    """A title in Sonarr's queue reads as downloading, with its progress."""
    upstream.on("GET", SONARR + "/api/v3/series", [])
    upstream.on("GET", SONARR + "/api/v3/queue", {"records": [
        {"series": {"tmdbId": 1396}, "downloadId": "a", "size": 100, "sizeleft": 25, "status": "downloading"}]})
    upstream.on("GET", RADARR + "/api/v3/movie", [])
    upstream.on("GET", RADARR + "/api/v3/queue", {"records": []})
    dl = await requests.arr_download(clients, "tv", "main", 1396)
    assert dl == {"progress": 0.75, "eta": None, "items": 1, "state": "downloading"}


async def test_direct_movie_request_uses_radarr_movie(clients, upstream, settings):
    """A request sent straight to Radarr looks the film up and adds it under /movie."""
    upstream.on("GET", SEERR + "/api/v1/settings/radarr",
                [{"id": 0, "isDefault": True, "is4k": False, "activeProfileId": 4, "activeDirectory": "/movies"}])
    upstream.on("GET", RADARR + "/api/v3/movie", [])
    upstream.on("GET", RADARR + "/api/v3/movie/lookup/tmdb", {"title": "The Matrix", "tmdbId": 603})
    upstream.on("POST", RADARR + "/api/v3/movie", {"id": 12})
    out = await requests.add_to_arr_directly(clients, settings, "movie", 603, [], "main")
    assert out == {"id": 12}
    assert_radarr_paths(upstream)
    added = upstream.find("POST", RADARR, "/api/v3/movie")[0].json
    assert (added["qualityProfileId"], added["rootFolderPath"], added["monitored"]) == (4, "/movies", True)


async def test_direct_series_request_uses_sonarr_series(clients, upstream, settings):
    """A request sent straight to Sonarr looks the show up and adds it under /series, monitoring only those seasons."""
    upstream.on("GET", SEERR + "/api/v1/settings/sonarr",
                [{"id": 0, "isDefault": True, "is4k": False, "activeProfileId": 6, "activeDirectory": "/tv"}])
    upstream.on("GET", SEERR + "/api/v1/tv/1396", {"externalIds": {"tvdbId": 81189}, "keywords": []})
    upstream.on("GET", SONARR + "/api/v3/series", [])
    upstream.on("GET", SONARR + "/api/v3/series/lookup",
                [{"title": "Breaking Bad", "seasons": [{"seasonNumber": n} for n in (0, 1, 2)]}])
    upstream.on("POST", SONARR + "/api/v3/series", {"id": 9})
    out = await requests.add_to_arr_directly(clients, settings, "tv", 1396, [2], "main")
    assert out == {"id": 9}
    assert_sonarr_paths(upstream)
    added = upstream.find("POST", SONARR, "/api/v3/series")[0].json
    assert [s["seasonNumber"] for s in added["seasons"] if s["monitored"]] == [2]
    assert added["rootFolderPath"] == "/tv"


async def test_direct_series_request_existing_show(clients, upstream, settings):
    """A show Sonarr already has: PUT /series/{id}, then a SeasonSearch command per season."""
    upstream.on("GET", SEERR + "/api/v1/settings/sonarr",
                [{"id": 0, "isDefault": True, "is4k": False, "activeProfileId": 6, "activeDirectory": "/tv"}])
    upstream.on("GET", SEERR + "/api/v1/tv/1396", {"externalIds": {"tvdbId": 81189}})
    upstream.on("GET", SONARR + "/api/v3/series",
                [{"id": 9, "seasons": [{"seasonNumber": 1, "monitored": False}, {"seasonNumber": 2, "monitored": False}]}])
    upstream.on("PUT", SONARR + "/api/v3/series/9", {})
    upstream.on("POST", SONARR + "/api/v3/command", {})
    await requests.add_to_arr_directly(clients, settings, "tv", 1396, [2], "main")
    assert_sonarr_paths(upstream)
    put = upstream.find("PUT", SONARR, "/api/v3/series/9")[0].json
    assert [s["monitored"] for s in put["seasons"]] == [False, True]
    assert [c.json for c in upstream.find("POST", SONARR, "/api/v3/command")] == [
        {"name": "SeasonSearch", "seriesId": 9, "seasonNumber": 2}]


def _split_show(upstream) -> None:
    """TMDB: one 4-episode season; Sonarr (TheTVDB): two seasons of 2, same air dates (the JUJUTSU KAISEN case)."""
    days = ["2024-01-0%d" % d for d in (1, 2, 3, 4)]
    upstream.on("GET", SEERR + "/api/v1/tv/500", {"seasons": [{"seasonNumber": 1, "episodeCount": 4}]})
    upstream.on("GET", SEERR + "/api/v1/tv/500/season/1",
                {"episodes": [{"episodeNumber": i + 1, "airDate": d} for i, d in enumerate(days)]})
    upstream.on("GET", SONARR + "/api/v3/series", [{"id": 21, "tmdbId": 500, "monitored": True, "seasons": [
        {"seasonNumber": 1, "statistics": {"totalEpisodeCount": 2}},
        {"seasonNumber": 2, "statistics": {"totalEpisodeCount": 2}}]}])
    upstream.on("GET", SONARR + "/api/v3/queue", {"records": []})
    upstream.on("GET", SONARR + "/api/v3/episode", [
        {"seasonNumber": s, "episodeNumber": e, "airDate": days[(s - 1) * 2 + e - 1]} for s in (1, 2) for e in (1, 2)])
    upstream.on("GET", RADARR + "/api/v3/movie", [])
    upstream.on("GET", RADARR + "/api/v3/queue", {"records": []})


async def test_season_sync_monitors_tvdb_seasons(clients, upstream):
    """A request for TMDB season 1 makes Sonarr monitor + search the TheTVDB seasons that hold it, via /series."""
    _split_show(upstream)
    upstream.on("GET", SONARR + "/api/v3/series/21", {"id": 21, "seasons": [
        {"seasonNumber": 1, "monitored": True}, {"seasonNumber": 2, "monitored": False}]})
    upstream.on("PUT", SONARR + "/api/v3/series/21", {})
    upstream.on("POST", SONARR + "/api/v3/command", {})
    assert await seasons.sync_request(clients, "main", 500, [1]) is True
    assert_sonarr_paths(upstream)
    put = upstream.find("PUT", SONARR, "/api/v3/series/21")[0].json
    assert [s["monitored"] for s in put["seasons"]] == [True, True]
    assert [c.json["seasonNumber"] for c in upstream.find("POST", SONARR, "/api/v3/command")] == [2]
    assert sorted(r[0] for r in store.query("SELECT tvdb_season FROM season_sync")) == [1, 2]


async def test_season_layout_maps_tvdb_to_tmdb(clients, upstream):
    """The air-date alignment puts TheTVDB S2E1 in TMDB's S1E3."""
    _split_show(upstream)
    lay = await seasons.layout(clients, 500)
    assert lay is not None
    assert lay.tmdb(2, 1) == (1, 3)
    assert lay.tvdb_seasons([1]) == [1, 2]


async def test_stale_reaper_deletes_dead_requests(clients, upstream, settings):
    """Dead requests (gone from Radarr, or unmonitored with aired episodes missing) are deleted from Seerr; the
    arrs are read through /movie, /series, /queue and /episode."""
    upstream.on("GET", SONARR + "/api/v3/series", [{"id": 21, "tmdbId": 77, "monitored": False}])
    upstream.on("GET", SONARR + "/api/v3/queue", {"records": []})
    upstream.on("GET", SONARR + "/api/v3/episode", [
        {"seasonNumber": 1, "episodeNumber": 1, "hasFile": False, "monitored": False, "airDateUtc": old(100)}])
    upstream.on("GET", RADARR + "/api/v3/movie", [{"id": 4, "tmdbId": 603, "hasFile": True}])
    upstream.on("GET", RADARR + "/api/v3/queue", {"records": []})
    upstream.on("GET", SEERR + "/api/v1/tv/77", {"seasons": [{"seasonNumber": 1, "episodeCount": 1}]})
    upstream.on("GET", SEERR + "/api/v1/request", {"results": [
        {"id": 1, "status": 2, "type": "tv", "media": {"tmdbId": 77}, "seasons": [{"seasonNumber": 1}], "createdAt": old()},
        {"id": 2, "status": 2, "type": "movie", "media": {"tmdbId": 999}, "createdAt": old()},       # gone from Radarr
        {"id": 3, "status": 2, "type": "movie", "media": {"tmdbId": 603}, "createdAt": old()},       # has its file
    ]})
    upstream.on("DELETE", SEERR + "/api/v1/request/1", None)
    upstream.on("DELETE", SEERR + "/api/v1/request/2", None)
    done = await stale.reap(clients, settings)
    assert len(done) == 2
    assert sorted(upstream.paths(SEERR, "DELETE")) == ["/api/v1/request/1", "/api/v1/request/2"]
    assert_sonarr_paths(upstream)
    assert_radarr_paths(upstream)


async def test_stale_reaper_keeps_young_and_direct_live(clients, upstream, settings):
    """A request younger than MIN_AGE is never judged; a direct request still monitored stays."""
    upstream.on("GET", SONARR + "/api/v3/series", [])
    upstream.on("GET", SONARR + "/api/v3/queue", {"records": []})
    upstream.on("GET", RADARR + "/api/v3/movie", [{"id": 4, "tmdbId": 10, "hasFile": False, "monitored": True}])
    upstream.on("GET", RADARR + "/api/v3/queue", {"records": []})
    upstream.on("GET", SEERR + "/api/v1/request", {"results": [
        {"id": 5, "status": 2, "type": "movie", "media": {"tmdbId": 999}, "createdAt": old(0)}]})
    store.execute("INSERT INTO direct_requests VALUES(?,?,?,?,?,?)", ("u", "movie", 10, "main", "[]", time.time() - 86400))
    assert await stale.reap(clients, settings) == []
    assert upstream.paths(SEERR, "DELETE") == []


async def test_storage_report_reads_movie_and_series(clients, upstream, settings):
    """Admin → storage lists Radarr /movie and Sonarr /series sizes, biggest first."""
    upstream.on("GET", RADARR + "/api/v3/movie", [{"id": 1, "title": "Small", "tmdbId": 1, "sizeOnDisk": 10},
                                                   {"id": 2, "title": "Nothing", "tmdbId": 2, "sizeOnDisk": 0}])
    upstream.on("GET", SONARR + "/api/v3/series", [{"id": 3, "title": "Big", "tmdbId": 3, "statistics": {"sizeOnDisk": 99}}])
    report = await extras.storage_report(clients, settings)
    assert [(i["title"], i["key"]) for i in report["items"]] == [("Big", "tv:3"), ("Small", "movie:1")]
    assert upstream.paths(RADARR) == ["/api/v3/movie"]
    assert upstream.paths(SONARR) == ["/api/v3/series"]


async def test_bazarr_episode_lookup_uses_series(clients, upstream):
    """An episode's Bazarr ids come from Bazarr's /api/series then /api/episodes (paths mapped between containers)."""
    upstream.on("GET", BAZARR + "/api/series", {"data": [{"path": "/tv/Show (2020)", "sonarrSeriesId": 5}]})
    upstream.on("GET", BAZARR + "/api/episodes", {"data": [
        {"path": "/tv/Show (2020)/Season 01/Show - S01E01.mkv", "sonarrEpisodeId": 9}]})
    item = {"Type": "Episode", "Path": "/media/tv/Show (2020)/Season 01/Show - S01E01.mkv"}
    target = await subtitles._bazarr_target(clients, item)
    assert target == {"inst": "main", "jf": "/media/", "bz": "/", "type": "episode", "id": 9, "series": 5}
    assert upstream.paths(BAZARR) == ["/api/series", "/api/episodes"]
    assert upstream.calls[1].params == {"seriesid[]": "5"}


async def test_bazarr_movie_lookup_uses_movies(clients, upstream):
    """A film's Bazarr id comes from Bazarr's /api/movies."""
    upstream.on("GET", BAZARR + "/api/movies", {"data": [{"path": "/movies/Film (1999)/Film.mkv", "radarrId": 3}]})
    target = await subtitles._bazarr_target(clients, {"Type": "Movie", "Path": "/media/movies/Film (1999)/Film.mkv"})
    assert target is not None and (target["type"], target["id"]) == ("movie", 3)
    assert upstream.paths(BAZARR) == ["/api/movies"]


async def test_bazarr_not_configured_is_skipped(tmp_path):
    """No Bazarr in any version: no lookup, no call."""
    from couchside.config import Version
    c = Clients(make_settings(tmp_path, main=Version("main")))
    assert await subtitles._bazarr_target(c, {"Type": "Movie", "Path": "/m/a.mkv"}) is None
    await c.close()
