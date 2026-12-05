"""Matching: normalize artist/title/mix, then score how likely two tracks are the same recording.

Used everywhere a track is compared: metadata lookups, playlist-to-library checks, HQ upgrades.

    a = parse("Kerri Chandler feat. Jerome Sydenham", "Rain (Original Mix)")
    b = parse("Kerri Chandler", "Rain - Extended Mix")
    score(a, b)  -> ~1.0  (original and extended mixes count as the same tune)
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher

# Mix names that describe the standard version of a tune, not a different one.
PLAIN_MIXES = {
    "", "original", "original mix", "extended", "extended mix", "extended version", "radio edit",
    "radio mix", "radio version", "club mix", "club edit", "main mix", "album version",
    "single version", "original version", "short edit", "clean", "explicit", "dirty", "intro",
    "intro clean", "intro dirty", "clean extended", "dirty extended", "extended original mix",
    "mixed", "edit", "short mix", "full length", "12 version", "12 mix", "7 version",
}
_MIX_WORDS = re.compile(
    r"\b(mix|remix|edit|dub|version|rework|bootleg|vip|instrumental|radio|extended|club|original|"
    r"remaster(ed)?|flip|refix|re-?edit|acapella|a cappella|reprise|live|demo)\b",
    re.I,
)
_REMASTER = re.compile(r"\b(\d{4} )?remaster(ed)?( \d{4})?( version)?\b|\bremastered\b", re.I)
_FEAT = re.compile(r"\s*\b(?:feat\.?|ft\.?|featuring)\s+", re.I)
_BRACKETS = re.compile(r"[\(\[]([^\)\]]*)[\)\]]")
_ARTIST_SPLIT = re.compile(r"\s*(?:,|;|/|\s&\s|\sx\s|\svs\.?\s|\sand\s|\s\+\s)\s*", re.I)
_REMIXER = re.compile(
    r"^(.*?)\s*(?:'s)?\s*\b(remix|mix|edit|dub|rework|bootleg|flip|refix|re-?edit|vip|version)\b", re.I
)


def fold(text: str | None) -> str:
    """Lowercase, strip accents, & -> and, punctuation -> spaces, collapse spaces. Keeps CJK."""
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text)
    text = "".join(
        c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)
    )
    text = text.casefold().replace("&", " and ").replace("$", "s")
    text = re.sub(r"[’'`´]", "", text)
    text = re.sub(r"[^\w\s]|_", " ", text)
    return re.sub(r"\s+", " ", text).strip()


@dataclass(frozen=True)
class Parsed:
    artist: str  # folded main artist string
    artists: frozenset  # folded individual names (main + featured)
    title: str  # folded core title, no mix or feat
    mix: str  # folded mix descriptor ("" for plain)
    plain: bool  # True if the mix is an original/extended/radio version
    remixers: frozenset = field(default_factory=frozenset)
    isrc: str = ""


def _split_artists(text: str) -> list[str]:
    return [fold(p) for p in _ARTIST_SPLIT.split(text or "") if fold(p)]


def parse(artist: str, title: str, mix: str = "", remixer: str = "", isrc: str = "") -> Parsed:
    artist = artist or ""
    title = title or ""
    featured: list[str] = []

    parts = _FEAT.split(artist, maxsplit=1)
    main_artist = parts[0]
    if len(parts) > 1:
        featured += _split_artists(parts[1])

    mixes: list[str] = [mix] if mix else []
    # " - Extended Mix" (Spotify style) at the end of the title.
    if " - " in title:
        head, tail = title.rsplit(" - ", 1)
        if _MIX_WORDS.search(tail) or _FEAT.match(" " + tail):
            title = head
            if _FEAT.match(" " + tail):
                featured += _split_artists(_FEAT.split(" " + tail, maxsplit=1)[-1])
            else:
                mixes.append(tail)
    for content in _BRACKETS.findall(title):
        if _FEAT.match(" " + content):
            featured += _split_artists(_FEAT.split(" " + content, maxsplit=1)[-1])
        elif _MIX_WORDS.search(content) or _REMASTER.search(content):
            mixes.append(content)
    title = _BRACKETS.sub(" ", title)
    tparts = _FEAT.split(title, maxsplit=1)  # "Title feat. X" without brackets
    if len(tparts) > 1:
        title = tparts[0]
        featured += _split_artists(tparts[1])

    mix_text = " ".join(_REMASTER.sub(" ", m) for m in mixes)
    mix_folded = fold(mix_text)
    # Merge duplicate plain descriptors such as "original mix extended mix".
    plain = mix_folded in PLAIN_MIXES or all(
        fold(m) in PLAIN_MIXES or not fold(_REMASTER.sub(" ", m)) for m in mixes
    )
    remixers: set[str] = set()
    if not plain:
        for m in mixes:
            found = _REMIXER.match(_REMASTER.sub(" ", m).strip())
            if found and fold(found.group(1)) and fold(found.group(1)) not in PLAIN_MIXES:
                remixers.update(_split_artists(found.group(1)))
        if remixer:
            remixers.update(_split_artists(remixer))
    main = _split_artists(main_artist)
    return Parsed(
        artist=" ".join(main) or fold(main_artist),
        artists=frozenset(main + featured),
        title=fold(title),
        mix="" if plain else mix_folded,
        plain=plain,
        remixers=frozenset(remixers),
        isrc=(isrc or "").upper().replace("-", "").strip(),
    )


def similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    seq = SequenceMatcher(None, a, b).ratio()
    ta, tb = set(a.split()), set(b.split())
    tokens = len(ta & tb) / max(len(ta | tb), 1)
    return max(seq, tokens)


def artist_similarity(a: Parsed, b: Parsed) -> float:
    if not a.artist or not b.artist:
        return 0.5  # unknown artist: neutral
    whole = similarity(a.artist, b.artist)
    if a.artists and b.artists:
        common = a.artists & b.artists
        if common:
            overlap = len(common) / min(len(a.artists), len(b.artists))
            whole = max(whole, 0.85 + 0.15 * overlap if overlap < 1 else 1.0)
        else:
            best = max(similarity(x, y) for x in a.artists for y in b.artists)
            whole = max(whole, best * 0.95)
    # Names run together without separators ("Cookie Dave Lee" vs "Cookie" + "Dave Lee").
    for x, y in ((a, b), (b, a)):
        if len(y.artists) > 1 and all(_has_words(x.artist, n) for n in y.artists):
            whole = max(whole, 0.95)
    return whole


def _has_words(text: str, words: str) -> bool:
    return bool(words) and f" {words} " in f" {text} "


def mix_similarity(a: Parsed, b: Parsed) -> float:
    if a.plain and b.plain:
        return 1.0
    if a.plain != b.plain:
        return 0.0
    if a.remixers and b.remixers:
        if a.remixers & b.remixers:
            return 1.0
        return max(similarity(x, y) for x in a.remixers for y in b.remixers)
    return similarity(a.mix, b.mix)


def score(a: Parsed, b: Parsed, review_cap: float = 0.75) -> float:
    """Confidence 0-1 that a and b are the same recording (same version/mix)."""
    if a.isrc and b.isrc:
        if a.isrc == b.isrc:
            return 1.0
    t = similarity(a.title, b.title)
    ar = artist_similarity(a, b)
    m = mix_similarity(a, b)
    total = 0.5 * t + 0.35 * ar + 0.15 * m
    if t < 0.6:
        total *= t
    if a.artist and b.artist and ar < 0.5:
        # Same or similar title by someone else entirely: a different record (or a cover).
        total = min(total, 0.5)
    if m < 0.8:
        if not a.plain and not b.plain:
            # Two different remixes are different records.
            total = min(total, 0.55)
        else:
            # Original vs a remix: at best "maybe", a human decides.
            total = min(total, review_cap)
    return round(total, 3)


def readings(artist: str, title: str, mix: str = "") -> list[tuple[str, str, str, str]]:
    """Other ways to read scrambled tags, as (how, artist, title, mix), most likely first.
    Downloaders often leave Artist empty and put everything in Title ("Gunk - Overmono",
    "Hideaway - Deep Dish Radio Edit - DeLacy"), or shift fields (Artist "Choose Me", Title
    "Joey Negro Club Mix - Cookie Dave Lee"). The tags as they are come first."""
    artist, title, mix = (artist or "").strip(), (title or "").strip(), (mix or "").strip()
    out = [("as tagged", artist, title, mix)]
    parts = [p.strip() for p in title.split(" - ") if p.strip()]
    mixy = lambda x: bool(_MIX_WORDS.search(x))  # noqa: E731
    if not artist and len(parts) >= 2:
        if len(parts) == 2:
            out += [("title - artist", parts[1], parts[0], mix), ("artist - title", parts[0], parts[1], mix)]
        else:
            middle = " - ".join(parts[1:-1])
            out += [("title - mix - artist", parts[-1], parts[0], " ".join(x for x in (middle, mix) if x)),
                    ("artist - title - mix", parts[0], parts[1], " - ".join(parts[2:]))]
    elif artist and len(parts) >= 2 and not mixy(parts[-1]):
        if mixy(parts[0]) or len(parts) > 2:
            # Shifted: Artist holds the title, Title holds "mix - artist".
            out.append(("artist field is the title", parts[-1], artist, " - ".join(parts[:-1])))
        # Title ends with a repeat of the artist(s): "phases - P-rallel Remix - SOLOMON".
        out.append(("artist repeated in title", artist, " - ".join(parts[:-1]), mix))
    elif artist and title and not mixy(title):
        out.append(("artist and title swapped", title, artist, mix))
    seen, uniq = set(), []
    for r in out:
        k = (fold(r[1]), fold(r[2]), fold(r[3]))
        if k not in seen and r[2]:
            seen.add(k)
            uniq.append(r)
    return uniq


def fixed_tags(found_artist: str, found_title: str, reading_mix: str = "") -> tuple[str, str]:
    """Artist/Title to write for a track whose tags were scrambled: the names as the source
    has them, keeping the mix from your file (Rekordbox has no mix field, so it goes in the
    title as "Title (Mix)") unless the source's title already names it."""
    # The source's own "(Extended Mix)"-style labels are dropped: the file may be another plain cut.
    title = re.sub(r"\s*[\(\[]([^\)\]]*)[\)\]]", lambda m: "" if fold(m.group(1)) in PLAIN_MIXES else m.group(0),
                   (found_title or "").strip()).strip()
    mix = (reading_mix or "").strip(" -()[]")
    if mix and fold(mix) not in fold(title):
        title = f"{title} ({mix})"
    return (found_artist or "").strip(), title


