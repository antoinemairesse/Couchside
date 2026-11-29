"""Soirées film: watch the same film together, in sync (Teleparty style), friends invited by a link.

- The host (a Couchside profile) creates a party for one Jellyfin item; the API keeps the host's Jellyfin token
  server-side and never hands it out.
- Friends open the link, give a nickname, and get a member token. Their video comes through the API
  (/api/party/<code>/jf/...), which only lets through this item's video, subtitles, trickplay and images, strips the
  token from Jellyfin's playlists and adds the host's credentials itself. Everyone shares one conversion (they are at
  the same spot anyway), so a party costs the server about as much as one viewer.
- A WebSocket per member carries play / pause / seek (anyone can) and emoji reactions; clients follow the shared
  clock and correct their drift.
Parties live in memory: they end with the evening (12 h), after 3 h with nobody connected, when the host ends them,
or when the API restarts.

Security (only the admin can host, see main.py):
- the code is the only secret of the link: 10 characters out of 32 = 50 bits, and an address that tries more than
  20 wrong codes in 10 minutes is refused for a while, so it cannot be guessed;
- a guest only ever gets this item's HLS stream (the party's own conversion: its DeviceId and PlaySessionId), its
  subtitles, trickplay and pictures; never the original file, another title, or the host's token;
- each guest has a random member token (144 bits) and the socket throttles what one guest can send.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import secrets
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx
from fastapi import HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import Response, StreamingResponse

from . import library, users
from .clients import CLIENT_HEADER, Clients, Upstream
from .config import Settings
from .users import User

log = logging.getLogger("couchside.party")
TTL = 12 * 3600
IDLE = 3 * 3600
MAX_MEMBERS = 20
CODE_LEN = 10
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
FAIL_WINDOW, FAIL_MAX = 600, 20          # wrong codes per address before it is refused for a while
MSG_WINDOW, MSG_MAX = 5.0, 12            # socket messages per guest
REACTIONS = {"😂", "😮", "❤️", "👏", "😱", "🔥", "😴", "🍿"}
PROFILE = {
    "MaxStreamingBitrate": 8_000_000,     # each friend pulls their own copy from the house: keep the upload sane
    "DirectPlayProfiles": [],
    "TranscodingProfiles": [{"Container": "ts", "Type": "Video", "VideoCodec": "h264", "AudioCodec": "aac,mp3", "Protocol": "hls",
                             "Context": "Streaming", "MaxAudioChannels": "2", "MinSegments": 1, "BreakOnNonKeyFrames": True}],
    # 1080p at most (web player: same): a 4K film became 4K H.264 at 8 Mb/s, heavier to convert and no sharper.
    "CodecProfiles": [{"Type": "Video", "Codec": "h264", "Conditions": [
        {"Condition": "LessThanEqual", "Property": "Width", "Value": "1920", "IsRequired": False},
        {"Condition": "LessThanEqual", "Property": "Height", "Value": "1080", "IsRequired": False}]}],
    "ContainerProfiles": [], "ResponseProfiles": [],
    # Text subtitles inside the stream: they keep to the picture's timestamps (web player, TV: same).
    "SubtitleProfiles": [{"Format": "vtt", "Method": "Hls"}, {"Format": "vtt", "Method": "External"}],
}


@dataclass
class Member:
    token: str
    name: str
    joined: float
    host: bool = False
    sockets: set = field(default_factory=set)
    last_seen: float = 0.0
    sent: list = field(default_factory=list)     # times of the last socket messages (throttle)


@dataclass
class Party:
    code: str
    host_id: str
    host_name: str
    host_token: str
    item_id: str
    image_ids: set                  # items whose pictures the guests may load (the film / episode, its series)
    key: str | None
    info: dict                      # public description (title, episode, runtime, subtitles, trickplay…)
    stream_path: str                # Jellyfin master playlist path+query (without the token)
    play_session: str | None
    created: float
    last_active: float
    playing: bool = False
    position: float = 0.0           # seconds, at `updated`
    updated: float = 0.0
    last_by: str | None = None
    members: dict[str, Member] = field(default_factory=dict)
    lang: str = "en"                # the host's language: what the guests read

    def now_position(self, now: float | None = None) -> float:
        now = now or time.time()
        return self.position + (now - self.updated if self.playing else 0.0)

    def state(self) -> dict:
        now = time.time()
        return {"playing": self.playing, "position": round(self.now_position(now), 3), "serverNow": now, "by": self.last_by,
                "members": [{"name": m.name, "host": m.host, "online": bool(m.sockets)} for m in self.members.values()]}


PARTIES: dict[str, Party] = {}


def _cleanup() -> None:
    now = time.time()
    for code, p in list(PARTIES.items()):
        online = any(m.sockets for m in p.members.values())
        if now - p.created > TTL or (not online and now - p.last_active > IDLE):
            PARTIES.pop(code, None)


FAILS: dict[str, list[float]] = {}


def client_ip(peer: str | None, headers) -> str:
    """The caller's address. Behind a reverse proxy, uvicorn already puts X-Forwarded-For there (--proxy-headers;
    FORWARDED_ALLOW_IPS says which proxies are trusted)."""
    return peer or "?"


def _recent_fails(ip: str, now: float) -> list[float]:
    return [t for t in FAILS.get(ip, ()) if now - t < FAIL_WINDOW]


def get(code: str, ip: str | None = None) -> Party:
    _cleanup()
    now = time.time()
    if ip and len(_recent_fails(ip, now)) >= FAIL_MAX:
        raise HTTPException(429, t("Too many tries: try again in a few minutes"))
    p = PARTIES.get(code.upper()) if re.fullmatch(r"[A-Za-z0-9]{6,16}", code or "") else None
    if not p:
        if ip:
            FAILS[ip] = _recent_fails(ip, now) + [now]
            if len(FAILS) > 5000:   # forget old addresses
                for k in [k for k in FAILS if not _recent_fails(k, now)]:
                    FAILS.pop(k, None)
        raise HTTPException(404, t("This party is over or the link is wrong"))
    return p


def member(p: Party, token: str | None) -> Member:
    m = p.members.get(token or "")
    if not m:
        raise HTTPException(403, t("Join the party first"))
    m.last_seen = time.time()
    return m


# ---------- creation ----------

def _lang2(code: str | None) -> str | None:
    if not code:
        return None
    c = code.lower()
    return {"fre": "fr", "fra": "fr", "eng": "en", "jpn": "ja", "spa": "es", "ger": "de", "deu": "de", "ita": "it"}.get(c, c[:2])


async def create(clients: Clients, settings: Settings, user: User, body: dict) -> dict:
    item_id = body.get("itemId") or ""
    if not re.fullmatch(r"[0-9a-f]{32}", item_id):
        raise HTTPException(400, t("Unknown item"))
    try:   # the host must be able to watch it (Jellyfin applies their library access)
        item = await clients.jf_get(user.token, f"/Items/{item_id}", userId=user.id, fields="Overview,Trickplay")
    except Upstream as exc:
        raise HTTPException(404, t("Title not found")) from exc
    code = "".join(secrets.choice(ALPHABET) for _ in range(CODE_LEN))
    device = f"couchside-party-{code.lower()}"
    header = f'MediaBrowser Client="Couchside Party", DeviceId="{device}", Token="{user.token}"'   # see CLIENT_HEADER
    probe = await clients._send("jellyfin", "POST", f"{settings.jellyfin_url}/Items/{item_id}/PlaybackInfo",
                                headers={"Authorization": header},
                                json={"UserId": user.id, "DeviceProfile": PROFILE, "EnableDirectPlay": False})
    src = (probe.get("MediaSources") or [{}])[0]
    streams = src.get("MediaStreams") or []
    want = _lang2(body.get("audio"))
    audios = [s for s in streams if s.get("Type") == "Audio"]
    audio = next((s for s in audios if _lang2(s.get("Language")) == want and s.get("IsDefault")), None) or \
        next((s for s in audios if _lang2(s.get("Language")) == want), None)
    audio_index = audio["Index"] if audio else src.get("DefaultAudioStreamIndex")
    # A text subtitle "chosen" for the stream: only then does Jellyfin put the subtitle tracks inside it (all of them;
    # each guest shows one or none). Never a picture subtitle: that one would be burned into the video.
    carrier = next((s["Index"] for s in streams if s.get("Type") == "Subtitle" and s.get("IsTextSubtitleStream")), -1)
    pi = await clients._send("jellyfin", "POST", f"{settings.jellyfin_url}/Items/{item_id}/PlaybackInfo",
                             headers={"Authorization": header},
                             # MediaSourceId: without it Jellyfin ignores the track indexes and takes the host's remembered ones
                             # (a picture subtitle would then be burned in for every guest).
                             json={"UserId": user.id, "DeviceProfile": PROFILE, "MaxStreamingBitrate": PROFILE["MaxStreamingBitrate"],
                                   "MediaSourceId": src.get("Id") or item_id,
                                   "AudioStreamIndex": audio_index, "SubtitleStreamIndex": carrier, "EnableDirectPlay": False,
                                   "EnableDirectStream": False, "EnableTranscoding": True, "AllowVideoStreamCopy": True,
                                   "AllowAudioStreamCopy": True, "AutoOpenLiveStream": True})
    src = (pi.get("MediaSources") or [{}])[0]
    url = src.get("TranscodingUrl")
    if not url:
        raise HTTPException(502, t("The server cannot prepare this video"))
    subs = []
    for s in src.get("MediaStreams") or []:
        external = s.get("DeliveryMethod") == "External" and s.get("DeliveryUrl")
        if s.get("Type") == "Subtitle" and (external or s.get("DeliveryMethod") == "Hls"):
            subs.append({"index": s["Index"], "lang": _lang2(s.get("Language")), "title": s.get("Title"),
                         "language": s.get("Language"), "forced": bool(s.get("IsForced")),
                         "url": _strip(s["DeliveryUrl"]) if external else None})
    trick = None
    tp = (item.get("Trickplay") or {}).get(src.get("Id")) or next(iter((item.get("Trickplay") or {}).values()), None)
    if tp:
        trick = min(tp.values(), key=lambda t: abs(t.get("Width", 0) - 320))
    segments = []
    try:
        seg = await clients.jf_get(user.token, f"/MediaSegments/{item_id}", includeSegmentTypes=["Intro", "Recap", "Outro"])
        segments = [{"type": s.get("Type"), "start": s.get("StartTicks", 0) / 1e7, "end": s.get("EndTicks", 0) / 1e7}
                    for s in seg.get("Items", [])]
    except Upstream:
        pass
    is_ep = item.get("Type") == "Episode"
    image = library.jf_image(item, "Backdrop") or library.jf_image(item, "Primary", 360)
    info = {
        "title": item.get("SeriesName") if is_ep else item.get("Name"),
        "episode": t("S{s}:E{e} “{name}”", s=item.get('ParentIndexNumber'), e=item.get('IndexNumber'), name=item.get('Name')) if is_ep else None,
        "year": item.get("ProductionYear"), "overview": item.get("Overview"),
        "runtime": (item.get("RunTimeTicks") or 0) / 1e7, "image": image, "sourceId": src.get("Id"),
        "subtitles": subs, "trickplay": trick, "segments": segments, "host": user.name,
        # The player's rule: subtitles when asked, or (VF profiles) only when the film has no audio in their language.
        "defaultSubtitle": _lang2(body.get("subtitles")) if body.get("subtitles")
        and (body.get("subtitlesOnlyIfMissing") is False or audio is None) else None,
    }
    now = time.time()
    image_ids = {item_id} | {i for i in (item.get("SeriesId"), item.get("ParentBackdropItemId"), item.get("SeasonId")) if i}
    p = Party(code, user.id, user.name, user.token, item_id, image_ids, body.get("key"), info, _strip(url), pi.get("PlaySessionId"),
              now, now, playing=False, position=float(body.get("position") or 0), updated=now, lang=users.ui_lang(user))
    host = Member(secrets.token_urlsafe(18), user.name[:1].upper() + user.name[1:], now, host=True, last_seen=now)
    p.members[host.token] = host
    _cleanup()
    PARTIES[code] = p
    return {"code": code, "member": host.token}


def _strip(url: str) -> str:
    """Jellyfin URL without its token (the proxy adds the host's credentials itself)."""
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k.lower() not in ("api_key", "apikey")]
    return parts.path + ("?" + urlencode(query) if query else "")


