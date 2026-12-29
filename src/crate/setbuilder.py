"""Build a set from the owner's own songs: `crate app` > "Build a set".

1. A brief says what the set is: length, shape, place, genres (as legs, for "house into disco"),
   tempo and so on. It comes from the form, or from a sentence (`read_prompt`).
2. The brief becomes a plan: one slot per song with a target energy and a set role.
3. Gemini rates how well a shortlist of owned songs suits the brief. It sees numbered songs and
   returns numbers, so it can't invent a song. Without Gemini this step is left out.
4. A search picks the order: energy, role, tempo, key and fit together, no repeated songs and no
   artist too close together. Songs the owner locked stay where they are.

Tempo and key are Rekordbox's when known, else measured (`beatkey.py`). Shapes, places and weights
are in sets.toml."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field

import numpy as np

from .ai import ask
from .beatkey import beatkey_of, key_distance
from .buckets import MAIN_STYLES, Buckets, decade, has_style
from .matching import fold
from .origin import COUNTRY_NAMES, LANGUAGE_NAMES, NATIONALITIES
from .roles import intensity_ranks, role_list, role_of, shapes
from .vibes import CapReached, Usage

ROLE_ENERGY = {"opener": -12, "reset": -18, "maintainer": 0, "booster": 6, "peak": 14, "pivot": 0}
NOT_A_SONG = re.compile(r"\b(a ?cap+ella|karaoke|skit|interlude|intro|outro|voice ?note|demo track|sample|megamix|continuous mix|dj mix|mixtape)\b", re.I)
VERSION_WORDS = re.compile(r"\s*[\(\[].*?[\)\]]|\s+-\s+.*$")
DECADES = ["Before 1970", "1970s", "1980s", "1990s", "2000s", "2010s", "2020s"]
SUNG_IN = {k: v for k, v in LANGUAGE_NAMES.items() if k not in ("mul", "cmn")}
DEFAULT = {"minutes": 60, "shape": "journey", "place": "", "pace": "", "legs": [], "avoid": [], "avoid_artists": [],
           "include": [], "bpm_min": 0, "bpm_max": 0, "energy": 0, "peaks": "any", "known": "any", "vibe": "", "notes": []}


@dataclass
class Song:
    key: str
    artist: str
    title: str
    bin: str
    styles: list[str]
    year: int
    bpm: float
    camelot: str
    energy: float
    role: str
    also: list[str]
    role_from: str  # "you", "ai" or "sound" (no role chosen yet: guessed for the set)
    duration: float
    grade: str = ""
    in_rekordbox: bool = False
    bpm_from: str = ""
    artists: frozenset = frozenset()
    name: str = ""  # the song whatever the version, to avoid playing two edits of it
    plays: int = 0
    rating: int = 0
    fame: float = 0.0  # 0 = a deep cut, 1 = everyone knows it
    sound: float = 0.0  # energy from the audio alone; `energy` also counts how crowds react
    country: str = ""
    language: str = ""


@dataclass
class Slot:
    at: float  # 0-1
    energy: float
    role: str
    leg: int
    new_leg: bool = False
    bpm: float = 0.0


@dataclass
class Plan:
    slots: list[Slot]
    notes: list[str] = field(default_factory=list)


# --- the songs -----------------------------------------------------------------------------------

def role_by_sound(shape: dict, energy: float) -> str:
    """A stand-in until the song has a real role. Never "peak": that takes knowing the song."""
    if energy < 22 or (energy < 38 and shape.get("hits_per_second", 9) < 3):
        return "reset"
    if energy < 45 and (shape.get("full_level_after_s", 0) >= 15 or shape.get("rise", 0) > 0.1):
        return "opener"
    if energy >= 68 or shape.get("drops", 0) >= 2 and energy >= 55:
        return "booster"
    return "maintainer"


def fame_of(track, result: dict, cache) -> float:
    """How well known a song is, from how many recordings of it MusicBrainz lists: covers, live
    versions and compilations pile up for songs people know. Uses saved lookups only."""
    from .sources import saved_search

    found = (result.get("candidates") or {}).get("musicbrainz") or {}
    count = max(saved_search(cache, track.artist, track.title, track.mix).get("count", 0),
                saved_search(cache, found.get("artist", ""), found.get("title", "")).get("count", 0) if found.get("title") else 0)
    return float(min(np.log2(1 + count) / 6, 1.0))


def performs(s: Song, who: str) -> bool:
    """"Earth, Wind & Fire" and "Whitney" both find their songs, whatever else is in the credit."""
    return bool(who) and f" {fold(who)} " in f" {fold(s.artist)} "


def load_songs(tracks, results: dict, config, cache) -> list[Song]:
    from .quality import cached_result
    from .tagger import final_origin

    ids = {r["id"] for r in role_list(config)}
    buckets = Buckets(config.settings("buckets"))
    limits = config.settings("sets").get("limits", {})
    rules = config.settings("quality")
    sound = shapes(tracks, cache, measure_missing=False)
    bins = {k: r.get("bucket", "") for k, r in results.items()}
    ranks = intensity_ranks(sound, bins)
    out = []
    for t in tracks:
        if not t.path or not limits.get("shortest_song", 90) <= (t.duration or 0) <= limits.get("longest_song", 720):
            continue
        if NOT_A_SONG.search(f"{t.title} {t.mix}"):
            continue
        r = results.get(t.key, {})
        bk = beatkey_of(t, cache)
        if not bk["bpm"] or t.key not in sound:
            continue  # can't be placed without a tempo and an energy
        rank = ranks[t.key]
        energy = 0.65 * rank["in_library"] + 0.35 * rank.get("in_its_bin", rank["in_library"])
        role = role_of(cache, t.key, cache.get("decisions", t.key), ids)
        sure = bool(role) and role["confidence"] != "low"
        name = role["role"] if sure else role_by_sound(sound[t.key], energy)
        energy = float(np.clip(energy + (ROLE_ENERGY[name] if sure else 0), 0, 100))
        audit = cached_result(cache, t.path, rules)
        bin_ = r.get("bucket", "")
        if not r and buckets.is_holiday(t.artist, t.title, t.album):
            bin_ = buckets.holiday_bucket
        origin = final_origin(r, cache.get("vibes", t.key)) if r.get("origin") else None
        title = t.title or t.path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        out.append(Song(
            key=t.key, artist=t.artist, title=title, bin=bin_, styles=r.get("genre_tags", []),
            year=r.get("bucket_year") or t.year or 0, bpm=bk["bpm"], camelot=bk["key"], energy=energy,
            role=name, also=role.get("also", []) if sure else [],
            role_from=("you" if role.get("confidence") == "you" else "ai") if sure else "sound",
            duration=t.duration, grade=audit["grade"] if audit else "", in_rekordbox=t.in_rekordbox, bpm_from=bk["from"],
            artists=frozenset(a for a in (fold(x) for x in re.split(r",|&| x | feat\.? | ft\.? ", t.artist)) if a),
            fame=fame_of(t, r, cache), sound=energy, name=fold(VERSION_WORDS.sub("", title)) or fold(title), plays=t.play_count, rating=t.rating,
            country=origin.country if origin else "", language=origin.language if origin else ""))
    fill_countries(out)
    learn(out, cache.get("song_facts", "all") or {})
    return out


def fill_countries(songs: list[Song]) -> None:
    """A song with no known country takes the one its main artist has on their other songs."""
    def lead(s: Song) -> str:
        return fold(re.split(r",|&| x | feat\.? | ft\.? ", s.artist)[0])

    seen: dict[str, dict[str, int]] = {}
    for s in songs:
        if s.country and lead(s):
            table = seen.setdefault(lead(s), {})
            table[s.country] = table.get(s.country, 0) + 1
    for s in songs:
        table = {} if s.country else seen.get(lead(s), {})
        if table and max(table.values()) >= 0.75 * sum(table.values()):
            s.country = max(table, key=table.get)
            if s.country == "JP" and s.language == "zho":
                s.language = "jpn"  # a kanji title, taken for Chinese while the country was unknown


def learn(songs: list[Song], facts: dict) -> None:
    """Use what the AI has said about songs in any set so far: the real year, and how hard a floor
    reacts. Loudness alone puts a loud album track above a quiet-sounding anthem."""
    for s in songs:
        f = facts.get(s.key)
        if not f:
            continue
        s.year = f.get("year") or s.year
        lift = f["lift"]
        s.energy = float(np.clip(0.45 * s.sound + 0.55 * (lift * 10 - 2), 0, 100))
        if s.role_from == "sound":
            s.role = ("peak" if lift >= 9 else "reset" if lift <= 3 and s.sound < 45 else "opener" if lift <= 4 and s.sound < 50
                      else "booster" if lift >= 8 else "maintainer")


def genre_names(songs: list[Song], bins: list[str]) -> list[str]:
    """Everything a leg can ask for: bins, main styles, then finer styles the library really has."""
    seen: dict[str, int] = {}
    for s in songs:
        for g in s.styles:
            seen[g.lstrip("#")] = seen.get(g.lstrip("#"), 0) + 1
    finer = [g for g, n in sorted(seen.items(), key=lambda kv: -kv[1]) if n >= 8 and g not in MAIN_STYLES]
    return [*bins, *MAIN_STYLES, *finer[:90]]


def is_genre(s: Song, g: str) -> bool:
    return s.bin == g or has_style(s.styles, g)


# --- where songs are from ----------------------------------------------------------------------------

def place_name(code: str) -> str:
    """"JP" -> "Japan", "jpn" -> "Japanese"."""
    name = COUNTRY_NAMES.get(code) or LANGUAGE_NAMES.get(code, code)
    return name.upper() if name in ("usa", "uk", "uae") else name.replace("-", " ").title()


def origin_names(songs: list[Song]) -> dict[str, list]:
    """Countries and languages with enough songs to be worth a button, most first: [code, name, songs]."""
    out = {}
    for field_, plural, known in (("country", "countries", COUNTRY_NAMES), ("language", "languages", SUNG_IN)):
        count: dict[str, int] = {}
        for s in songs:
            code = getattr(s, field_)
            if code in known and code != "XW":
                count[code] = count.get(code, 0) + 1
        out[plural] = [[c, place_name(c), n] for c, n in sorted(count.items(), key=lambda kv: -kv[1]) if n >= 3]
    return out


def has_origin(leg: dict) -> bool:
    return bool(leg["countries"] or leg["languages"])


def from_there(s: Song, leg: dict) -> bool:
    """From one of the leg's countries or sung in one of its languages (`both`: the two together)."""
    here, sung = s.country in leg["countries"], s.language in leg["languages"]
    return here and sung if leg["both"] else here or sung


