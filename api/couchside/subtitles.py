""""More subtitles" in the player: search, download, sync with the sound, delete (admin).

Two engines, one answer shape for the player:
- **Bazarr** for the titles it manages (one Bazarr per version, optional; its paths are worked out per title). It asks a dozen sites
  (sous-titres.eu, YIFY, Addic7ed, OpenSubtitles…) in 10-30 s, scores each result against the file, writes the
  subtitle next to the video, and can re-time a subtitle on the sound (ffsubsync).
- **Jellyfin's Open Subtitles plugin** for everything else (a language Bazarr does not search…). Instant, but the free OpenSubtitles account
  allows 20 downloads a day and Bazarr uses most of them: a refusal is reported as such.

The person's own Jellyfin token is used throughout (searching needs "subtitle management" on the account, which
Administration → Accounts sets). After Bazarr writes a file, Jellyfin has to read it again: an admin's token can ask for that
at once (/Items/…/Refresh); anyone else's can only report the new file (/Library/Media/Updated), which Jellyfin acts
on after its 60 s library-monitor delay.
"""
from __future__ import annotations

import asyncio
import logging
import math
import os
import re
import time

from fastapi import HTTPException

from .i18n import number, t
from .cache import cache
from .clients import Clients, Upstream
from .config import Settings
from .users import User

log = logging.getLogger("couchside.subtitles")

LANGS = {"fr": "fre", "en": "eng"}          # Jellyfin's search wants ISO 639-2/B
LANG2 = {"fre": "fr", "fra": "fr", "eng": "en", "fr": "fr", "en": "en"}
SOURCES = {
    "bluray": "bluray", "bdrip": "bluray", "brrip": "bluray", "blu-ray": "bluray", "bdremux": "bluray", "remux": "bluray",
    "web": "web", "webdl": "web", "web-dl": "web", "webrip": "web", "amzn": "web", "nf": "web", "dsnp": "web",
    "hdtv": "hdtv", "pdtv": "hdtv", "dvdrip": "dvd", "dvd": "dvd", "hdrip": "hdrip",
}
SOURCE_NAMES = {"bluray": "Blu-ray", "web": "WEB", "hdtv": "TV", "dvd": "DVD", "hdrip": "HDRip"}
RESOLUTIONS = ("2160p", "1080p", "720p", "576p", "480p")
# Cuts of a film: a subtitle made for another cut drifts after the first changed scene.
EDITIONS = {"unrated": "unrated", "uncut": "unrated", "extended": "extended", "directors": "directors",
            "dc": "directors", "theatrical": "theatrical", "ultimate": "extended"}
PROVIDERS = {
    "opensubtitlescom": "OpenSubtitles", "soustitreseu": "Sous-Titres.eu", "yifysubtitles": "YIFY",
    "supersubtitles": "Feliratok", "subsynchro": "SubSynchro", "betaseries": "BetaSeries", "gestdown": "Addic7ed",
    "tvsubtitles": "TVsubtitles", "wizdom": "Wizdom", "animetosho": "AnimeTosho", "animekalesi": "AnimeKalesi",
    "avistaz": "AvistaZ", "podnapisi": "Podnapisi", "subdl": "SubDL", "addic7ed": "Addic7ed",
    "subtitlecat": "Subtitle Cat", "subf2m": "Subf2m", "bsplayer": "BSPlayer", "subsource": "SubSource",
}
# Where the API sees the media: mounted read-only at the same paths as in Jellyfin (or under COUCHSIDE_MEDIA_PATH).
# Bazarr's own paths are worked out per title (same file names, different folders: see _bazarr_target).
# Jellyfin reads a title's files again (a subtitle added or deleted next to the video), nothing else.
_REFRESH_FILES = {"metadataRefreshMode": "Default", "imageRefreshMode": "None",
                  "replaceAllMetadata": "false", "replaceAllImages": "false"}

# OpenSubtitles said "no more today" (Jellyfin plugin): until when, to say so before anyone tries.
_os_blocked_until = 0.0


# ---------- shared ----------

def _words(name: str) -> list[str]:
    return [w for w in re.split(r"[^a-z0-9]+", name.lower()) if w]


