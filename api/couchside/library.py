"""The user's Jellyfin library, merged across the versions' libraries by TMDB id, and card builders."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from . import art, frtext
from .cache import cache
from .clients import Clients
from .users import User

TMDB_IMG = "https://image.tmdb.org/t/p"
FIELDS = "ProviderIds,DateCreated,Genres,OriginalTitle,SortName,PrimaryImageAspectRatio,Overview,OfficialRating"


@dataclass
class Entry:
    key: str                                   # "movie:603", "tv:1416" or "jf:<id>" without TMDB id
    media_type: str                            # "movie" | "tv"
    tmdb: int | None
    versions: dict[str, dict] = field(default_factory=dict)   # lang -> Jellyfin item

    def pick(self, lang: str) -> tuple[str, dict]:
        if lang in self.versions:
            return lang, self.versions[lang]
        other = next(iter(self.versions))
        return other, self.versions[other]


@dataclass
class Index:
    by_key: dict[str, Entry]
    by_jf: dict[str, Entry]                    # Jellyfin item id -> entry
    by_provider: dict[str, int]                # "tvdb:123" / "imdb:tt1" -> tmdb id (series and movies)


def key_of(media_type: str, tmdb: int | None, jf_id: str) -> str:
    return f"{media_type}:{tmdb}" if tmdb else f"jf:{jf_id}"


async def index(clients: Clients, user: User) -> Index:
    async def build() -> Index:
        by_key: dict[str, Entry] = {}
        by_jf: dict[str, Entry] = {}
        by_provider: dict[str, int] = {}
        for lib in user.visible_libraries:
            kind = "Movie" if lib.kind == "movies" else "Series"
            data = await clients.jf_get(
                user.token, "/Items", userId=user.id, parentId=lib.id, recursive="true",
                includeItemTypes=kind, fields=FIELDS + (",RecursiveItemCount" if kind == "Series" else ""), enableUserData="true",
                enableImageTypes="Primary,Backdrop,Thumb,Logo", imageTypeLimit=1,
            )
            media_type = "movie" if kind == "Movie" else "tv"
            for item in data.get("Items", []):
                if kind == "Series" and item.get("RecursiveItemCount") == 0:
                    continue        # every episode was deleted: the series can be requested again
                ids = {k.lower(): v for k, v in (item.get("ProviderIds") or {}).items()}
                tmdb = int(ids["tmdb"]) if str(ids.get("tmdb", "")).isdigit() else None
                if tmdb:
                    for p in ("tvdb", "imdb"):
                        if ids.get(p):
                            by_provider[f"{p}:{ids[p]}"] = tmdb
                key = key_of(media_type, tmdb, item["Id"])
                entry = by_key.setdefault(key, Entry(key, media_type, tmdb))
                entry.versions.setdefault(lib.lang, item)
                by_jf[item["Id"]] = entry
        frtext.ensure(clients, list(by_key))
        art.ensure_library(clients, user.token, [(k, next(iter(e.versions.values()))["Id"]) for k, e in by_key.items()])
        art.ensure_tmdb_en(clients, list(by_key))       # English titles / synopses (a VF copy may carry French ones)
        from . import sagas                             # which films belong to a saga (part 2 of 3…)
        sagas.ensure(clients, [(k, e.tmdb) for k, e in by_key.items() if e.media_type == "movie" and e.tmdb])
        return Index(by_key, by_jf, by_provider)

    return await cache.get(("index", user.token, tuple(lib.lang for lib in user.visible_libraries)), 120, build)


def invalidate(user: User) -> None:
    cache.invalidate(lambda k: k[:2] == ("index", user.token))


# ---------- genres (Jellyfin/TMDB English names → French, as shown everywhere in the apps) ----------

GENRE_FR = {
    "Comedy": "Comédie", "Drama": "Drame", "Action & Adventure": "Action & Aventure", "Adventure": "Aventure",
    "Sci-Fi & Fantasy": "Science-Fiction & Fantastique", "Science Fiction": "Science-Fiction", "Fantasy": "Fantastique",
    "Mystery": "Mystère", "Horror": "Horreur", "Family": "Familial", "Kids": "Enfants", "Documentary": "Documentaire",
    "History": "Histoire", "War": "Guerre", "War & Politics": "Guerre & Politique", "Music": "Musique",
    "Reality": "Téléréalité", "Soap": "Feuilleton", "Talk": "Talk-show", "News": "Actualités", "TV Movie": "Téléfilm",
    "Animation": "Animation", "Crime": "Crime", "Romance": "Romance", "Thriller": "Thriller", "Western": "Western",
    "Action": "Action", "Biography": "Biographie", "Sport": "Sport", "Musical": "Comédie musicale",
}


# French names are the genres' keys inside Couchside (filters, groups); English profiles see them in English.
GENRE_EN = {fr: en for en, fr in GENRE_FR.items()} | {
    "Science-Fiction & Fantastique": "Sci-Fi & Fantasy", "SF & Fantastique": "Sci-Fi & Fantasy",
    "Action & Aventure": "Action & Adventure", "Guerre & Politique": "War & Politics", "Comédie musicale": "Musical"}
GENRE_KEY = {en: fr for fr, en in GENRE_EN.items()} | {"Sci-Fi & Fantasy": "SF & Fantastique"}


def genre_label(genre: str) -> str:
    """A genre key as the profile reads it."""
    from .i18n import LANG
    return GENRE_EN.get(genre, genre) if LANG.get() == "en" else genre


def genre_key(label: str) -> str:
    """Back from what the profile picked to the genre key (French names are keys already)."""
    return GENRE_KEY.get(label, label)


def genres_fr_list(item: dict) -> list[str]:
    """The item's genre keys."""
    out: list[str] = []
    for g in item.get("Genres") or []:
        fr = GENRE_FR.get(g, g)
        if fr not in out:
            out.append(fr)
    return out


