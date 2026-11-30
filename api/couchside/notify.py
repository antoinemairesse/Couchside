"""Notifications: "X est prêt à regarder" (a request that arrived) and "Nouvel épisode de Y" (a series the person
watches). Kept per profile in the store (table news); the TV shows them as a banner, the web as a bell, and phones /
computers that allowed it get a real push notification (Web Push, VAPID keys in the data folder)."""
from __future__ import annotations

import asyncio
import base64
import datetime as dt
import json
import logging
import os
import time

from .i18n import t
from . import extras, features, library, requests, store
from fastapi import HTTPException

from .cache import cache
from .clients import Clients, Upstream
from .config import Settings
from .users import User

log = logging.getLogger("couchside.notify")
KEEP_DAYS = 30
_vapid: dict | None = None


# ---------- VAPID (web push identity of this server) ----------

def vapid(settings: Settings) -> dict:
    """{'private': pem path, 'public': base64url key for the browser}; created once in the data folder."""
    global _vapid
    if _vapid:
        return _vapid
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    path = os.path.join(settings.data_dir, "vapid.pem")
    if not os.path.exists(path):
        key = ec.generate_private_key(ec.SECP256R1())
        with open(path, "wb") as f:
            f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        os.chmod(path, 0o600)
    with open(path, "rb") as f:
        key = serialization.load_pem_private_key(f.read(), password=None)
    raw = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    _vapid = {"private": path, "public": base64.urlsafe_b64encode(raw).rstrip(b"=").decode()}
    return _vapid


# ---------- what is new for someone ----------

def _known(user: User, ref: str) -> bool:
    return bool(store.query("SELECT 1 FROM news WHERE user_id=? AND ref=?", (user.id, ref)))


def _add(user: User, ref: str, payload: dict) -> bool:
    """True when it is new (not known yet). Silent rows only remember that something was already announced."""
    if _known(user, ref):
        return False
    # OR IGNORE: two lookups at once (the app's and the push loop's) must not fail on the second insert.
    return store.execute_count("INSERT OR IGNORE INTO news(user_id, ref, created, payload, pushed) VALUES(?,?,?,?,?)",
                               (user.id, ref, time.time(), json.dumps(payload, ensure_ascii=False),
                                1 if payload.get("silent") else 0)) > 0