def _release(name: str) -> dict:
    """What identifies a release in a file name: group, source, resolution, cut."""
    words = _words(name)
    source = next((SOURCES[w] for w in words if w in SOURCES), None)
    if source is None and re.search(r"web[ ._-]?(dl|rip)", name.lower()):
        source = "web"
    m = re.search(r"-([A-Za-z0-9]{2,20})(?:\[[^\]]*\])?\s*$", re.sub(r"\.(mkv|mp4|avi|srt|sub|ass)$", "", name, flags=re.I))
    return {"group": m.group(1).lower() if m else None, "label": m.group(1) if m else None, "source": source,
            "resolution": next((w for w in words if w in RESOLUTIONS), None),
            "edition": next((EDITIONS[w] for w in words if w in EDITIONS), None), "words": set(words)}


async def _item(clients: Clients, user: User, item_id: str) -> dict:
    try:
        return await clients.jf_get(user.token, f"/Items/{item_id}", userId=user.id, fields="MediaStreams,Path,MediaSources")
    except Upstream as exc:
        if exc.status in (400, 404):
            raise HTTPException(404, t("Title not found")) from exc
        raise


def _fps(item: dict) -> float | None:
    for s in item.get("MediaStreams") or []:
        if s.get("Type") == "Video":
            return s.get("RealFrameRate") or s.get("AverageFrameRate")
    return None


def _fps_text(x: float) -> str:
    return number(x, 3)      # "23,976" in French, "23.976" in English


def _language(stream: dict) -> str | None:
    """A subtitle stream's language as the players name it ("fr", "en"), else as Jellyfin has it."""
    return LANG2.get((stream.get("Language") or "").lower(), stream.get("Language"))


def _subtitle_streams(item: dict) -> list[dict]:
    return [s for s in item.get("MediaStreams") or [] if s.get("Type") == "Subtitle"]


def _forbidden() -> HTTPException:
    return HTTPException(403, t("This account cannot download subtitles (turn it on in Administration → Accounts)"))


def _local(settings: Settings, path: str) -> str | None:
    """The file as this container sees it: same path as Jellyfin's, or under the media mount."""
    if not path:
        return None
    for candidate in (path, os.path.join(settings.media_path, path.lstrip("/"))):
        if os.path.exists(os.path.dirname(candidate)):
            return candidate
    return None


def _mtime(settings: Settings, path: str) -> float:
    local = _local(settings, path)
    try:
        return os.stat(local).st_mtime if local else 0.0
    except OSError:
        return 0.0


def _fresh_subtitle(settings: Settings, video: str, since: float) -> str | None:
    """A subtitle file written next to the video (same base name) since `since`, as a Jellyfin path."""
    local = _local(settings, video)
    if not local:
        return None
    folder, base = os.path.dirname(local), os.path.splitext(os.path.basename(local))[0]
    best: tuple[float, str] | None = None
    try:
        for name in os.listdir(folder):
            if name.startswith(base + ".") and name.lower().endswith((".srt", ".ass", ".ssa", ".vtt", ".sub")):
                when = os.stat(os.path.join(folder, name)).st_mtime
                if when >= since and (best is None or when > best[0]):
                    best = (when, name)
    except OSError:
        return None
    return os.path.join(os.path.dirname(video), best[1]) if best else None


def _match_text(why: set[str], mine: dict) -> tuple[str | None, str | None]:
    """Same words on the web and the TV."""
    if "hash" in why:
        return "exact", t("Made for this file")
    if "group" in why and mine["label"]:
        return "exact", t("Same release ({label})", label=mine['label'])
    parts = [SOURCE_NAMES.get(mine["source"] or "") if "source" in why else None,
             (mine["edition"] or "").upper() if "edition" in why else None]
    parts = [p for p in parts if p]
    if parts:
        return "close", t("Same source ({source})", source=' '.join(parts))
    return None, None


# ---------- Bazarr (VO and VF) ----------

def _common_tail(a: str, b: str) -> tuple[str, str] | None:
    """Two paths of the same file seen by two containers: their differing heads ("/data/tv/", "/tv/")."""
    pa, pb = a.split("/"), b.split("/")
    n = 0
    while n < min(len(pa), len(pb)) - 1 and pa[-1 - n] == pb[-1 - n]:
        n += 1
    if n == 0:
        return None
    return "/".join(pa[:-n]) + "/", "/".join(pb[:-n]) + "/"


