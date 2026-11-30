"""Extras: "Remove from Continue watching" / "Mark as watched", trailers, "Report a problem" and the
admin page (problems, everyone's requests, what takes the most room on the disk)."""
from __future__ import annotations

import asyncio
import datetime as dt
import ipaddress
import logging
import re
import time

from fastapi import HTTPException

from .i18n import t
from . import library, requests, store, tmdb
from .clients import Clients, Upstream
from .config import Settings
from .users import User, avatar_of

log = logging.getLogger("couchside.extras")


# ---------- "Continue watching": remove a title / mark as watched ----------

def hide_continue(user: User, key: str) -> None:
    store.execute("INSERT OR REPLACE INTO hidden_continue(user_id, key, hidden_at) VALUES(?,?,?)", (user.id, key, time.time()))


def hide_season(user: User, key: str, season: int) -> None:
    """"Remove from “Your shows continue”": this series leaves the row (and the "new season" news) until a
    later season than this one comes out."""
    store.execute("INSERT OR REPLACE INTO hidden_seasons(user_id, key, season, hidden_at) VALUES(?,?,?,?)",
                  (user.id, key, season, time.time()))


def hidden_seasons(user_id: str) -> dict[str, int]:
    return dict(store.query("SELECT key, season FROM hidden_seasons WHERE user_id=?", (user_id,)))


def season_hidden(hidden: dict[str, int], card: dict) -> bool:
    return card.get("key") in hidden and (card.get("season") or 0) <= hidden[card["key"]]


def hidden_continue(user: User) -> dict[str, float]:
    return dict(store.query("SELECT key, hidden_at FROM hidden_continue WHERE user_id=?", (user.id,)))


def _ts(iso: str | None) -> float:
    """Jellyfin dates ("2026-11-19T19:15:51.1339711Z") → epoch seconds."""
    if not iso:
        return 0.0
    m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d+))?", iso)
    if not m:
        return 0.0
    base = dt.datetime.fromisoformat(m.group(1)).replace(tzinfo=dt.timezone.utc).timestamp()
    return base + (float("0." + m.group(2)) if m.group(2) else 0.0)


async def filter_continue(clients: Clients, user: User, items: list[dict], idx: library.Index) -> list[dict]:
    """Drop what the person removed from "Continue watching", until they play it again (then it comes back by itself)."""
    hidden = hidden_continue(user)
    if not hidden:
        return items
    out = []
    for item in items:
        entry = idx.by_jf.get(item.get("SeriesId") or item["Id"])
        key = entry.key if entry else f"jf:{item['Id']}"
        at = hidden.get(key)
        if at is None:
            out.append(item)
            continue
        last = _ts((item.get("UserData") or {}).get("LastPlayedDate"))
        if not last and item.get("SeriesId"):     # next episode, never played: when was the series last watched?
            try:
                recent = await clients.jf_get(user.token, "/Items", userId=user.id, parentId=item["SeriesId"], recursive="true",
                                              includeItemTypes="Episode", sortBy="DatePlayed", sortOrder="Descending",
                                              limit=1, enableUserData="true")
                last = _ts(((recent.get("Items") or [{}])[0].get("UserData") or {}).get("LastPlayedDate"))
            except Upstream:
                last = 0.0
        if last > at:
            store.execute("DELETE FROM hidden_continue WHERE user_id=? AND key=?", (user.id, key))
            out.append(item)
    return out


async def set_played(clients: Clients, user: User, item_id: str, played: bool) -> None:
    await clients.jf(user.token, "POST" if played else "DELETE", f"/UserPlayedItems/{item_id}", params={"userId": user.id})


# ---------- trailers ----------

