"""Free metadata sources: MusicBrainz, Discogs, Last.fm, plus Deezer and iTunes Search as
fallbacks for tracks the first three can't find. Each returns a plain dict of what it
found (or None), with the candidate's own artist/title so the caller can score the match.

Keys come from .env: DISCOGS_TOKEN, LASTFM_API_KEY. A missing key just skips that source.
Deezer and iTunes Search are official public APIs that need no key."""

from __future__ import annotations

import os
import re

from .matching import _FEAT, artist_similarity, parse, score

MB = "https://musicbrainz.org/ws/2"
DISCOGS = "https://api.discogs.com"
LASTFM = "https://ws.audioscrobbler.com/2.0/"

_LUCENE = re.compile(r'([+\-!(){}\[\]^"~*?:\\/]|&&|\|\|)')


def primary_artist(artist: str) -> str:
    """'Fred again.., I. JORDAN' -> 'Fred again..'; 'CLIPZ, Jaykae, ' -> 'CLIPZ'; drops feat.;
    keeps 'Above & Beyond' whole."""
    main = _FEAT.split(artist or "", maxsplit=1)[0]
    # Not split on "&"/"and": names like "Above & Beyond" are one act.
    parts = [p.strip() for p in re.split(r"\s*(?:,|;|/|\sx\s|\svs\.?\s)\s*", main, flags=re.I) if p.strip()]
    return parts[0] if parts else (artist or "").strip()


def _q(text: str) -> str:
    return _LUCENE.sub(r"\\\1", text or "")


def _names(credit: list) -> str:
    return "".join((c.get("name") or c.get("artist", {}).get("name", "")) + (c.get("joinphrase") or "")
                   for c in credit or [])


# --- MusicBrainz ---------------------------------------------------------------------------

def first_year(want, recs: list[dict]) -> int:
    """The earliest release among recordings that are clearly this song. MusicBrainz lists reissues
    and bootlegs as recordings of their own, so the best match alone can be decades late. A remix
    only matches its own remix, so it keeps its own year."""
    years = []
    for r in recs:
        y = (r.get("first-release-date") or "")[:4]
        if y.isdigit() and int(y) > 1900 and score(want, parse(_names(r.get("artist-credit")), r.get("title", ""))) >= 0.93:
            years.append(int(y))
    return min(years, default=0)


def saved_search(cache, artist: str, title: str, mix: str = "") -> dict:
    """What the MusicBrainz search already said about this song, from the cache only (no request)."""
    from .http import cache_key

    want = parse(artist, title, mix)
    q = f'recording:"{_q(want.title)}"'
    if want.artist:
        q += f' AND artist:"{_q(primary_artist(artist))}"'
    return cache.get("mb", cache_key(f"{MB}/recording", {"query": q, "fmt": "json", "limit": 5})) or {}

def musicbrainz(http, artist: str, title: str, mix: str = "", isrc: str = "") -> dict | None:
    """Best recording for artist/title (or ISRC), with genres, tags, ISRCs, first release
    year/country, work language and artist country."""
    want = parse(artist, title, mix, isrc=isrc)
    recs: list[dict] = []
    via_isrc = False
    if want.isrc:
        data = http.get_json(f"{MB}/isrc/{want.isrc}", {"fmt": "json", "inc": "artist-credits"}, cache_ns="mb")
        recs = data.get("recordings", []) or []
        via_isrc = bool(recs)
    if not recs:
        q = f'recording:"{_q(want.title)}"'
        if want.artist:
            q += f' AND artist:"{_q(primary_artist(artist))}"'
        data = http.get_json(f"{MB}/recording", {"query": q, "fmt": "json", "limit": 5}, cache_ns="mb")
        recs = data.get("recordings", []) or []
    best, best_score = None, 0.0
    for r in recs:
        cand = parse(_names(r.get("artist-credit")), r.get("title", ""))
        s = score(want, cand)
        if via_isrc:
            s = max(s, 0.95)  # the ISRC identifies the recording; the name check only ranks
        if s > best_score:
            best, best_score = r, s
    original = first_year(want, recs)
    if not best:
        return None
    rec = http.get_json(
        f"{MB}/recording/{best['id']}",
        {"fmt": "json", "inc": "artist-credits+genres+tags+isrcs+work-rels+releases"},
        cache_ns="mb",
    )
    if rec.get("_not_found"):
        rec = best
    genres = [g["name"] for g in sorted(rec.get("genres", []) or [], key=lambda g: -g.get("count", 0))]
    tags = [t["name"] for t in sorted(rec.get("tags", []) or [], key=lambda t: -t.get("count", 0))]
    languages = []
    for rel in rec.get("relations", []) or []:
        work = rel.get("work") or {}
        languages += work.get("languages") or ([work["language"]] if work.get("language") else [])
    releases = rec.get("releases", []) or []
    dates = sorted(r.get("date", "") for r in releases if r.get("date"))
    first = rec.get("first-release-date") or (dates[0] if dates else "")
    artist_country = artist_area = ""
    credit = rec.get("artist-credit") or best.get("artist-credit") or []
    if credit:
        aid = (credit[0].get("artist") or {}).get("id")
        if aid:
            a = http.get_json(f"{MB}/artist/{aid}", {"fmt": "json", "inc": "genres+tags"}, cache_ns="mb")
            artist_country = a.get("country") or ""
            area = a.get("area") or {}
            artist_area = area.get("name", "")
            if not artist_country and area.get("iso-3166-1-codes"):
                artist_country = area["iso-3166-1-codes"][0]
            if not genres:
                genres = [g["name"] for g in sorted(a.get("genres", []) or [], key=lambda g: -g.get("count", 0))][:3]
    return {
        "source": "musicbrainz",
        "id": rec.get("id", best.get("id")),
        "artist": _names(credit),
        "title": rec.get("title", best.get("title", "")),
        "score": round(best_score, 3),
        "genres": genres,
        "tags": tags,
        "isrcs": rec.get("isrcs", []) or [],
        "year": min((y for y in (int(first[:4]) if first[:4].isdigit() else 0, original) if y), default=0),
        "release_country": next((r.get("country") for r in releases if r.get("country")), ""),
        "languages": languages,
        "artist_country": artist_country,
        "artist_area": artist_area,
        "url": f"https://musicbrainz.org/recording/{rec.get('id', best.get('id'))}",
    }


