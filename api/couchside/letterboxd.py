"""Letterboxd, for the profiles that link an account: the films logged, rated, liked and put on
the watchlist there. They give Films a « Letterboxd » filter (« 5 étoiles », « Ma watchlist »…), "Ta note Letterboxd" on a
title page, two home rows, and the recommendations stop suggesting films already seen there.

Letterboxd's API is private (granted on request) and its terms forbid scraping, so the data is only what Letterboxd hands
its members:
- the export (letterboxd.com → Settings → Data → Export): every film, but titles without TMDB ids. They are matched here
  once by name and year: the server's films, then the search catalog, then a TMDB search (through Seerr);
- the profile's public RSS feed: the latest 100 diary entries, with TMDB ids, read every 6 hours.
"""
from __future__ import annotations

import asyncio
import csv
import html
import io
import logging
import re
import time
import zipfile
from dataclasses import dataclass

import httpx
from fastapi import HTTPException

from .i18n import t
from . import catalog, library, store, tmdb
from .cache import cache
from .clients import Clients, Upstream
from .users import User

log = logging.getLogger("couchside.letterboxd")

FEED = "https://letterboxd.com/{}/rss/"
UA = "Mozilla/5.0 (compatible; Couchside/0.1)"
SYNC_EVERY = 6 * 3600
MAX_ZIP = 30 * 1024 * 1024          # a big export is ~2 MB
MAX_CSV = 40 * 1024 * 1024          # once unzipped (against zip bombs)
USERNAME = r"^[A-Za-z0-9_]{2,40}$"  # Letterboxd usernames: letters, digits and underscores

# Films filters (web and TV: same values and words).
FILTERS = {
    "5": "5 stars", "4.5": "4.5 stars and up", "4": "4 stars and up", "liked": "Liked ♥",
    "watched": "Already seen", "unwatched": "Not seen yet", "watchlist": "My watchlist",
}

_users: set[str] = set()                                     # lowercase Jellyfin names allowed to use it
_films: dict[str, dict[int, "Film"]] = {}                    # user id -> tmdb id -> film (read from the store)
_jobs: dict[str, dict] = {}                                  # user id -> import progress
_tasks: set[asyncio.Task] = set()


@dataclass
class Film:
    tmdb: int
    name: str
    year: int | None
    rating: float | None = None     # 0.5 to 5 stars
    liked: bool = False
    watched: bool = False
    watchlist: bool = False
    date: str | None = None         # last watched (diary) or rated, "YYYY-MM-DD"


def allowed(user: User) -> bool:
    return True


def require(user: User) -> None:
    if not allowed(user):
        raise HTTPException(403, t("Letterboxd is not turned on for this profile"))


def films(user: User) -> dict[int, Film]:
    """This profile's Letterboxd films (empty when it does not use Letterboxd)."""
    if not allowed(user):
        return {}
    got = _films.get(user.id)
    if got is None:
        rows = store.query("SELECT tmdb, name, year, rating, liked, watched, watchlist, date FROM lb_films WHERE user_id=?",
                           (user.id,))
        got = _films[user.id] = {r[0]: Film(r[0], r[1] or "", r[2], r[3], bool(r[4]), bool(r[5]), bool(r[6]), r[7])
                                 for r in rows}
    return got


def keep(film: Film | None, what: str) -> bool:
    """Does a film pass the Films filter [what] (FILTERS)?"""
    if what == "unwatched":
        return not (film and film.watched)
    if film is None:
        return False
    if what in ("5", "4.5", "4"):
        return (film.rating or 0) >= float(what)
    return {"liked": film.liked, "watched": film.watched, "watchlist": film.watchlist}.get(what, False)


def info(film: Film | None) -> dict | None:
    """"Ta note Letterboxd" on a title page."""
    if film is None:
        return None
    return {"rating": film.rating, "liked": film.liked, "watched": film.watched, "watchlist": film.watchlist,
            "date": film.date}


def status(user: User) -> dict:
    require(user)
    row = store.query("SELECT username, imported_at, synced_at, unmatched FROM lb_account WHERE user_id=?", (user.id,))
    username, imported, synced, unmatched = row[0] if row else (None, None, None, None)
    fs = films(user).values()
    job = _jobs.get(user.id) or {}
    return {
        "username": username, "importedAt": imported, "syncedAt": synced,
        "counts": {"films": len(fs), "watched": sum(f.watched for f in fs), "rated": sum(f.rating is not None for f in fs),
                   "fiveStars": sum((f.rating or 0) >= 5 for f in fs), "liked": sum(f.liked for f in fs),
                   "watchlist": sum(f.watchlist for f in fs)},
        "unmatched": [u for u in (unmatched or "").split("\n") if u][:200],
        "running": bool(job.get("running")), "progress": [job.get("done", 0), job.get("total", 0)],
        "error": job.get("error"), "filters": FILTERS,
    }


