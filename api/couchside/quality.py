"""Picture, sound and file of what is on the server, as short French texts for the title pages and the episode lists.

The clients (web and TV) only display these texts: a wording change here needs no new TV version.
"""
from __future__ import annotations

import os
import re
from collections import Counter

from .i18n import LANG, t, tn
from .cache import cache
from .clients import Clients
from .users import User

FIELDS = "MediaStreams,MediaSources,Path"
NB, WJ = "\u00a0", "\u2060"      # never cut "10 bits" or "H.264" at the end of a line (the TV did)
VIDEO = {"hevc": "HEVC", "h264": f"H.{WJ}264", "av1": "AV1", "vp9": "VP9", "mpeg2video": "MPEG-2", "mpeg4": "MPEG-4", "vc1": "VC-1"}
AUDIO = {"aac": "AAC", "eac3": "Dolby Digital+", "ac3": "Dolby Digital", "truehd": "Dolby TrueHD", "dts": "DTS", "flac": "FLAC",
         "opus": "Opus", "mp3": "MP3", "vorbis": "Vorbis", "alac": "ALAC"}
CHANNELS = {1: "mono", 2: "stereo", 6: "5.1", 7: "6.1", 8: "7.1"}
LANGS = {"fre": "French", "fra": "French", "eng": "English", "jpn": "Japanese", "spa": "Spanish", "ger": "German",
         "deu": "German", "ita": "Italian", "por": "Portuguese", "kor": "Korean", "chi": "Chinese", "zho": "Chinese",
         "rus": "Russian", "ara": "Arabic", "hin": "Hindi", "dut": "Dutch", "nld": "Dutch", "swe": "Swedish",
         "nor": "Norwegian", "dan": "Danish", "fin": "Finnish", "pol": "Polish", "tur": "Turkish", "tha": "Thai",
         "cze": "Czech", "ces": "Czech", "hun": "Hungarian", "heb": "Hebrew", "gre": "Greek", "ell": "Greek",
         "ukr": "Ukrainian", "per": "Persian", "fas": "Persian", "tam": "Tamil", "tel": "Telugu", "isl": "Icelandic", "ice": "Icelandic"}
SOURCES = (("Remux", r"remux"), ("WEB-DL", r"web-?dl"), ("WEBRip", r"web-?rip"), ("Blu-ray", r"blu-?ray|bd-?rip|br-?rip|\bbd\b"),
           ("HDTV", r"hdtv"), ("DVD", r"dvd"), ("WEB", r"\bweb\b"))


def _num(v: float, digits: int = 1) -> str:
    s = f"{v:.{digits}f}".rstrip("0").rstrip(".") if digits else f"{v:.0f}"
    return s.replace(".", ",") if LANG.get() == "fr" else s


def size_text(n: int | None) -> str | None:
    if not n:
        return None
    return f"{_num(n / 1e9)}{NB}{t('GB')}" if n >= 1e9 else f"{n / 1e6:.0f}{NB}{t('MB')}"


def _stream(item: dict, kind: str) -> dict | None:
    return next((s for s in item.get("MediaStreams") or [] if s.get("Type") == kind), None)


def resolution(v: dict) -> str:
    """By width as much as height: a 1920×800 film is 1080p, a 1440×1080 one too."""
    w, h = v.get("Width") or 0, v.get("Height") or 0
    if w >= 3200 or h >= 1700:
        return "4K"
    if w >= 2400 or h >= 1300:
        return "1440p"
    if w >= 1800 or h >= 1000:
        return "1080p"
    if w >= 1200 or h >= 700:
        return "720p"
    return f"{h}p" if h else "SD"


def hdr(v: dict) -> str | None:
    t = (v.get("VideoRangeType") or "").upper()
    if t.startswith("DOVI"):
        return "Dolby Vision"
    return {"HDR10": "HDR10", "HDR10PLUS": "HDR10+", "HLG": "HLG"}.get(t) or ("HDR" if v.get("VideoRange") == "HDR" else None)


def codec(v: dict) -> str:
    name = VIDEO.get((v.get("Codec") or "").lower(), (v.get("Codec") or "?").upper())
    return f"{name}{NB}10{NB}bits" if v.get("BitDepth") == 10 else name