@dataclass
class Match:
    score: float
    item: object


class Matcher:
    """Index of (Parsed, item) pairs with blocking on title words, so large libraries stay fast."""

    def __init__(self, entries: list[tuple[Parsed, object]]):
        self.entries = entries
        self.by_token: dict[str, list[int]] = {}
        self.by_isrc: dict[str, list[int]] = {}
        for i, (p, _) in enumerate(entries):
            for tok in self._tokens(p.title):
                self.by_token.setdefault(tok, []).append(i)
            if p.isrc:
                self.by_isrc.setdefault(p.isrc, []).append(i)

    @staticmethod
    def _tokens(title: str) -> set[str]:
        words = [w for w in title.split() if len(w) > 1 or not w.isascii()]
        return set(words or ([title] if title else []))

    def candidates(self, p: Parsed) -> set[int]:
        out: set[int] = set(self.by_isrc.get(p.isrc, [])) if p.isrc else set()
        for tok in self._tokens(p.title):
            out.update(self.by_token.get(tok, []))
        return out

    def best(self, p: Parsed, n: int = 3) -> list[Match]:
        scored = [Match(score(p, self.entries[i][0]), self.entries[i][1]) for i in self.candidates(p)]
        scored.sort(key=lambda m: m.score, reverse=True)
        return scored[:n]
