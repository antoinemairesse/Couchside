"""Shared test helpers: an isolated data folder, a fake upstream (Jellyfin / Seerr / Sonarr / Radarr / Bazarr) behind a
real `Clients`, settings, a profile, and a runner for `async def` tests (no plugin needed).

Everything is offline: no service, no internet. Each test gets its own SQLite store and an empty cache."""
from __future__ import annotations

import asyncio
import inspect
import json
import os
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

# Before anything imports couchside: no COUCHSIDE_* variable of the machine running the tests may leak in
# (config.load() reads them when couchside.main is imported), and the data folder is a throwaway one.
for _name in [n for n in os.environ if n.startswith("COUCHSIDE_")]:
    del os.environ[_name]
_DATA = tempfile.mkdtemp(prefix="couchside-tests-")
os.environ["COUCHSIDE_DATA_DIR"] = _DATA
os.environ["COUCHSIDE_WEB_DIR"] = os.path.join(_DATA, "no-web")
os.environ["COUCHSIDE_JELLYFIN_DB"] = os.path.join(_DATA, "no-jellyfin", "jellyfin.db")
os.environ["COUCHSIDE_MEDIA_PATH"] = os.path.join(_DATA, "no-media")

API_DIR = Path(__file__).resolve().parents[1]
REPO_DIR = API_DIR.parent
sys.path.insert(0, str(API_DIR))

import httpx  # noqa: E402
import pytest  # noqa: E402

from couchside import art, frtext, i18n, letterboxd, library, sagas, store, users  # noqa: E402
from couchside.cache import cache  # noqa: E402
from couchside.clients import Clients  # noqa: E402
from couchside.config import Arr, Settings, Version  # noqa: E402

JELLYFIN, SEERR = "http://jellyfin.test", "http://seerr.test"
SONARR, RADARR, BAZARR = "http://sonarr.test", "http://radarr.test", "http://bazarr.test"
USER_ID = "0123456789abcdef0123456789abcdef"


# ---------- async tests ----------

@pytest.hookimpl(tryfirst=True)
def pytest_pyfunc_call(pyfuncitem):
    """`async def test_…` run in a fresh event loop (keeps the suite free of pytest-asyncio)."""
    if inspect.iscoroutinefunction(pyfuncitem.obj):
        args = {name: pyfuncitem.funcargs[name] for name in pyfuncitem._fixtureinfo.argnames}
        asyncio.run(pyfuncitem.obj(**args))
        return True
    return None


# ---------- isolation ----------

@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """A fresh store, an empty cache, English, and no state left by another test."""
    store.init(str(tmp_path / "data"))
    cache.invalidate(lambda k: True)
    for module, name, value in ((frtext, "_texts", None), (art, "_lib", None), (art, "_tm", None),
                                (sagas, "_map", None), (letterboxd, "_films", {})):
        monkeypatch.setattr(module, name, value, raising=False)
    monkeypatch.setattr(users, "VERSION_AUDIO", {"main": "original"})
    token = i18n.LANG.set("en")
    yield
    i18n.LANG.reset(token)
    cache.invalidate(lambda k: True)


@pytest.fixture
def fr():
    """The calling profile reads French."""
    token = i18n.LANG.set("fr")
    yield
    i18n.LANG.reset(token)


# ---------- configuration and profile ----------

def make_settings(tmp_path: Path, **versions: Version) -> Settings:
    s = Settings(configured=True, language="en", jellyfin_url=JELLYFIN, seerr_url=SEERR, seerr_key="seerr-key",
                 data_dir=str(tmp_path / "data"), jellyfin_db=str(tmp_path / "jellyfin" / "jellyfin.db"),
                 media_path=str(tmp_path / "media"))
    s.versions = versions or {"main": Version(
        "main", "Main", sonarr=Arr(SONARR, "sonarr-key"), radarr=Arr(RADARR, "radarr-key"),
        bazarr=Arr(BAZARR, "bazarr-key"), seerr_radarr=0, seerr_sonarr=0, libraries=["Movies", "Shows"])}
    return s


@pytest.fixture
def settings(tmp_path, monkeypatch) -> Settings:
    s = make_settings(tmp_path)
    monkeypatch.setattr(library, "SETTINGS", s)
    monkeypatch.setattr(library, "DEFAULT", s.default_version)
    return s


def make_user(**kw: Any) -> users.User:
    base = dict(token="token", id=USER_ID, name="Alice", is_admin=False,
                libraries=[users.Library("lib-movies", "Movies", "movies", "main"),
                           users.Library("lib-shows", "Shows", "tvshows", "main")],
                seerr_id=7, seerr_permissions=users.AUTO_APPROVE, prefs=store.Prefs("main", ""), versions=("main",))
    base.update(kw)
    return users.User(**base)


@pytest.fixture
def user() -> users.User:
    return make_user()


# ---------- fake upstream services behind a real Clients ----------

@dataclass
class Call:
    method: str
    base: str            # "http://sonarr.test"
    path: str            # "/api/v3/series"
    params: dict
    json: Any


class FakeUpstream:
    """Answers the HTTP requests a real `Clients` sends (httpx.MockTransport) and records every one of them.

    on("GET", SONARR + "/api/v3/series", [...]) sets an answer (a value, or a function of the httpx.Request);
    anything not set answers 404, which `Clients` turns into an `Upstream` error."""

    def __init__(self) -> None:
        self.routes: dict[tuple[str, str, str], Any] = {}
        self.calls: list[Call] = []

    def on(self, method: str, url: str, answer: Any) -> "FakeUpstream":
        u = urlsplit(url)
        self.routes[(method.upper(), f"{u.scheme}://{u.netloc}", u.path)] = answer
        return self

    def handler(self, request: httpx.Request) -> httpx.Response:
        base = f"{request.url.scheme}://{request.url.host}"
        body = json.loads(request.content) if request.content else None
        self.calls.append(Call(request.method, base, request.url.path, dict(request.url.params), body))
        key = (request.method, base, request.url.path)
        if key not in self.routes:
            return httpx.Response(404, json={"message": f"not faked: {request.method} {request.url}"})
        answer = self.routes[key]
        data = answer(request) if callable(answer) else answer
        return httpx.Response(200, json=data)

    def paths(self, base: str, method: str | None = None) -> list[str]:
        return [c.path for c in self.calls if c.base == base and (method is None or c.method == method)]

    def find(self, method: str, base: str, path: str) -> list[Call]:
        return [c for c in self.calls if c.method == method and c.base == base and c.path == path]


@pytest.fixture
def upstream() -> FakeUpstream:
    return FakeUpstream()


@pytest.fixture
def clients(settings, upstream):
    c = Clients(settings)
    c.http = httpx.AsyncClient(transport=httpx.MockTransport(upstream.handler))
    return c


def async_value(value: Any) -> Callable[..., Any]:
    """An async function that returns `value` whatever it is called with (for monkeypatching)."""
    async def fn(*args: Any, **kw: Any) -> Any:
        return value
    return fn
