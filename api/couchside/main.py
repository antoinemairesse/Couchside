"""Couchside."""
from __future__ import annotations

import logging
import mimetypes
import os
import re
import secrets
import time
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request, WebSocket
from fastapi import Path as PathParam
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import accounts, catalog, config, setup, extras, features, imdb, letterboxd, library, movielens, trakt, notify, party, load, quality, requests, seasons, stats, store, subtitles, tmdb, users
from .cache import cache
from .clients import Clients, Upstream
from .i18n import t

log = logging.getLogger("couchside")
settings = config.load()
state: dict = {"tasks": []}


async def boot() -> None:
    """Start everything that needs the services (at start-up once configured, and after the wizard saves)."""
    import asyncio
    from . import art, sagas, stale
    cache.invalidate(lambda k: True)
    tmdb.LANG = settings.language
    library.SETTINGS, library.DEFAULT = settings, settings.default_version
    users.VERSION_AUDIO = {k: v.audio for k, v in settings.versions.items()}
    state["clients"] = Clients(settings)
    art.CLIENTS = sagas.CLIENTS = state["clients"]
    catalog.start(state["clients"])     # search index of well-known titles, built/refreshed in the background
    imdb.start(settings.data_dir)       # IMDb ratings (public dataset), refreshed weekly in the background
    movielens.start(settings.data_dir)  # films liked by the same people (MovieLens, optional data file)
    trakt.start(settings.trakt_client_id)   # series / films watched together on Trakt (optional)
    letterboxd.start(state["clients"])   # Letterboxd feeds of the profiles that use it, every 6 hours
    state["tasks"] = [
        asyncio.create_task(notify.loop(state["clients"], settings)),   # web push for the subscribed phones
        asyncio.create_task(party.keepalive()),                         # watch parties: keep the sockets alive
        asyncio.create_task(seasons.loop(state["clients"])),            # Sonarr follows TMDB-numbered requests
        asyncio.create_task(stale.loop(state["clients"], settings)),    # dead requests no longer block a title
    ]


async def shutdown() -> None:
    for task in state["tasks"]:
        task.cancel()
    state["tasks"] = []
    if state.get("clients"):
        await state.pop("clients").close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    store.init(settings.data_dir)
    if settings.configured:
        await boot()
    else:
        log.warning("Couchside is not set up yet: open it in a browser. Setup code: %s", settings.setup_code)
    yield
    await shutdown()


app = FastAPI(title="Couchside", version="1.0.0", lifespan=lifespan)
# The web app is served from the same origin later; allow the LAN/dev origins meanwhile.
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


@app.middleware("http")
async def web_headers(request: Request, call_next):
    """The web app's pages: always the current version (a stale page asks for chunks a deploy removed), never inside
    another site's frame. Hashed assets never change: cached for good."""
    response = await call_next(request)
    path = request.url.path
    if not path.startswith("/api/"):
        if path.startswith("/assets/"):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        elif path == "/" or path.endswith((".html", ".webmanifest")) or path == "/sw.js":
            response.headers["Cache-Control"] = "no-cache"
        response.headers["Content-Security-Policy"] = "frame-ancestors 'self'"
        response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.exception_handler(Upstream)
async def upstream_error(_: Request, exc: Upstream) -> JSONResponse:
    log.warning("%s", exc)
    return JSONResponse({"detail": t("{service} unavailable ({status})", service=exc.service, status=exc.status)}, status_code=502)


def clients() -> Clients:
    if not settings.configured or "clients" not in state:
        raise HTTPException(503, t("setup required"))
    return state["clients"]


async def current_user(request: Request) -> users.User:
    c = clients()
    return await users.resolve(c, settings, users.bearer(request))


# ---------- public ----------

@app.get("/api/health")
async def health() -> dict:
    return {"ok": True}


