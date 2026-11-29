"""Personal recommendations for the current profile, built from what this person actually watched.

Taste = every film they watched and every series they followed (from Jellyfin's database, so it survives
deleted files), plus what is in progress. Each title weighs by recency (half-life ~8 months) and engagement
(a series followed for 30 episodes counts more than one episode tried).

Then:
- TMDB recommendations of the strongest titles are pooled: a candidate recommended by several things you liked
  rises; it is nudged by your favourite genres, its rating and how well-known it is. Each source title can only
  fill a few places, so one binge-watched series does not take over the whole row.
- For films, a second source is crossed in: MovieLens (movielens.py), what 200,000 people who loved the same film
  also loved. For series (and films too), Trakt's "related" (trakt.py, when configured). A title several sources
  agree on rises the most.
- Ratings: TMDB's votes are few and generous (anime, K-dramas, fan favourites); IMDb's public ratings (imdb.py, often
  100x the votes) weigh in as soon as the IMDb id is known, and veto titles IMDb voters rate poorly.
- Titles already on the server and not watched yet are scored the same way plus by genre affinity alone, so the
  "on the server" row exists even when TMDB's suggestions and the library do not overlap much.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import math
from collections import defaultdict
from dataclasses import dataclass
from typing import Awaitable, Callable

from . import catalog, history, imdb, library, movielens, store, tmdb, trakt
from .cache import cache
from .clients import Clients, Upstream
from .config import Settings
from .library import Index
from .users import User

SEEDS = 14              # strongest titles used to look for recommendations
HALF_LIFE_DAYS = 240
PER_SEED_CAP = 4        # places one source title may fill in "Recommandé pour toi"
ML_PER_SEED = 30        # MovieLens neighbours taken per film
ML_WEIGHT = 1.0         # a MovieLens nearest neighbour counts like TMDB's first suggestion
TRAKT_WEIGHT = 0.9      # Trakt's "related" (series and films), when a client id is configured
EXTRA_DETAILS = 150     # MovieLens / Trakt titles TMDB did not list, looked up (one Seerr call each)

# Coarse genre buckets shared by TMDB ids (films and series differ) and Jellyfin genre names (EN or FR).
TMDB_GENRE = {
    28: "action", 12: "action", 10759: "action", 16: "animation", 35: "comedy", 80: "crime",
    99: "documentary", 18: "drama", 10751: "family", 10762: "family", 14: "fantasy", 878: "fantasy",
    10765: "fantasy", 36: "history", 27: "horror", 10402: "music", 9648: "mystery", 10749: "romance",
    53: "thriller", 10752: "war", 10768: "war", 37: "western", 10763: "news", 10764: "reality",
    10767: "talk", 10766: "soap", 10770: "tvmovie", 10762: "kids",
}
# Programmes nobody means by "something to watch" unless they watch that kind of thing: only suggested to them.
NICHE = {"reality", "soap", "talk", "news", "kids", "documentary"}
# Big production languages (anime, K-dramas, Dark, La casa de papel, Nordic noir…) are always welcome; others only
# when this person watches some, or for titles famous everywhere. The vote thresholds already drop obscure titles.
MAJOR_LANGS = {"en", "fr", "ja", "ko", "de", "es", "it", "da", "sv", "no", "nl"}
NAME_GENRE = [   # (word in the normalized genre name, bucket)
    ("action", "action"), ("aventure", "action"), ("adventure", "action"), ("animation", "animation"),
    ("anime", "animation"), ("comed", "comedy"), ("crime", "crime"), ("document", "documentary"),
    ("drama", "drama"), ("drame", "drama"), ("famil", "family"), ("kids", "kids"), ("enfant", "kids"),
    ("fantas", "fantasy"), ("science", "fantasy"), ("sci fi", "fantasy"), ("histo", "history"),
    ("horr", "horror"), ("music", "music"), ("musique", "music"), ("myst", "mystery"), ("romance", "romance"),
    ("thriller", "thriller"), ("suspense", "thriller"), ("war", "war"), ("guerre", "war"), ("western", "western"),
    ("reality", "reality"), ("realite", "reality"), ("talk", "talk"), ("news", "news"), ("actualite", "news"),
    ("soap", "soap"), ("feuilleton", "soap"),
]


def buckets_of_names(names: list[str]) -> set[str]:
    out = set()
    for name in names:
        n = catalog.norm(name)
        for word, bucket in NAME_GENRE:
            if word in n:
                out.add(bucket)
    return out


@dataclass
class Seed:
    media_type: str
    tmdb_id: int
    title: str
    weight: float


@dataclass
class Taste:
    seeds: list[Seed]
    watched: set[str]               # "movie:603", "tv:1396": never recommend these again
    genres: dict[str, float]        # genre bucket -> affinity 0..1
    langs: dict[str, float] = None  # original language -> weight, from what this person watched
    disliked: set = None            # "Pas pour moi": never suggested, and what they lead to is pushed down


@dataclass
class Picks:
    on_server: list[dict]           # library cards, best first (already watched titles excluded)
    to_request: list[dict]          # TMDB results not on the server, best first
    because: list[tuple[Seed, list[dict]]]


def _when(iso: str | None) -> dt.datetime | None:
    if not iso:
        return None
    text = iso.replace("Z", "+00:00")
    for candidate in (text[:26], text[:19], text[:10]):
        try:
            when = dt.datetime.fromisoformat(candidate)
        except ValueError:
            continue
        return when.astimezone(dt.timezone.utc).replace(tzinfo=None) if when.tzinfo else when
    return None


def _days_since(iso: str | None) -> float:
    when = _when(iso)
    if when is None:
        return 9999.0
    return max(0.0, (dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) - when).total_seconds() / 86400)


def _recency(iso: str | None) -> float:
    if _when(iso) is None:
        return 0.3
    return max(0.12, 0.5 ** (_days_since(iso) / HALF_LIFE_DAYS))


async def taste(clients: Clients, user: User, idx: Index, series_hist: dict[int, history.SeriesHistory]) -> Taste:
    seeds: dict[str, Seed] = {}
    watched: set[str] = set()

    def add(media_type: str, tmdb_id: int, title: str, weight: float) -> None:
        key = f"{media_type}:{tmdb_id}"
        if key in seeds:
            seeds[key].weight += weight
        else:
            seeds[key] = Seed(media_type, tmdb_id, title, weight)

    played, resume = await asyncio.gather(
        clients.jf_get(user.token, "/Items", userId=user.id, recursive="true", includeItemTypes="Movie",
                       isPlayed="true", sortBy="DatePlayed", sortOrder="Descending", limit=80,
                       fields="ProviderIds", enableUserData="true"),
        clients.jf_get(user.token, "/UserItems/Resume", userId=user.id, mediaTypes="Video", limit=30,
                       fields="ProviderIds", enableUserData="true"),
    )
    for item in (played or {}).get("Items", []):
        entry = idx.by_jf.get(item["Id"])
        if entry and entry.tmdb:
            watched.add(entry.key)
            add("movie", entry.tmdb, item.get("Name") or "", _recency((item.get("UserData") or {}).get("LastPlayedDate")))
    for item in (resume or {}).get("Items", []):
        entry = idx.by_jf.get(item.get("SeriesId") or item["Id"])
        if entry and entry.tmdb:
            watched.add(entry.key)
            data = item.get("UserData") or {}
            if item.get("Type") == "Movie" and (data.get("PlayedPercentage") or 0) < 20 and _days_since(data.get("LastPlayedDate")) > 21:
                continue        # started weeks ago and left: not a taste
            add(entry.media_type, entry.tmdb, item.get("SeriesName") or item.get("Name") or "",
                0.6 * _recency(data.get("LastPlayedDate")))
    for tmdb_id, h in series_hist.items():
        watched.add(f"tv:{tmdb_id}")
        if sum(h.seasons.values()) <= 2 and _days_since(h.last_played) > 21:
            continue            # tried an episode or two and dropped it: its suggestions would be noise
        entry = idx.by_key.get(f"tv:{tmdb_id}")
        title = entry.pick(user.prefs.lang)[1].get("Name") or "" if entry else ""
        engagement = min(1.6, 0.35 + sum(h.seasons.values()) / 12)
        add("tv", tmdb_id, title, engagement * _recency(h.last_played))

    # What they said on the title pages: J'aime / J'adore count like a recent watch, "Déjà vu" (seen elsewhere) a little;
    # all of them are never suggested again, nor is "Pas pour moi".
    disliked: set[str] = set()
    for key, (rating, seen_elsewhere) in store.feedback(user.id).items():
        media_type, _, ref = key.partition(":")
        if not ref.isdigit():
            continue
        if rating == -1:
            disliked.add(key)
            seeds.pop(key, None)
            continue
        watched.add(key)
        weight = {1: 0.9, 2: 1.5}.get(rating, 0.0) or (0.35 if seen_elsewhere else 0.0)
        if weight:
            add(media_type, int(ref), "", weight)

    # Letterboxd (its users only, letterboxd.py): films seen there are never suggested, the ones rated 4 stars or more
    # count like a watch here (from the day they were watched), 1.5 or less like "Pas pour moi". What they said
    # here wins.
    from . import letterboxd
    said = store.feedback(user.id)
    for tmdb_id, f in letterboxd.films(user).items():
        key = f"movie:{tmdb_id}"
        if key in said:
            continue
        if f.rating is not None and f.rating <= 1.5:
            disliked.add(key)
            seeds.pop(key, None)
            continue
        if f.watched:
            watched.add(key)
        if (f.rating or 0) >= 4:
            add("movie", tmdb_id, "", (1.5 if f.rating >= 4.5 else 0.9) * _recency(f.date))   # title from TMDB (French)

    # The strongest titles, with films and series both represented (series weigh more — many episodes — and would
    # otherwise leave "Recommandé pour toi" without a single film).
    ordered = sorted(seeds.values(), key=lambda s: s.weight, reverse=True)
    both = [s for s in ordered if s.media_type == "movie"][:5] + [s for s in ordered if s.media_type == "tv"][:5]
    strongest = sorted(both + [s for s in ordered if s not in both][: SEEDS - len(both)], key=lambda s: s.weight, reverse=True)
    from .features import _prefetch   # local import: features imports this module
    await _prefetch([tmdb.details(clients, s.media_type, s.tmdb_id) for s in strongest])
    genres: dict[str, float] = defaultdict(float)
    langs: dict[str, float] = defaultdict(float)
    for s in strongest:
        try:
            d = await tmdb.details(clients, s.media_type, s.tmdb_id)
        except Upstream:
            continue
        s.title = s.title or d.get("title") or d.get("name") or ""
        for b in {TMDB_GENRE.get(g["id"]) for g in d.get("genres", [])} - {None}:
            genres[b] += s.weight
        if d.get("originalLanguage"):
            langs[d["originalLanguage"]] += s.weight
    top = max(genres.values(), default=0) or 1
    return Taste([s for s in strongest if s.title], watched, {g: w / top for g, w in genres.items()}, dict(langs), disliked)


def _genre_buckets(r: dict) -> set[str]:
    ids = r.get("genreIds") or [g.get("id") for g in r.get("genres") or []]
    return {TMDB_GENRE.get(g) for g in ids} - {None}


_IMDB_IDS: dict[str, str] = {}        # "tv:1399" -> "tt0944947", learnt from TMDB details (process lifetime)


def imdb_of(r: dict) -> dict | None:
    """IMDb rating of a TMDB result ({rating, votes}), when its IMDb id is known."""
    media_type, tmdb_id = r.get("mediaType") or "movie", r.get("id")
    iid = r.get("imdbId") or (r.get("externalIds") or {}).get("imdbId") or _IMDB_IDS.get(f"{media_type}:{tmdb_id}")
    if not iid and media_type == "movie" and tmdb_id:
        iid = movielens.imdb_id(int(tmdb_id))
    return imdb.rating(iid)


def learn_imdb(media_type: str, d: dict) -> None:
    iid = d.get("imdbId") or (d.get("externalIds") or {}).get("imdbId")
    if iid and d.get("id"):
        _IMDB_IDS[f"{media_type}:{d['id']}"] = iid


def bayes(r: dict) -> float:
    """IMDb-style weighted rating: a 9/10 from 12 votes counts as about average, not as a masterpiece."""
    votes, avg = r.get("voteCount") or 0, r.get("voteAverage") or 0
    m = 400 if (r.get("mediaType") or "movie") == "movie" else 150
    return (votes * avg + m * 6.6) / (votes + m)


def acceptable(r: dict, t: "Taste | None" = None, also_lang: str | None = None) -> bool:
    """Worth suggesting: well known and well rated (recent releases need fewer votes), not a talk show, reality,
    soap, news, kids' or documentary programme unless this person watches that kind of thing, and in a language
    they watch (the big production languages always — see MAJOR_LANGS; others when famous everywhere)."""
    movie = (r.get("mediaType") or "movie") == "movie"
    votes, avg = r.get("voteCount") or 0, r.get("voteAverage") or 0
    released = (r.get("releaseDate") or r.get("firstAirDate") or "")[:10]
    recent = released >= (dt.date.today() - dt.timedelta(days=150)).isoformat()
    need = (60 if recent else 300) if movie else (40 if recent else 250)
    if released and released < (dt.date.today() - dt.timedelta(days=25 * 365)).isoformat():
        need *= 3               # an old title must be a known classic, not a forgotten 1978 sitcom
    im = imdb_of(r)
    if im and im["votes"] >= 3000 and im["rating"] < (6.0 if movie else 6.6):
        return False            # IMDb's (many more) voters did not like it
    if votes < need or avg < (6.3 if movie else 6.7):
        # Well known and well rated on IMDb is enough (French and older films get few TMDB votes).
        if not (im and im["votes"] >= (25000 if movie else 8000) and im["rating"] >= (6.8 if movie else 7.2)):
            return False
    genres = t.genres if t else {}
    buckets = _genre_buckets(r)
    if any(genres.get(b, 0) < 0.25 for b in buckets & NICHE):
        return False
    if {"family", "animation"} <= buckets and genres.get("family", 0) < 0.25 and votes < 2000:
        return False            # cartoons for children
    lang = r.get("originalLanguage")
    if lang and lang not in MAJOR_LANGS and lang != also_lang and not (t and t.langs and t.langs.get(lang)):
        if votes < (1500 if movie else 400):
            return False
    return True


def _known(votes: int) -> float:
    """0.4 for an unknown title, 1.0 from ~1,000 votes: people should recognise what we suggest."""
    return 0.4 + 0.6 * min(1.0, math.log10(votes + 1) / 3)


def _quality(r: dict) -> float:
    """0 for poorly rated titles, then rising fast with the weighted rating: 6.4 -> ~0.25, 7.5 -> ~0.7, 8.4 -> 1.
    The rating blends TMDB's and IMDb's (up to 70 % IMDb when it has many votes)."""
    votes = r.get("voteCount") or 0
    avg = r.get("voteAverage") or 0
    im = imdb_of(r)
    if im and im["votes"] >= 1000:
        if im["votes"] >= 3000 and im["rating"] <= 5.5:
            return 0.0
        w = min(0.7, im["votes"] / 20000)
        rating = (1 - w) * bayes(r) + w * (im["votes"] * im["rating"] + 5000 * 6.6) / (im["votes"] + 5000)
        return max(0.05, min(1.1, (rating - 5.9) / 2.5)) * _known(max(votes, im["votes"] // 15))
    if votes >= 50 and avg and avg <= 5.0:      # poorly rated by enough people
        return 0.0
    return max(0.05, min(1.1, (bayes(r) - 5.9) / 2.5)) * _known(votes)


def _freshness(r: dict) -> float:
    """A gentle preference for recent titles (rows lean new); classics still come through on merit."""
    year = (r.get("releaseDate") or r.get("firstAirDate") or "")[:4]
    if not year.isdigit():
        return 1.0
    age = dt.date.today().year - int(year)
    return 1.12 if age <= 3 else 1.0 if age <= 25 else 0.9 if age <= 45 else 0.8


def _affinity(t: Taste, buckets: set[str]) -> float:
    return sum(t.genres.get(b, 0) for b in buckets) / len(buckets) if buckets else 0.25


async def picks(clients: Clients, user: User, idx: Index, t: Taste) -> Picks:
    from .features import _prefetch
    await _prefetch([tmdb.recommendations(clients, s.media_type, s.tmdb_id) for s in t.seeds])
    # Second sources: MovieLens for films, Trakt for series and films. Their titles need TMDB details when TMDB did not
    # suggest them itself.
    ml = {s.tmdb_id: movielens.similar(s.tmdb_id, ML_PER_SEED) for s in t.seeds if s.media_type == "movie"}
    tr_lists = await asyncio.gather(*(trakt.related(s.media_type, s.tmdb_id) for s in t.seeds))
    tr = {(s.media_type, s.tmdb_id): lst for s, lst in zip(t.seeds, tr_lists)}
    # Their details cost a Seerr call each: only for the most promising (summed over the titles they come from) that
    # TMDB did not list itself.
    tmdb_results: dict[str, dict] = {}
    for s in t.seeds:
        try:
            for r in await tmdb.recommendations(clients, s.media_type, s.tmdb_id):
                r = {**r, "mediaType": r.get("mediaType") or s.media_type}
                tmdb_results.setdefault(f"{r['mediaType']}:{r.get('id')}", r)
        except Upstream:
            pass
    tmdb_keys = set(tmdb_results)
    raw: dict[str, float] = defaultdict(float)
    for s in t.seeds:
        near = [(tid, sim * ML_WEIGHT) for tid, sim in ml.get(s.tmdb_id, [])] if s.media_type == "movie" else []
        for tid, sim in near + [(tid, sim * TRAKT_WEIGHT) for tid, sim in tr.get((s.media_type, s.tmdb_id), [])]:
            raw[f"{s.media_type}:{tid}"] += s.weight * sim
    wanted = set(sorted((k for k in raw if k not in tmdb_keys and k not in t.watched), key=raw.get, reverse=True)[:EXTRA_DETAILS])
    await _prefetch([tmdb.details(clients, k.split(":")[0], int(k.split(":")[1])) for k in wanted], 12)
    score: dict[str, float] = defaultdict(float)
    source: dict[str, tuple[float, int]] = {}        # key -> (best contribution, seed index)
    result: dict[str, dict] = {}
    per_seed: list[tuple[Seed, list[str], dict[str, tuple[int | None, float | None]]]] = []

    def add(i: int, s: Seed, key: str, r: dict, contribution: float) -> None:
        score[key] += contribution
        if contribution > source.get(key, (0, 0))[0]:
            source[key] = (contribution, i)
        result.setdefault(key, r)

    for i, s in enumerate(t.seeds):
        try:
            recos = await tmdb.recommendations(clients, s.media_type, s.tmdb_id)
        except Upstream:
            recos = []
        signals: dict[str, tuple[int | None, float | None]] = {}     # key -> (TMDB rank, closeness from the others)
        for rank, r in enumerate(recos):
            r = {**r, "mediaType": r.get("mediaType") or s.media_type}
            key = f"{r['mediaType']}:{r.get('id')}"
            if r["mediaType"] not in ("movie", "tv") or key in t.watched or key in signals:
                continue
            add(i, s, key, r, s.weight / (1 + rank * 0.05))
            signals[key] = (rank, None)
        others = [(tid, sim, ML_WEIGHT) for tid, sim in ml.get(s.tmdb_id, [])] if s.media_type == "movie" else []
        others += [(tid, sim, TRAKT_WEIGHT) for tid, sim in tr.get((s.media_type, s.tmdb_id), [])]
        for tid, sim, weight in others:
            key = f"{s.media_type}:{tid}"
            if key in t.watched:
                continue
            r = result.get(key) or tmdb_results.get(key)
            if r is None:
                if key not in wanted:
                    continue
                try:
                    d = await tmdb.details(clients, s.media_type, tid)
                except Upstream:
                    continue
                r = as_result(d, s.media_type)
            add(i, s, key, r, s.weight * weight * sim)
            rank, before = signals.get(key, (None, None))
            signals[key] = (rank, max(before or 0.0, sim) + (0.25 * min(before, sim) if before else 0.0))
        if signals:
            per_seed.append((s, list(signals), signals))
    # TV series' IMDb ids come with their TMDB details: fetch them for the likely winners so IMDb can weigh in.
    likely = sorted(result, key=lambda k: score[k] * _quality(result[k]), reverse=True)[:80]
    missing = [k for k in likely if result[k]["mediaType"] == "tv" and not imdb_of(result[k])]
    await _prefetch([tmdb.details(clients, "tv", result[k]["id"]) for k in missing])
    for k in missing:
        try:
            learn_imdb("tv", await tmdb.details(clients, "tv", result[k]["id"]))
        except Upstream:
            pass

    # "Pas pour moi": what those titles lead to (TMDB and MovieLens) comes down a notch each time.
    pushed_down: dict[str, int] = defaultdict(int)
    for key in t.disliked or ():
        media_type, _, ref = key.partition(":")
        try:
            near = [f"{r.get('mediaType') or media_type}:{r.get('id')}" for r in (await tmdb.recommendations(clients, media_type, int(ref)))[:20]]
        except Upstream:
            near = []
        if media_type == "movie":
            near += [f"movie:{tid}" for tid, _ in movielens.similar(int(ref), 15)]
        for k in set(near):
            pushed_down[k] += 1
    for key in list(result):
        if key in (t.disliked or ()):
            del result[key]

    def final(key: str) -> float:
        r = result[key]
        buckets = {TMDB_GENRE.get(g) for g in r.get("genreIds") or []} - {None}
        return score[key] * (1 + 0.8 * _affinity(t, buckets)) * _quality(r) * _freshness(r) * 0.6 ** pushed_down.get(key, 0)

    ranked = sorted((k for k in result if acceptable(result[k], t) and final(k) > 0), key=final, reverse=True)

    # Not on the server: best first, but each source title fills at most PER_SEED_CAP places.
    used: dict[int, int] = defaultdict(int)
    to_request = []
    for k in ranked:
        if k in idx.by_key:
            continue
        seed = source[k][1]
        if used[seed] >= PER_SEED_CAP:
            continue
        used[seed] += 1
        to_request.append(result[k])

    to_request = _mix_types(to_request)

    # On the server, not watched: recommended-by-your-titles score + genre affinity + rating / fame.
    lib_scores: dict[str, float] = {}
    for key, entry in idx.by_key.items():
        if key in t.watched or key in (t.disliked or ()):
            continue
        _, item = entry.pick(user.prefs.lang)
        buckets = buckets_of_names(item.get("Genres") or [])
        rating = item.get("CommunityRating") or 6.5
        base = _affinity(t, buckets) * (0.5 + 0.06 * rating) * (1 + 0.08 * catalog.popularity(key))
        lib_scores[key] = base + (2.0 * final(key) if key in result else 0)
    on_server = [idx.by_key[k] for k in sorted(lib_scores, key=lib_scores.get, reverse=True) if lib_scores[k] > 0.15]

    # "Because you watched X": that title's own suggestions, re-ranked so known, well-rated ones come first.
    # "Because you watched…": the 3 strongest titles, but a film among them when there is a good film row to show
    # (series weigh more and would otherwise take every row).
    chosen = per_seed[:3]
    if chosen and not any(s.media_type == "movie" for s, _, _ in chosen):
        film = next((p for p in per_seed[3:] if p[0].media_type == "movie"
                     and sum(1 for k in p[1] if k in result and acceptable(result[k], t)) >= 8), None)
        if film:
            chosen = chosen[:2] + [film]
    because = []
    for s, keys, signals in chosen:
        good = [k for k in keys if k in result and acceptable(result[k], t)]
        good.sort(key=lambda k: score_for_seed(result[k], *signals[k]), reverse=True)
        because.append((s, [result[k] for k in good]))
    return Picks([library.card_from_entry(e, user) for e in on_server], to_request, because)


def _mix_types(ranked: list[dict]) -> list[dict]:
    """Films and series interleaved (at least a third of each when there are enough), each in its own best order."""
    movies = [r for r in ranked if r.get("mediaType") == "movie"]
    series = [r for r in ranked if r.get("mediaType") != "movie"]
    out: list[dict] = []
    while movies or series:
        n_movies = sum(1 for r in out if r.get("mediaType") == "movie")
        want_movie = movies and (not series or n_movies < len(out) / 3 or (ranked.index(movies[0]) < ranked.index(series[0])
                                                                           and n_movies < 2 * len(out) / 3))
        out.append(movies.pop(0) if want_movie else series.pop(0))
    return out


def score_for_seed(r: dict, rank: int | None, ml_sim: float | None = None) -> float:
    """"Because you watched X": without MovieLens, fame and rating first and TMDB's own order only as a tie-breaker
    (its order is noisy); with MovieLens (films), how much the same people liked it counts as much as the rating."""
    fame = _quality(r) * _known(r.get("voteCount") or 0) ** 2
    if ml_sim is None:
        return fame / (1 + (rank if rank is not None else 60) * 0.005)
    tmdb_part = 0.4 / (1 + rank * 0.08) if rank is not None else 0.0
    return math.sqrt(fame) * (0.3 + 1.4 * ml_sim + tmdb_part)     # sqrt: fame must not bring back the films everybody loves


def as_result(d: dict, media_type: str) -> dict:
    """TMDB details (Seerr) in the shape of a list result (what the card builders and the scoring read)."""
    learn_imdb(media_type, d)
    return {
        "id": d.get("id"), "mediaType": media_type, "title": d.get("title"), "name": d.get("name"),
        "originalTitle": d.get("originalTitle"), "originalName": d.get("originalName"),
        "posterPath": d.get("posterPath"), "backdropPath": d.get("backdropPath"), "overview": d.get("overview"),
        "releaseDate": d.get("releaseDate"), "firstAirDate": d.get("firstAirDate"), "voteAverage": d.get("voteAverage"),
        "voteCount": d.get("voteCount"), "popularity": d.get("popularity"), "originalLanguage": d.get("originalLanguage"),
        "genreIds": [g.get("id") for g in d.get("genres") or []], "mediaInfo": d.get("mediaInfo"), "imdbId": d.get("imdbId"),
    }


def _dump(value: tuple[Taste, Picks]) -> dict:
    t, p = value
    seed = lambda s: [s.media_type, s.tmdb_id, s.title, s.weight]   # noqa: E731
    return {"v": 1, "taste": {"seeds": [seed(s) for s in t.seeds], "watched": sorted(t.watched), "genres": t.genres,
                              "langs": t.langs or {}, "disliked": sorted(t.disliked or ())},
            "picks": {"on_server": p.on_server, "to_request": p.to_request,
                      "because": [[seed(s), results] for s, results in p.because]}}


def _load(data: dict) -> tuple[Taste, Picks]:
    if data.get("v") != 1:
        raise ValueError("old format")
    td, pd = data["taste"], data["picks"]
    t = Taste([Seed(*x) for x in td["seeds"]], set(td["watched"]), td["genres"], td["langs"], set(td["disliked"]))
    return t, Picks(pd["on_server"], pd["to_request"], [(Seed(*s), results) for s, results in pd["because"]])


async def for_user(clients: Clients, settings: Settings, user: User, idx: Index,
                   series_hist: "dict[int, history.SeriesHistory] | Callable[[], Awaitable[dict]]") -> tuple[Taste, Picks]:
    """Cached 30 min, then served as is while recomputed in the background, and kept on disk: the home page never
    waits for the ~3 s this takes (except the very first time for a profile and language)."""
    async def compute() -> tuple[Taste, Picks]:
        hist = series_hist if isinstance(series_hist, dict) else await series_hist()
        t = await taste(clients, user, idx, hist)
        return t, await picks(clients, user, idx, t)

    from .users import meta_lang
    ml = meta_lang(user)             # titles in French or English: not the same cards
    return await cache.swr(("reco", user.id, user.prefs.lang, ml), 1800, compute,
                           persist=(f"reco:{user.id}:{user.prefs.lang}:{ml}", _dump, _load))
