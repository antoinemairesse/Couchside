"""Configuration: written by the setup wizard to <data>/config.json, every value can be overridden by an environment
variable (COUCHSIDE_*, see .env.example).

A "version" is one Sonarr + Radarr pair (Bazarr optional) and the Jellyfin libraries it fills. Most setups have one.
Some keep two: dubbed in the household's language next to the original version (VF / VO in France), each in its own
libraries; profiles then pick a version and the catalogue can be filtered by it.
"""
from __future__ import annotations

import json
import os
import secrets
from dataclasses import dataclass, field, fields
from typing import Any

LANGUAGES = ("en", "fr")      # interface, titles and synopses


@dataclass
class Arr:
    url: str
    key: str


@dataclass
class Version:
    id: str                      # short, stable: "main", "vf", "vo"… (kept in profiles and requests)
    label: str = ""              # shown when there are several ("VF", "VO", "Original"…)
    audio: str = "original"      # "original" = original audio; or a language code ("fr") = dubbed in that language
    sonarr: Arr | None = None
    radarr: Arr | None = None
    bazarr: Arr | None = None
    seerr_radarr: int | None = None   # Seerr's id of this version's Radarr (Settings → Services)
    seerr_sonarr: int | None = None   # … and of its Sonarr (Radarr and Sonarr ids are counted separately)
    libraries: list[str] = field(default_factory=list)   # Jellyfin library names (movies / shows)

    @property
    def dubbed(self) -> bool:
        return self.audio != "original"


@dataclass
class Settings:
    configured: bool = False
    language: str = "en"                 # default language of new profiles (interface, titles, synopses)
    jellyfin_url: str = ""               # as Couchside reaches it
    jellyfin_public_url: str = ""        # as browsers reach it ("" = through Couchside's own /jellyfin proxy… or same)
    jellyfin_lan_url: str = ""
    api_public_url: str = ""             # Couchside's public address (watch-party invites, notifications)
    api_lan_url: str = ""
    seerr_url: str = ""
    seerr_key: str = ""
    versions: dict[str, Version] = field(default_factory=dict)
    trakt_client_id: str = ""
    jellyfin_db: str = "/jellyfin-data/jellyfin.db"   # optional read-only mount: full watch history, clean-up
    media_path: str = "/media"                         # optional read-only mount: free disk space
    data_dir: str = "/data"
    setup_code: str = ""

    # ---- derived views (the rest of the code reads these) ----
    @property
    def default_version(self) -> str:
        return next(iter(self.versions), "main")

    @property
    def multi(self) -> bool:
        return len(self.versions) > 1

    @property
    def sonarr(self) -> dict[str, Arr]:
        return {k: v.sonarr for k, v in self.versions.items() if v.sonarr}

    @property
    def radarr(self) -> dict[str, Arr]:
        return {k: v.radarr for k, v in self.versions.items() if v.radarr}


    @property
    def library_lang(self) -> dict[str, str]:
        """Jellyfin library name -> version id."""
        return {lib: k for k, v in self.versions.items() for lib in v.libraries}

    def bazarr(self, version: str) -> Arr | None:
        v = self.versions.get(version)
        return v.bazarr if v else None

    def version(self, vid: str) -> Version:
        return self.versions.get(vid) or next(iter(self.versions.values()), Version("main"))

    def server_id(self, version: str, media_type: str) -> int | None:
        """Seerr's server id of that version's Radarr (movie) / Sonarr (tv)."""
        v = self.versions.get(version)
        return None if v is None else (v.seerr_radarr if media_type == "movie" else v.seerr_sonarr)

    def version_of(self, media_type: str | None, server_id: int | None) -> str:
        """The version a Seerr request / media belongs to (no server id: Seerr's default one = the first version)."""
        if server_id is not None:
            for k, v in self.versions.items():
                if (v.seerr_radarr if media_type == "movie" else v.seerr_sonarr) == server_id:
                    return k
        return self.default_version

    def manages(self, media_type: str | None, server_id: int | None) -> bool:
        """Is a Seerr request on this server one of a version's? None = Seerr's default server (the first version);
        another id no version declares is a Radarr / Sonarr Couchside does not manage (version_of falls back to the
        first version for display, which must never lead to acting on that version's Radarr / Sonarr)."""
        return server_id is None or self.server_id(self.version_of(media_type, server_id), media_type) == server_id

    def replace_with(self, other: "Settings") -> None:
        """In place: every module holding this object sees the new configuration."""
        for f in fields(self):
            setattr(self, f.name, getattr(other, f.name))


# ---------- reading / writing ----------

def _path(data_dir: str) -> str:
    return os.path.join(data_dir, "config.json")


def _arr(d: Any) -> Arr | None:
    if isinstance(d, dict) and d.get("url"):
        return Arr(str(d["url"]).rstrip("/"), str(d.get("key") or ""))
    return None


def _int(x: Any) -> int | None:
    try:
        return None if x is None or x == "" else int(x)
    except (TypeError, ValueError):
        return None