# --- Discogs -----------------------------------------------------------------------------

def discogs(http, artist: str, title: str, mix: str = "") -> dict | None:
    token = os.environ.get("DISCOGS_TOKEN")
    if not token:
        return None
    data = http.get_json(
        f"{DISCOGS}/database/search",
        {"type": "release", "artist": primary_artist(artist), "track": parse(artist, title, mix).title, "per_page": 5},
        headers={"Authorization": f"Discogs token={token}"},
        cache_ns="discogs",
    )
    want = parse(artist, "")
    best, best_score = None, 0.0
    for r in data.get("results", []) or []:
        rel_artist = (r.get("title", "").split(" - ", 1)[0]).strip()
        rel_artist = re.sub(r"\s*\(\d+\)", "", rel_artist)
        a = artist_similarity(want, parse(rel_artist, ""))
        # The search already filtered to releases containing this track title, so the
        # artist decides; capped below a perfect score because the track itself is unverified.
        s = round(min(a * 0.9, 0.9), 3)
        if s > best_score:
            best, best_score = r, s
    if not best:
        return None
    labels = [re.sub(r"\s*\(\d+\)$", "", l) for l in best.get("label", []) or []]
    year = best.get("year") or 0
    return {
        "source": "discogs",
        "id": best.get("id"),
        "artist": best.get("title", "").split(" - ", 1)[0],
        "title": best.get("title", ""),
        "score": best_score,
        "genres": best.get("genre", []) or [],
        "styles": best.get("style", []) or [],
        "labels": labels,
        "year": int(year) if str(year).isdigit() else 0,
        "country": best.get("country", "") or "",
        "url": f"https://www.discogs.com{best['uri']}" if best.get("uri") else "",
    }


# --- Last.fm ------------------------------------------------------------------------------

_LASTFM_OFF = {"why": ""}  # set when Last.fm refuses the key for the rest of this run


def lastfm(http, artist: str, title: str, mix: str = "") -> dict | None:
    key = os.environ.get("LASTFM_API_KEY")
    if not key or not artist or _LASTFM_OFF["why"]:
        return None
    try:
        data = http.get_json(
            LASTFM,
            {"method": "track.getInfo", "artist": primary_artist(artist), "track": title, "autocorrect": 1,
             "api_key": key, "format": "json"},
            cache_ns="lastfm",
        )
    except Exception as exc:  # noqa: BLE001
        # Since late 2026 Last.fm's API needs a paid Pro subscription (error 33): treat it like a
        # missing key, not a lookup error, so tracks aren't retried on every run.
        body = getattr(exc, "body", "") or ""
        if getattr(exc, "status", 0) in (401, 403) and ('"error":33' in body or "Pro Required" in body
                                                       or '"error":10' in body or '"error":26' in body):
            _LASTFM_OFF["why"] = body[:200]
            return None
        raise
    t = data.get("track")
    if not t:
        return None
    cand_artist = (t.get("artist") or {}).get("name", "") if isinstance(t.get("artist"), dict) else str(t.get("artist", ""))
    s = score(parse(artist, title, mix), parse(cand_artist, t.get("name", ""), mix))
    tags = [x.get("name", "") for x in ((t.get("toptags") or {}).get("tag") or []) if x.get("name")]
    if not tags:
        # Last.fm returns an entry for almost any artist/title it has seen scrobbled, so an
        # entry with no community tags is weak evidence: at most "needs review" on its own.
        s = min(s, 0.75)
    return {
        "source": "lastfm",
        "artist": cand_artist,
        "title": t.get("name", ""),
        "score": s,
        "tags": tags,
        "album": ((t.get("album") or {}).get("title") or ""),
        "url": t.get("url", ""),
    }