def _audio(s: dict) -> str:
    profile = s.get("Profile") or ""
    name = AUDIO.get((s.get("Codec") or "").lower(), (s.get("Codec") or "?").upper())
    if name == "DTS" and profile not in ("", "DTS"):
        name = profile
    if "Atmos" in profile:
        name += " Atmos"
    ch = CHANNELS.get(s.get("Channels") or 0) or (t("{n} channels", n=s["Channels"]) if s.get("Channels") else "")
    lang = LANGS.get((s.get("Language") or "").lower())
    return " ".join(x for x in (t(lang) if lang else None, name, t(ch) if ch else None) if x)


def audio_text(item: dict) -> str | None:
    names = list(dict.fromkeys(_audio(s) for s in item.get("MediaStreams") or [] if s.get("Type") == "Audio"))
    more = len(names) - 4
    return ", ".join(names[:4] + ([tn(more, "+ {n} other", "+ {n} others")] if more > 0 else [])) or None


def source_of(item: dict) -> str | None:
    name = os.path.basename(item.get("Path") or "").lower()
    return next((label for label, rx in SOURCES if re.search(rx, name)), None)


def badge(v: dict) -> str:
    return resolution(v) + (" HDR" if hdr(v) else "")


def _media(item: dict) -> dict:
    return (item.get("MediaSources") or [{}])[0]


def video_text(v: dict, exact: bool = True) -> str:
    size = f" ({v['Width']}×{v['Height']})" if exact and v.get("Width") and v.get("Height") else ""
    return " · ".join(x for x in (resolution(v) + size, codec(v), hdr(v)) if x)


def episode(item: dict) -> str | None:
    """One short line for an episode: "1080p · HEVC 10 bits · 260 Mo"."""
    v = _stream(item, "Video")
    return " · ".join(x for x in (video_text(v, False), size_text(_media(item).get("Size"))) if x) if v else None


def film(item: dict) -> dict | None:
    v = _stream(item, "Video")
    if not v:
        return None
    m = _media(item)
    rate = m.get("Bitrate") or v.get("BitRate")
    container = (m.get("Container") or "").split(",")[0].upper()
    return {"badge": badge(v), "video": video_text(v), "audio": audio_text(item),
            "file": " · ".join(x for x in (source_of(item), container, size_text(m.get("Size")),
                                           f"{_num(rate / 1e6)}{NB}Mb/s" if rate else None) if x) or None}


def _top(counts: Counter, unit: str, limit: int = 3) -> str | None:
    """One value: itself. Several: each with how many episodes, the most common first."""
    if not counts:
        return None
    if len(counts) == 1:
        return next(iter(counts))
    rows = counts.most_common(limit)
    rest = sum(counts.values()) - sum(n for _, n in rows)
    return ", ".join(f"{k} ({n}{NB}{unit})" for k, n in rows) + (", " + t("others ({n})", n=f"{rest}{NB}{unit}") if rest else "")


def series(items: list[dict]) -> dict | None:
    items = [i for i in items if i.get("LocationType") != "Virtual" and _stream(i, "Video")]
    if not items:
        return None
    vids = [_stream(i, "Video") for i in items]
    badges = Counter(badge(v) for v in vids)
    total = sum(_media(i).get("Size") or 0 for i in items)
    sources = Counter(x for x in (source_of(i) for i in items) if x)
    return {"badge": badges.most_common(1)[0][0],
            "video": _top(Counter(video_text(v, False) for v in vids), t("ep.")),
            "audio": _top(Counter(a for a in (audio_text(i) for i in items) if a), t("ep."), 2),
            "file": " · ".join(x for x in (" / ".join(k for k, _ in sources.most_common(2)) or None,
                                           tn(len(items), "{n} episode", "{n} episodes"),
                                           t("{size} in all", size=size_text(total)) if total else None) if x)}


async def versions(clients: Clients, user: User, entry) -> list[dict]:
    """Every version this person can see (VF, VO), the one that plays first."""
    played, _ = entry.pick(user.prefs.lang)
    out = []
    for lang, item in sorted(entry.versions.items(), key=lambda kv: kv[0] != played):
        async def load(item_id: str = item["Id"]) -> dict | None:
            if entry.media_type == "movie":
                data = await clients.jf_get(user.token, "/Items", userId=user.id, ids=item_id, fields=FIELDS)
                return film((data.get("Items") or [{}])[0])
            data = await clients.jf_get(user.token, f"/Shows/{item_id}/Episodes", userId=user.id, isMissing="false", fields=FIELDS)
            return series(data.get("Items") or [])
        q = await cache.get(("quality", user.id, item["Id"], LANG.get()), 300, load)
        if q:
            out.append({"lang": lang, "current": lang == played, **q})
    return out
