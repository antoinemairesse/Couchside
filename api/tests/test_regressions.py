"""Bugs found in a review: language of TMDB data, watch-party subtitles, requests in a version Seerr cannot route,
the setup code and the setup wizard's error handling."""
from __future__ import annotations

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from conftest import JELLYFIN, SEERR, async_value, make_settings, make_user
from couchside import features, frtext, library, party, requests, sagas, setup, store, tmdb
from couchside.config import Arr, Version


# ---------- TMDB data in the instance's language ----------

async def test_tmdb_details_default_language_is_the_instances(clients, upstream, monkeypatch):
    """main.boot() sets tmdb.LANG after import: a call without a language must use it, not the import-time "en"."""
    monkeypatch.setattr(tmdb, "LANG", "fr")
    upstream.on("GET", SEERR + "/api/v1/movie/603", {"id": 603})
    upstream.on("GET", SEERR + "/api/v1/tv/1396/season/1", {"episodes": []})
    upstream.on("GET", SEERR + "/api/v1/collection/2344", {"id": 2344})
    await tmdb.details(clients, "movie", 603)
    await tmdb.season(clients, 1396, 1)
    await sagas.collection(clients, 2344)
    assert [c.params.get("language") for c in upstream.calls] == ["fr", "fr", "fr"]


async def test_tmdb_discover_default_language_is_the_instances(clients, upstream, monkeypatch):
    monkeypatch.setattr(tmdb, "LANG", "fr")
    upstream.on("GET", SEERR + "/api/v1/discover/trending", {"results": []})
    await tmdb.discover(clients, "trending")
    assert upstream.calls[0].params.get("language") == "fr"


async def test_frtext_fetches_french_on_an_english_instance(clients, upstream, monkeypatch):
    """frtext is the French titles / synopses: asked in French whatever the instance's language."""
    monkeypatch.setattr(tmdb, "LANG", "en")
    upstream.on("GET", SEERR + "/api/v1/movie/603",
                lambda r: {"id": 603, "title": "Matrix" if r.url.params.get("language") == "fr" else "The Matrix",
                           "overview": "", "originalLanguage": "en"})
    frtext._pending.add("movie:603")
    await frtext._fill(clients)
    assert frtext.title("movie:603") == "Matrix"


async def test_details_overview_in_the_readers_language(monkeypatch, settings, user):
    """A profile reading French on an English instance gets TMDB's French synopsis on a title page (a Japanese film)."""
    monkeypatch.setattr(tmdb, "LANG", "en")
    calls = []

    async def details(clients, media_type, tmdb_id, lang=None):
        calls.append(lang)
        return {"id": tmdb_id, "title": "Akira", "originalLanguage": "ja",
                "overview": "Néo-Tokyo…" if lang == "fr" else "Neo-Tokyo…"}
    monkeypatch.setattr(tmdb, "details", details)
    monkeypatch.setattr(library, "index", async_value(library.Index({}, {}, {})))
    monkeypatch.setattr(sagas, "for_detail", async_value(None))
    reader = make_user(prefs=store.Prefs("main", "", meta_lang="fr", ui_lang="fr"))
    out = await features.details(None, settings, reader, "movie", 603)
    assert out["overview"] == "Néo-Tokyo…"


# ---------- watch parties ----------

ITEM = "a" * 32


def _party_upstream(upstream) -> None:
    upstream.on("GET", JELLYFIN + f"/Items/{ITEM}", {"Id": ITEM, "Name": "Film", "Type": "Movie"})
    upstream.on("POST", JELLYFIN + f"/Items/{ITEM}/PlaybackInfo", {"PlaySessionId": "ps", "MediaSources": [{
        "Id": ITEM, "TranscodingUrl": f"/videos/{ITEM}/master.m3u8?DeviceId=d&api_key=secret",
        "MediaStreams": [{"Type": "Audio", "Index": 1, "Language": "fre", "IsDefault": True},
                         {"Type": "Subtitle", "Index": 2, "Language": "eng", "IsTextSubtitleStream": True,
                          "DeliveryMethod": "Hls"}]}]})
    upstream.on("GET", JELLYFIN + f"/MediaSegments/{ITEM}", {"Items": []})


async def test_party_keeps_subtitles_asked_with_audio_present(clients, upstream, settings, monkeypatch):
    """The web sends subtitlesOnlyIfMissing=false for "subtitles on": the request model must keep it, else the guests
    never get the subtitles when the film has audio in the host's language."""
    from couchside import main
    monkeypatch.setattr(party, "PARTIES", {})
    _party_upstream(upstream)
    body = main.PartyIn(itemId=ITEM, audio="fre", subtitles="eng", subtitlesOnlyIfMissing=False).model_dump()
    admin = make_user(is_admin=True)
    created = await party.create(clients, settings, admin, body)
    assert party.PARTIES[created["code"]].info["defaultSubtitle"] == "en"


# ---------- requests ----------