def origin_text(leg: dict) -> str:
    where = "from " + " or ".join(map(place_name, leg["countries"])) if leg["countries"] else ""
    words = [place_name(x) for x in leg["languages"] if x != "zxx"]
    sung = " or ".join([*(["sung in " + " or ".join(words)] if words else []), *(["with no words"] if "zxx" in leg["languages"] else [])])
    return (" and " if leg["both"] else " or ").join(x for x in (where, sung) if x)


def leg_text(leg: dict, empty: str) -> str:
    what = " / ".join([*(MAIN_STYLES.get(g, g) for g in leg["genres"]), *leg["decades"]])
    return " ".join(x for x in (what, origin_text(leg)) if x) or empty


# --- the brief -----------------------------------------------------------------------------------

def clean_brief(raw: dict, genres: list[str], config) -> dict:
    """A brief with only known values in sane ranges, whoever wrote it (form, AI or a test)."""
    sets = config.settings("sets")
    known = {fold(g): g for g in genres} | {fold(n): s for s, n in MAIN_STYLES.items()}

    def names(value) -> list[str]:
        value = value if isinstance(value, list) else []
        return list(dict.fromkeys(known[fold(str(g))] for g in value if fold(str(g)) in known))

    def codes(value, table: dict[str, str]) -> list[str]:
        value = value if isinstance(value, list) else []
        return list(dict.fromkeys(v for v in value if isinstance(v, str) and v in table))[:25]

    def text(value, size: int = 80) -> list[str]:
        return [str(v).strip()[:size] for v in value if str(v).strip()][:20] if isinstance(value, list) else []

    def number(value, low: float, high: float, default: float) -> float:
        try:
            return min(max(float(value), low), high)
        except (TypeError, ValueError):
            return default

    b = DEFAULT | {k: v for k, v in (raw or {}).items() if k in DEFAULT}
    b["minutes"] = int(number(b["minutes"], 10, 480, 60))
    b["shape"] = b["shape"] if b["shape"] in {s["id"] for s in sets.get("shape", [])} else "journey"
    b["place"] = b["place"] if b["place"] in {p["id"] for p in sets.get("place", [])} else ""
    b["pace"] = b["pace"] if b["pace"] in sets.get("pace", {}) else ""
    b["peaks"] = b["peaks"] if b["peaks"] in ("any", "end", "none") else "any"
    b["known"] = b["known"] if b["known"] in ("any", "hits", "deep") else "any"
    b["energy"] = int(number(b["energy"], -3, 3, 0))
    b["bpm_min"], b["bpm_max"] = (int(number(b[k], 0, 200, 0)) for k in ("bpm_min", "bpm_max"))
    if b["bpm_min"] and b["bpm_max"] and b["bpm_min"] > b["bpm_max"]:
        b["bpm_min"], b["bpm_max"] = b["bpm_max"], b["bpm_min"]
    b["avoid"], b["avoid_artists"], b["include"] = names(b["avoid"]), text(b["avoid_artists"]), text(b["include"])
    b["vibe"], b["notes"] = str(b["vibe"] or "")[:400], text((raw or {}).get("cannot") or b["notes"], 200)
    legs = []
    for leg in (b["legs"] if isinstance(b["legs"], list) else [])[:5]:
        if isinstance(leg, dict):
            decades = [d for d in leg.get("decades") or [] if d in DECADES]
            countries, languages = codes(leg.get("countries"), COUNTRY_NAMES), codes(leg.get("languages"), SUNG_IN)
            legs.append({"genres": names(leg.get("genres")), "decades": decades, "countries": countries, "languages": languages,
                         "both": bool(leg.get("both") and countries and languages), "share": number(leg.get("share"), 0.05, 1, 1.0)})
    legs = legs or [{"genres": [], "decades": [], "countries": [], "languages": [], "both": False, "share": 1.0}]
    total = sum(x["share"] for x in legs)
    b["legs"] = [x | {"share": round(x["share"] / total, 3)} for x in legs]
    return b