def _changed(user_id: str) -> None:
    _films.pop(user_id, None)
    cache.expire(lambda k: isinstance(k, tuple) and k[:2] in (("reco", user_id), ("new-seasons", user_id)))


# ---------- the export ZIP ----------

def _csv(z: zipfile.ZipFile, name: str) -> list[dict]:
    """A CSV of the export, at its root or in its one folder (not in "deleted/" or "orphaned/")."""
    found = [n for n in z.namelist()
             if n.lower() == name or (n.lower().endswith("/" + name)
                                      and not {"deleted", "orphaned"} & set(n.lower().split("/")[:-1]))]
    if not found:
        return []
    info_ = z.getinfo(min(found, key=len))
    if info_.file_size > MAX_CSV:
        raise HTTPException(400, t("File too big for a Letterboxd export"))
    try:
        text = z.read(info_).decode("utf-8-sig", errors="replace")
    except (zipfile.BadZipFile, RuntimeError, OSError) as exc:     # damaged or password-protected
        raise HTTPException(400, t("This ZIP is damaged or protected: download the Letterboxd export again")) from exc
    return list(csv.DictReader(io.StringIO(text)))


def _year(v: str | None) -> int | None:
    v = (v or "").strip()
    return int(v) if v.isdigit() else None


def read_zip(data: bytes) -> dict[tuple[str, int | None], dict]:
    """(name, year) -> {rating, liked, watched, watchlist, date} from the export ZIP."""
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise HTTPException(400, t("This file is not a ZIP: pick the Letterboxd export as it is")) from exc
    out: dict[tuple[str, int | None], dict] = {}

    def film(row: dict) -> dict | None:
        name = (row.get("Name") or "").strip()
        if not name:
            return None
        return out.setdefault((name, _year(row.get("Year"))), {"rating": None, "liked": False, "watched": False,
                                                                "watchlist": False, "date": None})

    def later(f: dict, date: str | None) -> None:
        date = (date or "").strip()[:10] or None
        if date and (f["date"] or "") < date:
            f["date"] = date

    for row in _csv(z, "watched.csv"):
        if (f := film(row)) is not None:
            f["watched"] = True
            later(f, row.get("Date"))
    for row in _csv(z, "diary.csv"):
        if (f := film(row)) is not None:
            f["watched"] = True
            later(f, row.get("Watched Date") or row.get("Date"))
    for row in _csv(z, "ratings.csv"):            # the film's current rating (the diary has the rating of each viewing)
        if (f := film(row)) is not None:
            try:
                f["rating"] = float(row.get("Rating") or "")
            except ValueError:
                pass
            later(f, row.get("Date"))
    for row in _csv(z, "likes/films.csv"):
        if (f := film(row)) is not None:
            f["liked"] = True
    for row in _csv(z, "watchlist.csv"):
        if (f := film(row)) is not None and not f["watched"]:
            f["watchlist"] = True
            later(f, row.get("Date"))      # added to the watchlist (most recent first in its home row)
    return out


async def _local_names(clients: Clients, user: User) -> dict[tuple[str, int | None], int]:
    """(normalized title, year) -> TMDB id: the search catalog's films, then the server's (they win)."""
    out: dict[tuple[str, int | None], int] = {}
    for it in catalog.all_items():
        if it.get("mediaType") != "movie":
            continue
        y = _year((it.get("releaseDate") or "")[:4])
        for name in (it.get("title"), it.get("originalTitle")):
            if name:
                out.setdefault((catalog.norm(name), y), it["id"])
    idx = await library.index(clients, user)
    for e in idx.by_key.values():
        if e.media_type == "movie" and e.tmdb:
            for item in e.versions.values():
                for name in (item.get("Name"), item.get("OriginalTitle")):
                    if name:
                        out[(catalog.norm(name), item.get("ProductionYear"))] = e.tmdb
    return out


