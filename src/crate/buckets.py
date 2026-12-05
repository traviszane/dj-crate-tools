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
        for b in settings.get("bucket", []):
            self.names.append(b["name"])
            self.lookup.setdefault(fold(b["name"]), b["name"])
            for g in b.get("genres", []):
                self.lookup.setdefault(fold(g), b["name"])
        self.ignore = {fold(t) for t in settings.get("ignore", {}).get("tags", [])}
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
            top = max(res.weights.values())
            res.bucket = next(n for n in self.names if res.weights.get(n) == top)
        tb = self.throwbacks
        if (res.bucket and tb.get("enabled") and year and year < int(tb.get("year_before", 0))
                and res.bucket in tb.get("from_buckets", [])):
            res.bucket = tb.get("bucket", res.bucket)
        return res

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
