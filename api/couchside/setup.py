"""First-run setup wizard (and Admin → Settings later): test each service, find Sonarr / Radarr through Seerr, save.

Before the first save, every call needs the setup code printed in the container's logs. Afterwards, only a Jellyfin
administrator of the configured server may read or change the settings.
"""
from __future__ import annotations

import logging
from typing import Any

import httpx
from fastapi import HTTPException

from . import config
from .config import Arr, Settings
from .i18n import t

log = logging.getLogger("couchside.setup")
HEADER = 'MediaBrowser Client="Couchside", Device="Couchside setup", DeviceId="couchside-setup", Version="0.1"'


def _http() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0), follow_redirects=True)


def _fail(service: str, exc: Exception | int) -> HTTPException:
    if isinstance(exc, int):
        msg = {401: "wrong API key or password", 403: "access denied", 404: "not found at this address"}.get(exc, f"error {exc}")
    else:
        msg = "cannot be reached at this address"
    return HTTPException(400, f"{service}: {msg}")


async def _get(service: str, url: str, **kw: Any) -> Any:
    async with _http() as http:
        try:
            r = await http.get(url, **kw)
        except httpx.HTTPError as exc:
            raise _fail(service, exc) from exc
    if r.status_code >= 400:
        raise _fail(service, r.status_code)
    try:
        return r.json()
    except ValueError as exc:
        raise HTTPException(400, f"{service}: this address does not answer like {service}") from exc


# ---------- Jellyfin ----------

async def jellyfin_info(url: str) -> dict:
    info = await _get("Jellyfin", url.rstrip("/") + "/System/Info/Public")
    if "Version" not in info:
        raise HTTPException(400, t("Jellyfin: this address does not answer like Jellyfin"))
    return {"name": info.get("ServerName"), "version": info.get("Version")}


async def jellyfin_login(url: str, username: str, password: str) -> dict:
    """An administrator's token on that Jellyfin (proves who sets Couchside up; lists the libraries)."""
    async with _http() as http:
        try:
            r = await http.post(url.rstrip("/") + "/Users/AuthenticateByName", json={"Username": username, "Pw": password},
                                headers={"Authorization": HEADER})
        except httpx.HTTPError as exc:
            raise _fail("Jellyfin", exc) from exc
    if r.status_code in (400, 401):
        raise HTTPException(400, t("Jellyfin: wrong username or password"))
    if r.status_code >= 400:
        raise _fail("Jellyfin", r.status_code)
    try:
        data = r.json()
    except ValueError:
        data = None
    if not isinstance(data, dict) or not data.get("AccessToken"):
        raise HTTPException(400, t("Jellyfin: this address does not answer like Jellyfin"))
    if not (data.get("User") or {}).get("Policy", {}).get("IsAdministrator"):
        raise HTTPException(403, t("Jellyfin: this account is not an administrator"))
    return {"token": data["AccessToken"], "user": data["User"]["Name"]}


async def jellyfin_key(url: str, key: str) -> dict:
    """A Jellyfin API key (Dashboard → API Keys) instead of an administrator's password: admin rights too."""
    async with _http() as http:
        try:
            r = await http.get(url.rstrip("/") + "/System/Info", headers={"Authorization": f'{HEADER}, Token="{key}"'})
        except httpx.HTTPError as exc:
            raise _fail("Jellyfin", exc) from exc
    if r.status_code in (401, 403):
        raise HTTPException(400, t("Jellyfin: wrong API key"))
    if r.status_code >= 400:
        raise _fail("Jellyfin", r.status_code)
    return {"token": key, "user": "API key"}


async def jellyfin_libraries(url: str, token: str) -> list[dict]:
    folders = await _get("Jellyfin", url.rstrip("/") + "/Library/VirtualFolders",
                         headers={"Authorization": f'{HEADER}, Token="{token}"'})
    if not isinstance(folders, list) or not all(isinstance(f, dict) and "Name" in f for f in folders):
        raise HTTPException(400, t("Jellyfin: this address does not answer like Jellyfin"))
    return [{"name": f["Name"], "kind": f.get("CollectionType"), "paths": f.get("Locations") or []}
            for f in folders if f.get("CollectionType") in ("movies", "tvshows")]


