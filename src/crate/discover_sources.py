"""Where new-song suggestions come from. Official APIs only, no scraping.

  deezer      related artists, artist mixes and listeners' playlists (no key)
  spotify     this year's releases on labels and by artists in the library (SPOTIFY_CLIENT_ID/SECRET)
  discogs     records collectors own or want most in your styles (DISCOGS_TOKEN)
  youtube     tracklists written under DJ sets (YOUTUBE_API_KEY)
  soundcloud  related tracks, and tracklists written under mixes (SOUNDCLOUD_CLIENT_ID/SECRET)

Each source takes the library profile's seeds and returns plain "finds":
  {"artist", "title", "source", "url", "date", "isrc", "dz", "ev": [{"kind", "why", "bin", "w", "seed"}]}
`w` (0-1) is how strongly that one clue suggests the song. Scoring and filtering are in discover.py."""

from __future__ import annotations

import base64
import datetime as dt
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from .http import HttpError, cache_key
from .matching import _MIX_WORDS, fold, similarity

DEEZER = "https://api.deezer.com"
SPOTIFY = "https://api.spotify.com/v1"
DISCOGS = "https://api.discogs.com"
YOUTUBE = "https://www.googleapis.com/youtube/v3"
SOUNDCLOUD = "https://api.soundcloud.com"
CACHE_NS = "discover_http"  # answers are reused for a few days, then asked again (new music comes out)

LINKS_NS = "discover_links"

NAMES = {"deezer": "Deezer", "spotify": "Spotify", "discogs": "Discogs", "youtube": "YouTube sets", "soundcloud": "SoundCloud"}
KEYS = {"deezer": (), "spotify": ("SPOTIFY_CLIENT_ID", "SPOTIFY_CLIENT_SECRET"), "discogs": ("DISCOGS_TOKEN",),
        "youtube": ("YOUTUBE_API_KEY",), "soundcloud": ("SOUNDCLOUD_CLIENT_ID", "SOUNDCLOUD_CLIENT_SECRET")}


def has_keys(source: str) -> bool:
    return all(os.environ.get(k) for k in KEYS[source])


class SourceStopped(RuntimeError):
    """This source can't answer any more today (limit reached, key refused). The others carry on."""


class Web:
    """Fetches for one run. Every worker thread gets its own connection and cache handle."""

    def __init__(self, make_http, workers: int = 4, should_stop=lambda: False):
        self.make_http, self.workers, self.should_stop = make_http, workers, should_stop
        self._local = threading.local()
        self._made: list = []
        self._lock = threading.Lock()
        self._tokens: dict[str, str] = {}
        self.requests = 0

    def http(self):
        if not hasattr(self._local, "http"):
            self._local.http = self.make_http()
            with self._lock:
                self._made.append(self._local.http)
        return self._local.http

    def close(self) -> None:
        for h in self._made:
            if getattr(h, "cache", None) is not None:
                h.cache.close()

    def get(self, url: str, params: dict | None = None, headers: dict | None = None) -> dict:
        if self.should_stop():
            return {}
        http, full = self.http(), cache_key(url, params)
        hit = http.cache.get(CACHE_NS, full) if http.cache is not None else None
        if hit is not None:
            return hit
        for wait in (2, 4, 6, 0):
            with self._lock:
                self.requests += 1
            data = http.get_json(url, params, headers=headers)
            error = data.get("error") if isinstance(data, dict) else None
            if isinstance(error, dict) and error.get("code") == 4 and wait:  # Deezer: "Quota limit exceeded"
                time.sleep(wait)
                continue
            break
        if error and url.startswith(DEEZER):
            return {}
        if http.cache is not None:
            http.cache.set(CACHE_NS, full, data)
        return data

    def map(self, fn, items: list, on_done=lambda: None) -> list:
        """fn over items in a few threads; one failed item never loses the rest."""
        failed: list[Exception] = []

        def one(item):
            if self.should_stop() or any(isinstance(e, SourceStopped) for e in failed):
                return None
            try:
                return fn(item)
            except Exception as exc:  # noqa: BLE001 - counted below
                failed.append(exc)
                return None
            finally:
                on_done()

        with ThreadPoolExecutor(self.workers) as pool:
            out = [x for x in pool.map(one, items) if x]
        stopped = next((e for e in failed if isinstance(e, SourceStopped)), None)
        if not out and (stopped or items and len(failed) == len(items)):
            raise stopped or failed[0]
        return out

    def token(self, source: str) -> str:
        """An app-only token (public data, no account access). Kept in memory for this run."""
        with self._lock:
            if source not in self._tokens:
                self._tokens[source] = _app_token(source)
            return self._tokens[source]


