"""Map detailed genres/styles/tags to ONE main bucket from buckets.toml, and turn the details
into #hashtags for the Comments field."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .matching import fold


def hashtag(text: str, prefix: str = "") -> str:
    """'Melodic House & Techno' -> '#melodic-house-and-techno', 'J-Pop' -> '#j-pop';
    with prefix 'from-': '#from-japan'."""
    slug = re.sub(r"\s+", "-", fold(text))
    return f"#{prefix}{slug}" if slug else ""


# The styles offered as one-click filters in the app and as Rekordbox playlists.
MAIN_STYLES = {
    "house": "House", "techno": "Techno", "trance": "Trance", "disco": "Disco", "funk": "Funk", "soul": "Soul",
    "r-and-b": "R&B", "hip-hop": "Hip-Hop", "pop": "Pop", "k-pop": "K-Pop", "j-pop": "J-Pop",
    "indie": "Indie", "rock": "Rock", "jazz": "Jazz",
}


def has_style(tags: list[str], style: str) -> bool:
    """A style covers its subgenres: "disco" includes #nu-disco. Same rule as hasStyle() in the app."""
    return any(f"-{style}-" in f"-{t.lstrip('#')}-" for t in tags) or (style == "r-and-b" and "#rnb" in tags)


def decade(year: int) -> str:
    return "" if not year else "Before 1970" if year < 1970 else f"{year // 10 * 10}s"


@dataclass
class BucketResult:
    bucket: str = ""
    weights: dict[str, float] = field(default_factory=dict)
    mapped: list[str] = field(default_factory=list)  # detailed genres that matched a bucket
    unmapped: list[str] = field(default_factory=list)  # genre-like tags that matched nothing


class Buckets:
    def __init__(self, settings: dict):
        self.names: list[str] = []
        self.lookup: dict[str, str] = {}
        self.family: dict[str, str] = {}  # bin -> the bin it competes together with
        for b in settings.get("bucket", []):
            self.names.append(b["name"])
            self.family[b["name"]] = b.get("family") or b["name"]
            self.lookup.setdefault(fold(b["name"]), b["name"])
            for g in b.get("genres", []):
                self.lookup.setdefault(fold(g), b["name"])
        self.ignore = {fold(t) for t in settings.get("ignore", {}).get("tags", [])}
        h = settings.get("holiday", {})
        self.holiday_bucket = h.get("bucket", "") if h.get("enabled") and h.get("bucket") in self.names else ""
        self._holiday = {k: [fold(w) for w in h.get(k, [])] for k in ("words", "except")}
        self._holiday_songs = {fold(s) for s in h.get("songs", [])}
        self.throwbacks = settings.get("throwbacks", {})

    def classify(self, weighted_tags: list[tuple[str, float]], year: int = 0) -> BucketResult:
        """weighted_tags: (tag, weight) in priority order. Returns the winning bucket."""
        res = BucketResult()
        seen: set[str] = set()
        for tag, weight in weighted_tags:
            f = fold(tag)
            if not f or f in seen or f in self.ignore:
                continue
            seen.add(f)
            bucket = self.lookup.get(f)
            if bucket:
                res.weights[bucket] = res.weights.get(bucket, 0) + weight
                if f != fold(bucket):
                    res.mapped.append(tag)
            else:
                res.unmapped.append(tag)
        if res.weights:
            totals: dict[str, float] = {}
            for name, w in res.weights.items():
                totals[self.family[name]] = totals.get(self.family[name], 0) + w
            best = max(totals.values())
            winner = next(self.family[n] for n in self.names if totals.get(self.family[n]) == best)
            own = {n: w for n, w in res.weights.items() if self.family[n] == winner}
            top = max(own.values())
            res.bucket = next(n for n in self.names if own.get(n) == top)
        tb = self.throwbacks
        if (res.bucket and tb.get("enabled") and year and year < int(tb.get("year_before", 0))
                and res.bucket in tb.get("from_buckets", [])):
            res.bucket = tb.get("bucket", res.bucket)
        return res

    def is_holiday(self, artist: str, title: str, album: str = "", tags: list[str] = ()) -> bool:
        """A holiday song by its lookup genres, its title or album, or the owner's song list."""
        if not self.holiday_bucket:
            return False
        if any(self.lookup.get(fold(t)) == self.holiday_bucket for t in tags):
            return True
        name, text = fold(title), f" {fold(title)} | {fold(album)} "

        def has(word: str) -> bool:
            return f" {word} " in text if word.isascii() else word in text  # no spaces in Japanese

        if any(map(has, self._holiday["except"])):
            return False
        return any(map(has, self._holiday["words"])) or f"{fold(artist)} {name}" in self._holiday_songs

    def is_bucket(self, genre: str) -> bool:
        return genre in self.names


def collect_tags(found: dict, existing_genre: str = "") -> list[tuple[str, float]]:
    """Genre evidence from lookups, most specific and reliable first."""
    out: list[tuple[str, float]] = []
    d = found.get("discogs") or {}
    out += [(s, 3.0) for s in d.get("styles", [])]
    out += [(g, 1.5) for g in d.get("genres", [])]
    mb = found.get("musicbrainz") or {}
    out += [(g, 2.5) for g in mb.get("genres", [])[:5]]
    out += [(t, 1.0) for t in mb.get("tags", [])[:5]]
    lf = found.get("lastfm") or {}
    out += [(t, max(2.0 - i * 0.25, 0.5)) for i, t in enumerate(lf.get("tags", [])[:6])]
    # Deezer (album-level) and iTunes genres are broad ("Dance", "Hip-Hop/Rap"): weak evidence.
    out += [(g, 1.0) for g in (found.get("deezer") or {}).get("genres", [])[:3]]
    out += [(g, 1.0) for g in (found.get("itunes") or {}).get("genres", [])[:1]]
    if existing_genre:
        for g in re.split(r"\s*[/,;]\s*", existing_genre):
            if g:
                out.append((g, 1.5))
    return out