def genre_labels(item: dict) -> list[str]:
    return [genre_label(g) for g in genres_fr_list(item)]


# ---------- images ----------

def jf_image(item: dict, kind: str = "Primary", height: int = 450) -> str | None:
    """Relative Jellyfin image path; the client prefixes the Jellyfin base URL it is using."""
    tags = item.get("ImageTags") or {}
    if kind == "Backdrop":
        if item.get("BackdropImageTags"):
            return f"/Items/{item['Id']}/Images/Backdrop/0?maxWidth=1280&quality=80&tag={item['BackdropImageTags'][0]}"
        if item.get("ParentBackdropItemId") and item.get("ParentBackdropImageTags"):
            return (f"/Items/{item['ParentBackdropItemId']}/Images/Backdrop/0?maxWidth=1280&quality=80"
                    f"&tag={item['ParentBackdropImageTags'][0]}")
        return None
    if kind == "Logo":
        # Title logo (transparent PNG), shown instead of the title text.
        if "Logo" in tags:
            return f"/Items/{item['Id']}/Images/Logo?maxWidth=640&maxHeight=260&tag={tags['Logo']}"
        if item.get("ParentLogoItemId") and item.get("ParentLogoImageTag"):
            return f"/Items/{item['ParentLogoItemId']}/Images/Logo?maxWidth=640&maxHeight=260&tag={item['ParentLogoImageTag']}"
        return None
    if kind in tags:
        return f"/Items/{item['Id']}/Images/{kind}?fillHeight={height}&quality=90&tag={tags[kind]}"
    if kind == "Primary" and item.get("SeriesId") and item.get("SeriesPrimaryImageTag"):
        return f"/Items/{item['SeriesId']}/Images/Primary?fillHeight={height}&quality=90&tag={item['SeriesPrimaryImageTag']}"
    return None


def tmdb_image(path: str | None, size: str = "w342") -> str | None:
    if path and path.startswith("http"):     # Seerr already gives some (season stills) as full URLs, full size
        return path.replace("/t/p/original/", f"/t/p/{size}/").replace(f"/t/p/{size}//", f"/t/p/{size}/")
    return f"{TMDB_IMG}/{size}{path}" if path else None


# ---------- cards ----------

def _saga(key: str) -> dict | None:
    if not key.startswith("movie:"):
        return None
    from . import sagas
    return sagas.badge(key)