def from_dict(d: dict, data_dir: str) -> Settings:
    versions: dict[str, Version] = {}
    for v in d.get("versions") or []:
        vid = str(v.get("id") or "main")
        versions[vid] = Version(
            id=vid, label=str(v.get("label") or ""), audio=str(v.get("audio") or "original"),
            sonarr=_arr(v.get("sonarr")), radarr=_arr(v.get("radarr")), bazarr=_arr(v.get("bazarr")),
            seerr_radarr=_int(v.get("seerr_radarr")), seerr_sonarr=_int(v.get("seerr_sonarr")),
            libraries=[str(x) for x in v.get("libraries") or []])
    jf = d.get("jellyfin") or {}
    seerr = d.get("seerr") or {}
    return Settings(
        configured=bool(jf.get("url") and seerr.get("url") and versions),
        language=d.get("language") if d.get("language") in LANGUAGES else "en",
        jellyfin_url=str(jf.get("url") or "").rstrip("/"),
        jellyfin_public_url=str(jf.get("public_url") or "").rstrip("/"),
        jellyfin_lan_url=str(jf.get("lan_url") or "").rstrip("/"),
        api_public_url=str(d.get("public_url") or "").rstrip("/"),
        api_lan_url=str(d.get("lan_url") or "").rstrip("/"),
        seerr_url=str(seerr.get("url") or "").rstrip("/"),
        seerr_key=str(seerr.get("key") or ""),
        versions=versions,
        trakt_client_id=str(d.get("trakt_client_id") or ""),
        data_dir=data_dir,
    )


def to_dict(s: Settings) -> dict:
    def arr(a: Arr | None) -> dict | None:
        return {"url": a.url, "key": a.key} if a else None
    return {
        "language": s.language,
        "jellyfin": {"url": s.jellyfin_url, "public_url": s.jellyfin_public_url, "lan_url": s.jellyfin_lan_url},
        "seerr": {"url": s.seerr_url, "key": s.seerr_key},
        "public_url": s.api_public_url, "lan_url": s.api_lan_url,
        "trakt_client_id": s.trakt_client_id,
        "versions": [{"id": v.id, "label": v.label, "audio": v.audio, "sonarr": arr(v.sonarr), "radarr": arr(v.radarr),
                      "bazarr": arr(v.bazarr), "seerr_radarr": v.seerr_radarr, "seerr_sonarr": v.seerr_sonarr,
                      "libraries": v.libraries}
                     for v in s.versions.values()],
    }


def _env_overrides(d: dict) -> dict:
    """COUCHSIDE_* variables win over the file (for people who prefer a .env)."""
    e = os.environ.get
    d = json.loads(json.dumps(d))
    for key, path in (("JELLYFIN_URL", ("jellyfin", "url")), ("JELLYFIN_PUBLIC_URL", ("jellyfin", "public_url")),
                      ("JELLYFIN_LAN_URL", ("jellyfin", "lan_url")), ("SEERR_URL", ("seerr", "url")),
                      ("SEERR_API_KEY", ("seerr", "key")), ("PUBLIC_URL", ("public_url",)), ("LAN_URL", ("lan_url",)),
                      ("LANGUAGE", ("language",)), ("TRAKT_CLIENT_ID", ("trakt_client_id",))):
        if e(f"COUCHSIDE_{key}"):
            node = d
            for p in path[:-1]:
                node = node.setdefault(p, {})
            node[path[-1]] = e(f"COUCHSIDE_{key}")
    # One version from the environment: COUCHSIDE_SONARR_URL/KEY, COUCHSIDE_RADARR_URL/KEY, COUCHSIDE_LIBRARIES.
    if e("COUCHSIDE_SONARR_URL") or e("COUCHSIDE_RADARR_URL"):
        v = {"id": "main", "audio": "original", "seerr_radarr": e("COUCHSIDE_SEERR_RADARR_ID"),
             "seerr_sonarr": e("COUCHSIDE_SEERR_SONARR_ID"),
             "libraries": [x.strip() for x in e("COUCHSIDE_LIBRARIES", "").split(",") if x.strip()]}
        for kind in ("sonarr", "radarr", "bazarr"):
            if e(f"COUCHSIDE_{kind.upper()}_URL"):
                v[kind] = {"url": e(f"COUCHSIDE_{kind.upper()}_URL"), "key": e(f"COUCHSIDE_{kind.upper()}_KEY", "")}
        d["versions"] = [v]
    return d


def read_file(data_dir: str) -> dict:
    try:
        with open(_path(data_dir)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def load() -> Settings:
    data_dir = os.environ.get("COUCHSIDE_DATA_DIR", "/data")
    s = from_dict(_env_overrides(read_file(data_dir)), data_dir)
    s.jellyfin_db = os.environ.get("COUCHSIDE_JELLYFIN_DB", s.jellyfin_db)
    s.media_path = os.environ.get("COUCHSIDE_MEDIA_PATH", s.media_path)
    s.setup_code = setup_code(data_dir)
    return s


def save(s: Settings) -> None:
    os.makedirs(s.data_dir, exist_ok=True)
    tmp = _path(s.data_dir) + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(to_dict(s), f, indent=2, ensure_ascii=False)
    os.replace(tmp, _path(s.data_dir))


def setup_code(data_dir: str) -> str:
    """Asked by the setup wizard: printed in the container's logs, so only whoever runs the server can set it up."""
    path = os.path.join(data_dir, "setup-code")
    try:
        with open(path) as f:
            code = f.read().strip()
            if code:
                return code
    except OSError:
        pass
    code = "-".join(secrets.token_hex(2).upper() for _ in range(3))
    try:
        os.makedirs(data_dir, exist_ok=True)
        with open(path, "w") as f:
            f.write(code)
        os.chmod(path, 0o600)
    except OSError:
        pass
    return code