# --- Deezer (official public API, no key) ---------------------------------------------------
# Deezer's search tolerates messy text, so it resolves scrambled tags into the real
# artist/title/ISRC; the other sources are then asked again with those. Genres are album-level.

DEEZER = "https://api.deezer.com"


def _deezer_query(artist: str, title: str, mix: str) -> list[dict]:
    core = parse(artist, title, mix)
    qs = []
    if artist:
        qs.append({"q": f'artist:"{primary_artist(artist)}" track:"{_BRACKETS_RE.sub(" ", title).split(" - ")[0].strip()}"'})
    qs.append({"q": " ".join(x for x in (primary_artist(artist) if artist else "", core.title) if x)})
    return qs


_BRACKETS_RE = re.compile(r"[\(\[][^\)\]]*[\)\]]")


def deezer(http, readings: list[tuple[str, str, str, str]]) -> dict | None:
    """Best Deezer track across the given readings of the tags, with ISRC, album genres,
    label and year. `found_as` says which reading matched."""
    best, best_score, best_how, best_want = None, 0.0, "", None
    for how, artist, title, mix in readings:
        want = parse(artist, title, mix)
        for params in _deezer_query(artist, title, mix):
            data = http.get_json(f"{DEEZER}/search", {**params, "limit": 10}, cache_ns="deezer")
            for r in data.get("data", []) or []:
                cand = parse((r.get("artist") or {}).get("name", ""), r.get("title", ""))
                s = score(want, cand)
                if s > best_score:
                    best, best_score, best_how, best_want = r, s, how, (artist, title, mix)
            if best_score >= 0.95:
                break
        if best_score >= 0.95:
            break
    if not best:
        return None
    tr = http.get_json(f"{DEEZER}/track/{best['id']}", None, cache_ns="deezer")
    if tr.get("_not_found") or tr.get("error"):
        tr = best
    # Score again with every credited artist (the search result lists only the main one).
    credited = list(dict.fromkeys(c.get("name", "").strip() for c in tr.get("contributors", []) or [] if c.get("name")))
    credited = [n for i, n in enumerate(credited) if n.lower() not in {m.lower() for m in credited[:i]}]
    names = ", ".join(credited) or (best.get("artist") or {}).get("name", "")
    s = max(best_score, score(parse(*best_want), parse(names, tr.get("title", best.get("title", "")))))
    album_id = (tr.get("album") or best.get("album") or {}).get("id")
    album = http.get_json(f"{DEEZER}/album/{album_id}", None, cache_ns="deezer") if album_id else {}
    genres = [g.get("name", "") for g in ((album.get("genres") or {}).get("data") or []) if g.get("name")]
    date = tr.get("release_date") or album.get("release_date") or ""
    return {
        "source": "deezer",
        "id": best.get("id"),
        "artist": names,
        "title": tr.get("title", best.get("title", "")),
        "score": round(s, 3),
        "isrc": (tr.get("isrc") or "").upper(),
        "genres": genres,
        "label": album.get("label", "") or "",
        "year": int(date[:4]) if date[:4].isdigit() else 0,
        "found_as": best_how,
        "reading": list(best_want),  # the (artist, title, mix) reading that matched
        "url": tr.get("link") or best.get("link", ""),
    }


# --- iTunes Search (official, no key) --------------------------------------------------------

ITUNES = "https://itunes.apple.com/search"


def itunes(http, readings: list[tuple[str, str, str, str]]) -> dict | None:
    """A genre of last resort: Apple's primary genre for the best matching song."""
    best, best_score, best_how = None, 0.0, ""
    for how, artist, title, mix in readings[:3]:
        want = parse(artist, title, mix)
        term = " ".join(x for x in (primary_artist(artist) if artist else "", want.title) if x)
        data = http.get_json(ITUNES, {"term": term, "entity": "song", "limit": 10, "media": "music"}, cache_ns="itunes")
        for r in data.get("results", []) or []:
            s = score(want, parse(r.get("artistName", ""), r.get("trackName", "")))
            if s > best_score:
                best, best_score, best_how = r, s, how
        if best_score >= 0.95:
            break
    if not best:
        return None
    date = best.get("releaseDate") or ""
    return {
        "source": "itunes",
        "artist": best.get("artistName", ""),
        "title": best.get("trackName", ""),
        "score": round(best_score, 3),
        "genres": [best["primaryGenreName"]] if best.get("primaryGenreName") else [],
        "year": int(date[:4]) if date[:4].isdigit() else 0,
        "found_as": best_how,
        "url": best.get("trackViewUrl", ""),
    }
