"""Search by actor, director or series creator: "tom hanks", "nolan", "spielb" -> their films and series.

TMDB's search (through Seerr) already finds people, word prefixes included ("tom han" -> Tom Hanks). Here we decide
which of them the query really names, then turn their filmography into search results:
- every query word must start a word of the name, and one must start the surname, so "tom" alone does not pull in
  Tom Holland's films, while "nolan", "hanks" or "spielb" work;
- the full name ("tom hanks", "christopher nol") gives a strong match; the surname alone a weak one, kept only for
  the most famous person and only if their best-known title beats the titles whose name matches the query
  ("nolan" -> Christopher Nolan, but "potter" stays Harry Potter, not Monica Potter's Saw);
- the filmography keeps real roles: directed, created or written, acted in a film, or in 3+ episodes of a series;
  never talk shows, news, reality TV, documentaries, "Self" appearances or uncredited cameos.
"""
from __future__ import annotations

import re

from . import catalog, library, tmdb
from .cache import cache
from .clients import Clients, Upstream

MIN_POPULARITY = 0.5          # TMDB person popularity: ~0.01-0.3 for unknowns, 2-3 Omar Sy, 10 Tom Hanks
SECOND_PERSON_RATIO = 0.4     # with a full name, a namesake must be at least this famous to be kept too
BONUS = {"full": 1.5, "surname": 0.0}   # same scale as catalog.MATCH_BONUS (3 = 1.5, 2 = 0.8)
SKIP_GENRES = {99, 10763, 10764, 10767}  # documentary, news, reality, talk show
CREW_JOBS = {"Director", "Creator", "Screenplay", "Writer", "Story", "Novel"}
NOT_A_ROLE = re.compile(r"\b(self|himself|herself|themselves|lui meme|elle meme|uncredited|non credite|archive)\b")


def _match(name: str, query: str) -> str | None:
    """'full' (the query names the whole person), 'surname' (only the surname), or None."""
    words, q = catalog.norm(name).split(), query.split()
    if not words or not q:
        return None
    if not all(any(w.startswith(x) for w in words) for x in q):
        return None
    if not any(words[-1].startswith(x) for x in q):
        return None                        # "tom" -> not Tom Hanks
    last = len(q) - 1                      # the word being typed may be incomplete
    full = all(any(x == w or (i == last and w.startswith(x)) for i, x in enumerate(q)) for w in words)
    return "full" if full else "surname"


def match(results: list[dict], query: str) -> list[tuple[dict, str]]:
    """The people of a TMDB search page that the query names, best first (at most 2)."""
    q = catalog.norm(query)
    found = []
    for r in results:
        if r.get("mediaType") != "person" or r.get("adult") or (r.get("popularity") or 0) < MIN_POPULARITY:
            continue
        kind = _match(r.get("name") or "", q)
        if kind:
            found.append((r, kind))
    found.sort(key=lambda f: (f[1] == "full", f[0].get("popularity") or 0), reverse=True)
    if not found:
        return []
    if found[0][1] == "surname":
        return found[:1]                   # "potter": Monica Potter only, not every Potter
    top = found[0][0].get("popularity") or 0
    return [f for f in found if f[1] == "full" and (f[0].get("popularity") or 0) >= SECOND_PERSON_RATIO * top][:2]


def _keep(c: dict) -> bool:
    if c.get("adult") or c.get("mediaType") not in ("movie", "tv") or not c.get("posterPath"):
        return False
    if not (c.get("releaseDate") or c.get("firstAirDate")):
        return False                       # announced, not dated yet
    return not SKIP_GENRES & set(c.get("genreIds") or [])


def _role(c: dict, crew: bool) -> bool:
    episodes = c.get("episodeCount")
    if crew:
        if c.get("job") not in CREW_JOBS:
            return False
        # A series' creator has no episode count; directing or writing a single episode is not "their" series.
        return c["mediaType"] == "movie" or c.get("job") == "Creator" or (episodes or 0) >= 2
    if NOT_A_ROLE.search(catalog.norm(c.get("character"))):
        return False
    return c["mediaType"] == "movie" or (episodes or 0) >= 3


async def credits(clients: Clients, person_id: int) -> list[dict]:
    """The titles this person really made or played in (one entry per title)."""
    async def load() -> list[dict]:
        data = await clients.seerr("GET", f"/person/{person_id}/combined_credits", params={"language": tmdb.LANG})
        out: dict[str, dict] = {}
        for crew, items in ((False, data.get("cast") or []), (True, data.get("crew") or [])):
            for c in items:
                if _keep(c) and _role(c, crew):
                    out.setdefault(f"{c['mediaType']}:{c['id']}", c)
        return list(out.values())

    return await cache.get(("tmdb-person-credits", person_id), 24 * 3600, load)


async def titles(clients: Clients, results: list[dict], query: str,
                 best_title: float) -> tuple[list[dict], dict[str, tuple[float, dict]]]:
    """(the people the query names, for display; {key: (score, TMDB title)} of their filmography).

    Scores are on the catalog's scale (popularity + match bonus), so they mix with the title matches;
    best_title is the score of the best title whose name matches the query."""
    people, scored = [], {}
    for person, kind in match(results, query):
        try:
            found = await credits(clients, person["id"])
        except Upstream:
            continue
        if kind == "surname" and max((catalog.score_pop(c) for c in found), default=0) + BONUS[kind] <= best_title:
            continue
        people.append({"id": person["id"], "name": person.get("name"),
                       "photo": library.tmdb_image(person.get("profilePath"), "w185")})
        for c in found:
            key = f"{c['mediaType']}:{c['id']}"
            score = catalog.score_pop(c) + BONUS[kind]
            if key not in scored or scored[key][0] < score:
                scored[key] = (score, c)
    return people, scored