async def test_request_in_version_without_seerr_server_does_not_go_to_seerr_default(clients, upstream, tmp_path, monkeypatch):
    """A second version whose Radarr is unknown to Seerr (no server id): Seerr would put the film in its default
    Radarr — the other version's. It must not be sent to Seerr that way."""
    s = make_settings(tmp_path, main=Version("main", "VF", radarr=Arr("http://radarr.test", "k"), seerr_radarr=0,
                                             libraries=["Films"]),
                      vo=Version("vo", "VO", sonarr=Arr("http://sonarr.test", "k"), seerr_sonarr=1, libraries=["Shows VO"]))
    upstream.on("POST", SEERR + "/api/v1/request", {"id": 99})
    upstream.on("GET", SEERR + "/api/v1/settings/radarr", [{"id": 0, "isDefault": True, "activeProfileId": 1,
                                                            "activeDirectory": "/movies"}])
    asker = make_user(libraries=[library_of("Films", "main"), library_of("Shows VO", "vo")], versions=("main", "vo"))
    clients.s = s
    with pytest.raises(HTTPException) as err:
        await requests.create(clients, s, asker, "movie", 603, None, "vo")
    assert err.value.status_code == 400
    assert not upstream.find("POST", SEERR, "/api/v1/request")


def library_of(name: str, version: str):
    from couchside.users import Library
    return Library(f"id-{name}", name, "movies" if "Films" in name else "tvshows", version)


# ---------- setup ----------

@pytest.fixture
def client():
    from couchside import main
    return TestClient(main.app)


def test_setup_code_tries_are_limited(client, monkeypatch):
    """The setup code (24 bits) cannot be brute-forced: after too many wrong codes an address is refused, even with
    the right one."""
    from couchside import main
    monkeypatch.setattr(main, "SETUP_FAILS", {})
    for _ in range(main.SETUP_FAIL_MAX):
        assert client.post("/api/setup/code", headers={"X-Setup-Code": "WRONG"}).status_code == 401
    r = client.post("/api/setup/code", headers={"X-Setup-Code": main.settings.setup_code})
    assert r.status_code == 429


def test_storage_needs_a_profile(client):
    """The disk space is not public: like every app route, it answers 503 before setup (401 without a token after)."""
    assert client.get("/api/storage").status_code == 503


async def test_setup_jellyfin_login_not_json_is_400(monkeypatch):
    """An address answering 200 with an HTML page (a proxy's login page) is a clear 400, not a 500."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>login</html>", headers={"content-type": "text/html"})
    monkeypatch.setattr(setup, "_http", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    with pytest.raises(HTTPException) as err:
        await setup.jellyfin_login("http://jf.test", "admin", "pw")
    assert err.value.status_code == 400


async def test_setup_libraries_unexpected_json_is_400(monkeypatch):
    """Another service answering JSON that is not Jellyfin's folder list: a 400 too."""
    monkeypatch.setattr(setup, "_http", lambda: httpx.AsyncClient(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json={"status": "ok"}))))
    with pytest.raises(HTTPException) as err:
        await setup.jellyfin_libraries("http://jf.test", "token")
    assert err.value.status_code == 400


# ---------- dead requests ----------

async def test_stale_reaper_skips_requests_of_a_seerr_server_no_version_has(clients, upstream, settings):
    """A request on a Seerr Radarr that no version declares (an anime / kids Radarr Couchside does not manage) is not
    judged against the default version's Radarr — where the film is absent — and deleted every hour."""
    import datetime as dt
    from conftest import RADARR, SONARR
    from couchside import stale
    old = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=30)).isoformat()
    upstream.on("GET", SONARR + "/api/v3/series", [])
    upstream.on("GET", SONARR + "/api/v3/queue", {"records": []})
    upstream.on("GET", RADARR + "/api/v3/movie", [])
    upstream.on("GET", RADARR + "/api/v3/queue", {"records": []})
    upstream.on("GET", SEERR + "/api/v1/request", {"results": [
        {"id": 8, "status": 2, "type": "movie", "serverId": 5, "media": {"tmdbId": 129}, "createdAt": old}]})
    upstream.on("DELETE", SEERR + "/api/v1/request/8", None)
    assert await stale.reap(clients, settings) == []
    assert not upstream.paths(SEERR, "DELETE")


async def test_season_sync_skips_requests_of_a_seerr_server_no_version_has(clients, upstream, settings, monkeypatch):
    """Same for the season sync: a request on an unmanaged Sonarr must not monitor and search seasons in the default
    version's Sonarr."""
    import datetime as dt
    from couchside import seasons
    synced = []

    async def sync_request(clients, lang, tmdb_id, tmdb_seasons):
        synced.append((lang, tmdb_id))
        return True
    monkeypatch.setattr(seasons, "sync_request", sync_request)
    recent = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=2)).isoformat()
    upstream.on("GET", SEERR + "/api/v1/request", {"results": [
        {"id": 8, "status": 2, "type": "tv", "serverId": 5, "media": {"tmdbId": 77}, "seasons": [{"seasonNumber": 2}],
         "createdAt": recent},
        {"id": 9, "status": 2, "type": "tv", "serverId": 0, "media": {"tmdbId": 78}, "seasons": [{"seasonNumber": 1}],
         "createdAt": recent}]})
    await seasons.sync_all(clients)
    assert synced == [("main", 78)]