def pick_trailer(details: dict, dub: str | None) -> dict | None:
    """A YouTube trailer from TMDB's videos: dubbed when `dub` is set (a dubbed version), else subtitled / original."""
    vids = [v for v in details.get("relatedVideos") or [] if v.get("site") == "YouTube" and v.get("key")]
    trailers = [v for v in vids if v.get("type") == "Trailer"] or [v for v in vids if v.get("type") == "Teaser"]
    if not trailers:
        return None

    def score(v: dict) -> tuple:
        name = (v.get("name") or "").lower()
        dubbed = bool(re.search(r"\bvf\b|français|francais|doublé|dubbed|\bdub\b", name))
        subbed = "vost" in name or "sous-titr" in name or "subtitled" in name
        lang_match = dubbed if dub else (subbed or not dubbed)
        # The main trailer, not a special cut (black & white, 4DX, re-release…), a TV spot or a making-of.
        odd = bool(re.search(r"b&w|black and white|noir et blanc|4dx|imax|re-?release|anniversary|spot|featurette|"
                             r"behind|making|clip|recap|reaction|fan", name))
        official = bool(re.search(r"official|officielle|officiel", name))
        main = bool(re.search(r"bande[- ]annonce|trailer", name))
        return (lang_match, not odd, main, official, v.get("size") or 0)

    best = max(trailers, key=score)
    return {"key": best["key"], "name": best.get("name"), "site": "YouTube"}


# ---------- "Report a problem" ----------

ISSUE_KINDS = {"video": (1, "Picture"), "audio": (2, "Sound"), "subtitles": (3, "Subtitles"), "other": (4, "Other")}