def _to_bz(target: dict, path: str) -> str:
    return target["bz"] + path[len(target["jf"]):] if path.startswith(target["jf"]) else path


def _to_jf(target: dict, path: str) -> str:
    return target["jf"] + path[len(target["bz"]):] if path.startswith(target["bz"]) else path


async def _bazarr_target(clients: Clients, item: dict) -> dict | None:
    """The Bazarr ids of a Jellyfin movie / episode, or None if no Bazarr manages it. Matched on the file and folder
    names (each container mounts the media at its own place); the differing heads are kept to translate paths."""
    path = item.get("Path") or ""
    if not path:
        return None
    for inst, v in clients.s.versions.items():
        if v.bazarr is None:
            continue

        def call(p: str, **params):
            return lambda: clients.bazarr("GET", p, inst=inst, params=params)
        try:
            if item.get("Type") == "Movie":
                movies = await cache.get(("bazarr-movies", inst), 300, call("/movies", start=0, length=-1))
                name = os.path.basename(path)
                m = next((x for x in movies.get("data", []) if os.path.basename(x.get("path") or "") == name
                          and _common_tail(path, x.get("path") or "")), None)
                if m:
                    jf, bz = _common_tail(path, m["path"])
                    return {"inst": inst, "jf": jf, "bz": bz, "type": "movie", "id": m["radarrId"]}
            elif item.get("Type") == "Episode":
                series = await cache.get(("bazarr-series", inst), 600, call("/series", start=0, length=-1))
                parts = path.split("/")
                show = next((x for x in series.get("data", [])
                             if os.path.basename((x.get("path") or "").rstrip("/")) in parts[:-1]), None)
                if not show:
                    continue
                sid = show["sonarrSeriesId"]
                episodes = await cache.get(("bazarr-episodes", inst, sid), 120, call("/episodes", **{"seriesid[]": sid}))
                name = os.path.basename(path)
                e = next((x for x in episodes.get("data", []) if os.path.basename(x.get("path") or "") == name), None)
                if e and (heads := _common_tail(path, e["path"])):
                    return {"inst": inst, "jf": heads[0], "bz": heads[1], "type": "episode", "id": e["sonarrEpisodeId"],
                            "series": sid}
        except Upstream as exc:
            log.warning("Bazarr %s lookup: %s", inst, exc)
    return None


async def _bazarr_langs(clients: Clients, inst: str) -> set[str]:
    """The languages that Bazarr searches (enabled in its settings); others go to Jellyfin's OpenSubtitles plugin."""
    async def load() -> set[str]:
        try:
            data = await clients.bazarr("GET", "/system/languages", inst=inst)
        except Upstream:
            return set()
        rows = data if isinstance(data, list) else (data or {}).get("data") or []
        return {r.get("code2") for r in rows if r.get("enabled") and r.get("code2")}
    return await cache.get(("bazarr-langs", inst), 3600, load)


async def _bazarr_history(clients: Clients, target: dict) -> list[dict]:
    if target["type"] == "movie":
        data = await clients.bazarr("GET", "/movies/history", inst=target["inst"], params={"radarrid": target["id"], "length": 30})
    else:
        data = await clients.bazarr("GET", "/episodes/history", inst=target["inst"], params={"episodeid": target["id"], "length": 30})
    return (data or {}).get("data") or []


def _syncs(history: list[dict], path: str) -> int:
    """How many re-timings (action 5) Bazarr logged for this subtitle file (its Bazarr path)."""
    return sum(1 for r in history if r.get("action") == 5 and r.get("subtitles_path") == path)


async def _bazarr_autosync(clients: Clients, inst: str) -> bool:
    """Bazarr's "automatic subtitles synchronization" setting."""
    async def load() -> bool:
        try:
            settings = (await clients.bazarr("GET", "/system/settings", inst=inst)) or {}
            return bool(settings.get("subsync", {}).get("use_subsync"))
        except Upstream:
            return False
    return await cache.get(("bazarr-autosync", inst), 300, load)