async def collect(clients: Clients, settings: Settings, user: User) -> list[dict]:
    """Look for news (at most every 5 minutes per person); returns the payloads that are new since last time."""
    async def compute() -> list[dict]:
        fresh: list[dict] = []
        first_time = not store.query("SELECT 1 FROM news WHERE user_id=? LIMIT 1", (user.id,))
        cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=14)
        # 1. Requests that arrived.
        try:
            for card in await requests.my_requests(clients, user, limit=30):
                req = card.get("request") or {}
                created = requests.parse_time(req.get("createdAt"))
                if req.get("status") == "available" and created and created >= cutoff - dt.timedelta(days=16):
                    p = {"kind": "ready", "title": t("Ready to watch"), "body": t("{title} is available", title=card.get('title')),
                         "key": card["key"], "image": card.get("backdrop") or card.get("poster"), "name": card.get("title")}
                    if _add(user, f"ready:{card['key']}", p):
                        fresh.append(p)
        except Upstream as exc:
            log.warning("news (requests) for %s: %s", user.name, exc)
        # 2. New episodes of series this person watches (added to the server in the last 14 days, not seen yet).
        try:
            idx = await library.index(clients, user)
            followed = set(await features.followed_series(clients, settings, user, idx))
            latest = await clients.jf_get(user.token, "/Items", userId=user.id, recursive="true", includeItemTypes="Episode",
                                          sortBy="DateCreated", sortOrder="Descending", limit=150, isPlayed="false",
                                          fields="DateCreated,ProviderIds", enableImageTypes="Primary,Thumb,Backdrop",
                                          enableUserData="true")
            # Only what comes after where the person got to (not specials, not an older season re-added).
            hist = await features.history_tmdb(clients, settings, user, idx)
            furthest = {t: max((sn, max(eps)) for sn, eps in h.episodes.items() if eps) for t, h in hist.items() if h.episodes}
            async def _from(entry: library.Entry) -> tuple[int, int]:
                """Where the person is in this series: its next episode to watch (anything before is not news)."""
                async def load() -> tuple[int, int]:
                    try:
                        nu = await features.next_up(clients, user, entry.pick(user.prefs.lang)[1]["Id"])
                    except Upstream:
                        return (0, 0)
                    return (nu.get("season") or 0, nu.get("episode") or 0) if nu and nu.get("resume") else (0, 0)
                return await cache.get(("news-from", user.id, entry.key), 900, load)

            # One notification per series however many episodes arrived together, after where the person got to.
            groups: dict[str, list[dict]] = {}
            for ep in latest.get("Items", []):
                created = ep.get("DateCreated") or ""
                entry = idx.by_jf.get(ep.get("SeriesId") or "")
                if not entry or not entry.tmdb or entry.tmdb not in followed or created[:10] < cutoff.date().isoformat():
                    continue
                if ep.get("SeriesId") != entry.pick(user.prefs.lang)[1]["Id"]:   # the copy this person watches only
                    continue
                s, e = ep.get("ParentIndexNumber"), ep.get("IndexNumber")
                # The next episode itself is news (when it arrives NextUp points at it), unless already started.
                if not s or e is None or (s, e) <= furthest.get(entry.tmdb, (0, 0)) or (s, e) < await _from(entry) \
                        or (ep.get("UserData") or {}).get("PlaybackPositionTicks"):
                    continue
                if not _known(user, f"ep:{entry.key}:{s}:{e}"):
                    groups.setdefault(entry.key, []).append(ep)
            for key, eps in groups.items():
                eps.sort(key=lambda x: (x.get("ParentIndexNumber") or 0, x.get("IndexNumber") or 0))
                first = eps[0]
                seasons = sorted({x.get("ParentIndexNumber") for x in eps})
                title, _ = library.localized(key, user, first.get("SeriesName"), None)
                if len(eps) == 1:
                    head, body = t("New episode"), t("{title} — S{s} E{e} “{name}”", title=title, s=seasons[0], e=first.get('IndexNumber'), name=first.get('Name'))
                elif len(seasons) == 1:
                    head, body = t("New episodes"), t("{title} — {n} new episodes (season {s})", title=title, n=len(eps), s=seasons[0])
                else:
                    head, body = t("New episodes"), t("{title} — {n} new episodes (seasons {s} to {e})", title=title, n=len(eps), s=seasons[0], e=seasons[-1])
                p = {"kind": "episode", "title": head, "body": body, "key": key, "season": seasons[0], "name": title,
                     "image": library.jf_image(first, "Primary", 360), "itemId": first["Id"]}
                for ep in eps:   # remember each episode, so it is never announced twice
                    _add(user, f"ep:{key}:{ep.get('ParentIndexNumber')}:{ep.get('IndexNumber')}", {"silent": True})
                if _add(user, f"eps:{key}:{first['Id']}:{eps[-1]['Id']}", p):
                    fresh.append(p)
        except Upstream as exc:
            log.warning("news (episodes) for %s: %s", user.name, exc)
        # 3. A new season of a series this person followed came out (from all their Jellyfin history, deleted series
        #    included) and is not on the server: suggest asking for it. Only seasons out for less than a month.
        try:
            idx = await library.index(clients, user)
            recent = (dt.date.today() - dt.timedelta(days=30)).isoformat()
            disliked = {k for k, (r, _) in store.feedback(user.id).items() if r == -1}
            hidden = extras.hidden_seasons(user.id)
            for card in await features.new_seasons(clients, settings, user, idx):
                n = card.get("season")
                if card.get("reason") != "next_aired" or (card.get("airDate") or "") < recent or card["key"] in disliked \
                        or extras.season_hidden(hidden, card):
                    continue
                p = {"kind": "season", "title": t("New season"), "body": t("{title} — season {n} is out, request it!", title=card.get('title'), n=n),
                     "key": card["key"], "season": n, "image": card.get("backdrop") or card.get("poster"), "name": card.get("title")}
                if _add(user, f"season:{card['key']}:{n}", p):
                    fresh.append(p)
        except Upstream as exc:
            log.warning("news (seasons) for %s: %s", user.name, exc)
        store.execute("DELETE FROM news WHERE user_id=? AND created < ?", (user.id, time.time() - KEEP_DAYS * 86400))
        if first_time:      # the first look only fills the list: no burst of old news, nothing marked new
            mark_seen(user)
            return []
        return fresh

    return await cache.get(("news", user.id), 300, compute)


def listing(user: User) -> dict:
    seen_rows = store.query("SELECT seen FROM news_seen WHERE user_id=?", (user.id,))
    seen = seen_rows[0][0] if seen_rows else 0.0
    rows = store.query("SELECT ref, created, payload FROM news WHERE user_id=? AND payload NOT LIKE '%\"silent\"%' "
                       "ORDER BY created DESC LIMIT 30", (user.id,))
    items = [{**json.loads(p), "ref": ref, "at": dt.datetime.fromtimestamp(c, dt.timezone.utc).isoformat(), "new": c > seen}
             for ref, c, p in rows]
    return {"items": items, "unseen": sum(1 for i in items if i["new"])}