@app.get("/api/config")
async def public_config() -> dict:
    """Everything a fresh client needs."""
    return {
        "configured": settings.configured,
        "language": settings.language,
        "jellyfin": {"lan": settings.jellyfin_lan_url, "public": settings.jellyfin_public_url or settings.jellyfin_url},
        "api": {"lan": settings.api_lan_url, "public": settings.api_public_url},
        "versions": [{"id": v.id, "label": v.label, "dubbed": v.dubbed, "audio": v.audio} for v in settings.versions.values()],
    }


# ---------- setup wizard / Admin → Settings ----------

# Wrong setup codes per address: the code has 24 bits, a fresh instance on the internet must not be guessable.
SETUP_FAIL_WINDOW, SETUP_FAIL_MAX = 600, 10
SETUP_FAILS: dict[str, list[float]] = {}


async def setup_guard(request: Request) -> None:
    """Not set up yet: the setup code from the logs. Set up: a Jellyfin administrator of the configured server."""
    if not settings.configured:
        now, ip = time.time(), _ip(request)
        fails = [f for f in SETUP_FAILS.get(ip, ()) if now - f < SETUP_FAIL_WINDOW]
        if len(fails) >= SETUP_FAIL_MAX:
            raise HTTPException(429, t("Too many tries: try again in a few minutes"))
        code = request.headers.get("x-setup-code", "").strip().upper()
        if not code or not secrets.compare_digest(code.encode(), settings.setup_code.encode()):
            SETUP_FAILS[ip] = fails + [now]
            if len(SETUP_FAILS) > 5000:      # forget old addresses
                for k in [k for k, v in SETUP_FAILS.items() if not any(now - f < SETUP_FAIL_WINDOW for f in v)]:
                    SETUP_FAILS.pop(k, None)
            raise HTTPException(401, t("wrong setup code"))
        return
    user = await current_user(request)
    if not user.is_admin:
        raise HTTPException(403, t("administrators only"))


class UrlIn(BaseModel):
    url: str = Field(..., max_length=500)


class LoginIn(UrlIn):
    username: str = Field("", max_length=200)
    password: str = Field("", max_length=500)
    apiKey: str = Field("", max_length=200)       # instead of a username / password


class LibrariesIn(UrlIn):
    token: str | None = Field(None, max_length=200)


class KeyIn(UrlIn):
    key: str = Field("", max_length=200)


class TestIn(KeyIn):
    kind: Literal["sonarr", "radarr", "bazarr"]


@app.get("/api/setup/status")
async def setup_status() -> dict:
    return {"configured": settings.configured}


@app.post("/api/setup/code", dependencies=[Depends(setup_guard)])
async def setup_code_ok() -> dict:
    return {"ok": True}


@app.post("/api/setup/jellyfin", dependencies=[Depends(setup_guard)])
async def setup_jellyfin(body: UrlIn) -> dict:
    return await setup.jellyfin_info(body.url)


@app.post("/api/setup/jellyfin/login", dependencies=[Depends(setup_guard)])
async def setup_jellyfin_login(body: LoginIn) -> dict:
    if body.apiKey:
        login = await setup.jellyfin_key(body.url, body.apiKey.strip())
    elif body.username:
        login = await setup.jellyfin_login(body.url, body.username, body.password)
    else:
        raise HTTPException(400, t("Jellyfin: an administrator's username or an API key is needed"))
    return {**login, "libraries": await setup.jellyfin_libraries(body.url, login["token"])}


@app.post("/api/setup/libraries", dependencies=[Depends(setup_guard)])
async def setup_libraries(body: LibrariesIn, request: Request) -> list[dict]:
    token = body.token or (users.bearer(request) if settings.configured else "")
    return await setup.jellyfin_libraries(body.url, token)


@app.post("/api/setup/seerr", dependencies=[Depends(setup_guard)])
async def setup_seerr(body: KeyIn) -> dict:
    return await setup.seerr_discover(body.url, body.key)


@app.post("/api/setup/test", dependencies=[Depends(setup_guard)])
async def setup_test(body: TestIn) -> dict:
    return await setup.arr_test(body.kind, body.url, body.key)