def rating_of(item: dict) -> float | None:
    """The title's rating out of 10: IMDb's, else Jellyfin's community rating (TMDB)."""
    r = imdb_score(item)
    return r if r is not None else (item.get("CommunityRating") or None)


def imdb_score(item: dict) -> float | None:
    """IMDb rating of a Jellyfin item (IMDb's public dataset, see imdb.py), or None (rating_of() falls back)."""
    from . import imdb
    ids = {k.lower(): v for k, v in (item.get("ProviderIds") or {}).items()}
    r = imdb.rating(ids.get("imdb"))
    return r["rating"] if r else None


def localized(key: str, user: User, title: str | None, overview: str | None) -> tuple[str | None, str | None]:
    """Title and synopsis in the profile's language: French from TMDB (frtext), English as Jellyfin has them."""
    from .users import meta_lang
    if meta_lang(user, frtext.original(key)) == "fr":     # French originals too (a French film in a VO profile)
        return frtext.title(key) or title, frtext.overview(key) or overview
    en = art.tmdb_en(key)
    return en.get("title") or title, en.get("overview") or overview


def pictures(key: str, user: User) -> dict:
    """Poster / logo / thumb in the profile's language (art.py), when known."""
    from .users import meta_lang
    return art.library_art(key, meta_lang(user, frtext.original(key)))


def card_from_entry(entry: Entry, user: User, **extra: Any) -> dict:
    lang, item = entry.pick(user.prefs.lang)
    ud = item.get("UserData") or {}
    title, overview = localized(entry.key, user, item.get("Name"), item.get("Overview"))
    pics = pictures(entry.key, user)
    card = {
        "key": entry.key,
        "mediaType": entry.media_type,
        "tmdbId": entry.tmdb,
        "title": title,
        "year": item.get("ProductionYear"),
        "poster": pics.get("poster") or jf_image(item),
        "backdrop": jf_image(item, "Backdrop"),
        "logo": pics.get("logo") or jf_image(item, "Logo"),
        "overview": overview,
        "genres": genre_labels(item)[:3],
        "officialRating": item.get("OfficialRating"),
        "imdbRating": imdb_score(item),
        "rating": item.get("CommunityRating"),
        "saga": _saga(entry.key),
        "jellyfinId": item["Id"],
        "versions": {k: v["Id"] for k, v in entry.versions.items()},
        "lang": lang,
        "status": "available",
        "played": bool(ud.get("Played")),
        "playedPct": round((ud.get("PlayedPercentage") or 0) / 100, 3),
        "unplayed": ud.get("UnplayedItemCount"),
    }
    card.update(extra)
    return card


def card_from_jf_item(item: dict, idx: Index, user: User, **extra: Any) -> dict:
    """Episode or other item straight from Jellyfin (Resume, Next up, ...)."""
    ud = item.get("UserData") or {}
    entry = idx.by_jf.get(item.get("SeriesId") or item["Id"])
    is_ep = item.get("Type") == "Episode"
    base = entry.pick(user.prefs.lang)[1] if entry and entry.versions else item   # the film / the series
    sub = None
    if is_ep:
        sub = f"S{item.get('ParentIndexNumber', 0)}·E{item.get('IndexNumber', 0)} · {item.get('Name')}"
    pics = pictures(entry.key, user) if entry else {}
    title, overview = localized(entry.key, user, base.get("Name"), base.get("Overview")) if entry else (
        item.get("SeriesName") if is_ep else item.get("Name"), item.get("Overview"))
    card = {
        "key": entry.key if entry else f"jf:{item['Id']}",
        "mediaType": "tv" if is_ep or item.get("Type") == "Series" else "movie",
        "tmdbId": entry.tmdb if entry else None,
        "title": title,
        "subtitle": sub,
        # An episode's ProductionYear is its air year; the card describes the series.
        "year": (next(iter(entry.versions.values())).get("ProductionYear") if entry and entry.versions else None)
                if is_ep else item.get("ProductionYear"),
        # An episode's card shows the series (poster, art, logo); its own still is "still".
        "poster": pics.get("poster") or (jf_image(base, "Primary") if is_ep and base is not item else jf_image(item, "Primary")),
        "thumb": (pics.get("thumb") if not is_ep else None) or jf_image(item, "Thumb") or jf_image(item, "Backdrop")
                 or jf_image(item, "Primary", 300),
        "still": jf_image(item, "Primary", 300) if is_ep else None,
        "backdrop": jf_image(item, "Backdrop") or jf_image(base, "Backdrop"),
        "logo": pics.get("logo") or jf_image(base, "Logo"),
        "overview": overview,
        "genres": genre_labels(base)[:3],
        "imdbRating": imdb_score(base),
        "jellyfinId": item["Id"],
        "status": "available",
        "played": bool(ud.get("Played")),
        "playedPct": round((ud.get("PlayedPercentage") or 0) / 100, 3),
        "kind": "episode" if is_ep else "item",
    }
    card.update(extra)
    return card