def public(p: Party) -> dict:
    return {"code": p.code, **p.info, "state": p.state(), "streamUrl": f"/api/party/{p.code}/jf{p.stream_path}"}


def join(p: Party, name: str) -> dict:
    name = re.sub(r"[\x00-\x1f<>]", "", (name or "").strip())[:24]
    if not name:
        raise HTTPException(400, t("Pick a nickname"))
    if len(p.members) >= MAX_MEMBERS:
        raise HTTPException(403, t("The party is full"))
    taken = {m.name.lower() for m in p.members.values()}
    base, n = name, 2
    while name.lower() in taken:
        name = f"{base} {n}"
        n += 1
    m = Member(secrets.token_urlsafe(18), name, time.time(), last_seen=time.time())
    p.members[m.token] = m
    p.last_active = time.time()
    return {"member": m.token, "name": m.name}


async def end(clients: Clients, settings: Settings, p: Party, user: User) -> None:
    if user.id != p.host_id:
        raise HTTPException(403, t("Only the host can end the party"))
    await _broadcast(p, {"type": "ended"})
    PARTIES.pop(p.code, None)
    try:   # stop the shared conversion
        await clients.jf(p.host_token, "DELETE", "/Videos/ActiveEncodings",
                         params={"deviceId": f"couchside-party-{p.code.lower()}", "playSessionId": p.play_session})
    except Upstream:
        pass


