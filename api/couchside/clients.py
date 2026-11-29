"""HTTP clients for Jellyfin, Seerr, Sonarr and Radarr."""
from __future__ import annotations

from typing import Any

import httpx

from .config import Arr, Settings

# Always sent with a person's token. No Device= / Version=: Jellyfin copies those onto the token's device, so every TV
# and browser showed up with the API's own name in Jellyfin. Without them Jellyfin keeps the device's own name; the API keeps its own DeviceId (its sessions).
CLIENT_HEADER = 'MediaBrowser Client="Couchside", DeviceId="couchside"'


class Upstream(Exception):
    def __init__(self, service: str, status: int, detail: str = "") -> None:
        super().__init__(f"{service} answered {status}: {detail[:200]}")
        self.service = service
        self.status = status


class Clients:
    def __init__(self, settings: Settings) -> None:
        self.s = settings
        self.http = httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=5.0))

    async def close(self) -> None:
        await self.http.aclose()

    async def _send(self, service: str, method: str, url: str, **kw: Any) -> Any:
        try:
            r = await self.http.request(method, url, **kw)
        except httpx.HTTPError as exc:
            raise Upstream(service, 502, str(exc)) from exc
        if r.status_code >= 400:
            raise Upstream(service, r.status_code, r.text)
        if not r.content:
            return None
        ctype = r.headers.get("content-type", "")
        return r.json() if "json" in ctype else r.text

    # Jellyfin, always with the end user's token so that Jellyfin applies their library access.
    async def jf(self, token: str, method: str, path: str, **kw: Any) -> Any:
        headers = {"Authorization": f'{CLIENT_HEADER}, Token="{token}"'}
        return await self._send("jellyfin", method, self.s.jellyfin_url + path, headers=headers, **kw)

    async def jf_get(self, token: str, path: str, **params: Any) -> Any:
        clean = {k: v for k, v in params.items() if v is not None}
        return await self.jf(token, "GET", path, params=clean)

    # Seerr with the admin API key; as_user makes Seerr act as that Seerr user.
    async def seerr(self, method: str, path: str, as_user: int | None = None, **kw: Any) -> Any:
        headers = {"X-Api-Key": self.s.seerr_key}
        if as_user is not None:
            headers["X-Api-User"] = str(as_user)
        return await self._send("seerr", method, f"{self.s.seerr_url}/api/v1{path}", headers=headers, **kw)

    # One Bazarr per version: manual subtitle searches take 5-30 s (every provider is asked).
    async def bazarr(self, method: str, path: str, inst: str, **kw: Any) -> Any:
        target = self.s.bazarr(inst)
        if target is None:
            raise Upstream(f"bazarr_{inst}", 503, "not configured")
        kw.setdefault("timeout", httpx.Timeout(90.0, connect=5.0))
        return await self._send(f"bazarr_{inst}", method, f"{target.url}/api{path}",
                                headers={"X-API-KEY": target.key}, **kw)

    async def arr(self, kind: str, lang: str, path: str, **params: Any) -> Any:
        target: Arr | None = (self.s.sonarr if kind == "sonarr" else self.s.radarr).get(lang)
        if target is None:
            raise Upstream(f"{kind}_{lang}", 503, "not configured")
        return await self._send(
            f"{kind}_{lang}", "GET", f"{target.url}/api/v3{path}",
            headers={"X-Api-Key": target.key}, params=params,
        )
