"""Find new music: songs the owner doesn't have yet, chosen from what they do have.

    profile()  who and what the library is made of, per bin (artists, labels, styles)
    run()      asks every source that has its key (discover_sources.py), merges the finds, drops songs
               already owned or voted on, scores the rest and keeps the best per bin
    vote()     "want" / "no". Both teach the next run: artists, labels and kinds of clue go up or down
    check_tracklist()  a pasted tracklist, split into songs owned and songs missing

Only artist, song, label and style names are sent out, never files or the library itself."""

from __future__ import annotations

import datetime as dt
import math
import random
import re
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from urllib.parse import urlparse

from . import discover_sources as src
from .matching import _ARTIST_SPLIT, _FEAT, Matcher, Parsed, artist_similarity, fold, parse, score

DEFAULTS = {
    "artists": 90,          # library artists to start from in one run, spread over the bins
    "related_artists": 150, # similar artists to look into
    "learn_artists": 120,   # library artists whose similar artists are looked up and remembered, each run
    "styles_per_bin": 2,    # Deezer playlist searches per bin
    "labels": 45,           # labels to check for this year's releases
    "spotify_artists": 45,
    "discogs_styles": 10,
    "discogs_records": 40,
    "youtube_searches": 8,  # 100 of the 10,000 free units each
    "soundcloud_artists": 25,
    "per_bin": 30,          # suggestions kept per bin
    "per_artist": 2,        # at most this many by one artist in a bin
    "new_days": 120,        # "New release" = out within this many days
    "keep_answers_days": 6,
    # Labels too big to say anything about taste, and styles too broad to search for.
    "big_labels": ["atlantic", "columbia", "rca", "interscope", "epic", "republic", "capitol", "warner", "island", "sony", "jive",
                   "a and m", "emi", "arista", "universal", "motown", "polydor", "def jam", "cbs", "geffen", "elektra", "virgin",
                   "mercury", "parlophone", "mca", "not on label", "self released", "white label", "unknown", "distrokid", "ministry of sound"],
    "broad_styles": ["electronic", "pop", "dance", "funk soul", "rap hip hop", "rock", "ballad", "alternative", "alternativo", "vocal",
                     "experimental", "electro", "techno house", "folk world and country", "latin", "holiday", "christmas"],
}
KINDS = {"own-artist": "Artists you have", "new-by-artist": "Artists you have", "similar": "Similar artists", "mix": "Similar artists",
         "related": "Similar artists", "playlist": "Playlists", "label": "Labels you have", "wanted": "Record collectors",
         "staple": "Record collectors", "set": "DJ sets"}
# The most of a bin's list each kind of clue may fill. In evals/run_discover_eval.py similar artists found the
# owner's hidden favourites far more often than the others, so they get the most room. The rest is kept for
# what they can't show: this year's releases, records and what DJs play.
SHARE = {"Similar artists": 0.6, "Artists you have": 0.2, "Labels you have": 0.2, "Playlists": 0.1, "Record collectors": 0.14, "DJ sets": 0.4}
# Not something a DJ would want suggested.
_JUNK = re.compile(r"\b(karaoke|tribute|made famous|in the style of|originally performed|cover version|8d audio|sped up|slowed|nightcore|"
                   r"reverb|workout|ringtone|lullaby|commentary|skit|interlude|continuous mix|dj mix|mixed by|megamix|medley|"
                   r"instrumental version|a ?cappella|voice memo)\b", re.I)
_NOBODY = {"", "various", "various artists", "unknown", "unknown artist", "va", "dj", "traditional"}
_NS, _VOTES = "discover", "discover_votes"


@dataclass(frozen=True)
class Seed:
    key: str  # folded name, or "label:..." / "style:..."
    name: str
    bin: str
    strength: float = 0.5  # 0-1 within its bin
    songs: tuple = ()
    count: int = 0

    def with_bin(self, name: str) -> "Seed":
        return replace(self, bin=name)