SETTINGS = None            # config.Settings (set by main.boot())
DEFAULT = "main"           # the first version (set by main.boot())


def version_of(media_type: str | None, server_id: int | None) -> str:
    return SETTINGS.version_of(media_type, server_id) if SETTINGS else DEFAULT


def requested_langs(info: dict, media_type: str | None = None) -> set[str]:
    """Languages Seerr has a live request for. Seerr's status is per title, not per version: a request for one version made the
    title look "requested" for the profiles of the other version, who then could not ask for it."""
    reqs = info.get("requests")
    if reqs is not None:
        return {version_of(r.get("type") or media_type, r.get("serverId")) for r in reqs if r.get("status") in (1, 2)}
    if info.get("status") in (2, 3, 4) or info.get("downloadStatus"):     # lists: no requests, the server that has it
        return {version_of(info.get("mediaType") or media_type, info.get("serviceId"))}
    return set()


def direct_langs(media_type: str, tmdb_id: int) -> set[str]:
    """Languages someone asked for straight in Radarr/Sonarr (when Seerr refused a second version)."""
    from . import store
    return {r[0] for r in store.query("SELECT lang FROM direct_requests WHERE media_type=? AND tmdb_id=?", (media_type, tmdb_id))}


def requested_for(user: User, media_type: str, tmdb_id: int, info: dict) -> bool:
    """Is the version this person watches (their language) already requested?"""
    return user.prefs.lang in requested_langs(info, media_type) | direct_langs(media_type, tmdb_id)


def card_from_tmdb(result: dict, idx: Index, user: User, **extra: Any) -> dict:
    """A TMDB result (from Seerr). If it is already in the user's library, it becomes a library card."""
    media_type = result.get("mediaType") or ("tv" if "firstAirDate" in result or "name" in result else "movie")
    key = f"{media_type}:{result['id']}"
    if key in idx.by_key:
        return card_from_entry(idx.by_key[key], user, **extra)
    date = result.get("releaseDate") or result.get("firstAirDate") or ""
    info = result.get("mediaInfo") or {}
    status = "missing"
    if requested_for(user, media_type, result["id"], info):
        status = "downloading" if info.get("downloadStatus") else "requested"
    from .users import meta_lang
    title = result.get("title") or result.get("name")
    poster_path = result.get("posterPath")
    # TMDB lists come in the instance's language (tmdb.LANG): for English readers, TMDB's English title and poster
    # (art.py, filled in the background), French originals excepted.
    if meta_lang(user, result.get("originalLanguage")) == "en":
        en = art.tmdb_en(key)
        if en:
            title, poster_path = en.get("title") or title, en.get("poster") or poster_path
        else:
            art.ensure_tmdb_en(None, [key])
            if result.get("originalLanguage") == "en":
                title = result.get("originalTitle") or result.get("originalName") or title
    card = {
        "key": key,
        "mediaType": media_type,
        "tmdbId": result["id"],
        "title": title,
        "year": int(date[:4]) if date[:4].isdigit() else None,
        "poster": tmdb_image(poster_path),
        "backdrop": tmdb_image(result.get("backdropPath"), "w780"),
        "jellyfinId": None,
        "status": status,
        "rating": result.get("voteAverage"),
        "overview": result.get("overview") or None,
        "saga": _saga(key),
    }
    card.update(extra)
    return card