# ---------- media proxy (this item only) ----------

def _undash(text: str) -> str:
    # Jellyfin writes ids with or without dashes ("d593beed-0672-…" in its own playlists).
    return re.sub(r"([0-9a-f]{8})-([0-9a-f]{4})-([0-9a-f]{4})-([0-9a-f]{4})-([0-9a-f]{12})", r"\1\2\3\4\5", text.lower())


def _allowed(p: Party, path: str, query: list[tuple[str, str]]) -> bool:
    """Only what the party's player needs: its own HLS conversion, subtitles, trickplay and pictures."""
    low = _undash(path)
    m = re.match(r"^/items/([0-9a-f]{32})/images/[a-z]+(/\d+)?$", low)
    if m:
        return m.group(1) in p.image_ids
    base = f"/videos/{p.item_id}/"
    if not low.startswith(base):
        return False
    rest = low[len(base):]
    source = _undash(p.info.get("sourceId") or p.item_id)
    if re.fullmatch(rf"({source}|{p.item_id})/subtitles/\d+/\d+/stream\.(vtt|srt)", rest):
        return True
    if re.fullmatch(rf"({source}|{p.item_id})/subtitles/\d+/(subtitles\.m3u8|stream\.vtt)", rest):
        return True                     # subtitles inside the stream: their playlist and pieces
    if re.fullmatch(r"trickplay/\d+/(\d+\.jpg|tiles\.m3u8)", rest):
        return True
    if rest == "master.m3u8":
        return True                     # its query is replaced by the party's own (see proxy)
    if re.fullmatch(r"(main\.m3u8|hls1/[a-z0-9]+/-?\d+\.(ts|mp4|m4s))", rest):
        return _same_stream(p, query)
    return False