def read_origins(low: str, genres: list[str]) -> list[tuple[int, list[str], list[str]]]:
    """[(where in the text, countries, languages)]: "japanese", "from japan", "sung in japanese"."""
    named = [f" {fold(g)} " for g in genres if f" {fold(g)} " in low]
    out = []
    for word, (countries, languages) in NATIONALITIES.items():
        m = re.search(rf" {word} ", low)
        if not m or any(f" {word} " in g for g in named):  # "french house" is a style
            continue
        only = languages and re.search(rf" (?:in|sung in) {word} | {word} (?:language|lyrics|vocals?|singing|speaking) ", low)
        out.append((m.start(), [] if only else countries, languages))
    for code, name in COUNTRY_NAMES.items():
        if (m := re.search(rf" {re.escape(fold(name.replace('-', ' ')))} ", low)) and not any(m[0] in g for g in named):
            out.append((m.start(), [code], []))
    return sorted(out)


def read_prompt_offline(text: str, genres: list[str], config) -> dict:
    """The plain-word version of `read_prompt`, for when Gemini is off or used up for today."""
    low = " " + fold(text) + " "
    b: dict = {"vibe": text, "notes": ["Read without AI, so only plain words were understood. Check the choices."]}
    if m := re.search(r"(\d+(?:\.\d+)?)\s*-?\s*(hours?|hrs?|h)\b", text, re.I):
        b["minutes"] = float(m[1]) * 60
    if m := re.search(r"(\d+)\s*-?\s*(minutes?|mins?|m)\b", text, re.I):
        b["minutes"] = b.get("minutes", 0) + float(m[1])
    if m := re.search(r"(\d{2,3})\s*(?:-|to|–)\s*(\d{2,3})\s*bpm", text, re.I):
        b["bpm_min"], b["bpm_max"] = m[1], m[2]
    sets = config.settings("sets")
    for kind, words in (("shape", {"warmup": "warm up|warmup|opening for", "closing": "closing|last hour|wind down",
                                   "peak": "peak time|peak hour|prime time", "steady": "background|steady|dinner",
                                   "build": "build up|builds|building"}),
                        ("place", {p["id"]: "|".join(fold(w) for w in re.split(r" / ", p["name"])) for p in sets.get("place", [])})):
        for id_, pattern in words.items():
            if re.search(rf" ({pattern}) ", low):
                b.setdefault(kind, id_)
    found = [(m.start(), -len(g), g) for g in genres for part in {fold(MAIN_STYLES.get(g, g.replace("-", " "))), *(fold(p) for p in g.split(" / "))}
             if part and (m := re.search(rf" {re.escape(part)} ", low))]
    picked: list[tuple[int, str]] = []
    for at, size, g in sorted(found):
        if not any(a <= at < a + 1 for a, _ in picked):
            picked.append((at, g))
    into = [m.start() for m in re.finditer(r" (?:into|then|to) ", low)]
    origins = read_origins(low, genres)
    marks = [a for a, *_ in [*picked, *origins]]
    cuts = [c for c in into if any(a < c for a in marks) and any(a > c for a in marks)][:3]
    edges = [0, *cuts, len(low)]
    legs = [{"genres": [g for a, g in picked if lo <= a < hi], "countries": [c for a, cs, _ in origins if lo <= a < hi for c in cs],
             "languages": [x for a, _, ls in origins if lo <= a < hi for x in ls]} for lo, hi in zip(edges, edges[1:], strict=False)]
    for leg in legs:
        if "zxx" in leg["languages"] and leg["countries"]:  # "Japanese instrumentals" are from Japan and have no words
            leg.update(languages=["zxx"], both=True)
    decades = [f"{'19' if int(d) >= 30 else '20'}{d}s" for d in re.findall(r"\b(?:19|20)?([0-9]0)s\b", text)]
    b["legs"] = [x | {"decades": decades, "share": 1} for x in legs if any(x.values())] or [{"genres": [], "decades": decades, "share": 1}]
    return clean_brief(b, genres, config)


def read_prompt(text: str, current: dict | None, genres: list[str], config, cache) -> tuple[dict, bool]:
    """(brief, was Gemini used). With `current`, the text is a change to that brief."""
    sets = config.settings("sets")
    if config.provider != "fake":
        usage = Usage(cache, config.section("vibes").get("daily_request_cap", 50))
        try:
            reply = ask("set_brief", {
                "genres": ", ".join(genres), "decades": ", ".join(DECADES),
                "countries": ", ".join(f"{c} {place_name(c)}" for c in COUNTRY_NAMES if c != "XW"),
                "languages": ", ".join(f"{c} {place_name(c)}" for c in SUNG_IN),
                "shapes": json.dumps([{k: s[k] for k in ("id", "about")} for s in sets.get("shape", [])]),
                "places": json.dumps([{k: p[k] for k in ("id", "about")} for p in sets.get("place", [])]),
                "current": json.dumps(current) if current else "(none: this is a new set)", "request": text}, "set_brief", on_attempt=usage.take)
            for _, countries, languages in read_origins(f" {fold(text)} ", genres):  # "Japanese" always means both, not just when the AI thinks of it
                for leg in reply["legs"]:
                    if countries and languages and set(leg.get("countries") or []) == set(countries) and not leg.get("languages"):
                        leg["languages"] = languages
            return clean_brief(reply, genres, config), True
        except Exception as e:  # noqa: BLE001 - cap used up, offline, overloaded: the plain reader still works
            if not isinstance(e, CapReached):
                print(f"set brief: {type(e).__name__}: {e}", flush=True)
    b = read_prompt_offline(text, genres, config)
    if current:  # keep what the words don't mention
        new = {k: v for k, v in b.items() if v != DEFAULT[k] and k not in ("vibe", "legs")}
        if any(leg["genres"] or leg["decades"] for leg in b["legs"]):
            new["legs"] = b["legs"]
        elif has_origin(b["legs"][0]):  # "make it Japanese" keeps the genres
            new["legs"] = [leg | {k: b["legs"][0][k] for k in ("countries", "languages", "both")} for leg in current["legs"]]
        b = clean_brief(current | new | {"vibe": f"{current.get('vibe', '')}. {text}"}, genres, config)
    return b, False


