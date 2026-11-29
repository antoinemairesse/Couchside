"""Admin → Comptes: Jellyfin accounts for family and friends, set up the way Couchside needs them.

A new account is a Jellyfin user (hidden from Jellyfin's login screen; VF libraries, VO ones or both), allowed to
download subtitles (player → « Plus de sous-titres »), imported into Seerr (requests) and given its Couchside language.
Everything is done with the admin's own Jellyfin token: the API keeps no admin credentials of its own.
"""
from __future__ import annotations

import logging
import re
from typing import Literal

from fastapi import HTTPException

from .i18n import t
from . import store
from .cache import cache
from .clients import Clients, Upstream
from .config import Settings
from .users import AUTO_APPROVE, AVATARS, User, seerr_users

log = logging.getLogger("couchside.accounts")

REQUEST = 32          # Seerr: may request (the default for new Seerr users here)
NAME_RE = re.compile(r"^[\w][\w .'-]{0,31}$")


def _norm(uid: str) -> str:
    return uid.replace("-", "").lower()


async def _libraries(clients: Clients, settings: Settings, admin: User) -> dict[str, tuple[str, str]]:
    """Library id -> (name, version id) for the movie / series libraries Couchside knows."""
    folders = await clients.jf_get(admin.token, "/Library/VirtualFolders")
    return {
        _norm(f["ItemId"]): (f["Name"], settings.library_lang[f["Name"]])
        for f in folders
        if f.get("Name") in settings.library_lang and f.get("CollectionType") in ("movies", "tvshows")
    }


Access = str      # a version id, or "all"


def _folders(libs: dict[str, tuple[str, str]], access: Access) -> list[str]:
    return [lid for lid, (_, lang) in libs.items() if access == "all" or lang == access]


def _avatar(uid: str) -> str:
    prefs = store.get_prefs(uid, "")
    return prefs.avatar or str(int(uid[:8], 16) % AVATARS + 1)


async def list_accounts(clients: Clients, settings: Settings, admin: User) -> list[dict]:
    people = await clients.jf_get(admin.token, "/Users")
    libs = await _libraries(clients, settings, admin)
    seerr = await seerr_users(clients)
    out = []
    for u in people:
        uid, pol = _norm(u["Id"]), u.get("Policy", {})
        is_admin = bool(pol.get("IsAdministrator"))
        if is_admin or pol.get("EnableAllFolders"):
            langs = list(settings.versions)
        else:
            have = {libs[_norm(f)][1] for f in pol.get("EnabledFolders", []) if _norm(f) in libs}
            langs = [lang for lang in settings.versions if lang in have]
        su = seerr.get(uid)
        out.append({
            "id": uid, "name": u["Name"], "isAdmin": is_admin, "disabled": bool(pol.get("IsDisabled")),
            "hasPassword": bool(u.get("HasPassword")), "langs": langs,
            "subtitles": is_admin or bool(pol.get("EnableSubtitleManagement")),
            "lastActivity": u.get("LastActivityDate") or u.get("LastLoginDate"),
            "seerr": su is not None, "autoApprove": bool(su and su.get("permissions", 0) & (AUTO_APPROVE | 2)),
            "lang": store.get_prefs(uid, settings.default_version).lang,
            "avatar": _avatar(uid),
        })
    # Admins first, then by name.
    out.sort(key=lambda a: (not a["isAdmin"], a["disabled"], a["name"].lower()))
    return out


async def _jf_user(clients: Clients, admin: User, uid: str) -> dict:
    try:
        u = await clients.jf_get(admin.token, f"/Users/{uid}")
    except Upstream as exc:
        if exc.status in (400, 404):
            raise HTTPException(404, t("Account not found")) from exc
        raise
    if u.get("Policy", {}).get("IsAdministrator"):
        # Never from here: a wrong click must not lock the admin out (Jellyfin's dashboard is there for that).
        raise HTTPException(403, t("Administrator accounts are managed in Jellyfin"))
    return u


async def _set_policy(clients: Clients, admin: User, uid: str, policy: dict) -> None:
    await clients.jf(admin.token, "POST", f"/Users/{uid}/Policy", json=policy)