@app.get("/api/setup", dependencies=[Depends(setup_guard)])
async def setup_get() -> dict:
    return setup.public_view(settings)


@app.put("/api/setup", dependencies=[Depends(setup_guard)])
async def setup_save(request: Request) -> dict:
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(400, t("invalid settings"))
    new = await setup.validate(body, settings.data_dir)
    new.jellyfin_db, new.media_path, new.setup_code = settings.jellyfin_db, settings.media_path, settings.setup_code
    config.save(new)
    await shutdown()
    settings.replace_with(new)
    await boot()
    log.info("settings saved: %d version(s)", len(settings.versions))
    return {"ok": True}


# ---------- me ----------

@app.get("/api/me")
async def me(user: users.User = Depends(current_user)) -> dict:
    return {
        "id": user.id, "name": user.name, "isAdmin": user.is_admin, "letterboxd": True,
        "langs": user.langs, "hasSeerr": user.seerr_id is not None, "canSubtitles": user.can_subtitles,
        "prefs": {"lang": user.prefs.lang, "langOnly": user.lang_only, "voSubtitles": user.prefs.vo_subtitles,
                  "metaLang": users.meta_lang(user), "uiLang": users.ui_lang(user),
                  "avatar": users.avatar(user), "subSize": users.sub_size(user), "subBackground": user.prefs.sub_bg == "1",
                  "skipIntro": user.prefs.skip_intro == "1"},
        "avatar": users.avatar(user),
        "libraries": [{"id": lib.id, "name": lib.name, "kind": lib.kind, "lang": lib.lang} for lib in user.libraries],
    }


class PrefsIn(BaseModel):
    lang: str = Field(..., max_length=40)              # version id
    langOnly: bool | None = None                        # only that version's titles vs every version's; absent: unchanged
    voSubtitles: Literal["fr", "en", "none", ""] = ""
    metaLang: Literal["fr", "en", ""] | None = None     # absent: unchanged
    uiLang: Literal["fr", "en"] | None = None           # absent: unchanged
    avatar: str | None = Field(None, pattern=r"^[0-9]{1,3}$")
    subSize: Literal["small", "normal", "large"] | None = None
    subBackground: bool | None = None
    skipIntro: bool | None = None                      # intros / recaps skipped by themselves; absent: unchanged


@app.put("/api/me/prefs")
async def put_prefs(body: PrefsIn, user: users.User = Depends(current_user)) -> dict:
    if body.lang not in user.langs:
        raise HTTPException(403, t("This version is not available to this profile"))
    old = user.prefs
    store.set_prefs(user.id, store.Prefs(body.lang, body.voSubtitles,
                                         body.metaLang if body.metaLang is not None else old.meta_lang,
                                         body.avatar if body.avatar is not None else old.avatar,
                                         body.subSize if body.subSize is not None else old.sub_size,
                                         ("1" if body.subBackground else "0") if body.subBackground is not None else old.sub_bg,
                                         ("1" if body.langOnly else "") if body.langOnly is not None else old.lang_only,
                                         body.uiLang if body.uiLang is not None else old.ui_lang,
                                         ("1" if body.skipIntro else "") if body.skipIntro is not None else old.skip_intro))
    _forget(user)        # titles, synopses and rows are built with these: start this person's pages afresh
    return {"ok": True}


# ---------- content ----------

@app.get("/api/home")
async def home(part: Literal["fast", "full"] = "full", user: users.User = Depends(current_user)) -> dict:
    return await features.home(clients(), settings, user, fast=part == "fast")


@app.get("/api/storage")
async def storage(user: users.User = Depends(current_user)) -> dict:
    return features.storage(settings)


@app.get("/api/server")
async def server_load(user: users.User = Depends(current_user)) -> dict:
    """Processor, memory and disks of the server, next to the free space (load.py)."""
    return await load.now()