# --- the plan --------------------------------------------------------------------------------------

def place_of(brief: dict, config) -> dict:
    return next((p for p in config.settings("sets").get("place", []) if p["id"] == brief["place"]), {})


def crowd(brief: dict, config) -> str:
    """"hits", "deep" or "any": what was asked for, else what the place usually wants."""
    return brief["known"] if brief["known"] != "any" else place_of(brief, config).get("known", "any")


def minutes_on(s: Song, brief: dict, config) -> float:
    """How long this song stays on, in minutes: nobody plays every song to the last second."""
    sets = config.settings("sets")
    pace = brief["pace"] or place_of(brief, config).get("pace") or "normal"
    return max(min(s.duration / 60 - 0.4, float(sets.get("pace", {}).get(pace, 3.25))), 1.0)


def make_plan(brief: dict, count: int, config) -> Plan:
    sets = config.settings("sets")
    shape = next(s for s in sets["shape"] if s["id"] == brief["shape"])
    place = place_of(brief, config)
    xs, ys = zip(*shape["curve"], strict=True)
    at = np.linspace(0, 1, count) if count > 1 else np.array([0.5])
    energy = np.interp(at, xs, ys) + place.get("energy", 0) + 9 * brief["energy"]
    energy = np.clip(energy, 5, place.get("max_energy", 98))
    edges = np.cumsum([leg["share"] for leg in brief["legs"]])
    slots, since = [], 0
    for i in range(count):
        leg = int(min(np.searchsorted(edges, at[i] + 1e-9 if i else 0, side="right"), len(edges) - 1))
        new_leg = bool(slots) and leg != slots[-1].leg
        e, before, after = energy[i], energy[max(i - 1, 0)], energy[min(i + 1, count - 1)]
        if i < max(1, round(count * 0.12)) and energy[0] < 60:
            role = "opener"
        elif i and energy[: i + 1].max() - e > 14 and after >= e - 1 or brief["shape"] == "closing" and at[i] > 0.85:
            role = "reset"
        elif e >= 88 and since % 2 == 0:
            role = "peak"
        elif since >= 2 or e >= 84 or e - before > 9:  # two or three to hold, then one to lift
            role = "booster"
        else:
            role = "maintainer"
        if role == "peak" and (brief["peaks"] == "none" or brief["peaks"] == "end" and at[i] < 0.75):
            role = "booster"
        since = 0 if role == "booster" else since + 1
        slots.append(Slot(float(at[i]), float(e), role, leg, new_leg))
    if brief["peaks"] == "end" and energy[-1] >= 60:
        slots[-1].role = "peak"
        slots[-1].energy = max(slots[-1].energy, min(90, place.get("max_energy", 98)))
    return Plan(slots)


def fit_to_origin(songs: list[Song], brief: dict, holiday: str, count: int) -> tuple[dict, int, list[str]]:
    """(brief, most songs the set can have, notes). Country and language are rules, so a leg the library
    can't fill gets shorter, and so does the set."""
    legs = brief["legs"]
    if not any(map(has_origin, legs)):
        return brief, 10_000, []
    need = [max(1, round(leg["share"] * count)) for leg in legs]
    pools = leg_pools(songs, brief, holiday, [], need)
    have = [len({songs[j].name for j in np.flatnonzero(pool)}) if has_origin(leg) else 10_000 for leg, pool in zip(legs, pools, strict=True)]
    keep = [min(n, h) for n, h in zip(need, have, strict=True)]
    short = [(leg, h) for leg, n, h in zip(legs, need, have, strict=True) if h < n]
    if not sum(keep):
        raise ValueError(f"None of your songs fit {leg_text(short[0][0], 'this')}. Songs with no known country or language can't be counted: "
                         "you can set those in the Library tab.")
    notes = [(f"You have {h} songs close enough" if h > 1 else "You have one song close enough" if h else "You have no songs close enough")
             + f" to {leg_text(leg, 'this')}, so the set is shorter. Songs with no known country or language aren't counted." for leg, h in short]
    if short:
        legs = [leg | {"share": k / sum(keep)} for leg, k in zip(legs, keep, strict=True) if k]
        brief = brief | {"legs": legs, "minutes": max(3, round(brief["minutes"] * sum(keep) / sum(need)))}
    spare = len(legs) > 1  # shares round: leave one over, so a leg never runs dry before the next
    left = [h for h in have if h]
    return brief, max(1, min(int((h - (spare and h > 1)) / leg["share"] + 1e-6) for h, leg in zip(left, legs, strict=True))), notes


# --- choosing songs ---------------------------------------------------------------------------------

def tempo_gap(a, b):
    """Percent between two tempos, counting half and double time as the same beat."""
    ratio = np.log2(np.asarray(b, dtype=float) / a)
    direct = np.abs(ratio)
    double = np.abs(np.abs(ratio) - 1)
    return (2 ** np.minimum(direct, double) - 1) * 100, double < direct