async def _seerr_link(clients: Clients, uid: str, auto_approve: bool) -> str | None:
    """Import the Jellyfin user into Seerr (or find it) and set its rights. Returns a problem, or None."""
    try:
        su = (await seerr_users(clients)).get(uid)
        if su is None:
            created = await clients.seerr("POST", "/user/import-from-jellyfin", json={"jellyfinUserIds": [uid]})
            su = next((x for x in created or [] if _norm(x.get("jellyfinUserId") or "") == uid), None)
            cache.invalidate(lambda k: k == ("seerr-users",))
        if su is None:
            return t("not imported into Seerr")
        perms = REQUEST | (AUTO_APPROVE if auto_approve else 0)
        # Keep any other right given in Seerr by hand; only the auto-approve bit follows the switch.
        current = int(su.get("permissions") or 0)
        wanted = (current | perms) if auto_approve else ((current | REQUEST) & ~AUTO_APPROVE)
        if wanted != current:
            await clients.seerr("POST", f"/user/{su['id']}/settings/permissions", json={"permissions": wanted})
            cache.invalidate(lambda k: k == ("seerr-users",))
        return None
    except Upstream as exc:
        log.warning("Seerr link for %s: %s", uid, exc)
        return t("Seerr unreachable: requests will go through the admin account")


def _forget_user_cache() -> None:
    # Library access and Seerr rights are cached per token for 5 min (users.resolve): drop them all.
    cache.invalidate(lambda k: isinstance(k, tuple) and k and k[0] in ("user", "seerr-users"))


async def create(clients: Clients, settings: Settings, admin: User, name: str, password: str, access: Access,
                 lang: str, auto_approve: bool, ui_lang: str | None = None) -> dict:
    name = " ".join(name.split())
    if not NAME_RE.match(name):
        raise HTTPException(400, t("Invalid name (letters, digits, spaces, dashes; 32 characters at most)"))
    people = await clients.jf_get(admin.token, "/Users")
    if any(u["Name"].lower() == name.lower() for u in people):
        raise HTTPException(409, t("The name “{name}” is already taken", name=name))
    libs = await _libraries(clients, settings, admin)
    created = await clients.jf(admin.token, "POST", "/Users/New", json={"Name": name, "Password": password})
    uid = _norm(created["Id"])
    try:
        policy = dict(created.get("Policy") or {})
        policy.update({
            "IsAdministrator": False, "IsHidden": True, "IsDisabled": False,
            "EnableAllFolders": False, "EnabledFolders": _folders(libs, access),
            "EnableRemoteAccess": True, "EnableMediaPlayback": True,
            "EnableAudioPlaybackTranscoding": True, "EnableVideoPlaybackTranscoding": True, "EnablePlaybackRemuxing": True,
            "EnableSubtitleManagement": True,          # « Plus de sous-titres » in the player
            "EnableContentDeletion": False, "EnableContentDeletionFromFolders": [],
            "EnableCollectionManagement": False, "EnableLiveTvManagement": False, "EnablePublicSharing": False,
            "EnableRemoteControlOfOtherUsers": False, "EnableAllDevices": True, "EnableContentDownloading": True,
        })
        await _set_policy(clients, admin, uid, policy)
    except Exception:
        # Half-made account (no library access): remove it rather than leave a broken login behind.
        try:
            await clients.jf(admin.token, "DELETE", f"/Users/{uid}")
        except Upstream:
            log.warning("could not remove half-created user %s", uid)
        raise
    store.set_prefs(uid, store.Prefs(lang if access == "all" else access, "", ui_lang=ui_lang or settings.language))
    problem = await _seerr_link(clients, uid, auto_approve)
    _forget_user_cache()
    return {"ok": True, "id": uid, "name": name, "problem": problem}


async def update(clients: Clients, settings: Settings, admin: User, uid: str, *, password: str | None,
                 access: Access | None, disabled: bool | None, auto_approve: bool | None, subtitles: bool | None) -> dict:
    uid = _norm(uid)
    u = await _jf_user(clients, admin, uid)
    problem = None
    if password is not None:
        await clients.jf(admin.token, "POST", "/Users/Password", params={"userId": uid},
                         json={"NewPw": password, "ResetPassword": False})
    if access is not None or disabled is not None or subtitles is not None:
        policy = dict(u.get("Policy") or {})
        if access is not None:
            libs = await _libraries(clients, settings, admin)
            keep = [f for f in policy.get("EnabledFolders", []) if _norm(f) not in libs]   # e.g. Sport: untouched
            policy["EnableAllFolders"] = False
            policy["EnabledFolders"] = keep + _folders(libs, access)
            if access != "all":                        # only one version left: the profile starts in it
                prefs = store.get_prefs(uid, settings.default_version)
                if prefs.lang != access:
                    prefs.lang = access
                    store.set_prefs(uid, prefs)
        if disabled is not None:
            policy["IsDisabled"] = disabled
        if subtitles is not None:
            policy["EnableSubtitleManagement"] = subtitles
        await _set_policy(clients, admin, uid, policy)
    if auto_approve is not None:
        problem = await _seerr_link(clients, uid, auto_approve)
    _forget_user_cache()
    return {"ok": True, "problem": problem}
