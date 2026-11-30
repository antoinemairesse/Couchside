"""Search as you type: title matching (catalog), people (actors, directors) and studios / channels."""
from __future__ import annotations

from conftest import SEERR
from couchside import catalog, people, studios


# ---------- catalog ----------

def test_norm_strips_accents_and_punctuation():
    """norm() lowercases, drops accents and punctuation, single spaces."""
    assert catalog.norm("L'Été meurtrier") == "l ete meurtrier"
    assert catalog.norm("  Spider-Man:  No Way Home ") == "spider man no way home"
    assert catalog.norm(None) == ""


def test_match_level_prefix_words_initials_substring():
    """3 = name starts with the query, 2 = word prefixes or initials, 1 = substring (4+ letters), 0 = no."""
    assert catalog.match_level(["breaking bad"], "bre") == 3
    assert catalog.match_level(["the dark knight"], "dark kni") == 2
    assert catalog.match_level(["game of thrones"], "got") == 2
    assert catalog.match_level(["avengers"], "enge") == 1
    assert catalog.match_level(["avengers"], "eng") == 0
    assert catalog.match_level(["breaking bad"], "") == 0


def test_match_level_best_of_names():
    """The original title counts too: any name may match."""
    assert catalog.match_level(["le voyage de chihiro", "spirited away"], "spiri") == 3


# ---------- people ----------

def test_person_first_name_alone_is_not_a_match():
    """"tom" does not name Tom Hanks: one query word must start the surname."""
    assert people._match("Tom Hanks", "tom") is None


def test_person_surname_and_full_name():
    """The surname alone is a weak match; the whole name, last word possibly unfinished, a strong one."""
    assert people._match("Tom Hanks", "hanks") == "surname"
    assert people._match("Steven Spielberg", "spielb") == "surname"
    assert people._match("Tom Hanks", "tom hanks") == "full"
    assert people._match("Christopher Nolan", "christopher nol") == "full"


def test_person_every_query_word_must_match():
    """A query word that starts no word of the name rules the person out."""
    assert people._match("Tom Hanks", "tom cruise") is None


def _person(name: str, popularity: float, **kw) -> dict:
    return {"mediaType": "person", "name": name, "popularity": popularity, "id": hash(name) % 1000, **kw}


def test_match_keeps_famous_namesakes_on_full_name():
    """A full name keeps namesakes at least 40% as famous as the first, at most two; unknowns and adults are out."""
    results = [_person("Chris Evans", 10), _person("Chris Evans", 5), _person("Chris Evans", 1),
               _person("Chris Evans", 50, adult=True), _person("Chris Evans", 0.1),
               {"mediaType": "movie", "title": "Chris Evans", "popularity": 99}]
    found = people.match(results, "Chris Evans")
    assert [(p["popularity"], kind) for p, kind in found] == [(10, "full"), (5, "full")]


def test_match_surname_only_keeps_one():
    """A surname alone keeps only the most famous person of that name."""
    found = people.match([_person("Maggie Smith", 10), _person("Will Smith", 20)], "smith")
    assert [(p["name"], kind) for p, kind in found] == [("Will Smith", "surname")]


def test_match_full_beats_surname():
    """A full-name match wins over a more famous person the query only partly names."""
    found = people.match([_person("Will Jaden Smith", 30), _person("Will Smith", 20)], "will smith")
    assert [(p["name"], kind) for p, kind in found] == [("Will Smith", "full")]


# ---------- studios ----------

def test_known_studio_aliases_and_prefix():
    """Listed studios answer to their aliases, accents ignored, and to a 4+ letter prefix."""
    assert studios.known("Disney").name == "Disney"
    assert studios.known("ghib").name == "Studio Ghibli"
    assert studios.known("Pathé").name == "Pathé"
    assert studios.known("pixar").name == "Pixar"
    assert studios.known("pix") is None
    assert studios.known("") is None
    assert studios.known("my own studio") is None


def test_for_details_prefers_channel_and_listed_studio():
    """Title pages name the channel of a series, else listed studios, else the first company."""
    tv = {"networks": [{"id": 213, "name": "Netflix, Inc."}], "productionCompanies": [{"id": 999, "name": "Foo Films"}]}
    assert studios.for_details(tv, "tv") == ["Netflix"]
    chihiro = {"productionCompanies": [{"id": 888, "name": "Tokuma Shoten"}, {"id": 10342, "name": "Studio Ghibli"}]}
    assert studios.for_details(chihiro, "movie") == ["Studio Ghibli"]
    unlisted = {"productionCompanies": [{"id": 888, "name": "Tokuma Shoten"}, {"id": 889, "name": "dentsu"}]}
    assert studios.for_details(unlisted, "movie") == ["Tokuma Shoten"]
    assert studios.for_details({}, "movie") == []


async def test_scored_listed_studio(clients, upstream):
    """A listed studio's titles come from Seerr's studio pages, with the full bonus; adult / posterless ones are out."""
    upstream.on("GET", SEERR + "/api/v1/discover/movies/studio/10342", {"studio": {"name": "Studio Ghibli"}, "results": [
        {"id": 129, "posterPath": "/p.jpg", "voteCount": 999, "popularity": 50},
        {"id": 130, "posterPath": None},
        {"id": 131, "posterPath": "/a.jpg", "adult": True}]})
    shown, names, found = await studios.scored(clients, "ghibli")
    assert shown == {"name": "Studio Ghibli", "listed": True}
    assert names == ["Studio Ghibli"]
    assert list(found) == ["movie:129"]
    score, title = found["movie:129"]
    assert score == catalog.score_pop(title) + studios.BONUS


async def test_scored_unlisted_company_needs_three_titles(clients, upstream):
    """An exact company name with fewer than 3 titles is not worth a studio row."""
    upstream.on("GET", SEERR + "/api/v1/search/company", {"results": [{"id": 888, "name": "Tokuma Shoten"}]})
    upstream.on("GET", SEERR + "/api/v1/discover/movies/studio/888", {"results": [
        {"id": 1, "posterPath": "/1.jpg"}, {"id": 2, "posterPath": "/2.jpg"}]})
    assert await studios.scored(clients, "Tokuma Shoten") == (None, [], {})


async def test_scored_unknown_query(clients, upstream):
    """A query naming no studio gives nothing (and Seerr errors are swallowed)."""
    assert await studios.scored(clients, "zzzz qqqq") == (None, [], {})