def leg_pools(songs: list[Song], brief: dict, bins_holiday: str, notes: list[str], need: list[int]) -> list[np.ndarray]:
    """Which songs may play in each leg."""
    no_artist = {fold(a) for a in brief["avoid_artists"]}
    asked_holiday = any(bins_holiday in leg["genres"] for leg in brief["legs"])

    def allowed(s: Song) -> bool:
        if s.bin == bins_holiday and bins_holiday and not asked_holiday:
            return False  # nobody wants Christmas songs by accident
        return not (s.artists & no_artist or any(is_genre(s, g) for g in brief["avoid"]))

    ok = np.array([allowed(s) for s in songs], dtype=bool)
    if brief["bpm_min"] or brief["bpm_max"]:
        low, high = brief["bpm_min"] or 0, brief["bpm_max"] or 999
        bpm = np.array([s.bpm for s in songs])
        # "85 to 100" also takes a song measured at 180; "nothing over 126" means just that.
        times = (0.5, 1, 2) if brief["bpm_min"] and brief["bpm_max"] else (1,)
        ok &= sum((bpm * m >= low - 0.5) & (bpm * m <= high + 0.5) for m in times) > 0
    pools = []
    for leg, n in zip(brief["legs"], need, strict=True):
        genre = np.array([not leg["genres"] or any(is_genre(s, g) for g in leg["genres"]) for s in songs], dtype=bool)
        era = np.array([not leg["decades"] or decade(s.year) in leg["decades"] for s in songs], dtype=bool)
        there = np.array([not has_origin(leg) or from_there(s, leg) for s in songs], dtype=bool)
        pool = ok & genre & era & there
        label = leg_text(leg, "this set")
        if pool.sum() < n and leg["decades"] and (ok & genre & there).sum() > pool.sum():
            notes.append(f"Only {int(pool.sum())} songs fit {label}, so other years were let in.")
            pool = ok & genre & there
        if pool.sum() < n:
            # Closest thing the library has: the bins most of those songs live in, else everything allowed.
            bins = [s.bin for s, g in zip(songs, genre, strict=True) if g and s.bin]
            # With a country or language, better a short techno set than one filled up with pop.
            homes = {b for b in set(bins) if not has_origin(leg) or b in leg["genres"] or bins.count(b) >= 0.25 * len(bins)}
            wider = ok & there & np.array([s.bin in homes for s in songs], dtype=bool)
            if not has_origin(leg):
                notes.append(f"Only {int(pool.sum())} songs fit {label}, so similar songs fill the gaps.")
                pool = wider if wider.sum() >= n else ok
            elif (wider & ~pool).any():  # where it's from is a rule: never fill up with songs from elsewhere
                notes.append(f"Only {int(pool.sum())} songs fit {label}, so similar songs {origin_text(leg)} fill the gaps.")
                pool = pool | wider
        pools.append(pool)
    return pools


# Cost by steps on the Camelot wheel: the same key and its neighbours are free, the rest clash.
KEY_COST = np.array([0.0, 0.0, 0.45, 0.8, 0.92, 1.04, 1.16, 1.2])


class Search:
    """Scores every song for every slot, then finds the best running order."""

    def __init__(self, songs: list[Song], brief: dict, plan: Plan, pools, config, fit: dict[str, float], seed: int = 0, spots: dict | None = None):
        w = {"energy": 1.0, "role": 0.8, "tempo": 1.2, "key": 0.7, "fit": 1.5, "variety": 0.35} | config.settings("sets").get("weights", {})
        self.songs, self.brief, self.plan, self.w = songs, brief, plan, w
        limits = config.settings("sets").get("limits", {})
        self.max_tempo = float(limits.get("max_tempo_change", 6))
        self.spacing = int(limits.get("songs_between_same_artist", 8))
        pace = brief["pace"] or place_of(brief, config).get("pace") or "normal"
        self.quick = pace == "quick"
        self.bpm = np.array([s.bpm for s in songs])
        self.energy = np.array([s.energy for s in songs])
        self.keynum = np.array([int(s.camelot[:-1]) if s.camelot else 0 for s in songs])
        self.major = np.array([s.camelot.endswith("B") for s in songs])
        rng = np.random.default_rng(seed)
        base = rng.random(len(songs)) * w["variety"]
        base += np.array([0.0 if s.role_from != "sound" else 0.15 for s in songs])
        base -= np.array([0.08 * s.rating + 0.04 * min(s.plays, 5) for s in songs])
        base += np.array([0.8 if s.grade in ("Low bitrate", "Likely transcode") else 0.0 for s in songs])
        base -= np.array([1.0 if any(performs(s, a) for a in brief["include"]) else 0.0 for s in songs])
        fame = np.array([s.fame for s in songs])
        base += {"hits": 2.0 * (1 - fame), "deep": 1.2 * fame}.get(crowd(brief, config), 0.25 * (1 - fame))
        if fit:
            scores = np.array([fit.get(s.key, 3.0) for s in songs], dtype=float)
            base += w["fit"] * ((10 - scores) / 5) ** 1.5
            # A song the AI calls wrong for this is only used if nothing else is left.
            base += np.where(scores <= 2, 6.0, 0.0)
        first, last = (np.array([float((spots or {}).get(s.key) == x and fit.get(s.key, 0) >= 6) for s in songs]) for x in ("first", "last"))
        self.slot_cost = np.empty((len(plan.slots), len(songs)))
        # "Full energy" for a soul set is its own hottest songs, not a techno track's loudness, so the
        # curve is bent halfway toward what these genres really range over.
        span = {}
        for leg, pool in enumerate(pools):
            span[leg] = np.percentile(self.energy[pool], (4, 96)) if pool.sum() > 5 else (0, 100)
        self.aim = []
        for i, slot in enumerate(plan.slots):
            low, high = span[slot.leg]
            aim = float(np.clip(0.5 * slot.energy + 0.5 * (low + (high - low) * slot.energy / 100), low, high))
            self.aim.append(aim)
            off = np.abs(self.energy - aim) / 12
            role = np.array([0.0 if s.role == slot.role else 0.35 if slot.role in s.also else 1.0 for s in songs])
            # Wrong in a way the floor notices: an anthem too early, or a ballad at the peak.
            role += np.array([1.5 if s.role == "peak" and slot.role != "peak" and slot.energy < 80
                              else 2.0 if s.role == "reset" and slot.energy > 70 else 0.0 for s in songs])
            if brief["peaks"] == "none" or brief["peaks"] == "end" and slot.at < 0.75:
                role += np.array([3.0 if s.role == "peak" else 0.0 for s in songs])
            cost = base + w["energy"] * off**1.5 + w["role"] * role
            if slot.new_leg:
                cost = cost - np.array([0.5 if "pivot" in (s.role, *s.also) else 0.0 for s in songs])
            # The first and last songs are what people remember. Save the closers for the end.
            if i == 0:
                cost = cost - 2.0 * first
            elif slot.at > 0.35:
                cost = cost + 1.0 * first
            if i == len(plan.slots) - 1:
                cost = cost - 3.5 * last
            elif slot.at < 0.8:
                cost = cost + 2.5 * last
            self.slot_cost[i] = np.where(pools[slot.leg], cost, np.inf)

    def move_cost(self, last: int, slot: Slot, to: np.ndarray) -> np.ndarray:
        """Cost of going from song `last` to each song in `to`."""
        energy, keynum = self.energy[to], self.keynum[to]
        gap, double = tempo_gap(self.bpm[last], self.bpm[to])
        free = 1.0 + (0.5 if self.quick else 0) + (0.5 if slot.new_leg else 0)
        over = gap / (self.max_tempo * free)
        tempo = np.where(over <= 0.5, 0, np.where(over <= 1, over - 0.5, 0.5 + 2.0 * (over - 1)))
        tempo = np.minimum(tempo, 2.0 if self.quick or slot.new_leg else 4.0) + 0.3 * double
        step = np.abs(keynum - self.keynum[last])
        step = np.minimum(step, 12 - step) + (self.major[to] != self.major[last])
        key = KEY_COST[np.clip(step, 0, 7)]
        key = np.where((keynum == 0) | (self.keynum[last] == 0), 0.5, key)
        jump = np.maximum(np.abs(energy - self.energy[last]) - 22, 0) / 12
        return self.w["tempo"] * tempo + self.w["key"] * key * (0.6 if self.quick else 1) + 0.6 * jump

    def run(self, locked: dict[int, int], width: int = 24, branch: int = 14) -> list[int]:
        n, size = len(self.plan.slots), len(self.songs)
        by_name: dict[str, list[int]] = {}
        by_artist: dict[str, list[int]] = {}
        for i, s in enumerate(self.songs):
            by_name.setdefault(s.name, []).append(i)
            for a in s.artists:
                by_artist.setdefault(a, []).append(i)
        per_artist = 1 if n <= 10 else 2 if n <= 30 else 3
        wanted = {a for a in by_artist if any(f" {fold(w)} " in f" {a} " for w in self.brief["include"])}

        def versions(j: int) -> list[int]:
            return [k for k in by_name[self.songs[j].name] if self.same_song(j, k)]

        held = np.zeros(size, dtype=bool)  # locked songs and their other versions
        for j in locked.values():
            held[versions(j)] = True
        beams = [(0.0, [], held)]
        for i, slot in enumerate(self.plan.slots):
            if i in locked:
                one = np.array([locked[i]])
                beams = sorted(((cost + (float(self.move_cost(path[-1], slot, one)[0]) if path else 0.0), [*path, locked[i]], used)
                                for cost, path, used in beams), key=lambda x: x[0])
                continue
            # Only songs that suit this spot are worth comparing; the rest can never win. Enough are kept
            # that used songs and repeated artists don't empty the list.
            row = self.slot_cost[i]
            keep = min(size, 300 + 12 * n)
            few = np.argpartition(row, keep - 1)[:keep] if keep < size else np.arange(size)
            few = few[np.isfinite(row[few])]
            if not len(few):
                break
            own = row[few] + (self.move_cost(locked[i + 1], self.plan.slots[i + 1], few) if i + 1 in locked else 0.0)  # land well on it
            ahead = {a for d in range(1, self.spacing + 1) if i + d in locked for a in self.songs[locked[i + d]].artists}
            nxt = []
            for cost, path, used in beams:
                near, count = set(ahead), {}
                for back, j in enumerate(reversed(path)):
                    for a in self.songs[j].artists:
                        count[a] = count.get(a, 0) + 1
                        if back < self.spacing:
                            near.add(a)
                extra = np.zeros(size)
                for a in near | {a for a, c in count.items() if c >= per_artist}:
                    extra[by_artist.get(a, [])] += 2.0 if a in wanted else 12.0
                total = own + extra[few] + (self.move_cost(path[-1], slot, few) if path else 0.0)
                total[used[few]] = np.inf
                best = np.argpartition(total, min(branch, len(total)) - 1)[:branch]
                nxt += [(cost + float(total[b]), path, int(few[b]), used) for b in best if np.isfinite(total[b])]
            if not nxt:
                break  # the library ran out of songs for this brief
            nxt.sort(key=lambda x: x[0])
            beams, seen = [], set()
            for cost, path, j, used in nxt:  # keep beams that differ in more than their order
                mark = (j, frozenset(path))
                if mark in seen:
                    continue
                seen.add(mark)
                after = used.copy()
                after[versions(j)] = True
                beams.append((cost, [*path, j], after))
                if len(beams) >= width:
                    break
        return beams[0][1]

    def same_song(self, a: int, b: int) -> bool:
        """The same title by the same artist is one song; two songs called "Stay" are not."""
        x, y = self.songs[a], self.songs[b]
        return a == b or bool(x.artists & y.artists) or not x.artists or not y.artists