LbFilter = Literal["5", "4.5", "4", "liked", "watched", "unwatched", "watchlist"]     # letterboxd.FILTERS


@app.get("/api/library/{media_type}")
async def browse(media_type: Literal["movie", "tv"], sort: Literal["added", "title", "year", "rating", "runtime", "lb"] = "added",
                 genre: str | None = None, start: int = 0, limit: int = 60, minRating: float | None = None,
                 lb: LbFilter | None = None, quality: Literal["4k"] | None = None,
                 user: users.User = Depends(current_user)) -> dict:
    return await features.browse(clients(), user, media_type, sort, genre, max(start, 0), min(max(limit, 1), 200),
                                 minRating if minRating and 0 < minRating <= 10 else None, lb,
                                 uhd=quality == "4k", settings=settings)


@app.get("/api/discover/{media_type}")
async def discover(media_type: Literal["movie", "tv"], page: int = 1, genre: str | None = None,
                   minRating: float | None = None, lb: LbFilter | None = None,
                   user: users.User = Depends(current_user)) -> dict:
    return await features.discover(clients(), settings, user, media_type, min(max(page, 1), 200), genre,
                                   minRating if minRating and 0 < minRating <= 10 else None, lb)


# ---------- Letterboxd (each profile may link its account) ----------

@app.get("/api/letterboxd")
async def letterboxd_status(user: users.User = Depends(current_user)) -> dict:
    return letterboxd.status(user)


class LetterboxdIn(BaseModel):
    username: str | None = Field(None, pattern=letterboxd.USERNAME)


@app.put("/api/letterboxd")
async def letterboxd_account(body: LetterboxdIn, user: users.User = Depends(current_user)) -> dict:
    """The Letterboxd username (its public RSS feed, read every 6 hours); null forgets it."""
    return await letterboxd.set_username(clients(), user, body.username)


@app.post("/api/letterboxd/import")
async def letterboxd_import(request: Request, user: users.User = Depends(current_user)) -> dict:
    """The export ZIP (letterboxd.com → Settings → Data → Export), sent as the request body."""
    letterboxd.require(user)
    if int(request.headers.get("content-length") or 0) > letterboxd.MAX_ZIP:
        raise HTTPException(413, t("File too big for a Letterboxd export (30 MB at most)"))
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > letterboxd.MAX_ZIP:
            raise HTTPException(413, t("File too big for a Letterboxd export (30 MB at most)"))
    return await letterboxd.import_zip(clients(), user, bytes(data))


@app.delete("/api/letterboxd")
async def letterboxd_forget(user: users.User = Depends(current_user)) -> dict:
    letterboxd.forget(user)
    return {"ok": True}


# Before the generic route: Starlette stops at the first path that matches, and "jf" then failed its int check (422),
# so titles known only to Jellyfin could not be opened.
@app.get("/api/item/jf/{jf_id}")
async def item_jf(jf_id: str, user: users.User = Depends(current_user)) -> dict:
    return await features.details_jf(clients(), user, jf_id)


@app.get("/api/item/{media_type}/{tmdb_id}")
async def item(media_type: Literal["movie", "tv"], tmdb_id: int, user: users.User = Depends(current_user)) -> dict:
    return await features.details(clients(), settings, user, media_type, tmdb_id)


@app.get("/api/item/{media_type}/{tmdb_id}/after")
async def item_after(media_type: Literal["movie", "tv"], tmdb_id: int, user: users.User = Depends(current_user)) -> dict:
    """"Continue with…": what to watch next at the end (features.after)."""
    return await features.after(clients(), user, media_type, tmdb_id)


@app.get("/api/item/{media_type}/{tmdb_id}/trailer")
async def item_trailer(media_type: Literal["movie", "tv"], tmdb_id: int, user: users.User = Depends(current_user)) -> dict:
    """The YouTube trailer of a title, for the web's hover preview (silent, computers only)."""
    try:
        d = await tmdb.details(clients(), media_type, tmdb_id)
    except Upstream:
        return {"key": None}
    found = await features.trailer(clients(), media_type, tmdb_id, d, user.prefs.lang)
    return {"key": (found or {}).get("key")}