SEGMENT_KEYS = {"runtimeticks", "actualsegmentlengthticks"}   # what Jellyfin adds to each segment's URL
FREE_KEYS = {"audiocodec"}                                    # Jellyfin rewrites it between master.m3u8 and main.m3u8


def _same_stream(p: Party, query: list[tuple[str, str]]) -> bool:
    """A guest's playlist / segment URL must be the party's own conversion, as Jellyfin wrote it: the same parameters
    with the same values (no other device or session, no heavier bitrate or size that would start another ffmpeg on
    the server's GPU), each once (Jellyfin reads the first of duplicates, this check would read the last)."""
    keys = [k.lower() for k, _ in query]
    if len(keys) != len(set(keys)):
        return False
    stored = {k.lower(): v for k, v in parse_qsl(p.stream_path.partition("?")[2], keep_blank_values=True)}
    given = {k.lower(): v for k, v in query}
    if not set(given) <= set(stored) | SEGMENT_KEYS:
        return False
    if any(given.get(k) != v for k, v in stored.items() if k not in FREE_KEYS):
        return False
    return all(given[k].isdigit() for k in SEGMENT_KEYS if k in given)


def _rewrite_playlist(text: str, token: str) -> str:
    """Remove Jellyfin's token from every URI of an HLS playlist and add the member's instead."""
    def fix(uri: str) -> str:
        if uri.startswith("http"):
            uri = urlsplit(uri)._replace(scheme="", netloc="").geturl()
        base, _, query = uri.partition("?")
        q = [(k, v) for k, v in parse_qsl(query, keep_blank_values=True) if k.lower() not in ("api_key", "apikey", "m")]
        q.append(("m", token))
        return base + "?" + urlencode(q)

    out = []
    for line in text.splitlines():
        if line and not line.startswith("#"):
            out.append(fix(line))
        else:
            out.append(re.sub(r'URI="([^"]+)"', lambda mm: f'URI="{fix(mm.group(1))}"', line))
    return "\n".join(out) + "\n"