# --- asking how well songs fit -----------------------------------------------------------------------

def shortlist(search: Search, songs: list[Song], size: int, skip=()) -> list[int]:
    """The best songs for every slot in turn, so every part of the set has enough to choose from."""
    ranked = [list(np.argsort(row)) for row in search.slot_cost]
    out: dict[int, None] = {}
    artists: dict[str, int] = {}
    for depth in range(len(songs)):
        for row, order in zip(search.slot_cost, ranked, strict=True):
            if len(out) >= size:
                return list(out)
            j = int(order[depth]) if depth < len(order) else -1
            if j < 0 or not np.isfinite(row[j]) or j in out or songs[j].key in skip:
                continue
            a = next(iter(sorted(songs[j].artists)), songs[j].key)
            if artists.get(a, 0) < 4:
                artists[a] = artists.get(a, 0) + 1
                out[j] = None
    return list(out)


def describe_brief(brief: dict, config) -> str:
    place = place_of(brief, config)
    legs = " then ".join(", ".join([*(MAIN_STYLES.get(g, g) for g in leg["genres"]), *leg["decades"], *filter(None, [origin_text(leg)])]) or "any genre" for leg in brief["legs"])
    unwanted = [*(MAIN_STYLES.get(g, g) for g in brief["avoid"]), *brief["avoid_artists"]]
    known = {"hits": "The crowd wants songs it knows and can sing.", "deep": "Prefer deep cuts over well-known songs.", "any": ""}[crowd(brief, config)]
    return "\n".join(x for x in (f"Request: {brief['vibe'] or '(none, go by the rest)'}", f"Place: {place.get('about', 'not given')}",
                                 f"Genres in order: {legs}", f"Not wanted: {', '.join(unwanted)}" if unwanted else "", known) if x)


def fit_tag(brief: dict, config) -> str:
    return hashlib.sha256(f"2|{brief['shape']}|{describe_brief(brief, config)}".encode()).hexdigest()[:16]


def spots_of(brief: dict, config, cache) -> dict[str, str]:
    """Songs the AI said belong at the very start or very end of this set."""
    return cache.get("set_fit", fit_tag(brief, config) + ":spot") or {}


