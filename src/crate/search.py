"""Search the library by artist, title, bucket, tag, quality grade, origin or language.

Words that name a language ("japanese"), a country ("mexico", "japan") or a grade
("transcode", "lossless") become filters; everything else must appear in the track's text
(artist, title, mix, genre, bucket, hashtags, vibes). Example: "japanese house",
"spanish peak-time", "lossless techno"."""

from __future__ import annotations

from .buckets import hashtag
from .matching import fold
from .origin import COUNTRY_NAMES, LANGUAGE_NAMES
from .quality import GRADES, cached_result
from .tagger import final_origin, results_for

_LANG_WORDS = {v: k for k, v in LANGUAGE_NAMES.items()} | {"chinese": "zho"}
_COUNTRY_WORDS = {v.replace("-", " "): k for k, v in COUNTRY_NAMES.items()} | {
    "us": "US", "america": "US", "united states": "US", "england": "GB", "britain": "GB",
    "south korea": "KR", "puerto rico": "PR", "south africa": "ZA"}
_GRADE_WORDS = {"lossless": "Lossless", "320": "True 320", "true": "True 320", "transcode": "Likely transcode",
                "transcodes": "Likely transcode", "suspect": "Suspect: check manually",
                "low bitrate": "Low bitrate", "lowbitrate": "Low bitrate"}


def records(tracks, cache, quality_rules: dict | None = None, config=None) -> list[dict]:
    results = results_for(tracks, cache, config)
    out = []
    for t in tracks:
        r = results.get(t.key, {})
        vibe = cache.get("vibes", t.key)
        o = final_origin(r, vibe).to_dict() if r else {}
        audit = cached_result(cache, t.path, quality_rules) if t.path else None
        tags = list(r.get("genre_tags", [])) + [hashtag(v) for v in (vibe or {}).get("vibes", [])]
        out.append({
            "artist": t.artist, "title": t.title, "mix": t.mix, "genre": t.genre,
            "bucket": r.get("bucket", ""), "tags": tags, "vibes": (vibe or {}).get("vibes", []),
            "energy": (vibe or {}).get("energy"), "country": o.get("country", ""),
            "language": o.get("language", ""), "origin_confidence": o.get("confidence", ""),
            "grade": audit["grade"] if audit else "", "rating": t.rating, "play_count": t.play_count,
            "in_rekordbox": t.in_rekordbox, "folder": t.folder, "path": t.path,
            "playlists": t.playlists, "comments": t.comments,
        })
    return out


def _parse_query(query: str) -> tuple[dict, list[str]]:
    q = fold(query)
    filters: dict = {}
    # Multi-word names first ("south korea", "low bitrate").
    for table, key in ((_COUNTRY_WORDS, "country"), (_GRADE_WORDS, "grade"), (_LANG_WORDS, "language")):
        for word in sorted(table, key=len, reverse=True):
            w = fold(word)
            if w and f" {w} " in f" {q} " and key not in filters:
                filters[key] = table[word]
                q = f" {q} ".replace(f" {w} ", " ").strip()
    return filters, [w for w in q.split() if w]


def search(recs: list[dict], query: str, limit: int = 25) -> dict:
    filters, words = _parse_query(query)
    hits = []
    for r in recs:
        if "language" in filters and r["language"] != filters["language"]:
            # "japanese house" should also find Japanese-made instrumentals.
            if not (filters["language"] == "jpn" and r["country"] == "JP"):
                continue
        if "country" in filters and r["country"] != filters["country"]:
            continue
        if "grade" in filters and r["grade"] != filters["grade"]:
            continue
        text = fold(" ".join([r["artist"], r["title"], r["mix"], r["genre"], r["bucket"], r["comments"],
                              " ".join(r["tags"]), " ".join(r["vibes"])]))
        compact = text.replace(" ", "")
        if all(w in text or w.replace(" ", "") in compact for w in words):
            score = sum(3 for w in words if w in fold(r["artist"] + " " + r["title"])) + r["rating"] + min(r["play_count"], 20) / 5
            hits.append((score, r))
    hits.sort(key=lambda x: -x[0])
    keep = ["artist", "title", "mix", "bucket", "tags", "energy", "country", "language", "grade", "rating",
            "play_count", "in_rekordbox", "folder", "path"]
    return {"query": query, "filters": filters, "words": words, "total": len(hits),
            "tracks": [{k: r[k] for k in keep} for _, r in hits[:limit]]}


def grade_of(grade: str) -> str:
    return grade if grade in GRADES else ""