def _app_token(source: str) -> str:
    import httpx

    cid, secret = (os.environ[k] for k in KEYS[source])
    url = {"spotify": "https://accounts.spotify.com/api/token", "soundcloud": "https://secure.soundcloud.com/oauth/token"}[source]
    auth = base64.b64encode(f"{cid}:{secret}".encode()).decode()
    r = httpx.post(url, data={"grant_type": "client_credentials"}, headers={"Authorization": f"Basic {auth}"}, timeout=20)
    if r.status_code != 200:
        raise SourceStopped(f"{NAMES[source]} refused the key (HTTP {r.status_code}).")
    return r.json()["access_token"]


def _find(artist, title, source, ev, url="", date="", isrc="", dz=None) -> dict:
    return {"artist": artist, "title": title, "source": source, "url": url, "date": date or "", "isrc": isrc or "",
            "dz": dz, "ev": [ev]}


def _ev(kind, why, seed, w) -> dict:
    return {"kind": kind, "why": why, "bin": seed.bin, "w": round(w, 3), "seed": seed.key}


# --- Deezer ---------------------------------------------------------------------------------------

def deezer_artist(web: Web, seed) -> dict | None:
    """The right artist of that name: found through a song in the library when possible."""
    for title in seed.songs[:2]:
        r = web.get(f"{DEEZER}/search", {"q": f'artist:"{seed.name}" track:"{title}"', "limit": 5})
        for t in r.get("data") or []:
            if fold(t["artist"]["name"]) == seed.key and similarity(fold(t["title"].split("(")[0]), fold(title)) >= 0.8:
                return t["artist"]
    r = web.get(f"{DEEZER}/search/artist", {"q": seed.name, "limit": 5})
    same = [a for a in r.get("data") or [] if fold(a["name"]) == seed.key]
    # Several artists with one name: guessing would bring in the wrong music.
    return same[0] if len(same) == 1 or same and same[0].get("nb_fan", 0) > 5000 else None


def artist_links(web: Web, seed) -> dict | None:
    """{"id", "related": [[id, name], ...]} for a library artist. Remembered for months (who sounds like whom
    hardly changes), so every search adds artists and later ones know the library better."""
    cache = web.http().cache
    hit = cache.get(LINKS_NS, seed.key) if cache is not None else None
    if hit is not None:
        return hit if hit.get("id") else None
    a = deezer_artist(web, seed)
    rel = web.get(f"{DEEZER}/artist/{a['id']}/related", {"limit": 20}).get("data") or [] if a else []
    got = {"id": a["id"], "related": [[r["id"], r["name"]] for r in rel]} if a else {"id": None}
    if cache is not None and not web.should_stop():
        cache.set(LINKS_NS, seed.key, got)
    return got if a else None


def _dz(t: dict, ev: dict) -> dict:
    return _find(t["artist"]["name"], t["title"], "deezer", ev, t.get("link", ""), isrc=t.get("isrc", ""), dz=t["id"])


def similar_artists(links: dict[str, dict], profile, n: int) -> list[dict]:
    """Artists not in the library that the library's artists point to, best first, spread over the bins.
    One pointing at them says little; several say a lot (evals/run_discover_eval.py measures this)."""
    found: dict[str, dict] = {}
    for key, link in links.items():
        seed = profile.artists.get(key)
        if not seed or not link.get("id"):
            continue
        for i, (rid, name) in enumerate(link["related"]):
            f = fold(name)
            if f in profile.artists or not f:
                continue
            slot = found.setdefault(f, {"id": rid, "name": name, "from": []})
            slot["from"].append((seed, (1 + min(seed.count, 8)) ** 0.5 * (1 - i / 30) * profile.likes.of(key)))
    by_bin: dict[str, list] = {}
    for slot in found.values():
        slot["from"].sort(key=lambda x: -x[1])
        bins: dict[str, float] = {}
        for seed, w in slot["from"]:
            bins[seed.bin] = bins.get(seed.bin, 0) + w
        slot["score"] = sum(w for _, w in slot["from"]) * profile.likes.of_artist(slot["name"])
        slot["bin"] = max(bins, key=bins.get)
        by_bin.setdefault(slot["bin"], []).append(slot)
    share = {b: len(v) ** 0.5 for b, v in by_bin.items()}
    out = []
    for b, slots in by_bin.items():
        # A little shuffling, so the next search doesn't bring the same artists again.
        slots.sort(key=lambda x: -x["score"] * profile.rng.uniform(0.75, 1.25))
        keep = slots[: max(round(n * share[b] / sum(share.values())), 4)]
        top = max((x["score"] for x in keep), default=1) or 1
        for x in keep:
            x["w"] = 0.24 + 0.38 * (x["score"] / top) ** 0.5
        out += keep
    return out