def mark_seen(user: User) -> None:
    store.execute("INSERT OR REPLACE INTO news_seen(user_id, seen) VALUES(?,?)", (user.id, time.time()))


# ---------- web push ----------

# The browsers' push services: the server only ever posts to them (any https address made it post anywhere).
PUSH_HOSTS = ("fcm.googleapis.com", "updates.push.services.mozilla.com", "web.push.apple.com", ".notify.windows.com",
              ".push.apple.com")


def subscribe(user: User, sub: dict) -> None:
    from urllib.parse import urlsplit
    endpoint = sub.get("endpoint")
    host = urlsplit(str(endpoint or "")).hostname or ""
    keys = sub.get("keys") or {}
    if not str(endpoint or "").startswith("https://") or not any(host == h.lstrip(".") or host.endswith(h) for h in PUSH_HOSTS) \
            or not isinstance(keys.get("p256dh"), str) or not isinstance(keys.get("auth"), str):
        raise ValueError("abonnement invalide")
    store.execute("INSERT OR REPLACE INTO push_subs(endpoint, user_id, token, sub, created) VALUES(?,?,?,?,?)",
                  (endpoint, user.id, user.token, json.dumps(sub), time.time()))


def unsubscribe(endpoint: str, user_id: str | None = None) -> None:
    """user_id: only that profile's subscription (from the app); None: the push service said it is gone."""
    if user_id is None:
        store.execute("DELETE FROM push_subs WHERE endpoint=?", (endpoint,))
    else:
        store.execute("DELETE FROM push_subs WHERE endpoint=? AND user_id=?", (endpoint, user_id))


def _send(settings: Settings, sub: dict, payload: dict) -> bool:
    """False when the subscription is gone (browser uninstalled / permission removed)."""
    from pywebpush import WebPushException, webpush
    try:
        webpush(subscription_info=sub, data=json.dumps(payload, ensure_ascii=False), vapid_private_key=vapid(settings)["private"],
                vapid_claims={"sub": settings.api_public_url if settings.api_public_url.startswith("https://") else "mailto:admin@localhost"}, ttl=24 * 3600, timeout=10)
        return True
    except WebPushException as exc:
        status = getattr(exc.response, "status_code", None)
        log.warning("push failed (%s): %s", status, exc)
        return status not in (404, 410)
    except Exception as exc:  # noqa: BLE001 - network error, bad keys: this one only, try again next time
        log.warning("push failed: %s", exc)
        return True


async def push(settings: Settings, user_id: str, payload: dict) -> int:
    sent = 0
    for endpoint, sub in store.query("SELECT endpoint, sub FROM push_subs WHERE user_id=?", (user_id,)):
        ok = await asyncio.to_thread(_send, settings, json.loads(sub), payload)
        if ok:
            sent += 1
        else:
            unsubscribe(endpoint)
    return sent


async def loop(clients: Clients, settings: Settings) -> None:
    """Every 10 minutes, look for news for every profile that has a phone/computer subscribed, and push them."""
    from . import users
    await asyncio.sleep(60)
    while True:
        subs: dict[str, list[str]] = {}
        try:
            for user_id, token in store.query("SELECT user_id, token FROM push_subs"):
                subs.setdefault(user_id, []).append(token)
        except Exception:  # noqa: BLE001
            log.exception("notification loop")
        for user_id, tokens in subs.items():
            try:      # one profile's trouble must not skip the others
                user = None
                for token in dict.fromkeys(tokens):          # a device's token may have been revoked: the next one
                    try:
                        user = await users.resolve(clients, settings, token)
                        break
                    except HTTPException as exc:
                        if exc.status_code == 401:     # revoked (logged out): its subscriptions go
                            store.execute("DELETE FROM push_subs WHERE token=?", (token,))
                if user is None:
                    continue
                await collect(clients, settings, user)
                # Everything not pushed yet (also what the app's own check found first), from the last 2 days.
                rows = store.query("SELECT ref, payload FROM news WHERE user_id=? AND pushed=0 AND created > ?",
                                   (user.id, time.time() - 2 * 86400))
                for ref, raw in rows:
                    p = json.loads(raw)
                    img = p.get("image")
                    if img and img.startswith("/"):        # Jellyfin path → public address (the phone is not on the LAN)
                        img = settings.jellyfin_public_url + img
                    await push(settings, user.id, {**p, "imageUrl": img,
                                                   "url": f"/#/title/{p['key']}" + (f"?s={p['season']}" if p.get("season") else "")})
                    store.execute("UPDATE news SET pushed=1 WHERE user_id=? AND ref=?", (user.id, ref))
            except Exception:  # noqa: BLE001
                log.exception("notification loop (%s)", user_id)
        await asyncio.sleep(600)