async def _search(clients: Clients, name: str, year: int | None) -> int | None:
    """TMDB's search (titles in every language): the film of that year, the same title first, else TMDB's best."""
    results = [r for r in await tmdb.search(clients, name) if r.get("mediaType") == "movie"]
    want = catalog.norm(name)

    def y(r: dict) -> int | None:
        return _year((r.get("releaseDate") or "")[:4])

    def same(r: dict) -> bool:
        return want in (catalog.norm(r.get("title")), catalog.norm(r.get("originalTitle")))

    if year is None:
        return next((r["id"] for r in results if same(r)), None)
    for test in (lambda r: y(r) == year and same(r), lambda r: y(r) == year,
                 lambda r: y(r) is not None and abs(y(r) - year) == 1 and same(r)):
        hit = next((r for r in results if test(r)), None)
        if hit:
            return hit["id"]
    return None


async def _match(clients: Clients, user: User, keys: list[tuple[str, int | None]], job: dict) -> dict:
    """(name, year) -> TMDB id or None, remembered (lb_match) so a new import only searches the new films."""
    known = {(n, y or None): t for n, y, t in store.query("SELECT name, year, tmdb FROM lb_match")}
    out = {k: known[k] for k in keys if known.get(k)}
    todo = [k for k in keys if k not in out]
    local = await _local_names(clients, user)
    rest = []
    for name, year in todo:
        n = catalog.norm(name)
        hit = next((local[(n, y)] for y in ((year, year - 1, year + 1) if year else (None,)) if (n, y) in local), None)
        if hit:
            out[(name, year)] = hit
        else:
            rest.append((name, year))
    job["done"] = len(out)
    sem = asyncio.Semaphore(4)

    async def one(name: str, year: int | None) -> None:
        async with sem:
            try:
                out[(name, year)] = await _search(clients, name, year)
            except Upstream:
                pass            # searched again next time
            job["done"] += 1

    await asyncio.gather(*(one(n, y) for n, y in rest))
    store.batch([("INSERT OR REPLACE INTO lb_match(name, year, tmdb) VALUES(?,?,?)",
                  [(n, y or 0, t) for (n, y), t in out.items() if t and (n, y) not in known])])
    return out


async def import_zip(clients: Clients, user: User, data: bytes) -> dict:
    """Replace this profile's Letterboxd films with the export's (in the background: a first import searches TMDB for
    a few hundred titles), then read the RSS feed for what was logged since the export."""
    require(user)
    parsed = read_zip(data)
    if not parsed:
        raise HTTPException(400, t("No film in this file: is it the Letterboxd export?"))
    job = _jobs.setdefault(user.id, {})
    if job.get("running"):
        raise HTTPException(409, t("An import is already running"))
    job.update(running=True, error=None, done=0, total=len(parsed))

    async def run() -> None:
        try:
            ids = await _match(clients, user, list(parsed), job)
            rows: dict[int, tuple] = {}
            for (name, year), f in parsed.items():
                t = ids.get((name, year))
                if not t:
                    continue
                old = rows.get(t)          # two Letterboxd entries for one TMDB film: keep the fullest
                if old and (old[4] or 0) >= (f["rating"] or 0) and old[6]:
                    continue
                rows[t] = (user.id, t, name, year, f["rating"], int(f["liked"]), int(f["watched"]),
                           int(f["watchlist"]), f["date"])
            missing = sorted(f"{n} ({y})" if y else n for (n, y) in parsed if not ids.get((n, y)))
            store.batch([
                ("DELETE FROM lb_films WHERE user_id=?", [(user.id,)]),
                ("INSERT OR REPLACE INTO lb_films(user_id, tmdb, name, year, rating, liked, watched, watchlist, date) "
                 "VALUES(?,?,?,?,?,?,?,?,?)", list(rows.values())),
                ("INSERT INTO lb_account(user_id, imported_at, unmatched) VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE "
                 "SET imported_at=excluded.imported_at, unmatched=excluded.unmatched",
                 [(user.id, time.time(), "\n".join(missing))]),
            ])
            _changed(user.id)
            log.info("letterboxd import for %s: %d films, %d not found", user.name, len(rows), len(missing))
            username = _username(user)
            if username:
                await sync(clients, user.id, username)
        except Exception as exc:       # shown on the settings page
            log.exception("letterboxd import for %s", user.name)
            job["error"] = getattr(exc, "detail", None) or t("The import failed")
        finally:
            job["running"] = False

    task = asyncio.create_task(run())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return status(user)


