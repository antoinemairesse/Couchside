"""The FastAPI app: the routes the web app calls (web/src/api.ts) exist with their methods, and the public / setup
endpoints answer before Couchside is set up. The lifespan (background jobs) is never started."""
from __future__ import annotations

import re

import pytest
from fastapi.routing import APIRoute, APIWebSocketRoute
from fastapi.testclient import TestClient

from conftest import REPO_DIR
from couchside import config

# (method, path) of every call in web/src/api.ts and the setup wizard (web/src/pages/Setup.tsx).
WEB_ROUTES = [
    ("GET", "/api/config"), ("GET", "/api/me"), ("PUT", "/api/me/prefs"), ("GET", "/api/home"),
    ("GET", "/api/item/{media_type}/{tmdb_id}"), ("GET", "/api/item/{media_type}/{tmdb_id}/similar"),
    ("GET", "/api/item/{media_type}/{tmdb_id}/after"), ("GET", "/api/item/{media_type}/{tmdb_id}/trailer"),
    ("GET", "/api/item/tv/{tmdb_id}/season/{season}"), ("GET", "/api/series/{series_jf_id}/season/{season}"),
    ("GET", "/api/quality/{key}"), ("GET", "/api/search"), ("GET", "/api/discover/{media_type}"),
    ("GET", "/api/library/{media_type}"), ("GET", "/api/calendar"), ("GET", "/api/random"), ("POST", "/api/refresh"),
    ("GET", "/api/requests"), ("POST", "/api/requests"),
    ("GET", "/api/letterboxd"), ("PUT", "/api/letterboxd"), ("DELETE", "/api/letterboxd"), ("POST", "/api/letterboxd/import"),
    ("POST", "/api/continue/hide"), ("POST", "/api/new-seasons/hide"), ("POST", "/api/played/{item_id}"),
    ("POST", "/api/issues"), ("GET", "/api/notifications"), ("POST", "/api/notifications/seen"),
    ("POST", "/api/push/subscribe"), ("POST", "/api/push/unsubscribe"), ("POST", "/api/push/test"),
    ("PUT", "/api/feedback/{key}"), ("GET", "/api/mylist"), ("PUT", "/api/mylist/{key}"), ("DELETE", "/api/mylist/{key}"),
    ("GET", "/api/server"), ("GET", "/api/stats"), ("GET", "/api/admin/stats"),
    ("GET", "/api/admin/live"), ("GET", "/api/admin/issues"), ("POST", "/api/admin/issues/{issue_id}"),
    ("GET", "/api/admin/requests"), ("GET", "/api/admin/storage"), ("GET", "/api/admin/accounts"),
    ("POST", "/api/admin/accounts"), ("PATCH", "/api/admin/accounts/{uid}"),
    ("GET", "/api/subtitles/{item_id}"), ("POST", "/api/subtitles/{item_id}"), ("POST", "/api/subtitles/{item_id}/sync"),
    ("DELETE", "/api/subtitles/{item_id}/{index}"),
    ("POST", "/api/party"), ("GET", "/api/party/{code}"), ("POST", "/api/party/{code}/join"), ("DELETE", "/api/party/{code}"),
    ("GET", "/api/party/{code}/jf/{path:path}"),
    ("GET", "/api/setup"), ("PUT", "/api/setup"), ("GET", "/api/setup/status"), ("POST", "/api/setup/code"),
    ("POST", "/api/setup/jellyfin"), ("POST", "/api/setup/jellyfin/login"), ("POST", "/api/setup/libraries"),
    ("POST", "/api/setup/seerr"), ("POST", "/api/setup/test"), ("GET", "/api/health"),
]


@pytest.fixture(scope="module")
def main():
    from couchside import main as m
    return m


@pytest.fixture(scope="module")
def api_routes(main) -> set[tuple[str, str]]:
    return {(method, r.path) for r in main.app.routes if isinstance(r, APIRoute) for method in r.methods}


@pytest.fixture
def client(main):
    """Without `with`: the lifespan (store, background jobs) does not run."""
    return TestClient(main.app)


def test_web_routes_exist(api_routes):
    """Each route the web app calls exists with that method."""
    missing = [route for route in WEB_ROUTES if route not in api_routes]
    assert not missing, f"routes the web app calls but the API lacks: {missing}"


def test_party_websocket_route(main):
    """The watch-party socket is served at /api/party/{code}/ws."""
    assert any(isinstance(r, APIWebSocketRoute) and r.path == "/api/party/{code}/ws" for r in main.app.routes)


