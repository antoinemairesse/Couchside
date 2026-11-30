"""Who is calling: Jellyfin token -> user, libraries they can see, languages they may use, Seerr account."""
from __future__ import annotations

from dataclasses import dataclass, field

from fastapi import HTTPException, Request

from . import store
from .cache import cache
from .clients import Clients, Upstream
from .config import LANGUAGES, Settings
from .i18n import LANG, t

# Seerr permission bits (server/lib/permissions.ts).
ADMIN, MANAGE_REQUESTS, AUTO_APPROVE = 2, 16, 128
AUTO_APPROVE_MOVIE, AUTO_APPROVE_TV = 256, 512


@dataclass
class Library:
    id: str
    name: str
    kind: str   # "movies" | "tvshows"
    lang: str   # version id (config.Version)


@dataclass
class User:
    token: str
    id: str                      # Jellyfin user id (32 hex, no dashes)
    name: str
    is_admin: bool
    libraries: list[Library]
    seerr_id: int | None
    seerr_permissions: int
    can_subtitles: bool = False      # Jellyfin "subtitle management": may download subtitles (player)
    prefs: store.Prefs = field(default_factory=lambda: store.Prefs("main", ""))
    versions: tuple[str, ...] = ("main",)      # every version, in the configured order

    @property
    def langs(self) -> list[str]:
        """Versions this person may watch and request: those whose libraries they can see."""
        have = {lib.lang for lib in self.libraries}
        return [v for v in self.versions if v in have] or [self.versions[0]]

    @property
    def lang_only(self) -> bool:
        """Only the chosen version's titles (Settings), for a profile that has several."""
        return self.prefs.lang_only == "1" and len(self.langs) > 1 and self.prefs.lang in self.langs

    @property
    def visible_libraries(self) -> list[Library]:
        """The libraries the catalogue is built from: all of them, or only the chosen version's."""
        if self.lang_only:
            return [lib for lib in self.libraries if lib.lang == self.prefs.lang]
        return self.libraries

    def can_auto_approve(self, media_type: str) -> bool:
        bits = ADMIN | MANAGE_REQUESTS | AUTO_APPROVE
        bits |= AUTO_APPROVE_MOVIE if media_type == "movie" else AUTO_APPROVE_TV
        return bool(self.seerr_permissions & bits)


def bearer(request: Request) -> str:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    raise HTTPException(401, t("missing Jellyfin token"))


async def seerr_users(clients: Clients) -> dict[str, dict]:
    async def load() -> dict[str, dict]:
        data = await clients.seerr("GET", "/user", params={"take": 500})
        return {
            (u.get("jellyfinUserId") or "").replace("-", "").lower(): u
            for u in data.get("results", [])
            if u.get("jellyfinUserId")
        }

    return await cache.get(("seerr-users",), 600, load)


async def resolve(clients: Clients, settings: Settings, token: str) -> User:
    async def load() -> User:
        try:
            me = await clients.jf_get(token, "/Users/Me")
        except Upstream as exc:
            if exc.status in (401, 403):
                raise HTTPException(401, t("invalid Jellyfin token")) from exc
            raise
        uid = me["Id"].replace("-", "").lower()
        views = await clients.jf_get(token, "/UserViews", userId=uid)
        libraries = [
            Library(v["Id"], v["Name"], v.get("CollectionType", ""), settings.library_lang[v["Name"]])
            for v in views.get("Items", [])
            if v.get("Name") in settings.library_lang and v.get("CollectionType") in ("movies", "tvshows")
        ]
        su = (await seerr_users(clients)).get(uid)
        return User(
            token=token,
            id=uid,
            name=me["Name"],
            is_admin=bool(me.get("Policy", {}).get("IsAdministrator")),
            libraries=libraries,
            seerr_id=su["id"] if su else None,
            seerr_permissions=su.get("permissions", 0) if su else 0,
            versions=tuple(settings.versions) or ("main",),
            can_subtitles=bool(me.get("Policy", {}).get("IsAdministrator") or me.get("Policy", {}).get("EnableSubtitleManagement")),
        )

    user: User = await cache.get(("user", token), 300, load)
    prefs = store.get_prefs(user.id, settings.default_version)
    if not prefs.ui_lang:
        prefs.ui_lang = settings.language
    LANG.set(prefs.ui_lang if prefs.ui_lang in LANGUAGES else "en")
    if prefs.lang not in user.langs:
        prefs.lang = user.langs[0]
    user.prefs = prefs
    return user


AVATARS = 24   # web/public/avatars/1..24.png (tools/avatars.sh)


def sub_size(user: User) -> str:
    return user.prefs.sub_size or "normal"


def meta_lang(user: User, original: str | None = None) -> str:
    """Language of titles and synopses: the profile's choice, else its interface language. A title whose original
    language is one Couchside speaks keeps its own title in an original-audio version (a French film stays French)."""
    lang = user.prefs.meta_lang or ui_lang(user)
    if original in LANGUAGES and original != lang and VERSION_AUDIO.get(user.prefs.lang) == "original":
        return original
    return lang


def ui_lang(user: User) -> str:
    return user.prefs.ui_lang or "en"


# Version id -> its audio ("original" or a language code), set by main.boot().
VERSION_AUDIO: dict[str, str] = {}


def default_avatar(user_id: str) -> str:
    """One picked from the user id: stable, and different for each person."""
    return str(int(user_id[:8], 16) % AVATARS + 1)


def avatar(user: User) -> str:
    """The chosen avatar, else the default one."""
    return user.prefs.avatar or default_avatar(user.id)


def avatar_of(user_id: str) -> str:
    """Someone else's avatar (admin pages), without resolving their profile."""
    return store.get_prefs(user_id, "").avatar or default_avatar(user_id)