async def _bazarr_files(clients: Clients, target: dict) -> list[dict]:
    """Bazarr's external subtitle files for the title: [{path (Jellyfin's), bz_path (Bazarr's), code2, hi, forced}]."""
    if target["type"] == "movie":
        data = await clients.bazarr("GET", "/movies", inst=target["inst"], params={"radarrid[]": target["id"]})
    else:
        data = await clients.bazarr("GET", "/episodes", inst=target["inst"], params={"episodeid[]": target["id"]})
    rows = data.get("data") or []
    return [{**s, "bz_path": s["path"], "path": _to_jf(target, s["path"])}
            for s in (rows[0].get("subtitles") or [] if rows else []) if s.get("path")]


def _truthy(v: object) -> bool:
    return str(v).lower() == "true"


async def _bazarr_search(clients: Clients, target: dict, item: dict, lang: str) -> list[dict]:
    async def run() -> list[dict]:
        if target["type"] == "movie":
            data = await clients.bazarr("GET", "/providers/movies", inst=target["inst"], params={"radarrid": target["id"]})
        else:
            data = await clients.bazarr("GET", "/providers/episodes", inst=target["inst"], params={"episodeid": target["id"]})
        return (data or {}).get("data") or []

    try:
        found = await cache.get(("bazarr-search", target["inst"], target["type"], target["id"]), 600, run)
    except Upstream as exc:
        raise HTTPException(502, t("Bazarr does not answer, try again in a moment")) from exc
    mine = _release(os.path.basename(item.get("Path") or ""))
    out = []
    for r in found:
        if (r.get("language") or "").split(":")[0] != lang:
            continue
        matches, misses = set(r.get("matches") or []), set(r.get("dont_matches") or [])
        release = [x for x in (r.get("release_info") or []) if x]
        # Another film of the saga (Saw X for Saw), another episode, or half of a 2-CD release: never right.
        if misses & ({"title", "year"} if target["type"] == "movie" else {"series", "season", "episode"}):
            continue
        if any(re.search(r"\bcd ?[1-4]\b", x, re.I) for x in release):
            continue
        why = {w for w, k in (("hash", "hash"), ("group", "release_group"), ("source", "source"), ("edition", "edition"))
               if k in matches}
        match, text = _match_text(why, mine)
        name = release[0].split("\n")[0] if release else PROVIDERS.get(r.get("provider"), r.get("provider"))
        if "." not in name and len(name) <= 24 and r.get("provider") in ("gestdown", "addic7ed", "tvsubtitles"):
            name = f"Version {name}"     # Addic7ed only gives the release group ("LOL", "dvdrip REWARD")
        machine = bool(re.search(r"auto.?translat|machine.?transl|\bai\b|google", " ".join(release), re.I))
        sid = f"bz|{r.get('provider')}|{r.get('subtitle')}|{_truthy(r.get('hearing_impaired'))}|{_truthy(r.get('forced'))}"
        out.append({
            "id": sid, "name": name, "provider": PROVIDERS.get(r.get("provider"), r.get("provider")),
            "score": r.get("score"), "match": match, "matchText": text, "fpsWarning": None,
            "hearingImpaired": _truthy(r.get("hearing_impaired")), "forced": _truthy(r.get("forced")),
            "machine": machine, "downloads": None, "uploader": r.get("uploader") or None,
        })
    out.sort(key=lambda x: (x["forced"], x["machine"], -(x["score"] or 0)))
    return out[:60]


# ---------- Jellyfin (Open Subtitles plugin) ----------