@dataclass
class Profile:
    artists: dict[str, Seed]
    labels: list[Seed]
    styles: dict[str, list[tuple[str, int]]]  # bin -> [(style, songs)]
    matcher: Matcher
    rng: random.Random = field(default_factory=random.Random)
    likes: "Likes" = None
    deezer_ids: dict[str, int] = field(default_factory=dict)  # artist -> the right one of that name, once found

    def knows(self, artist: str) -> bool:
        return any(n in self.artists for n in names_in(artist))

    def bin_of(self, artist: str) -> str:
        return next((self.artists[n].bin for n in names_in(artist) if n in self.artists), "")

    def owns(self, artist: str, title: str, isrc: str = "") -> bool:
        return owned(self.matcher, parse(artist, title, isrc=isrc))

    def style_seed(self, bin_name: str, style: str) -> Seed:
        return Seed(f"style:{fold(style)}", style, bin_name)

    def pick(self, seeds: list[Seed], n: int) -> list[Seed]:
        """A different, weighted choice each run, so searching again brings new songs."""
        keyed = [(self.rng.random() ** (1 / max((0.15 + s.strength) * self.likes.of(s.key), 0.01)), s) for s in seeds]
        return [s for _, s in sorted(keyed, key=lambda x: -x[0])[:n]]

    def artist_seeds(self, n: int) -> list[Seed]:
        """Spread over the bins: a big bin gets more, a small one still gets its share."""
        by_bin = defaultdict(list)
        for s in self.artists.values():
            by_bin[s.bin].append(s)
        share = {b: math.sqrt(len(v)) for b, v in by_bin.items()}
        total = sum(share.values()) or 1
        groups = [self.pick(v, max(round(n * share[b] / total), 3)) for b, v in by_bin.items()]
        # Mixed, so a source that uses only the first few still sees every bin.
        return [s for i in range(max(map(len, groups), default=0)) for s in (g[i] for g in groups if i < len(g))]

    def label_seeds(self, n: int) -> list[Seed]:
        return self.pick(self.labels, n)

    def styles_to_search(self, n: int, per_bin: bool = True) -> list[tuple[str, str]]:
        """[(bin, style)]: n for every bin, or n in all."""
        out = []
        for b, styles in self.styles.items():
            seeds = [Seed(f"style:{s}", s, b, min(c / styles[0][1], 1)) for s, c in styles[:10]]
            out += [(b, s.name) for s in self.pick(seeds, n if per_bin else max(n // max(len(self.styles), 1), 1) + 1)]
        if not per_bin:
            self.rng.shuffle(out)
            out = out[:n]
        return out


def names_in(artist: str) -> list[str]:
    main = _FEAT.split(artist or "", maxsplit=1)[0]
    return list(dict.fromkeys(n for n in [fold(main), *(fold(p) for p in _ARTIST_SPLIT.split(main))] if n not in _NOBODY))


def owned(matcher: Matcher, p: Parsed, at_least: float = 0.8) -> bool:
    """Owned as this version. A remix of a song they have is still a new song (it scores 0.75)."""
    best = matcher.best(p, 1)
    return bool(best) and best[0].score >= at_least


def settings(config) -> dict:
    return DEFAULTS | config.section("discover")


def library_matcher(tracks, results) -> Matcher:
    """Every way each song is known: its tags, and the names its confident lookups gave."""
    entries = []
    for t in tracks:
        entries.append((t.parsed, t))
        for c in (results.get(t.key) or {}).get("candidates", {}).values():
            if (c.get("score") or 0) >= 0.85 and c.get("artist") and c.get("title") and not c["title"].startswith(f"{c['artist']} - "):
                entries.append((parse(c["artist"], c["title"]), t))
    return Matcher(entries)


def profile(tracks, results, config, likes: "Likes", bins: list[str] | None = None, seed: int = 0) -> Profile:
    from .buckets import Buckets

    opts = settings(config)
    holiday = (config.settings("buckets").get("holiday") or {}).get("bucket", "")
    artists, labels, styles = {}, {}, defaultdict(Counter)
    lookup = Buckets(config.settings("buckets")).lookup
    big, broad = [fold(x) for x in opts["big_labels"]], {fold(x) for x in opts["broad_styles"]}

    def add(table, key, name, bin_name, w, title=""):
        a = table.setdefault(key, {"names": Counter(), "bins": Counter(), "w": 0.0, "n": 0, "songs": []})
        a["names"][name] += 1
        a["bins"][bin_name] += w
        a["w"] += w
        a["n"] += 1
        if title:
            a["songs"].append((w, title))

    for t in tracks:
        r = results.get(t.key) or {}
        b = r.get("bucket", "")
        # Holiday songs would fill the list all year: only when that bin is asked for.
        if not b or b == holiday and holiday not in (bins or []):
            continue
        w = 1 + 0.5 * max(t.rating - 2, 0) + min(t.play_count, 10) / 5
        main = _FEAT.split(t.artist or "", maxsplit=1)[0]
        for name in _ARTIST_SPLIT.split(main):
            if fold(name) not in _NOBODY:
                add(artists, fold(name), name.strip(), b, w, t.parsed.title and re.split(r"\s*[\(\[]|\s-\s", t.title)[0].strip())
        label = re.sub(r"\s*\(\d+\)$", "", r.get("label") or t.label or "").strip()
        lf = f" {fold(label)} "
        if label and not any(f" {x} " in lf for x in big):
            add(labels, fold(label), label, b, w)
        for tag in r.get("genre_tags", []):
            style = tag.lstrip("#").replace("-", " ")
            # A style is searched for in the bin it belongs to, not in every bin where a song happens to carry it.
            if fold(style) not in broad and lookup.get(fold(style), b) == b:
                styles[b][style.replace(" and ", " & ").replace("r & b", "R&B")] += 1

    def seeds(table, prefix="", least=1):
        out = []
        for key, a in table.items():
            if a["n"] >= least:
                out.append(Seed(prefix + key, a["names"].most_common(1)[0][0], a["bins"].most_common(1)[0][0], math.sqrt(a["w"]),
                                tuple(x for _, x in sorted(a["songs"], key=lambda x: -x[0])[:3]), a["n"]))
        top = Counter()
        for s in out:
            top[s.bin] = max(top[s.bin], s.strength)
        return [replace(s, strength=round(s.strength / top[s.bin], 3)) for s in out if not bins or s.bin in bins]

    return Profile({s.key: s for s in seeds(artists)}, seeds(labels, "label:", 2),
                   {b: c.most_common(12) for b, c in styles.items() if not bins or b in bins},
                   library_matcher(tracks, results), random.Random(seed), likes)


# --- votes --------------------------------------------------------------------------------------------

class Likes:
    """What the owner's votes say about an artist, a label, a style or a kind of clue: 1 = nothing yet."""

    def __init__(self, votes: dict[str, dict]):
        self.want, self.no = Counter(), Counter()
        for v in votes.values():
            c = v.get("song") or {}
            side = self.want if v.get("vote") == "want" else self.no
            side.update({f"artist:{n}" for n in names_in(c.get("artist", ""))} | {e["seed"] for e in c.get("ev", [])}
                        | {f"kind:{e['kind']}" for e in c.get("ev", [])})

    def of(self, key: str) -> float:
        w, n = self.want[key], self.no[key]
        steady = 6 if key.startswith("kind:") else 2  # one vote shouldn't switch off a whole kind of clue
        return min(max(2 * (w + steady) / (w + n + 2 * steady), 0.25), 1.75)

    def of_artist(self, artist: str) -> float:
        got = [self.of(f"artist:{n}") for n in names_in(artist)]
        return min(got) if any(g < 1 for g in got) else max(got, default=1.0)


def song_id(artist: str, title: str) -> str:
    p = parse(artist, title)
    return " | ".join((sorted(p.artists) or [p.artist])[0:1] + [p.title, p.mix])


def votes(cache) -> dict[str, dict]:
    return cache.all(_VOTES)


def vote(cache, song: dict, value: str) -> str:
    """Save (or with value "" undo) a vote. `song` needs artist and title; the rest is kept if given."""
    artist, title = str(song.get("artist") or "").strip()[:300], str(song.get("title") or "").strip()[:300]
    if not title or value not in ("want", "no", ""):
        raise ValueError("A vote needs a song, and want or no.")
    key = str(song.get("id") or "")[:700] or song_id(artist, title)
    if not value:
        cache.delete(_VOTES, key)
        return key
    keep = {k: song[k] for k in ("url", "date", "isrc", "dz", "bin", "sources", "duration") if song.get(k)}
    ev = [{k: e.get(k) for k in ("kind", "why", "bin", "w", "seed")} for e in song.get("ev") or [] if isinstance(e, dict)
          and isinstance(e.get("kind"), str) and isinstance(e.get("seed"), str)][:8]
    cache.set(_VOTES, key, {"vote": value, "time": time.time(), "song": {"id": key, "artist": artist, "title": title, "ev": ev, **keep}})
    return key


# --- a run --------------------------------------------------------------------------------------------

def merge(finds: list[dict]) -> list[dict]:
    """One entry per song, with every clue that led to it."""
    by_title: dict[tuple, list] = defaultdict(list)
    out = []
    for f in finds:
        if not f["artist"] or not f["title"] or _JUNK.search(f["title"]) or _JUNK.search(f["artist"]) or fold(f["artist"]) in _NOBODY:
            continue
        p = parse(f["artist"], f["title"], isrc=f["isrc"])
        if not p.title:
            continue
        same = next((s for s in by_title[p.title, p.mix] if artist_similarity(s["p"], p) >= 0.85), None)
        if same is None:
            same = {"p": p, "artist": f["artist"], "title": f["title"], "url": f["url"], "date": f["date"], "isrc": f["isrc"], "dz": f["dz"],
                    "ev": [], "sources": []}
            by_title[p.title, p.mix].append(same)
            out.append(same)
        for k in ("url", "isrc", "dz"):
            same[k] = same[k] or f[k]
        same["date"] = min(filter(None, (same["date"], f["date"])), default="")
        if f["source"] not in same["sources"]:
            same["sources"].append(f["source"])
        same["ev"] += [e for e in f["ev"] if e["why"] not in {x["why"] for x in same["ev"]}]
    return out


def rate(song: dict, likes: Likes, me: Profile | None = None, buckets=None) -> None:
    """Each separate clue adds to the score, with less from repeats of the same kind."""
    miss, kinds = 1.0, Counter()
    song["ev"].sort(key=lambda e: -e["w"])
    bins = Counter()
    for e in song["ev"]:
        # Two playlists of one style mostly hold the same hits: hardly a second opinion.
        repeat = 0.25 if e["kind"] == "playlist" else 0.6
        w = e["w"] * likes.of(f"kind:{e['kind']}") * likes.of(e["seed"]) * repeat ** kinds[KINDS[e["kind"]]]
        kinds[KINDS[e["kind"]]] += 1
        miss *= 1 - min(w, 0.9)
        bins[e["bin"]] += w
    song["score"] = round((1 - miss) * likes.of_artist(song["artist"]), 4)
    if song.get("rank", 0) > 850_000:
        song["score"] = round(song["score"] * 0.7, 4)  # a worldwide hit: they know it, and chose not to have it
    # The bin: where the clues point, the artist's usual bin, and what kind of album it's on.
    total = sum(bins.values()) or 1
    bins = Counter({b: w / total for b, w in bins.items()})
    if me and (usual := me.bin_of(song["artist"])):
        bins[usual] += 1
    if buckets and song.get("genres"):
        got = buckets.classify([(g, 1.0) for g in song["genres"][:2]]).bucket
        if got:
            bins[got] += 0.6
    song["bin"] = bins.most_common(1)[0][0] if bins else ""
    song["bins"] = [b for b, _ in bins.most_common()]


def best_per_bin(songs: list[dict], per_bin: int, per_artist: int, allowed=lambda s: True) -> list[dict]:
    out, count = [], Counter()
    for s in sorted(songs, key=lambda s: -s["score"]):
        names = [(s["bin"], n) for n in names_in(s["artist"])]
        # A mix of reasons, and no single artist, label or style behind more than a sixth.
        top = s["ev"][0] if s.get("ev") else None
        kind = KINDS[top["kind"]] if top else ""
        group, why = (s["bin"], "kind", kind), (s["bin"], "seed", top["seed"] if top else "")
        if count[s["bin"]] >= per_bin or any(count[n] >= per_artist for n in names) or top and (
                count[group] >= max(per_bin * SHARE.get(kind, 1), 1) or count[why] >= max(per_bin // 6, 3)):
            continue
        if not allowed(s):  # asked last: comparing with the whole library is the slow part
            continue
        count[s["bin"]] += 1
        count.update((group, why))
        count.update(names)
        out.append(s)
    return out


def _keep(song: dict, test) -> None:
    song["ev"] = [e for e in song["ev"] if test(e)]


def check_clues(web: src.Web, song: dict, track: dict, me: Profile) -> None:
    """Drop clues that turn out to be about another artist or label with the same name."""
    ids = {c["id"] for c in track.get("contributors") or [] if c.get("id")} | {track["artist"]["id"]}
    _keep(song, lambda e: e["kind"] != "new-by-artist" or me.deezer_ids.get(e["seed"]) in ids)
    album = web.get(f"{src.DEEZER}/album/{track['album']['id']}") if (track.get("album") or {}).get("id") else {}
    label = f" {fold(album.get('label'))} "
    _keep(song, lambda e: e["kind"] != "label" or f" {_bare_label(e['seed'])} " in f" {_bare_label(label)} ")
    song["genres"] = [g["name"] for g in (album.get("genres") or {}).get("data") or [] if g.get("name")]
    song["rank"] = track.get("rank") or 0


def _bare_label(name: str) -> str:
    return re.sub(r"\b(records|recordings|recording|music|label|ltd|limited|inc|llc|the)\b", " ", fold(name.removeprefix("label:"))).strip()


def details(web: src.Web, song: dict, me: Profile | None = None) -> bool:
    """The song's page on Deezer: exact names, release date, and whether a preview exists. True if found."""
    if not song["dz"]:
        want = parse(song["artist"], song["title"], isrc=song["isrc"])
        first = _ARTIST_SPLIT.split(_FEAT.split(song["artist"], maxsplit=1)[0])[0].strip()
        r = web.get(f"{src.DEEZER}/search", {"q": f"{first} {want.title} {' '.join(sorted(want.remixers))}".strip(), "limit": 10})
        hits = [(score(want, parse(t["artist"]["name"], t["title"])), t) for t in r.get("data") or []]
        best = max(hits, key=lambda x: x[0], default=(0, None))
        if best[0] < 0.85:
            return False
        song["dz"] = best[1]["id"]
    t = web.get(f"{src.DEEZER}/track/{song['dz']}")
    if not t.get("title"):
        song["dz"] = None
        return False
    if me:
        check_clues(web, song, t, me)
    names = list(dict.fromkeys(c["name"] for c in t.get("contributors") or [] if c.get("name")))
    song |= {"artist": ", ".join(names) or t["artist"]["name"], "title": t["title"], "isrc": song["isrc"] or t.get("isrc", ""),
             "duration": t.get("duration", 0), "preview": bool(t.get("preview")), "deezer": t.get("link", ""), "found": True}
    date = t.get("release_date") or ""
    if date and not date.startswith("0"):
        song["date"] = min(filter(None, (song["date"], date)))
    return True


def _varied(ev: list[dict]) -> list[dict]:
    """Different kinds of reason first."""
    seen, first, rest = set(), [], []
    for e in ev:
        (rest if KINDS[e["kind"]] in seen else first).append(e)
        seen.add(KINDS[e["kind"]])
    return first + rest


def _is_new(date: str, days: int) -> bool:
    try:
        d = dt.date.fromisoformat(date[:10]) if len(date) >= 10 else dt.date(int(date[:4]), int(date[5:7] or 1), 28) if len(date) >= 7 else None
    except ValueError:
        return False
    return bool(d) and (dt.date.today() - d).days <= days


def run(tracks, results, config, cache, bins: list[str] | None = None, make_http=None, on_step=lambda d, t: None,
        should_stop=lambda: False, say=lambda text: None, save: bool = True, seed: int | None = None, only: list[str] | None = None) -> dict:
    from .buckets import Buckets
    from .cache import open_cache
    from .http import Http

    opts = settings(config)
    before = cache.get(_NS, "latest") or {}
    voted = votes(cache)
    likes = Likes(voted)
    number = before.get("runs", 0) + 1
    me = profile(tracks, results, config, likes, bins, number if seed is None else seed)
    if not me.artists:
        raise RuntimeError("No songs with a bin yet. Run Look up tracks first.")
    cache.forget(src.CACHE_NS, opts["keep_answers_days"])
    cache.forget(src.LINKS_NS, 180)
    web = src.Web(make_http or (lambda: Http(config, open_cache(config))), should_stop=should_stop)
    seeds = me.artist_seeds(opts["artists"])
    on = [s for s in src.SOURCES if src.has_keys(s) and (only is None or s in only)]
    done, notes, finds = [0], {}, []
    expected = opts["artists"] + opts["learn_artists"] + opts["related_artists"] + opts["labels"] + opts["spotify_artists"] + opts["discogs_records"]

    def step():
        done[0] += 1
        on_step(min(done[0], expected), expected)

    def ask(name):
        try:
            got = src.SOURCES[name](web, seeds, me, opts, step)
            notes[name] = {"found": len(got), "error": ""}
            return got
        except Exception as exc:  # noqa: BLE001 - one source down never stops the others
            text = str(exc) if isinstance(exc, src.SourceStopped) else f"{src.NAMES[name]} didn't answer ({type(exc).__name__})."
            notes[name] = {"found": 0, "error": text[:200]}
            return []

    try:
        say(f"Asking {', '.join(src.NAMES[s] for s in on)} about your artists, labels and styles...")
        with ThreadPoolExecutor(len(on) or 1) as pool:
            for got in pool.map(ask, on):
                finds += got
        songs = merge(finds)
        found = len(songs)
        seen = Matcher([(parse(v["song"]["artist"], v["song"]["title"]), k) for k, v in voted.items()])
        for s in songs:
            rate(s, likes, me)
        # Look up more than needed: some turn out to be owned under another name, or a clue was wrong.
        short = best_per_bin(songs, opts["per_bin"] * 3 // 2, opts["per_artist"] + 1,
                             lambda s: not owned(me.matcher, s["p"]) and not owned(seen, s["p"]))
        say("Checking each song: release date, preview, and that you don't have it...")
        done[0], expected = 0, len(short)
        web.map(lambda s: details(web, s, me), short, step)
    finally:
        web.close()

    buckets, ready = Buckets(config.settings("buckets")), {}
    tb = buckets.throwbacks
    for s in short:
        p = parse(s["artist"], s["title"], isrc=s["isrc"])
        if owned(me.matcher, p) or owned(seen, p) or _JUNK.search(s["title"]) or s.get("duration") and not 75 <= s["duration"] <= 1200:
            continue
        year = int(s["date"][:4]) if s["date"][:4].isdigit() else 0
        for e in s["ev"]:
            # Stores date reissues as new. Once the real date is known, say what's true.
            if e["kind"] in ("new-by-artist", "label") and year and year < dt.date.today().year - 1:
                e["why"] = e["why"].replace("New from", "More from").replace("Out this year on", "On")
                e["w"] *= 0.6
                e["kind"] = "own-artist" if e["kind"] == "new-by-artist" else e["kind"]
        s["ev"] = list({e["why"]: e for e in s["ev"]}.values())
        if not s["ev"]:
            continue  # every clue was about someone else of the same name
        rate(s, likes, me, buckets)
        if buckets.is_holiday(s["artist"], s["title"]):
            if s["bin"] != buckets.holiday_bucket:
                continue
        elif tb.get("enabled") and year:
            classic = year < int(tb.get("year_before", 0))
            if classic and s["bin"] in tb.get("from_buckets", []):
                s["bin"] = tb.get("bucket", s["bin"])
            elif not classic and s["bin"] == tb.get("bucket"):  # too new for that bin
                s["bin"] = next((b for b in s["bins"] if b != tb.get("bucket")), (tb.get("from_buckets") or [s["bin"]])[0])
        if not s.get("found"):
            s["score"] = round(s["score"] * 0.8, 4)  # not on Deezer: no preview, and the name is unchecked
        key = song_id(s["artist"], s["title"])
        item = {k: s.get(k) for k in ("artist", "title", "url", "deezer", "date", "isrc", "dz", "score", "bin", "sources", "duration", "preview")}
        item |= {"id": key, "ev": _varied(s["ev"])[:4], "new": _is_new(s["date"], opts["new_days"]), "year": year, "run": number}
        if key not in ready or ready[key]["score"] < item["score"]:
            ready[key] = item
    # Songs from earlier runs you haven't voted on stay, but slowly make room for new ones.
    for old in before.get("items", []):
        if old["id"] not in ready and old["id"] not in voted and not me.owns(old["artist"], old["title"], old.get("isrc") or ""):
            ready[old["id"]] = old | {"score": round(old["score"] * 0.85, 4), "new": _is_new(old["date"], opts["new_days"])}
    items = best_per_bin(list(ready.values()), opts["per_bin"], opts["per_artist"])
    out = {"items": items, "time": time.time(), "runs": number, "sources": notes, "found": found, "requests": web.requests}
    if save and not (should_stop() and not items):
        cache.set(_NS, "latest", out)
    return out


# --- for the app and the command line -----------------------------------------------------------------

class Owned:
    """Remembers which songs are in the library, so the app answers fast until the library changes."""

    def __init__(self, tracks, results):
        self.matcher, self._known = library_matcher(tracks, results), {}

    def has(self, song: dict) -> bool:
        if song["id"] not in self._known:
            self._known[song["id"]] = owned(self.matcher, parse(song["artist"], song["title"], isrc=song.get("isrc") or ""))
        return self._known[song["id"]]


def state(lib: Owned, config, cache) -> dict:
    """Suggestions without the ones voted on or bought since, plus the want list."""
    latest, voted = cache.get(_NS, "latest") or {}, votes(cache)
    have = lib.has
    from .stores import store_links

    region = config.section("stores").get("qobuz_region", "us-en")
    wants = [v["song"] | {"time": v["time"], "have": have(v["song"]), "links": store_links(v["song"]["artist"], v["song"]["title"], "", region)}
             for v in voted.values() if v["vote"] == "want"]
    return {
        "items": [i | {"links": store_links(i["artist"], i["title"], "", region)} for i in latest.get("items", [])
                  if i["id"] not in voted and not have(i)],
        "wants": sorted(wants, key=lambda x: (x["have"], -x["time"])),
        "no": sum(v["vote"] == "no" for v in voted.values()),
        "time": latest.get("time", 0), "kinds": KINDS,
        "sources": [{"id": s, "name": src.NAMES[s], "on": src.has_keys(s), "keys": list(src.KEYS[s]),
                     **latest.get("sources", {}).get(s, {"found": None, "error": ""})} for s in src.SOURCES],
    }


def check_tracklist(text: str, lib: Owned, config, web: src.Web | None = None) -> dict:
    """Which songs in a pasted tracklist (or under a YouTube link, with a key) are owned."""
    name, video = "", src.youtube_id(text) if len(text.split()) == 1 else ""
    if video:
        if not src.has_keys("youtube") or web is None:
            raise ValueError("Reading a YouTube link needs a YouTube key. You can paste the tracklist text itself instead.")
        name, songs = src.youtube_video(web, video)
    else:
        songs = src.parse_tracklist(text)
    if not songs:
        raise ValueError("No songs found. Each line should look like: Artist - Title")
    from .stores import store_links

    m, out = lib.matcher, []
    region = config.section("stores").get("qobuz_region", "us-en")
    for artist, title in songs[:300]:
        best = m.best(parse(artist, title), 1)
        s = best[0].score if best else 0
        t = best[0].item if best else None
        out.append({"id": song_id(artist, title), "artist": artist, "title": title, "have": "yes" if s >= 0.8 else "maybe" if s >= 0.74 else "no",
                    "yours": {"key": t.key, "name": f"{t.artist} - {t.title}{f' ({t.mix})' if t.mix else ''}"} if t and s >= 0.74 else None,
                    "links": store_links(artist, title, "", region)})
    return {"name": name, "songs": out}


def wanted_tracks(cache) -> list:
    """The want list as Track objects, for `crate buy-list --from wants`."""
    from .library import Track

    return [Track(key=f"want:{k}", artist=v["song"]["artist"], title=v["song"]["title"], isrc=v["song"].get("isrc") or "")
            for k, v in votes(cache).items() if v["vote"] == "want"]


def preview_url(http, dz: int) -> str:
    """A fresh link to Deezer's own 30-second preview (they expire after minutes, so never cached)."""
    url = (http.get_json(f"{src.DEEZER}/track/{int(dz)}") or {}).get("preview") or ""
    u = urlparse(url)
    return url if u.scheme == "https" and (u.hostname or "").endswith(".dzcdn.net") else ""