@app.get("/api/item/{media_type}/{tmdb_id}/similar")
async def item_similar(media_type: Literal["movie", "tv"], tmdb_id: int, user: users.User = Depends(current_user)) -> list[dict]:
    return await features.similar(clients(), user, media_type, tmdb_id)


@app.get("/api/item/tv/{tmdb_id}/season/{season}")
async def item_season(tmdb_id: int, season: int, user: users.User = Depends(current_user)) -> list[dict]:
    return await features.season_episodes(clients(), user, tmdb_id, season)


@app.get("/api/quality/{key}")
async def item_quality(key: str, user: users.User = Depends(current_user)) -> list[dict]:
    """Picture, sound and file of each version on the server (title pages); empty when it is not there."""
    entry = (await library.index(clients(), user)).by_key.get(key)
    return await quality.versions(clients(), user, entry) if entry else []


@app.get("/api/series/{series_jf_id}/season/{season}")
async def season_episodes(series_jf_id: str, season: int, user: users.User = Depends(current_user)) -> list[dict]:
    return await features.episodes(clients(), user, series_jf_id, season)


@app.get("/api/search")
async def search(q: str, page: int = 1, user: users.User = Depends(current_user)) -> dict:
    q = q.strip()
    if len(q) < 2:
        return {"library": [], "requestable": [], "page": 1, "hasMore": False}
    return await features.search(clients(), user, q[:100], min(max(page, 1), 50))


@app.get("/api/calendar")
async def calendar(days: int = 14, user: users.User = Depends(current_user)) -> list[dict]:
    return await features.calendar(clients(), settings, user, min(max(days, 1), 60))


@app.get("/api/random")
async def random_pick(type: Literal["movie", "tv"] | None = None, user: users.User = Depends(current_user)) -> dict:
    return await features.random_pick(clients(), user, type)


@app.post("/api/refresh")
async def refresh(user: users.User = Depends(current_user)) -> dict:
    """Pull-to-refresh: forget this person's cached library view."""
    library.invalidate(user)
    return {"ok": True}


# ---------- viewing statistics ("My stats"; the admin sees every profile) ----------

@app.get("/api/stats")
async def my_stats(period: Literal["30", "365", "all"] = "365", user_id: str | None = Query(None, alias="user"),
                   user: users.User = Depends(current_user)) -> dict:
    uid = (user_id or user.id).replace("-", "").lower()
    if uid != user.id:
        extras.require_admin(user)
    return await stats.for_user(clients(), settings, user, uid, period)


@app.get("/api/admin/stats")
async def admin_stats(period: Literal["30", "365", "all"] = "365", user: users.User = Depends(current_user)) -> dict:
    extras.require_admin(user)
    return await stats.overview(clients(), settings, user, period)


@app.get("/api/mylist")
async def mylist(user: users.User = Depends(current_user)) -> list[dict]:
    return await features.my_list(clients(), user)


@app.put("/api/mylist/{key}")
async def mylist_add(key: str, user: users.User = Depends(current_user)) -> dict:
    if not re.fullmatch(r"(movie|tv):\d+|jf:[0-9a-f]{32}", key):
        raise HTTPException(400, t("Unknown title"))
    store.mylist_set(user.id, key, True)
    return {"ok": True}


@app.delete("/api/mylist/{key}")
async def mylist_remove(key: str, user: users.User = Depends(current_user)) -> dict:
    store.mylist_set(user.id, key, False)
    return {"ok": True}


# ---------- 👎 / 👍 / 👍👍 and "Seen elsewhere" (recommendations) ----------

class FeedbackIn(BaseModel):
    rating: Literal[-1, 1, 2] | None = None
    seen: bool = False