async def report_issue(clients: Clients, user: User, body: dict) -> dict:
    kind = body.get("kind")
    if kind not in ISSUE_KINDS:
        raise HTTPException(400, t("Unknown kind of problem"))
    key = body.get("key") or ""
    season, episode = body.get("season"), body.get("episode")
    message = (body.get("message") or "").strip()[:500]
    position = int(body.get("positionMs") or 0)
    title = (body.get("title") or "").strip()[:200]
    issue_id = store.execute(
        "INSERT INTO issues(user_id, user_name, key, title, item_id, season, episode, position_ms, kind, message, created) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (user.id, user.name, key, title, body.get("itemId"), season, episode, position, kind, message, time.time()))
    # Also in Seerr when it knows the title (it only syncs its default servers' libraries), so its notifications fire too.
    media_type, _, tmdb_id = key.partition(":")
    if media_type in ("movie", "tv") and tmdb_id.isdigit():
        try:
            d = await tmdb.details(clients, media_type, int(tmdb_id))
            media_id = (d.get("mediaInfo") or {}).get("id")
            if media_id:
                at = t(" (at {m} min {s} s)", m=position // 60000, s=f"{position // 1000 % 60:02d}") if position else ""
                text = t("{kind}{at} — reported from Couchside", kind=t(ISSUE_KINDS[kind][1]), at=at) + (f": {message}" if message else "")
                created = await clients.seerr("POST", "/issue", as_user=user.seerr_id, json={
                    "issueType": ISSUE_KINDS[kind][0], "message": text, "mediaId": media_id,
                    "problemSeason": season or 0, "problemEpisode": episode or 0})
                if created and created.get("id"):
                    store.execute("UPDATE issues SET seerr_id=? WHERE id=?", (created["id"], issue_id))
        except Upstream as exc:
            log.warning("Seerr issue not created: %s", exc)
    return {"ok": True, "id": issue_id}


# ---------- admin ----------

def require_admin(user: User) -> None:
    if not user.is_admin:
        raise HTTPException(403, t("Administrators only"))


def list_issues() -> list[dict]:
    rows = store.query("SELECT id, user_name, key, title, item_id, season, episode, position_ms, kind, message, created, resolved, "
                       "seerr_id FROM issues ORDER BY resolved IS NOT NULL, created DESC LIMIT 200")
    names = ["id", "user", "key", "title", "itemId", "season", "episode", "positionMs", "kind", "message", "created", "resolved", "seerrId"]
    return [dict(zip(names, r)) for r in rows]


async def resolve_issue(clients: Clients, issue_id: int, resolved: bool) -> None:
    rows = store.query("SELECT seerr_id FROM issues WHERE id=?", (issue_id,))
    if not rows:
        raise HTTPException(404, t("Report not found"))
    store.execute("UPDATE issues SET resolved=? WHERE id=?", (time.time() if resolved else None, issue_id))
    if rows[0][0]:
        try:
            await clients.seerr("POST", f"/issue/{rows[0][0]}/{'resolved' if resolved else 'open'}")
        except Upstream as exc:
            log.warning("Seerr issue status: %s", exc)


SEERR_STATUS = {1: "Waiting for approval", 2: "Approved", 3: "Declined", 4: "Failed", 5: "Done"}
MEDIA_STATUS = {1: "unknown", 2: "pending", 3: "processing", 4: "partly available", 5: "available", 6: "deleted"}


async def all_requests(clients: Clients, user: User) -> list[dict]:
    """Everyone's requests (Seerr), newest first, with the title and where it stands."""
    data = await clients.seerr("GET", "/request", params={"take": 60, "skip": 0, "sort": "added", "filter": "all"})
    results = data.get("results", [])
    idx = await library.index(clients, user)

    async def one(req: dict) -> dict | None:
        media = req.get("media") or {}
        media_type, tmdb_id = req.get("type"), media.get("tmdbId")
        if not tmdb_id:
            return None
        try:
            d = await tmdb.details(clients, media_type, tmdb_id)
        except Upstream:
            d = {}
        card = library.card_from_tmdb({**d, "id": tmdb_id, "mediaType": media_type}, idx, user) if d else {
            "key": f"{media_type}:{tmdb_id}", "title": f"TMDB {tmdb_id}", "mediaType": media_type}
        by = req.get("requestedBy") or {}
        dl = (media.get("downloadStatus") or []) + (media.get("downloadStatus4k") or [])
        progress = None
        if dl:
            size = sum(x.get("size") or 0 for x in dl)
            left = sum(x.get("sizeLeft") or 0 for x in dl)
            progress = round(1 - left / size, 3) if size else None
        try:   # same status as "My requests" (Seerr alone does not know the other versions' libraries)
            st = await requests.request_status(clients, user, idx, req)
            status_text = requests.download_text(st["download"]) if st.get("download") else \
                t(requests.STATUS_TEXT.get(st["status"], st["status"]))
            status = st["status"]
            if st.get("download"):
                progress = st["download"].get("progress", progress)
        except Upstream:
            status, status_text = "unknown", t(SEERR_STATUS.get(req.get("status"), "?"))
        return {
            **card,
            "status": "available" if status == "available" else "requested",
            "requestState": status,
            "requestText": status_text,
            "requestedBy": by.get("displayName") or by.get("jellyfinUsername") or by.get("email") or "?",
            "requestedAt": req.get("createdAt"),
            "requestStatus": t(SEERR_STATUS.get(req.get("status"), str(req.get("status")))),
            "mediaStatus": t(MEDIA_STATUS.get(media.get("status"), str(media.get("status")))),
            "seasons": [s.get("seasonNumber") for s in req.get("seasons") or []],
            "server": clients.s.version(clients.s.version_of(req.get("type"), req.get("serverId"))).label,
            "progress": progress,
        }

    out = await asyncio.gather(*(one(r) for r in results))
    return [x for x in out if x]


async def storage_report(clients: Clients, settings: Settings) -> dict:
    """What takes the room: every film and series in Radarr/Sonarr (every version), biggest first."""
    from .features import storage

    async def arr_items(kind: str, lang: str) -> list[dict]:
        try:
            rows = await clients.arr(kind, lang, "/movie" if kind == "radarr" else "/series")
        except Upstream:
            return []
        out = []
        for r in rows or []:
            size = r.get("sizeOnDisk") if kind == "radarr" else (r.get("statistics") or {}).get("sizeOnDisk")
            if not size:
                continue
            tmdb_id = r.get("tmdbId")
            out.append({
                "arr": kind, "lang": lang, "arrId": r.get("id"), "title": r.get("title"), "year": r.get("year"),
                "key": f"{'movie' if kind == 'radarr' else 'tv'}:{tmdb_id}" if tmdb_id else None,
                "sizeBytes": size, "added": r.get("added"),
                "poster": next((i.get("remoteUrl") for i in r.get("images") or [] if i.get("coverType") == "poster"), None),
            })
        return out

    parts = await asyncio.gather(*(arr_items(k, l) for k in ("radarr", "sonarr")
                                   for l in (settings.radarr if k == "radarr" else settings.sonarr)))
    items = sorted((x for p in parts for x in p), key=lambda x: -x["sizeBytes"])
    return {"storage": storage(settings), "items": items[:150], "count": len(items)}


# ---------- admin: who is connected, who watches what (live) ----------

REASONS = {
    "ContainerNotSupported": "file format", "VideoCodecNotSupported": "video codec", "AudioCodecNotSupported": "audio codec",
    "SubtitleCodecNotSupported": "burned-in subtitles", "ContainerBitrateExceedsLimit": "bitrate too high",
    "VideoBitrateNotSupported": "video bitrate", "AudioChannelsNotSupported": "audio channels", "VideoLevelNotSupported": "video level",
    "VideoProfileNotSupported": "video profile", "VideoRangeTypeNotSupported": "HDR", "DirectPlayError": "browser player",
    "AudioBitrateNotSupported": "audio bitrate", "VideoResolutionNotSupported": "resolution",
}


STALE_PAUSE_S = 30 * 60


def _on_lan(ip: str) -> bool:
    """A private address (home network, VPN, Docker) rather than the internet. A prefix test also counted 172.217.x
    (Google) as home, and missed IPv6 / loopback addresses."""
    try:
        addr = ipaddress.ip_address(ip.split("%")[0])
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return addr.is_private


async def live(clients: Clients, user: User) -> dict:
    """Jellyfin's sessions: what is playing right now (with progress, device, how it is streamed) and who was around."""
    sessions = await clients.jf_get(user.token, "/Sessions")
    now = time.time()
    playing, recent = [], []
    for s in sessions or []:
        uid = (s.get("UserId") or "").replace("-", "")
        if not uid:
            continue
        last = _ts(s.get("LastActivityDate"))
        ip = s.get("RemoteEndPoint") or ""
        where = "home" if _on_lan(ip) else "internet"
        base = {
            "user": s.get("UserName"), "userId": uid, "avatar": avatar_of(uid), "device": s.get("DeviceName"),
            "client": f"{s.get('Client')} {s.get('ApplicationVersion') or ''}".strip(), "where": where,
            "lastActivity": last,
        }
        item = s.get("NowPlayingItem")
        ps = s.get("PlayState") or {}
        # Paused for long = not really watching: a TV put on standby keeps an app alive and its
        # paused player checking in, so the session stayed "en pause" all night. Listed with the recent ones instead.
        if item and ps.get("IsPaused") and now - _ts(s.get("LastPausedDate")) > STALE_PAUSE_S:
            item = None
        if item:
            ti = s.get("TranscodingInfo") or {}
            method = ps.get("PlayMethod") or ""
            how = {"DirectPlay": t("Direct play"), "DirectStream": t("Direct stream")}.get(method, t("Conversion"))
            if method == "Transcode":
                parts = []
                if ti.get("IsVideoDirect") is False:
                    parts.append(t("video → {codec}", codec=ti.get('VideoCodec') or '?'))
                if ti.get("IsAudioDirect") is False:
                    parts.append(t("audio → {codec}", codec=ti.get('AudioCodec') or '?'))
                why = [t(REASONS.get(r, r)) for r in ti.get("TranscodeReasons") or []]
                how = t("Conversion") + (f" ({', '.join(parts)})" if parts else "") + (f" — {', '.join(why)}" if why else "")
            is_ep = item.get("Type") == "Episode"
            playing.append({**base,
                "title": item.get("SeriesName") if is_ep else item.get("Name"),
                "episode": t("S{s}:E{e} “{name}”", s=item.get('ParentIndexNumber'), e=item.get('IndexNumber'), name=item.get('Name')) if is_ep else None,
                "year": item.get("ProductionYear"),
                "image": library.jf_image(item, "Backdrop") or library.jf_image(item, "Primary", 360),
                "positionMs": (ps.get("PositionTicks") or 0) // 10_000, "runtimeMs": (item.get("RunTimeTicks") or 0) // 10_000,
                "paused": bool(ps.get("IsPaused")), "method": how,
                "bitrate": ti.get("Bitrate"), "resolution": f"{ti.get('Width')}×{ti.get('Height')}" if ti.get("Width") else None,
                "itemId": item.get("Id"), "seriesId": item.get("SeriesId"),
            })
        elif now - last < 24 * 3600:
            recent.append(base)
    recent.sort(key=lambda x: -x["lastActivity"])
    # One line per person and device.
    seen, uniq = set(), []
    for r in recent:
        k = (r["userId"], r["device"], r["client"])
        if k not in seen:
            seen.add(k)
            uniq.append(r)
    return {"playing": playing, "recent": uniq[:30], "now": now}