# ---------- Seerr (Jellyseerr / Seerr) and the arrs it knows ----------

def _arr_url(s: dict) -> str:
    scheme = "https" if s.get("useSsl") else "http"
    base = (s.get("baseUrl") or "").strip("/")
    return f"{scheme}://{s.get('hostname')}:{s.get('port')}" + (f"/{base}" if base else "")


async def seerr_discover(url: str, key: str) -> dict:
    """Seerr's own status, plus the Radarr / Sonarr servers it is set up with (addresses and keys included)."""
    base = url.rstrip("/") + "/api/v1"
    headers = {"X-Api-Key": key}
    status = await _get("Seerr", base + "/status", headers=headers)
    await _get("Seerr", base + "/settings/main", headers=headers)       # checks the key (status is public)
    radarr = await _get("Seerr", base + "/settings/radarr", headers=headers)
    sonarr = await _get("Seerr", base + "/settings/sonarr", headers=headers)

    def server(kind: str, s: dict) -> dict:
        return {"kind": kind, "id": s.get("id"), "name": s.get("name"), "url": _arr_url(s), "key": s.get("apiKey", ""),
                "is4k": bool(s.get("is4k")), "isDefault": bool(s.get("isDefault"))}
    return {"version": status.get("version"),
            "radarr": [server("radarr", s) for s in radarr or []],
            "sonarr": [server("sonarr", s) for s in sonarr or []]}


async def arr_test(kind: str, url: str, key: str) -> dict:
    name = {"sonarr": "Sonarr", "radarr": "Radarr", "bazarr": "Bazarr"}[kind]
    if kind == "bazarr":
        data = await _get(name, url.rstrip("/") + "/api/system/status", headers={"X-API-KEY": key})
        return {"version": (data.get("data") or {}).get("bazarr_version")}
    data = await _get(name, url.rstrip("/") + "/api/v3/system/status", headers={"X-Api-Key": key})
    if (data.get("appName") or name).lower() != kind:
        raise HTTPException(400, f"{name}: this address is a {data.get('appName')}, not {name}")
    return {"version": data.get("version")}


# ---------- the whole form ----------

def public_view(s: Settings) -> dict:
    """The settings as the wizard edits them (keys included: only the setup code holder / an admin sees this)."""
    return config.to_dict(s)


async def validate(body: dict, data_dir: str) -> Settings:
    """Everything tested before anything is saved: a half-working setup is worse than the wizard again."""
    s = config.from_dict(body, data_dir)
    if not s.jellyfin_url or not s.seerr_url or not s.seerr_key:
        raise HTTPException(400, t("Jellyfin and Seerr are required"))
    if not s.versions:
        raise HTTPException(400, t("At least one Sonarr or Radarr is required"))
    await jellyfin_info(s.jellyfin_url)
    await seerr_discover(s.seerr_url, s.seerr_key)
    seen_libs: set[str] = set()
    for v in s.versions.values():
        if not (v.sonarr or v.radarr):
            raise HTTPException(400, f"Version “{v.label or v.id}”: a Sonarr or a Radarr is required")
        for kind in ("sonarr", "radarr", "bazarr"):
            a: Arr | None = getattr(v, kind)
            if a:
                await arr_test(kind, a.url, a.key)
        if not v.libraries:
            raise HTTPException(400, f"Version “{v.label or v.id}”: pick its Jellyfin libraries")
        if seen_libs & set(v.libraries):
            raise HTTPException(400, t("A library can belong to one version only"))
        seen_libs |= set(v.libraries)
    if s.multi and any(not v.label for v in s.versions.values()):
        raise HTTPException(400, t("With several versions, each needs a name (for example VF and VO)"))
    return s