@app.put("/api/feedback/{key}")
async def feedback_set(key: str, body: FeedbackIn, user: users.User = Depends(current_user)) -> dict:
    """"Not for me / I like it / I love it", plus "Seen elsewhere" (seen outside the server): the recommendations
    learn from it (reco.py) and stop suggesting it."""
    if not re.fullmatch(r"(movie|tv):\d+", key):
        raise HTTPException(400, t("Unknown title"))
    store.feedback_set(user.id, key, body.rating, body.seen)
    cache.expire(lambda k: k[:2] in (("reco", user.id), ("new-seasons", user.id)))   # recomputed in the background
    return {"ok": True, "rating": body.rating, "seen": body.seen}


# ---------- "Continue watching": remove / mark as watched ----------

class HideIn(BaseModel):
    key: str = Field(max_length=80)


@app.post("/api/continue/hide")
async def continue_hide(body: HideIn, user: users.User = Depends(current_user)) -> dict:
    extras.hide_continue(user, body.key)
    _forget(user)
    return {"ok": True}


class HideSeasonIn(BaseModel):
    key: str = Field(max_length=80, pattern=r"^tv:\d+$")
    season: int = Field(ge=0, le=500)


@app.post("/api/new-seasons/hide")
async def new_seasons_hide(body: HideSeasonIn, user: users.User = Depends(current_user)) -> dict:
    """"Remove from “Your shows continue”" (web and TV), until a later season comes out."""
    extras.hide_season(user, body.key, body.season)
    _forget(user)
    return {"ok": True}


class PlayedIn(BaseModel):
    played: bool = True


@app.post("/api/played/{item_id}")
async def played(item_id: str, body: PlayedIn, user: users.User = Depends(current_user)) -> dict:
    if not re.fullmatch(r"[0-9a-f]{32}", item_id):
        raise HTTPException(400, t("Unknown item"))
    await extras.set_played(clients(), user, item_id, body.played)
    _forget(user)
    return {"ok": True}


def _forget(user: users.User) -> None:
    """Rows built for this person are out of date."""
    cache.invalidate(lambda k: isinstance(k, tuple) and (user.token in k or user.id in k))


# ---------- "Report a problem" ----------

class IssueIn(BaseModel):
    kind: Literal["video", "audio", "subtitles", "other"]
    key: str | None = Field(None, max_length=80)
    title: str | None = Field(None, max_length=200)
    itemId: str | None = Field(None, max_length=40)
    season: int | None = None
    episode: int | None = None
    positionMs: int | None = None
    message: str | None = Field(None, max_length=500)


@app.post("/api/issues")
async def create_issue(body: IssueIn, user: users.User = Depends(current_user)) -> dict:
    return await extras.report_issue(clients(), user, body.model_dump())


# ---------- notifications ----------

@app.get("/api/notifications")
async def notifications(user: users.User = Depends(current_user)) -> dict:
    await notify.collect(clients(), settings, user)
    return {**notify.listing(user), "vapidPublicKey": notify.vapid(settings)["public"]}


@app.post("/api/notifications/seen")
async def notifications_seen(user: users.User = Depends(current_user)) -> dict:
    notify.mark_seen(user)
    return {"ok": True}


class PushIn(BaseModel):
    subscription: dict


@app.post("/api/push/subscribe")
async def push_subscribe(body: PushIn, user: users.User = Depends(current_user)) -> dict:
    try:
        notify.subscribe(user, body.subscription)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    await notify.collect(clients(), settings, user)     # fills the list, so only what comes next is pushed
    return {"ok": True}


class EndpointIn(BaseModel):
    endpoint: str = Field(max_length=2000)


@app.post("/api/push/unsubscribe")
async def push_unsubscribe(body: EndpointIn, user: users.User = Depends(current_user)) -> dict:
    notify.unsubscribe(body.endpoint, user.id)
    return {"ok": True}