async def proxy(clients: Clients, settings: Settings, p: Party, path: str, query: list[tuple[str, str]], token: str | None,
                range_header: str | None = None):
    path = "/" + path.lstrip("/")
    q = [(k, v) for k, v in query if k.lower() not in ("m", "api_key", "apikey")]
    if not _allowed(p, path, q):
        raise HTTPException(403, t("Not in the party"))
    if not re.match(r"^/items/[0-9a-f-]{32,36}/images/", path.lower()):   # pictures show on the invitation page
        member(p, token)
    if _undash(path).endswith("/master.m3u8"):   # always the party's conversion, whatever the guest asks
        path, _, stored = p.stream_path.partition("?")
        q = parse_qsl(stored, keep_blank_values=True)
    url = f"{settings.jellyfin_url}{path}" + ("?" + urlencode(q) if q else "")
    headers = {"Authorization": f'{CLIENT_HEADER}, Token="{p.host_token}"'}
    if range_header:
        headers["Range"] = range_header
    p.last_active = time.time()
    req = clients.http.build_request("GET", url, headers=headers, timeout=httpx.Timeout(60.0, connect=5.0))
    r = await clients.http.send(req, stream=True)
    ctype = r.headers.get("content-type", "application/octet-stream")
    if r.status_code >= 400:
        await r.aclose()
        raise HTTPException(r.status_code, t("Video unavailable"))
    if "mpegurl" in ctype.lower() or path.lower().endswith(".m3u8"):
        body = (await r.aread()).decode("utf-8", "replace")
        await r.aclose()
        return Response(_rewrite_playlist(body, token or ""), media_type="application/vnd.apple.mpegurl",
                        headers={"Cache-Control": "no-store"})

    async def body_iter():
        try:
            async for chunk in r.aiter_raw():
                yield chunk
        finally:
            await r.aclose()

    passthrough = {k: v for k, v in r.headers.items()
                   if k.lower() in ("content-length", "content-range", "accept-ranges", "cache-control", "last-modified", "etag")}
    return StreamingResponse(body_iter(), status_code=r.status_code, media_type=ctype, headers=passthrough)