async def _jellyfin_search(clients: Clients, user: User, item: dict, item_id: str, lang: str) -> list[dict]:
    try:
        found = await clients.jf_get(user.token, f"/Items/{item_id}/RemoteSearch/Subtitles/{LANGS[lang]}",
                                     isPerfectMatch="false")
    except Upstream as exc:
        if exc.status in (401, 403):
            raise _forbidden() from exc
        raise HTTPException(502, t("OpenSubtitles does not answer, try again in a moment")) from exc
    mine = _release(os.path.basename(item.get("Path") or ""))
    fps = _fps(item)
    out = []
    for r in found or []:
        rel = _release(r.get("Name") or "")
        score, why = 0.0, set()
        if r.get("IsHashMatch"):
            score += 60; why.add("hash")
        if mine["group"] and (rel["group"] == mine["group"] or mine["group"] in rel["words"]):
            score += 25; why.add("group")
        if mine["source"] and rel["source"] == mine["source"]:
            score += 10; why.add("source")
        if mine["resolution"] and rel["resolution"] == mine["resolution"]:
            score += 4
        if rel["edition"] != mine["edition"]:
            score -= 8
        elif mine["edition"]:
            score += 12; why.add("edition")
        sub_fps, fps_warning = r.get("FrameRate") or 0, None
        if fps and sub_fps and abs(sub_fps - fps) >= 0.02:
            score -= 25
            if "hash" in why:      # OpenSubtitles' hash links are loose; the frame rate is not
                score -= 60; why.discard("hash")
            fps_warning = t("Made for {a} frames/s, the video is at {b}: may be out of sync", a=_fps_text(sub_fps), b=_fps_text(fps))
        elif fps and sub_fps:
            score += 8
        machine = bool(r.get("AiTranslated") or r.get("MachineTranslated"))
        score -= 15 if machine else 0
        score -= 30 if r.get("Forced") else 0      # only the foreign bits: rarely what people look for here
        score -= 2 if r.get("HearingImpaired") else 0
        downloads = int(r.get("DownloadCount") or 0)
        score += 6 * math.log10(1 + downloads) + float(r.get("CommunityRating") or 0) / 2
        match, text = _match_text(why, mine)
        out.append({
            "id": f"jf|{r['Id']}", "name": r.get("Name") or "Sans nom", "provider": "OpenSubtitles",
            "score": None, "match": match, "matchText": text, "fpsWarning": fps_warning,
            "hearingImpaired": bool(r.get("HearingImpaired")), "forced": bool(r.get("Forced")), "machine": machine,
            "downloads": downloads, "uploader": r.get("Author") or None, "_score": score,
        })
    out.sort(key=lambda x: -x["_score"])
    for x in out:
        del x["_score"]
    return out[:40]


# ---------- what the players call ----------

def _existing(item: dict, files: list[dict] | None, admin: bool, synced: bool) -> list[dict]:
    paths = {f["path"] for f in files or []}
    return [{
        "index": s["Index"], "language": _language(s),
        "title": s.get("DisplayTitle") or s.get("Title"), "external": bool(s.get("IsExternal")),
        "canSync": synced and s.get("Path") in paths,
        "canDelete": admin and bool(s.get("IsExternal")),
    } for s in _subtitle_streams(item)]


async def search(clients: Clients, user: User, item_id: str, lang: str) -> dict:
    item = await _item(clients, user, item_id)
    if not user.can_subtitles:
        raise _forbidden()
    target = await _bazarr_target(clients, item)
    files = await _bazarr_files(clients, target) if target else None
    use_bazarr = target is not None and lang in await _bazarr_langs(clients, target["inst"])
    if use_bazarr:
        results = await _bazarr_search(clients, target, item, lang)
    else:
        results = await _jellyfin_search(clients, user, item, item_id, lang)
    blocked = None
    if not use_bazarr and _os_blocked_until > time.time():
        blocked = t("OpenSubtitles: today's download limit is reached, try again tomorrow")
    return {
        "engine": "bazarr" if use_bazarr else "jellyfin", "file": os.path.basename(item.get("Path") or "") or None,
        "results": results, "existing": _existing(item, files, user.is_admin, target is not None), "notice": blocked,
    }


async def _jellyfin_reads(clients: Clients, user: User, item_id: str, path: str, created: bool) -> dict | None:
    """Make Jellyfin read the title's files again, and wait until it lists `path`. Returns the stream, or None."""
    try:
        if user.is_admin:
            await clients.jf(user.token, "POST", f"/Items/{item_id}/Refresh", params=_REFRESH_FILES)
        else:
            await clients.jf(user.token, "POST", "/Library/Media/Updated",
                             json={"Updates": [{"Path": path, "UpdateType": "Created" if created else "Modified"}]})
    except Upstream as exc:
        log.warning("Jellyfin refresh after a subtitle: %s", exc)
    deadline = time.monotonic() + (25 if user.is_admin else 95)
    while time.monotonic() < deadline:
        await asyncio.sleep(1.5)
        stream = next((s for s in _subtitle_streams(await _item(clients, user, item_id)) if s.get("Path") == path), None)
        if stream:
            return stream
    return None