# ---------- the RSS feed ----------

def _tag(item: str, name: str) -> str | None:
    m = re.search(rf"<{name}>(.*?)</{name}>", item, re.S)
    return html.unescape(m.group(1)).strip() if m else None


def parse_feed(text: str) -> list[dict]:
    """The diary entries of a Letterboxd RSS feed (reviews and lists without a film are left out), oldest first."""
    out = []
    for item in re.findall(r"<item>(.*?)</item>", text, re.S):
        tmdb_id, watched = _tag(item, "tmdb:movieId"), _tag(item, "letterboxd:watchedDate")
        if not (tmdb_id or "").isdigit() or not watched:
            continue
        rating = _tag(item, "letterboxd:memberRating")
        out.append({"tmdb": int(tmdb_id), "name": _tag(item, "letterboxd:filmTitle") or "",
                    "year": _year(_tag(item, "letterboxd:filmYear")), "date": watched[:10],
                    "rating": float(rating) if rating and re.fullmatch(r"\d(\.\d)?", rating) else None,
                    "liked": _tag(item, "letterboxd:memberLike") == "Yes"})
    return sorted(out, key=lambda e: e["date"])


def _username(user: User) -> str | None:
    row = store.query("SELECT username FROM lb_account WHERE user_id=?", (user.id,))
    return row[0][0] if row and row[0][0] else None


async def fetch_feed(clients: Clients, username: str) -> list[dict]:
    try:
        r = await clients.http.get(FEED.format(username), headers={"User-Agent": UA}, follow_redirects=True,
                                   timeout=httpx.Timeout(20.0, connect=5.0))
    except httpx.HTTPError as exc:
        raise Upstream("letterboxd", 502, str(exc)) from exc
    if r.status_code == 404:
        raise HTTPException(404, t("No Letterboxd profile “{name}”", name=username))
    if r.status_code >= 400:
        raise Upstream("letterboxd", r.status_code, r.text[:200])
    return parse_feed(r.text)


async def sync(clients: Clients, user_id: str, username: str) -> int:
    """Add what the RSS feed shows (logged since the export, or everything recent without an export)."""
    entries = await fetch_feed(clients, username)
    store.batch([
        ("INSERT INTO lb_films(user_id, tmdb, name, year, rating, liked, watched, watchlist, date) VALUES(?,?,?,?,?,?,1,0,?) "
         "ON CONFLICT(user_id, tmdb) DO UPDATE SET rating=COALESCE(excluded.rating, rating), "
         "liked=MAX(liked, excluded.liked), watched=1, watchlist=0, date=MAX(COALESCE(date, ''), excluded.date)",
         [(user_id, e["tmdb"], e["name"], e["year"], e["rating"], int(e["liked"]), e["date"]) for e in entries]),
        ("INSERT INTO lb_account(user_id, username, synced_at) VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE "
         "SET username=excluded.username, synced_at=excluded.synced_at", [(user_id, username, time.time())]),
    ])
    _changed(user_id)
    return len(entries)


async def set_username(clients: Clients, user: User, username: str | None) -> dict:
    require(user)
    if username:
        await sync(clients, user.id, username)   # checks the profile exists before keeping it
    else:
        store.execute("UPDATE lb_account SET username=NULL WHERE user_id=?", (user.id,))
    return status(user)


def forget(user: User) -> None:
    require(user)
    store.batch([("DELETE FROM lb_films WHERE user_id=?", [(user.id,)]),
                 ("DELETE FROM lb_account WHERE user_id=?", [(user.id,)])])
    _changed(user.id)


async def _loop(clients: Clients) -> None:
    """Every 6 hours, the feed of each profile that gave its Letterboxd name."""
    while True:
        await asyncio.sleep(600)
        for user_id, username, synced in store.query("SELECT user_id, username, synced_at FROM lb_account "
                                                     "WHERE username IS NOT NULL"):
            if time.time() - (synced or 0) < SYNC_EVERY:
                continue
            try:
                n = await sync(clients, user_id, username)
                log.info("letterboxd feed of %s: %d entries", username, n)
            except Exception as exc:  # noqa: BLE001 - the loop must keep going (network, locked database…)
                log.warning("letterboxd feed of %s: %s", username, exc)


def start(clients: Clients, settings) -> None:
    for t in list(_tasks):
        t.cancel()
    _tasks.clear()
    if True:
        task = asyncio.create_task(_loop(clients))
        _tasks.add(task)