@app.post("/api/push/test")
async def push_test(user: users.User = Depends(current_user)) -> dict:
    sent = await notify.push(settings, user.id, {"kind": "test", "title": "Couchside",
                                                 "body": t("Notifications work on this device 👍"), "url": "/#/"})
    return {"sent": sent}


# ---------- admin ----------

@app.get("/api/admin/issues")
async def admin_issues(user: users.User = Depends(current_user)) -> list[dict]:
    extras.require_admin(user)
    return extras.list_issues()


class ResolveIn(BaseModel):
    resolved: bool = True


@app.post("/api/admin/issues/{issue_id}")
async def admin_issue_resolve(issue_id: int, body: ResolveIn, user: users.User = Depends(current_user)) -> dict:
    extras.require_admin(user)
    await extras.resolve_issue(clients(), issue_id, body.resolved)
    return {"ok": True}


@app.get("/api/admin/requests")
async def admin_requests(user: users.User = Depends(current_user)) -> list[dict]:
    extras.require_admin(user)
    return await extras.all_requests(clients(), user)


@app.get("/api/admin/live")
async def admin_live(user: users.User = Depends(current_user)) -> dict:
    extras.require_admin(user)
    return {**await extras.live(clients(), user), "parties": party.admin_list()}


# ---------- accounts (Administration → Accounts) ----------

@app.get("/api/admin/accounts")
async def admin_accounts(user: users.User = Depends(current_user)) -> list[dict]:
    extras.require_admin(user)
    return await accounts.list_accounts(clients(), settings, user)


class AccountIn(BaseModel):
    name: str = Field(min_length=1, max_length=32)
    password: str = Field(min_length=4, max_length=128)
    access: str = Field("all", max_length=40)      # a version id, or "all"
    lang: str | None = Field(None, max_length=40)  # the version the profile starts in
    uiLang: Literal["en", "fr"] | None = None
    autoApprove: bool = True


def _access(access: str | None) -> str | None:
    if access is not None and access != "all" and access not in settings.versions:
        raise HTTPException(400, t("Unknown version"))
    return access


@app.post("/api/admin/accounts")
async def admin_account_create(body: AccountIn, user: users.User = Depends(current_user)) -> dict:
    extras.require_admin(user)
    lang = body.lang if body.lang in settings.versions else settings.default_version
    return await accounts.create(clients(), settings, user, body.name, body.password,
                                 _access(body.access) or "all", lang, body.autoApprove, body.uiLang)


class AccountPatch(BaseModel):
    password: str | None = Field(None, min_length=4, max_length=128)
    access: str | None = Field(None, max_length=40)
    disabled: bool | None = None
    autoApprove: bool | None = None
    subtitles: bool | None = None


@app.patch("/api/admin/accounts/{uid}")
async def admin_account_update(uid: str, body: AccountPatch, user: users.User = Depends(current_user)) -> dict:
    extras.require_admin(user)
    if not re.fullmatch(r"[0-9a-fA-F-]{32,36}", uid):
        raise HTTPException(400, t("invalid id"))
    return await accounts.update(clients(), settings, user, uid, password=body.password,
                                 access=_access(body.access),
                                 disabled=body.disabled, auto_approve=body.autoApprove,
                                 subtitles=body.subtitles)


# ---------- subtitles (player → "More subtitles") ----------

ITEM_ID = r"^[0-9a-f]{32}$"


@app.get("/api/subtitles/{item_id}")
async def subtitles_search(item_id: str = PathParam(pattern=ITEM_ID), lang: Literal["fr", "en"] = "fr",
                           user: users.User = Depends(current_user)) -> dict:
    return await subtitles.search(clients(), user, item_id, lang)


class SubtitleIn(BaseModel):
    id: str = Field(min_length=1, max_length=300, pattern=r"^[\w.|\-]+$")


@app.post("/api/subtitles/{item_id}")
async def subtitles_download(body: SubtitleIn, item_id: str = PathParam(pattern=ITEM_ID),
                             user: users.User = Depends(current_user)) -> dict:
    return await subtitles.download(clients(), settings, user, item_id, body.id)