def _stream_out(s: dict) -> dict:
    return {"ok": True, "index": s["Index"], "language": _language(s),
            "title": s.get("DisplayTitle") or s.get("Title")}


async def download(clients: Clients, settings: Settings, user: User, item_id: str, subtitle_id: str) -> dict:
    global _os_blocked_until
    if not user.can_subtitles:
        raise _forbidden()
    item = await _item(clients, user, item_id)
    kind, _, rest = subtitle_id.partition("|")

    if kind == "bz":
        provider, sub, hi, forced = (rest.split("|") + ["", "", "", ""])[:4]
        target = await _bazarr_target(clients, item)
        if not target or not provider or not sub:
            raise HTTPException(400, t("Search again"))
        before = {f["path"]: _mtime(settings, f["path"]) for f in await _bazarr_files(clients, target)}
        history = await _bazarr_history(clients, target)
        syncs_before = {p: _syncs(history, p) for p in {r.get("subtitles_path") for r in history}}
        started = time.time()
        params = {"hi": hi or "False", "forced": forced or "False", "original_format": "False",
                  "provider": provider, "subtitle": sub}
        try:
            if target["type"] == "movie":
                await clients.bazarr("POST", "/providers/movies", inst=target["inst"], params={"radarrid": target["id"], **params})
            else:
                await clients.bazarr("POST", "/providers/episodes", inst=target["inst"],
                                     params={"seriesid": target["series"], "episodeid": target["id"], **params})
        except Upstream as exc:
            raise HTTPException(502, t("Bazarr could not download it, try another one")) from exc
        # Bazarr downloads in its job queue: wait for a new file, or a fresh one in place of the same language. Looked
        # for on the disk (next to the video): Bazarr only lists it in its own database once its re-timing is done.
        path = None
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline and path is None:
            await asyncio.sleep(1.5)
            path = _fresh_subtitle(settings, item.get("Path") or "", started - 2)
            if path is None:
                for f in await _bazarr_files(clients, target):
                    if f["path"] not in before or _mtime(settings, f["path"]) > max(before[f["path"]], started - 2):
                        path = f["path"]
                        break
        if path is None:
            raise HTTPException(504, t("The subtitle did not arrive (site down?): try another one"))
        # Bazarr re-times every new subtitle on the voices (subsync, ~5-20 s): wait for it, so the player starts on the
        # synced file (a subtitle made for another release is often a few tenths of a second off).
        # Bazarr logs it as history action 5 for that file; it can finish before the file is even seen here.
        if forced != "True" and await _bazarr_autosync(clients, target["inst"]):
            bz_path = _to_bz(target, path)
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline:
                if _syncs(await _bazarr_history(clients, target), bz_path) > syncs_before.get(bz_path, 0):
                    break
                await asyncio.sleep(1.5)
        cache.invalidate(lambda k: isinstance(k, tuple) and k[:1] == ("bazarr-search",))
        known = next((s for s in _subtitle_streams(item) if s.get("Path") == path), None)
        stream = await _jellyfin_reads(clients, user, item_id, path, created=known is None)
        if stream is None and known is not None:
            stream = known       # same file rewritten: Jellyfin reads its content at each request anyway
        if stream is None:
            return {"ok": True, "pending": True,
                    "message": t("Downloaded; Jellyfin will add it within a minute (restart the video to see it)")}
        return _stream_out(stream)

    if kind == "jf" and rest:
        known = {s.get("Path") for s in _subtitle_streams(item) if s.get("IsExternal")}
        try:
            await clients.jf(user.token, "POST", f"/Items/{item_id}/RemoteSearch/Subtitles/{rest}")
        except Upstream as exc:
            if exc.status in (401, 403):
                raise _forbidden() from exc
            raise HTTPException(502, t("The download failed, try another one")) from exc
        # Jellyfin answers before the file is written and scanned (and also when it failed: it only logs it).
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            await asyncio.sleep(1)
            new = [s for s in _subtitle_streams(await _item(clients, user, item_id))
                   if s.get("IsExternal") and s.get("Path") not in known]
            if new:
                return _stream_out(new[-1])
        # The usual cause: the free account's 20 downloads a day are used up (Bazarr shares it). Say it until 01:00 UTC.
        _os_blocked_until = (time.time() // 86400 + 1) * 86400 + 3600
        raise HTTPException(504, t("OpenSubtitles sent nothing: the limit of 20 downloads a day is probably reached. Try again tomorrow"))
    raise HTTPException(400, t("Unknown subtitle"))


async def _bazarr_file(clients: Clients, user: User, item_id: str, index: int) -> tuple[dict, dict, dict]:
    item = await _item(clients, user, item_id)
    stream = next((s for s in _subtitle_streams(item) if s.get("Index") == index), None)
    if stream is None:
        raise HTTPException(404, t("Subtitle not found"))
    target = await _bazarr_target(clients, item)
    f = next((f for f in await _bazarr_files(clients, target) if f["path"] == stream.get("Path")), None) if target else None
    return stream, target or {}, f or {}


async def sync(clients: Clients, settings: Settings, user: User, item_id: str, index: int) -> dict:
    """Re-times a subtitle on the sound (Bazarr + ffsubsync, ~1 min for a film)."""
    if not user.can_subtitles:
        raise _forbidden()
    stream, target, f = await _bazarr_file(clients, user, item_id, index)
    if not f:
        raise HTTPException(400, t("This subtitle is not managed by Bazarr (inside the video, or from elsewhere)"))
    before = _mtime(settings, f["path"])
    try:
        await clients.bazarr("PATCH", "/subtitles", inst=target["inst"], params={
            "action": "sync", "language": f.get("code2") or settings.language,   # Bazarr gave no code: the instance's language
            "path": f["bz_path"], "type": target["type"],
            "id": target["id"], "hi": str(bool(f.get("hi"))), "forced": str(bool(f.get("forced")))})
    except Upstream as exc:
        raise HTTPException(502, t("Bazarr could not start the re-timing")) from exc
    deadline = time.monotonic() + 240
    while time.monotonic() < deadline:
        await asyncio.sleep(2)
        if _mtime(settings, f["path"]) > before:
            await asyncio.sleep(1)       # let the write finish
            return {"ok": True, "index": stream["Index"]}
    raise HTTPException(504, t("The re-timing takes too long; it goes on in the background, restart the video later"))


async def delete(clients: Clients, user: User, item_id: str, index: int) -> dict:
    stream, target, f = await _bazarr_file(clients, user, item_id, index)
    if not stream.get("IsExternal"):
        raise HTTPException(400, t("This subtitle is inside the video file: it cannot be deleted on its own"))
    try:
        if f:      # Bazarr's file (next to the video, owned by root): Bazarr deletes it and forgets it
            params = {"language": f.get("code2") or "", "forced": str(bool(f.get("forced"))), "hi": str(bool(f.get("hi"))),
                      "path": f["bz_path"]}
            if target["type"] == "movie":
                await clients.bazarr("DELETE", "/movies/subtitles", inst=target["inst"], params={"radarrid": target["id"], **params})
            else:
                await clients.bazarr("DELETE", "/episodes/subtitles", inst=target["inst"],
                                     params={"seriesid": target["series"], "episodeid": target["id"], **params})
            cache.invalidate(lambda k: isinstance(k, tuple) and k[:1] == ("bazarr-search",))
            await clients.jf(user.token, "POST", f"/Items/{item_id}/Refresh", params=_REFRESH_FILES)
        else:
            await clients.jf(user.token, "DELETE", f"/Videos/{item_id}/Subtitles/{index}")
    except Upstream as exc:
        if exc.status in (401, 403):
            raise HTTPException(403, t("Administrators only")) from exc
        raise HTTPException(409, t("This file cannot be deleted from here (it belongs to Radarr / Sonarr)")) from exc
    return {"ok": True}