def rate_fit(candidates: list[Song], brief: dict, config, cache) -> tuple[dict, str]:
    """({song key: 0-10}, note). Saved per request, so reshuffling the same set costs nothing."""
    about, tag = describe_brief(brief, config), fit_tag(brief, config)
    have = cache.get("set_fit", tag) or {}
    new = [s for s in candidates if s.key not in have]
    if len(new) > 0.25 * len(candidates):
        usage = Usage(cache, config.section("vibes").get("daily_request_cap", 50))
        rows = [{"id": i, "artist": s.artist, "title": s.title, "genre": s.bin, "styles": [g.lstrip("#") for g in s.styles[:4]],
                 "year": s.year or None, "bpm": round(s.bpm), "energy": round(s.energy)} for i, s in enumerate(new)]
        facts = cache.get("song_facts", "all") or {}
        spots = spots_of(brief, config, cache)
        about += f"\nShape: {next((x['about'] for x in config.settings('sets')['shape'] if x['id'] == brief['shape']), '')}"
        try:
            reply = ask("set_fit", {"brief": about, "songs": "\n".join(json.dumps(r, ensure_ascii=False) for r in rows)}, "set_fit", on_attempt=usage.take)
            for x in reply["songs"]:
                if 0 <= x["id"] < len(new):
                    s = new[x["id"]]
                    have[s.key] = x["fit"]
                    facts[s.key] = {"lift": x["lift"]}
                    if x["spot"] != "any":
                        spots[s.key] = x["spot"]
                    if 1900 < x["year"] < (s.year or 9999):  # only ever earlier: tags carry reissue dates
                        facts[s.key]["year"] = x["year"]
            cache.set("set_fit", tag, have)
            cache.set("set_fit", tag + ":spot", spots)
            cache.set("song_facts", "all", facts)
        except CapReached:
            return have, "Today's AI limit is used up, so songs were matched by sound, genre and role only."
        except Exception as e:  # noqa: BLE001 - a set without AI taste beats no set
            print(f"set fit: {type(e).__name__}: {e}", flush=True)
            return have, "Gemini didn't answer, so songs were matched by sound, genre and role only."
    return have, ""


# --- putting it together ------------------------------------------------------------------------------

def find_included(songs: list[Song], include: list[str]) -> tuple[list[int], list[str]]:
    """Songs asked for by name, and names the library doesn't have."""
    found, missing = [], []
    for want in include:
        w = fold(want)
        if any(performs(s, want) for s in songs):
            continue  # an artist: handled as a preference
        parts = [fold(p) for p in re.split(r"\s+[-–—]\s+|\s+by\s+", want)]
        best = [i for i, s in enumerate(songs) if s.name and (s.name == w or len(parts) > 1 and any(
            s.name == p and any(performs(s, q) for q in parts if q != p) for p in parts))]
        if best:
            found.append(min(best, key=lambda i: (-round(songs[i].fame, 1), len(songs[i].title))))
        else:
            missing.append(want)
    return found, missing


def transition(a: Song, b: Song) -> dict:
    """What happens between two songs, in words a DJ would use."""
    gap, double = tempo_gap(a.bpm, b.bpm)
    gap, double = float(gap), bool(double)
    key = key_distance(a.camelot, b.camelot) if a.camelot and b.camelot else None
    tempo = "half / double time" if double and gap <= 6 else "same tempo" if gap < 0.8 else f"{b.bpm - a.bpm:+.0f} BPM"
    keys = "keys unknown" if key is None else "same key" if key == 0 else "keys mix" if key == 1 else "keys are a stretch" if key == 2 else "keys clash"
    grade = "smooth" if gap <= 4 and key is not None and key <= 1 else "cut" if gap > 8 else "careful" if gap > 6 or key is None or key > 2 else "fine"
    return {"gap": round(gap, 1), "tempo": tempo, "keys": keys, "grade": grade}


def describe_set(chosen: list[Song], slots: list[Slot], brief: dict, config) -> dict:
    rows, clock = [], 0.0
    for i, s in enumerate(chosen):
        on = minutes_on(s, brief, config)
        rows.append({"key": s.key, "artist": s.artist, "title": s.title, "bin": s.bin, "year": s.year, "bpm": s.bpm, "camelot": s.camelot,
                     "energy": round(s.energy), "role": s.role, "role_from": s.role_from, "grade": s.grade, "country": s.country, "language": s.language, "in_rekordbox": s.in_rekordbox,
                     "bpm_from": s.bpm_from, "at": round(clock, 1), "minutes": round(on, 1),
                     "target": round(slots[i].energy) if i < len(slots) else None, "job": slots[i].role if i < len(slots) else "",
                     "move": transition(chosen[i - 1], s) if i else None})
        clock += on
    moves = [r["move"]["grade"] for r in rows[1:]]
    return {"songs": rows, "minutes": round(clock), "smooth": sum(m in ("smooth", "fine") for m in moves), "moves": len(moves),
            "not_in_rekordbox": sum(not r["in_rekordbox"] for r in rows)}