class SyncIn(BaseModel):
    index: int


@app.post("/api/subtitles/{item_id}/sync")
async def subtitles_sync(body: SyncIn, item_id: str = PathParam(pattern=ITEM_ID),
                         user: users.User = Depends(current_user)) -> dict:
    return await subtitles.sync(clients(), settings, user, item_id, body.index)


@app.delete("/api/subtitles/{item_id}/{index}")
async def subtitles_delete(index: int, item_id: str = PathParam(pattern=ITEM_ID),
                           user: users.User = Depends(current_user)) -> dict:
    extras.require_admin(user)
    return await subtitles.delete(clients(), user, item_id, index)


# ---------- watch parties (synchronised viewing with friends, invited by link) ----------

class PartyIn(BaseModel):
    itemId: str = Field(pattern=r"^[0-9a-f]{32}$")
    key: str | None = Field(None, max_length=80)
    audio: str | None = Field(None, max_length=8)
    subtitles: str | None = Field(None, max_length=8)
    subtitlesOnlyIfMissing: bool | None = None      # false: subtitles even with audio in the profile's language
    position: float | None = None


@app.post("/api/party")
async def party_create(body: PartyIn, user: users.User = Depends(current_user)) -> dict:
    extras.require_admin(user)    # only the admin hosts watch parties (the guests come by link)
    return await party.create(clients(), settings, user, body.model_dump())


def _ip(request: Request) -> str:
    return party.client_ip(request.client.host if request.client else None, request.headers)


@app.get("/api/party/{code}")
async def party_get(code: str, request: Request) -> dict:
    return party.public(party.get(code, _ip(request)))


class JoinIn(BaseModel):
    name: str = Field(max_length=40)


@app.post("/api/party/{code}/join")
async def party_join(code: str, body: JoinIn, request: Request) -> dict:
    return party.join(party.get(code, _ip(request)), body.name)


@app.delete("/api/party/{code}")
async def party_end(code: str, user: users.User = Depends(current_user)) -> dict:
    await party.end(clients(), settings, party.get(code), user)
    return {"ok": True}


@app.get("/api/party/{code}/jf/{path:path}")
async def party_media(code: str, path: str, request: Request):
    return await party.proxy(clients(), settings, party.get(code, _ip(request)), path, list(request.query_params.multi_items()),
                             request.query_params.get("m") or request.headers.get("x-party-member"), request.headers.get("range"))


@app.websocket("/api/party/{code}/ws")
async def party_ws(ws: WebSocket, code: str) -> None:
    await party.socket(ws, code, ws.query_params.get("m"),
                       party.client_ip(ws.client.host if ws.client else None, ws.headers))


@app.get("/api/admin/storage")
async def admin_storage(user: users.User = Depends(current_user)) -> dict:
    extras.require_admin(user)
    return await extras.storage_report(clients(), settings)


# ---------- requests ----------

@app.get("/api/requests")
async def my_requests(user: users.User = Depends(current_user)) -> list[dict]:
    return await features.mark_release(clients(), await requests.my_requests(clients(), user))


class RequestIn(BaseModel):
    mediaType: Literal["movie", "tv"]
    tmdbId: int
    seasons: list[int] | None = Field(default=None, max_length=100)
    lang: str | None = Field(None, max_length=40)     # version id


@app.post("/api/requests")
async def create_request(body: RequestIn, user: users.User = Depends(current_user)) -> dict:
    return await requests.create(clients(), settings, user, body.mediaType, body.tmdbId, body.seasons,
                                 body.lang or user.prefs.lang)


# ---------- web app (built into /web by web/build.sh), mounted last so /api/* wins ----------

mimetypes.add_type("application/manifest+json", ".webmanifest")
WEB_DIR = os.environ.get("COUCHSIDE_WEB_DIR", "/web")
if os.path.isdir(WEB_DIR):
    app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