def deezer(web: Web, seeds, profile, opts, step) -> list[dict]:
    out: list[dict] = []

    def from_artist(seed):
        a = artist_links(web, seed)
        if not a:
            return None
        finds = [_dz(t, _ev("own-artist", f"More from {seed.name}", seed, 0.24 + 0.22 * seed.strength))
                 for t in web.get(f"{DEEZER}/artist/{a['id']}/top", {"limit": 10}).get("data") or []]
        for t in web.get(f"{DEEZER}/artist/{a['id']}/radio", {"limit": 40}).get("data") or []:
            if t["artist"]["id"] != a["id"]:
                finds.append(_dz(t, _ev("mix", f"In Deezer's {seed.name} mix", seed, 0.22 + 0.15 * seed.strength)))
        return finds

    for finds in web.map(from_artist, seeds, step):
        out += finds

    # Learn a few more of the library's artists each time, those with the most songs first.
    memory = web.http().cache
    known = memory.all(LINKS_NS) if memory is not None else {}
    new = sorted((s for k, s in profile.artists.items() if k not in known), key=lambda s: -s.count)[: opts["learn_artists"]]
    web.map(lambda s: artist_links(web, s), new, step)
    links = memory.all(LINKS_NS) if memory is not None else {}
    profile.deezer_ids |= {k: v["id"] for k, v in links.items() if v.get("id")}

    def from_similar(slot):
        names = list(dict.fromkeys(s.name for s, _ in slot["from"]))[:3]
        seed = slot["from"][0][0].with_bin(slot["bin"])
        tops = web.get(f"{DEEZER}/artist/{slot['id']}/top", {"limit": 5}).get("data") or []
        return [_dz(t, _ev("similar", f"{slot['name']} is similar to {_and(names)}", seed, slot["w"] * (1 - i * 0.08))) for i, t in enumerate(tops)]

    for finds in web.map(from_similar, similar_artists(links, profile, opts["related_artists"]), step):
        out += finds

    def from_style(item):
        """Playlists named after a style, kept only if they already hold plenty of the owner's artists."""
        bin_name, style = item
        finds = []
        r = web.get(f"{DEEZER}/search/playlist", {"q": style, "limit": 12})
        lists = [p for p in r.get("data") or [] if 25 <= p.get("nb_tracks", 0) <= 600][:4]
        for p in lists:
            tracks = web.get(f"{DEEZER}/playlist/{p['id']}/tracks", {"limit": 100}).get("data") or []
            known = sum(profile.knows(t["artist"]["name"]) for t in tracks)
            share = known / max(len(tracks), 1)
            if known < 4 or share < 0.12:
                continue
            seed = profile.style_seed(bin_name, style)
            why = f"In the playlist “{p['title'].strip()[:60]}”, with {known} songs by artists you have"
            finds += [_dz(t, _ev("playlist", why, seed, min(0.10 + 0.5 * share, 0.36))) for t in tracks]
        return finds

    for finds in web.map(from_style, profile.styles_to_search(opts["styles_per_bin"]), step):
        out += finds
    return out