def build_set(songs: list[Song], brief: dict, config, cache, locked: dict[int, str] | None = None, avoid_keys=(), seed: int = 0,
              use_ai: bool = True) -> dict:
    """The whole thing. `locked` = {position: song key} kept as they are."""
    buckets = config.settings("buckets")
    holiday = buckets.get("holiday", {}).get("bucket", "")
    keep = set((locked or {}).values())
    songs = [s for s in songs if s.key not in set(avoid_keys) or s.key in keep]
    index = {s.key: i for i, s in enumerate(songs)}
    fixed = {int(i): index[k] for i, k in (locked or {}).items() if k in index}
    notes: list[str] = list(brief["notes"])
    rough = np.median([minutes_on(s, brief, config) for s in songs]) if songs else 3
    if not songs:
        raise ValueError("No songs are ready yet. Run Look up tracks, then Measure BPM & key.")
    asked_for = brief["minutes"]
    brief, most, short = fit_to_origin(songs, brief, holiday, max(2, round(brief["minutes"] / rough)))
    notes += short
    most = max(most, max(fixed, default=0) + 1)
    count = min(max(2, round(brief["minutes"] / rough), max(fixed, default=0) + 1), most)
    wanted, missing = find_included(songs, brief["include"])
    notes += [f"“{m}” isn't in your library (or isn't ready yet)." for m in missing]

    def middle(n: int, place: dict) -> list[int]:
        """Open slots for songs asked for by name: not burned in the first songs, not left to the last one."""
        free = [i for i in range(n) if i not in place]
        return [i for i in free if 0.2 * n <= i < 0.95 * n - 1] or free

    def attempt(n: int, fit: dict, told: list[str]):
        plan = make_plan(brief, n, config)
        need = [sum(s.leg == i for s in plan.slots) for i in range(len(brief["legs"]))]
        pools = leg_pools(songs, brief, holiday, told, need)
        search = Search(songs, brief, plan, pools, config, fit, seed, spots_of(brief, config, cache) if fit else None)
        place = {i: j for i, j in fixed.items() if i < n}
        for j in wanted:
            if j not in place.values():
                free = middle(n, place)
                spot = np.abs(np.array([plan.slots[i].energy for i in free]) - songs[j].energy) + [0 if plan.slots[i].role in (songs[j].role, *songs[j].also) else 8 for i in free]
                place[free[int(np.argmin(spot))]] = j
        for want in brief["include"]:  # an artist asked for by name gets at least one song
            theirs = [j for j, s in enumerate(songs) if performs(s, want)]
            free = middle(n, place)
            if theirs and free and not set(theirs) & set(place.values()):
                cost = search.slot_cost[np.ix_(free, theirs)]
                if not np.isfinite(cost).any():  # outside the genres asked for, but asked for by name
                    aim = np.array(search.aim)[free][:, None]
                    cost = np.abs(search.energy[theirs][None, :] - aim) / 12 - 2 * np.array([songs[j].fame for j in theirs])
                at, which = np.unravel_index(int(np.argmin(cost)), cost.shape)
                place[free[at]] = theirs[which]
        return plan, search, place

    fit, ai = {}, False
    if use_ai and config.provider != "fake":
        size = int(config.section("sets").get("ai_shortlist", 160))
        fit = cache.get("set_fit", fit_tag(brief, config)) or {}
        ai = bool(fit)
        for _ in range(3):  # until enough songs suit it, show the AI the next best ones
            if sum(v >= 6 for v in fit.values()) >= 1.6 * count:
                break
            _, search, _ = attempt(count, {}, [])
            few = shortlist(search, songs, min(size, max(80, count * 7)), skip=fit)
            if not few:
                break
            fit, note = rate_fit([songs[j] for j in few], brief, config, cache)
            ai = bool(fit)
            if note:
                notes.append(note)
                break
            learn(songs, cache.get("song_facts", "all") or {})
    best = None
    search = None
    for width in (5, 5, 24, 24):  # song lengths differ: settle on a count that fills the time
        told: list[str] = []
        plan, search, place = attempt(count, fit, told)
        path = search.run(place, width)
        total = sum(minutes_on(songs[j], brief, config) for j in path)
        off = round((brief["minutes"] - total) / rough)
        if width == 24 and (best is None or abs(brief["minutes"] - total) < abs(brief["minutes"] - best[3])):
            best = plan, path, told, total, search.aim
        if width == 24 and not off:
            break
        if len(path) == count:
            count = min(max(2, count + off, max(fixed, default=0) + 1), most)
    plan, path, told, total, aim = best
    notes += told
    if len(path) < len(plan.slots) and total < brief["minutes"] - rough:
        notes.append(f"Your library ran out of songs for this, so the set is {round(total)} minutes instead of {brief['minutes']}.")
    asked = [s.energy for s in plan.slots]
    for s, a in zip(plan.slots, aim, strict=True):
        s.energy = a
    out = describe_set([songs[j] for j in path], plan.slots, brief, config)
    by_key = {s.key: s for s in songs}
    chosen = [by_key[r["key"]] for r in out["songs"]]
    close = sum(bool(a.artists & b.artists) for i, a in enumerate(chosen) for b in chosen[i + 1:i + 5])
    if close > 1:
        notes.append("There aren't enough different artists for a set this long, so some come back quickly. Try a shorter set or add a genre.")
    off = [r["energy"] - a for r, a in zip(out["songs"], asked, strict=False)]
    if np.mean(np.abs(off)) > 16:
        notes.append(f"Your songs for this are {'calmer' if np.mean(off) < 0 else 'more intense'} than the shape asks for, so it won't {'hit as hard' if np.mean(off) < 0 else 'stay as soft'} as planned.")
    guessed = sum(r["role_from"] == "sound" for r in out["songs"])
    if guessed > len(out["songs"]) / 2:
        notes.append(f"{guessed} of {len(out['songs'])} songs don't have a set role yet, so OCDJ judged them just for this set. Run Set roles to check them twice.")
    if place_of(brief, config).get("id") == "wedding" or re.search(r"\b(clean|kid|family|explicit)", brief["vibe"], re.I):
        notes.append("OCDJ can't hear lyrics, so check for explicit songs yourself.")
    return out | {"brief": brief | {"minutes": asked_for}, "notes": list(dict.fromkeys(notes)), "ai": ai, "curve": [round(s.energy) for s in plan.slots]}


def alternatives(songs: list[Song], brief: dict, keys: list[str], at: int, config, cache, avoid_keys=(), count: int = 8) -> list[dict]:
    """The best other songs for one position, judged with the songs before and after it."""
    index = {s.key: i for i, s in enumerate(songs)}
    path = [index[k] for k in keys if k in index]
    if not 0 <= at < len(path):
        return []
    plan = make_plan(brief, len(path), config)
    need = [1] * len(brief["legs"])
    pools = leg_pools(songs, brief, config.settings("buckets").get("holiday", {}).get("bucket", ""), [], need)
    search = Search(songs, brief, plan, pools, config, cache.get("set_fit", fit_tag(brief, config)) or {}, spots=spots_of(brief, config, cache))
    total, everyone = search.slot_cost[at].copy(), np.arange(len(songs))
    if at:
        total += search.move_cost(path[at - 1], plan.slots[at], everyone)
    if at + 1 < len(path):
        total += search.move_cost(path[at + 1], plan.slots[at + 1], everyone)
    others = [j for i, j in enumerate(path) if i != at]
    names = {songs[j].name for j in path}
    near = {a for i, j in enumerate(path) if i != at and abs(i - at) <= search.spacing for a in songs[j].artists}
    banned = set(avoid_keys)
    out, seen = [], set()
    for j in np.argsort(total):
        s = songs[j]
        if len(out) >= count or not np.isfinite(total[j]):
            break
        if j in others or s.name in names or s.name in seen or s.artists & near or s.key in banned:
            continue
        seen.add(s.name)
        row = {"key": s.key, "artist": s.artist, "title": s.title, "bpm": s.bpm, "camelot": s.camelot, "energy": round(s.energy), "role": s.role}
        row["into"] = transition(songs[path[at - 1]], s) if at else None
        row["out"] = transition(s, songs[path[at + 1]]) if at + 1 < len(path) else None
        out.append(row)
    return out


def export_set(name: str, keys: list[str], tracks, config) -> dict:
    """One playlist, in order, as a Rekordbox XML to import (playlist only, see playlists.py)."""
    import time

    from .playlists import write_playlists_xml

    by_key = {t.key: t for t in tracks}
    chosen = [by_key[k] for k in keys if k in by_key]
    if not chosen:
        raise ValueError("The set is empty.")
    name = " ".join(re.sub(r"[\x00-\x1f/]+", " ", name).split())[:80] or f"Set {time.strftime('%b %-d')}"
    safe = re.sub(r"[^a-z0-9]+", "-", fold(name)).strip("-")[:50] or "set"
    path = config.path("output") / f"crate-set-{safe}-{time.strftime('%Y%m%d-%H%M%S')}.xml"
    write_playlists_xml(chosen, {name: [t.key for t in chosen]}, path, root_name="OCDJ sets")
    return {"path": str(path), "name": name, "songs": len(chosen), "not_in_rekordbox": sum(not t.in_rekordbox for t in chosen)}