# ---------- sync ----------

async def _broadcast(p: Party, msg: dict) -> None:
    data = json.dumps(msg, ensure_ascii=False)
    for m in list(p.members.values()):
        for ws in list(m.sockets):
            try:
                await ws.send_text(data)
            except Exception:  # noqa: BLE001 - a dead socket goes away on its own
                m.sockets.discard(ws)


async def socket(ws: WebSocket, code: str, token: str | None, ip: str | None = None) -> None:
    try:
        p = get(code, ip)
    except HTTPException:
        p = None
    m = p.members.get(token or "") if p else None
    await ws.accept()
    from .i18n import LANG
    LANG.set(p.lang if p else "en")      # what the guests read: the host's language
    if not p or not m:
        await ws.send_text(json.dumps({"type": "error", "message": t("Party not found")}))
        await ws.close()
        return
    first = not m.sockets
    m.sockets.add(ws)
    p.last_active = time.time()
    await ws.send_text(json.dumps({"type": "state", **p.state(), "you": m.name}))
    if first:
        await _broadcast(p, {"type": "event", "text": t("{name} joined the party", name=m.name), **p.state()})
    try:
        while True:
            msg = json.loads(await ws.receive_text())
            if not isinstance(msg, dict):
                continue
            kind = msg.get("type")
            now = time.time()
            p.last_active = now
            if kind != "ping":     # one guest cannot flood the others
                m.sent = [t for t in m.sent if now - t < MSG_WINDOW]
                if len(m.sent) >= MSG_MAX:
                    continue
                m.sent.append(now)
            if kind in ("play", "pause", "seek"):
                pos = msg.get("position")
                # A real position in the film (not 1e308 / Infinity: every player jumped and the admin page broke).
                if isinstance(pos, (int, float)) and not isinstance(pos, bool) and math.isfinite(pos) \
                        and 0 <= pos <= (p.info.get("runtime") or 6 * 3600) + 5:
                    p.position = float(pos)
                else:
                    p.position = p.now_position(now)
                p.playing = {"play": True, "pause": False}.get(kind, p.playing)
                p.updated = now
                p.last_by = m.name
                text = {"play": t("{name} pressed play", name=m.name), "pause": t("{name} paused", name=m.name),
                        "seek": t("{name} moved the playback", name=m.name)}[kind]
                await _broadcast(p, {"type": "state", **p.state(), "action": kind, "text": text})
            elif kind == "reaction" and msg.get("emoji") in REACTIONS:
                await _broadcast(p, {"type": "reaction", "emoji": msg["emoji"], "name": m.name, "serverNow": now})
            elif kind == "ping":
                await ws.send_text(json.dumps({"type": "pong", "serverNow": now, "t": msg.get("t")}))
    except (WebSocketDisconnect, RuntimeError, ValueError, KeyError, TypeError):
        pass
    finally:
        m.sockets.discard(ws)
        if not m.sockets and p.code in PARTIES:
            await _broadcast(p, {"type": "event", "text": t("{name} left", name=m.name), **p.state()})


def admin_list() -> list[dict]:
    _cleanup()
    return [{"code": p.code, "title": p.info.get("title"), "episode": p.info.get("episode"), "host": p.host_name,
             "image": p.info.get("image"), "playing": p.playing, "positionMs": int(p.now_position() * 1000),
             "runtimeMs": int((p.info.get("runtime") or 0) * 1000),
             "members": [{"name": m.name, "host": m.host, "online": bool(m.sockets)} for m in p.members.values()]}
            for p in PARTIES.values()]


async def keepalive() -> None:
    """Pings every 25 s so idle sockets survive proxies (some proxies close silent WebSockets after ~100 s)."""
    while True:
        await asyncio.sleep(25)
        for p in list(PARTIES.values()):
            await _broadcast(p, {"type": "tick", "serverNow": time.time()})