def _and(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


# --- Spotify ----------------------------------------------------------------------------------------

def spotify(web: Web, seeds, profile, opts, step) -> list[dict]:
    head = {"Authorization": f"Bearer {web.token('spotify')}"}
    today = dt.date.today()
    years = f"{today.year}" if today.month > 3 else f"{today.year - 1}-{today.year}"

    def search(q: str) -> list[dict]:
        try:
            r = web.get(f"{SPOTIFY}/search", {"q": q, "type": "track", "limit": 10}, headers=head)
        except HttpError as exc:
            if exc.status in (401, 403, 429):
                raise SourceStopped(f"Spotify stopped answering (HTTP {exc.status}).") from exc
            raise
        return [t for t in (r.get("tracks") or {}).get("items") or [] if t]

    def finds(tracks, ev):
        return [_find(", ".join(a["name"] for a in t["artists"]), t["name"], "spotify", dict(ev),
                      (t.get("external_urls") or {}).get("spotify", ""), (t.get("album") or {}).get("release_date", ""),
                      (t.get("external_ids") or {}).get("isrc", "")) for t in tracks]

    def by_label(seed):
        tracks = search(f'label:"{_plain(seed.name)}" year:{years}')
        return finds(tracks, _ev("label", f"Out this year on {seed.name}, a label you have {seed.count} songs from",
                                 seed, 0.20 + 0.22 * seed.strength))

    def by_artist(seed):
        tracks = [t for t in search(f'artist:"{_plain(seed.name)}" year:{years}')
                  if any(fold(a["name"]) == seed.key for a in t["artists"])]
        return finds(tracks, _ev("new-by-artist", f"New from {seed.name}", seed, 0.36 + 0.22 * seed.strength))

    out: list[dict] = []
    jobs = [(by_label, s) for s in profile.label_seeds(opts["labels"])] + [(by_artist, s) for s in seeds[: opts["spotify_artists"]]]
    for f in web.map(lambda j: j[0](j[1]), jobs, step):
        out += f
    return out


def _plain(text: str) -> str:
    return text.replace('"', " ").strip()


# --- Discogs ----------------------------------------------------------------------------------------

def discogs(web: Web, seeds, profile, opts, step) -> list[dict]:
    head = {"Authorization": f"Discogs token={os.environ['DISCOGS_TOKEN']}"}
    year = dt.date.today().year

    def search(item):
        (bin_name, style), kind = item
        q = {"style": style, "per_page": 12, "sort_order": "desc"}
        q |= {"type": "release", "year": year, "sort": "want"} if kind == "wanted" else {"type": "master", "sort": "have", "format": "12\""}
        return [(r, bin_name, style, kind, i) for i, r in enumerate(web.get(f"{DISCOGS}/database/search", q, headers=head).get("results") or [])]

    hits: dict[str, tuple] = {}
    styles = profile.styles_to_search(opts["discogs_styles"], per_bin=False)
    for rows in web.map(search, [(s, k) for s in styles for k in ("wanted", "staple")], step):
        for r, bin_name, style, kind, i in rows:
            artist = r.get("title", "").split(" - ")[0]
            if fold(artist) in ("various", "various artists") or not r.get("resource_url"):
                continue
            # Records by artists already in the library first, then the most wanted.
            rank = i - (12 if profile.knows(_discogs_name(artist)) else 0)
            old = hits.get(fold(r["title"]))
            if old is None or rank < old[0]:
                hits[fold(r["title"])] = (rank, r, bin_name, style, kind)
    best = sorted(hits.values(), key=lambda x: x[0])[: opts["discogs_records"]]

    def tracks(item):
        rank, r, bin_name, style, kind = item
        d = web.get(r["resource_url"], headers=head)
        main = _and([_discogs_name(a["name"]) for a in d.get("artists") or []] or [r["title"].split(" - ")[0]])
        c = r.get("community") or {}
        reissue = {"Reissue", "Repress", "Remastered"} & set(r.get("format") or [])
        if kind == "wanted":
            why = f"On one of this year's most wanted {style} {'reissues' if reissue else 'records'} on Discogs"
        else:
            why = f"A {style} staple: {c.get('have', 0):,} collectors have it on Discogs"
        seed = profile.style_seed(bin_name, style)
        w = 0.42 if rank < 0 else 0.28
        url = f"https://www.discogs.com{r['uri']}" if str(r.get("uri", "")).startswith("/") else ""
        date = str(r.get("year", "")) if kind == "wanted" and not reissue else ""
        songs = [t for t in d.get("tracklist") or [] if t.get("title") and t.get("type_", "track") == "track"][:4]
        return [_find(_and([_discogs_name(a["name"]) for a in t["artists"]]) if t.get("artists") else main, t["title"],
                      "discogs", _ev(kind, why, seed, w - 0.04 * i), url, date) for i, t in enumerate(songs)]

    out: list[dict] = []
    for f in web.map(tracks, best, step):
        out += f
    return out


def _discogs_name(name: str) -> str:
    return re.sub(r"\s*\(\d+\)|\*$", "", name).strip()


# --- tracklists written as text --------------------------------------------------------------------

_TIME = r"[\[\(]?\s*(?:\d{1,2}:)?\d{1,3}:\d{2}\s*[\]\)]?"
_LEAD = re.compile(rf"^\s*(?:(?:#?\d{{1,3}}\s*(?:[.)\]-]|:(?!\d))\s*|{_TIME}\s*(?:[-–—|:]\s*(?:{_TIME})?\s*)?|[•*▪►▶+-]\s+|w/\s*))+", re.I)
_NUMBERED = re.compile(rf"^\s*(?:#?\d{{1,3}}\s*[.):\]]\s|{_TIME})|{_TIME}\s*$")
_DASH = re.compile(r"\s+[-–—]\s+|\s+[–—]|[–—]\s+")
_NOT_A_SONG = re.compile(r"https?:|www\.|@\w|\.com\b|\b(instagram|facebook|twitter|tiktok|soundcloud|spotify|subscribe|follow|booking|"
                         r"tickets|merch|patreon|telegram|discord|recorded|filmed|directed|copyright)\b", re.I)


def parse_tracklist(text: str, strict: bool = False) -> list[tuple[str, str]]:
    """(artist, title) for each song line in pasted text. strict = only lines with a time or number in
    front (or a time at the end), for text that also holds other things, like a video description."""
    out, seen = [], set()
    for line in (text or "")[:60_000].splitlines():
        line = line.strip()
        if not 5 < len(line) < 220 or _NOT_A_SONG.search(line) or strict and not _NUMBERED.search(line):
            continue
        line = _LEAD.sub("", line, count=1)
        line = re.sub(rf"\s*{_TIME}\s*$", "", line).strip()
        # A label in brackets at the end: "Artist - Title [Defected]". Mix names stay.
        line = re.sub(r"\s*\[([^\]]*)\]\s*$", lambda m: m[0] if _MIX_WORDS.search(m[1]) else "", line)
        parts = _DASH.split(line, maxsplit=1)
        if len(parts) != 2:
            continue
        artist, title = (p.strip(" \"“”'·|") for p in parts)
        names = {fold(artist), fold(title)}
        if not all(names) or names & {"id", "unknown", "unreleased", "intro", "outro"} or len(artist) > 90 or len(title) > 120:
            continue
        k = (fold(artist), fold(title))
        if k not in seen:
            seen.add(k)
            out.append((artist, title))
    return out


def set_finds(name: str, url: str, songs: list[tuple[str, str]], source: str, profile, fallback) -> list[dict]:
    """Songs from one DJ set. A set counts more the more of the owner's own music is in it."""
    if len(songs) < 5:
        return []
    owned = sum(profile.owns(a, t) for a, t in songs)
    known = sum(profile.knows(a) for a, _ in songs)
    if known < 2:
        return []
    bins = [b for a, _ in songs if (b := profile.bin_of(a))]
    seed = fallback.with_bin(max(set(bins), key=bins.count)) if bins else fallback
    have = f"{owned} song{'s' if owned != 1 else ''} you have" if owned else f"{known} by artists you have"
    why = f"Played in “{name.strip()[:70]}”, a set with {have}"
    w = min(0.22 + 0.5 * (known + owned) / len(songs), 0.6)
    return [_find(a, t, source, _ev("set", why, seed, w), url) for a, t in songs]


# --- YouTube ----------------------------------------------------------------------------------------

def youtube_id(text: str) -> str:
    m = re.search(r"(?:youtu\.be/|youtube\.com/(?:watch\?(?:[^\s#]*&)?v=|live/|shorts/|embed/))([\w-]{11})", text or "")
    return m[1] if m else ""


def _yt(web: Web, what: str, params: dict) -> dict:
    try:
        # The key goes in a header, so it never ends up in a web address, the cache or an error message.
        return web.get(f"{YOUTUBE}/{what}", params, headers={"X-Goog-Api-Key": os.environ["YOUTUBE_API_KEY"]})
    except HttpError as exc:
        if "commentsDisabled" in exc.body or what == "commentThreads":
            return {}
        if exc.status == 400 or exc.status in (401, 403, 429):
            why = "Today's free YouTube limit is used up." if "quota" in exc.body.lower() else f"YouTube refused the key (HTTP {exc.status})."
            raise SourceStopped(why) from exc
        raise


def youtube_tracklist(web: Web, video: dict) -> list[tuple[str, str]]:
    """From the description, or from a viewer's comment when the description has none."""
    songs = parse_tracklist(video["snippet"].get("description", ""), strict=True)
    if len(songs) >= 5:
        return songs
    r = _yt(web, "commentThreads", {"part": "snippet", "videoId": video["id"], "order": "relevance", "maxResults": 30, "textFormat": "plainText"})
    texts = [c["snippet"]["topLevelComment"]["snippet"].get("textDisplay", "") for c in r.get("items") or []]
    return max([songs, *(parse_tracklist(t, strict=True) for t in texts)], key=len)


def youtube(web: Web, seeds, profile, opts, step) -> list[dict]:
    # One search costs 100 of the 10,000 free units a day, everything else 1.
    wanted = [(s, f"{s.name} dj set tracklist") for s in seeds[: opts["youtube_searches"] - 3]]
    wanted += [(profile.style_seed(b, s), f"{s} dj set tracklist") for b, s in profile.styles_to_search(3, per_bin=False)]

    def search(item):
        seed, q = item
        r = _yt(web, "search", {"part": "snippet", "q": q, "type": "video", "videoDuration": "long", "maxResults": 10})
        return [(i["id"]["videoId"], seed) for i in r.get("items") or [] if i.get("id", {}).get("videoId")]

    videos: dict[str, object] = {}
    for hits in web.map(search, wanted, step):
        for vid, seed in hits:
            videos.setdefault(vid, seed)
    ids, out = list(videos), []
    for start in range(0, len(ids), 50):
        r = _yt(web, "videos", {"part": "snippet", "id": ",".join(ids[start:start + 50])})

        def read(v):
            return set_finds(v["snippet"].get("title", "a set"), f"https://www.youtube.com/watch?v={v['id']}", youtube_tracklist(web, v),
                             "youtube", profile, videos[v["id"]])

        for f in web.map(read, r.get("items") or [], step):
            out += f
    return out


def youtube_video(web: Web, video_id: str) -> tuple[str, list[tuple[str, str]]]:
    items = _yt(web, "videos", {"part": "snippet", "id": video_id}).get("items") or []
    return (items[0]["snippet"].get("title", ""), youtube_tracklist(web, items[0])) if items else ("", [])


# --- SoundCloud -------------------------------------------------------------------------------------

def _sc_song(t: dict) -> tuple[str, str]:
    """Uploads are often titled "Artist - Title"; otherwise the uploader is the artist."""
    title = t.get("title") or ""
    parts = _DASH.split(title, maxsplit=1)
    if len(parts) == 2 and not _MIX_WORDS.search(parts[1].split("(")[0]):
        return parts[0].strip(), parts[1].strip()
    return t.get("metadata_artist") or (t.get("user") or {}).get("username", ""), title


def soundcloud(web: Web, seeds, profile, opts, step) -> list[dict]:
    head = {"Authorization": f"OAuth {web.token('soundcloud')}"}

    def get(path: str, params: dict) -> list[dict]:
        try:
            r = web.get(f"{SOUNDCLOUD}{path}", params, headers=head)
        except HttpError as exc:
            if exc.status in (401, 403, 429):
                raise SourceStopped(f"SoundCloud stopped answering (HTTP {exc.status}).") from exc
            raise
        return r if isinstance(r, list) else r.get("collection") or []

    def from_seed(seed):
        finds = []
        for title in seed.songs[:2]:
            mine = next((t for t in get("/tracks", {"q": f"{seed.name} {title}", "limit": 5, "access": "playable"})
                         if similarity(fold(_sc_song(t)[1].split("(")[0]), fold(title)) >= 0.75), None)
            if not mine:
                continue
            for t in get(f"/tracks/{mine.get('urn') or mine.get('id')}/related", {"limit": 20, "access": "playable"}):
                if 90_000 <= (t.get("duration") or 0) <= 900_000:
                    artist, name = _sc_song(t)
                    finds.append(_find(artist, name, "soundcloud", _ev("related", f"SoundCloud pairs it with {seed.name}'s “{title}”", seed,
                                                                         0.22 + 0.18 * seed.strength),
                                       t.get("permalink_url", ""), str(t.get("release_year") or ""), t.get("isrc") or ""))
            break
        for t in get("/tracks", {"q": f"{seed.name} mix tracklist", "limit": 10, "duration[from]": 1_500_000}):
            finds += set_finds(t.get("title", "a mix"), t.get("permalink_url", ""), parse_tracklist(t.get("description") or "", strict=True),
                               "soundcloud", profile, seed)
        return finds

    out: list[dict] = []
    for f in web.map(from_seed, seeds[: opts["soundcloud_artists"]], step):
        out += f
    return out


SOURCES = {"deezer": deezer, "spotify": spotify, "discogs": discogs, "youtube": youtube, "soundcloud": soundcloud}