# api.ts template parts that are not a plain id (itemExtra's `${what}`).
TEMPLATE_VALUES = {"what": ["similar", "after", "trailer"]}


def test_every_api_ts_path_has_a_route(main):
    """Every '/api/…' literal in web/src/api.ts reaches a route (template parts replaced by a value)."""
    src = REPO_DIR / "web" / "src" / "api.ts"
    if not src.exists():
        pytest.skip("web/ is not here")
    literals = re.findall(r"""['"`](/api/[^'"`]*)['"`]""", src.read_text(encoding="utf-8"))
    assert len(literals) > 40
    routes = [r for r in main.app.routes if isinstance(r, (APIRoute, APIWebSocketRoute))]
    for lit in literals:
        for what in TEMPLATE_VALUES["what"] if "${what}" in lit else [""]:
            path = re.sub(r"\$\{([^}]*)\}", lambda m: what if m.group(1) == "what" else "1", lit).split("?")[0]
            assert any(r.path_regex.match(path) for r in routes), f"{lit} ({path}) matches no API route"


def test_health(client):
    """/api/health answers without any service."""
    r = client.get("/api/health")
    assert (r.status_code, r.json()) == (200, {"ok": True})


def test_config_before_setup(client):
    """/api/config tells a fresh client that Couchside is not set up."""
    body = client.get("/api/config").json()
    assert body["configured"] is False
    assert body["versions"] == []


def test_protected_route_before_setup(client):
    """Before setup, the app's routes answer 503 "setup required"."""
    r = client.get("/api/me", headers={"Authorization": "Bearer x"})
    assert (r.status_code, r.json()["detail"]) == (503, "setup required")


def test_setup_code_is_checked(client, main):
    """The setup wizard needs the code from the logs."""
    assert client.post("/api/setup/code").status_code == 401
    assert client.post("/api/setup/code", headers={"X-Setup-Code": "WRONG"}).status_code == 401
    ok = client.post("/api/setup/code", headers={"X-Setup-Code": main.settings.setup_code.lower()})
    assert ok.status_code == 200


def test_unknown_api_route_is_404(client):
    """Unknown routes under /api are 404, not the web app's index page."""
    assert client.get("/api/no-such-route").status_code == 404


# ---------- configuration file ----------

def test_config_round_trip(tmp_path):
    """config.json written by the wizard reads back the same (versions, arrs, Seerr server ids, libraries)."""
    d = {"language": "fr", "jellyfin": {"url": "http://jf:8096/", "public_url": "", "lan_url": ""},
         "seerr": {"url": "http://seerr:5055", "key": "k"}, "public_url": "", "lan_url": "", "trakt_client_id": "",
         "versions": [{"id": "vf", "label": "VF", "audio": "fr", "sonarr": {"url": "http://sonarr:8989/", "key": "s"},
                       "radarr": {"url": "http://radarr:7878", "key": "r"}, "bazarr": None,
                       "seerr_radarr": "1", "seerr_sonarr": 2, "libraries": ["Films"]}]}
    s = config.from_dict(d, str(tmp_path))
    assert s.configured and s.language == "fr" and s.jellyfin_url == "http://jf:8096"
    assert s.sonarr["vf"].url == "http://sonarr:8989" and s.server_id("vf", "movie") == 1
    assert s.library_lang == {"Films": "vf"} and s.versions["vf"].dubbed
    again = config.from_dict(config.to_dict(s), str(tmp_path))
    assert config.to_dict(again) == config.to_dict(s)


def test_config_needs_jellyfin_seerr_and_a_version(tmp_path):
    """Not "configured" until Jellyfin, Seerr and one version are there; unknown languages fall back to English."""
    s = config.from_dict({"language": "de", "jellyfin": {"url": "http://jf"}, "seerr": {"url": "http://s"}}, str(tmp_path))
    assert (s.configured, s.language) == (False, "en")


def test_version_of_seerr_server(tmp_path):
    """A Seerr request's server id picks its version; no id means the first (default) version."""
    from conftest import make_settings
    from couchside.config import Version
    s = make_settings(tmp_path, vf=Version("vf", seerr_radarr=0, seerr_sonarr=0),
                      vo=Version("vo", seerr_radarr=1, seerr_sonarr=3))
    assert s.version_of("movie", 1) == "vo"
    assert s.version_of("tv", 3) == "vo"
    assert s.version_of("tv", 1) == "vf"
    assert s.version_of("movie", None) == "vf"
