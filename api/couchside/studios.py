"""Studios and channels: "Ghibli", "Disney", "Pixar", "Netflix" in the search -> their films and series; the title
pages show who made a title ("Studio Ghibli", "HBO").

TMDB's company search is too noisy to trust on its own ("disney" -> Disney Türkiye, Disney Research, Disney XD...),
so the well-known names are listed here with their TMDB company ids (films) and network ids (series). Any other
company works when the query is its exact name (what a title page links to: "Tokuma Shoten").
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass

from . import catalog, tmdb
from .cache import cache
from .clients import Clients, Upstream


@dataclass(frozen=True)
class Studio:
    name: str                                    # shown (title pages, "Titles from: …")
    aliases: tuple[str, ...]                     # normalized (catalog.norm) query forms
    companies: tuple[int, ...] = ()              # TMDB production companies (films, and series they produced)
    networks: tuple[int, ...] = ()               # TMDB networks (series)
    listed: bool = True                          # one of KNOWN (else an exact company name)


# Ids checked against Seerr (/discover/movies/studio/<id>, /discover/tv/network/<id>) on 2026-11-30.
KNOWN: tuple[Studio, ...] = (
    Studio("Disney", ("disney", "walt disney", "disney plus"), (2, 6125, 3166), (2739, 54)),
    Studio("Pixar", ("pixar",), (3,)),
    Studio("Studio Ghibli", ("ghibli", "studio ghibli"), (10342,)),
    Studio("DreamWorks", ("dreamworks", "dreamworks animation"), (521, 7)),
    Studio("Marvel", ("marvel", "marvel studios"), (420, 7505)),
    Studio("Lucasfilm", ("lucasfilm",), (1,)),
    Studio("Illumination", ("illumination",), (6704,)),
    Studio("Sony Pictures Animation", ("sony animation", "sony pictures animation"), (2251,)),
    Studio("Aardman", ("aardman",), (297,)),
    Studio("Blue Sky Studios", ("blue sky", "blue sky studios"), (9383,)),
    Studio("A24", ("a24",), (41077,)),
    Studio("Warner Bros.", ("warner", "warner bros", "warner bros pictures"), (174,)),
    Studio("Universal", ("universal", "universal pictures"), (33,)),
    Studio("Paramount", ("paramount", "paramount pictures"), (4,), (4330,)),
    Studio("Columbia Pictures", ("columbia", "columbia pictures"), (5,)),
    Studio("20th Century", ("20th century", "20th century fox", "20th century studios"), (25, 127928)),
    Studio("Lionsgate", ("lionsgate",), (1632,)),
    Studio("New Line Cinema", ("new line", "new line cinema"), (12,)),
    Studio("Gaumont", ("gaumont",), (9,)),
    Studio("Pathé", ("pathe",), (7981,)),
    Studio("Netflix", ("netflix",), (), (213,)),
    Studio("HBO", ("hbo", "hbo max"), (3268,), (49, 3186)),
    Studio("Apple TV+", ("apple tv", "apple tv plus"), (), (2552,)),
    Studio("Prime Video", ("prime video", "amazon", "amazon prime"), (), (1024,)),
    Studio("Canal+", ("canal", "canal plus"), (), (285,)),
    Studio("Crunchyroll", ("crunchyroll",), (), (1112,)),
)
_BY_COMPANY = {c: s for s in KNOWN for c in s.companies}
_BY_NETWORK = {n: s for s in KNOWN for n in s.networks}

PAGES = 3            # TMDB pages (20 titles, most popular first) per company / network for the search
BONUS = 1.5          # same scale as catalog.MATCH_BONUS: a studio named in full ranks like a title named in full
BONUS_UNLISTED = 0.3  # a company that merely has the query as its name must not bury the titles that match it


def known(query: str) -> Studio | None:
    """The listed studio the query names: an alias, or its start once 4 letters are typed ("ghib")."""
    q = catalog.norm(query)
    if not q:
        return None
    for s in KNOWN:
        if q in s.aliases or catalog.norm(s.name) == q:
            return s
    if len(q) >= 4:
        return next((s for s in KNOWN if any(a.startswith(q) for a in s.aliases)), None)
    return None


async def find(clients: Clients, query: str) -> Studio | None:
    """A listed studio, else a TMDB company whose name is exactly the query."""
    s = known(query)
    if s or len(catalog.norm(query)) < 3:
        return s
    from urllib.parse import quote

    async def load() -> list[dict]:
        data = await clients.seerr("GET", f"/search/company?query={quote(query)}&page=1")
        return data.get("results") or []

    try:
        results = await cache.get(("tmdb-company-search", catalog.norm(query)), 24 * 3600, load)
    except Upstream:
        return None
    q = catalog.norm(query)
    exact = [r["id"] for r in results if catalog.norm(r.get("name")) == q][:2]
    return Studio(next(r["name"] for r in results if r["id"] == exact[0]), (q,), tuple(exact), listed=False) if exact else None


async def _page(clients: Clients, kind: str, sid: int, page: int) -> tuple[str | None, list[dict]]:
    path = f"/discover/movies/studio/{sid}" if kind == "company" else f"/discover/tv/network/{sid}"
    media = "movie" if kind == "company" else "tv"

    async def load() -> tuple[str | None, list[dict]]:
        data = await clients.seerr("GET", path, params={"page": page, "language": tmdb.LANG})
        owner = (data.get("studio") or data.get("network") or {}).get("name")
        return owner, [{**r, "mediaType": r.get("mediaType") or media} for r in data.get("results") or []]

    try:
        return await cache.get(("tmdb-studio", kind, sid, page), 24 * 3600, load)
    except Upstream:
        return None, []


async def titles(clients: Clients, studio: Studio) -> tuple[list[str], list[dict]]:
    """(TMDB names of the companies / networks — Jellyfin's "Studios" use them —, their best-known titles)."""
    jobs = [_page(clients, "company", c, p) for c in studio.companies for p in range(1, PAGES + 1)]
    jobs += [_page(clients, "network", n, p) for n in studio.networks for p in range(1, PAGES + 1)]
    names: list[str] = []
    out: dict[str, dict] = {}
    for owner, results in await asyncio.gather(*jobs):
        if owner and owner not in names:
            names.append(owner)
        for r in results:
            if r.get("adult") or not r.get("posterPath"):
                continue
            out.setdefault(f"{r['mediaType']}:{r['id']}", r)
    return names, list(out.values())


async def scored(clients: Clients, query: str) -> tuple[dict | None, list[str], dict[str, tuple[float, dict]]]:
    """For the search: (the studio, for display; its TMDB names; {key: (score, TMDB title)})."""
    studio = await find(clients, query)
    if not studio:
        return None, [], {}
    names, found = await titles(clients, studio)
    if not found or (not studio.listed and len(found) < 3):
        return None, [], {}
    bonus = BONUS if studio.listed else BONUS_UNLISTED
    return ({"name": studio.name, "listed": studio.listed},
            names, {f"{r['mediaType']}:{r['id']}": (catalog.score_pop(r) + bonus, r) for r in found})


def for_details(d: dict, media_type: str) -> list[str]:
    """Who made a title, for its page: the channel of a series, the listed studios, else the first production
    company. "Le Voyage de Chihiro" -> Studio Ghibli (not Tokuma Shoten, dentsu, Mitsubishi...)."""
    out: list[str] = []
    for n in d.get("networks") or [] if media_type == "tv" else []:
        out.append(_BY_NETWORK[n["id"]].name if n.get("id") in _BY_NETWORK else n.get("name"))
    companies = d.get("productionCompanies") or []
    listed = [_BY_COMPANY[c["id"]].name for c in companies if c.get("id") in _BY_COMPANY]
    out += listed or ([] if out else [c.get("name") for c in companies[:1]])     # a channel says enough
    return [n for n in dict.fromkeys(out) if n][:3]
