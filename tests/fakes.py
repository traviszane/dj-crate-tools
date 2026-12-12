"""Test fixtures that need no network and no ffmpeg: tone files, fake MP3/FLAC containers,
a fake Rekordbox XML export, and fake HTTP / Spotify responses."""

from __future__ import annotations

import json
import struct
import wave
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import numpy as np


# --- audio ------------------------------------------------------------------------------------

def noise_wav(path: Path, cutoff_khz: float | None, seconds: float = 3.0, sr: int = 44100, seed: int = 1) -> Path:
    """16-bit stereo WAV of pink-ish noise, brick-wall low-passed at cutoff_khz (None = full band)."""
    rng = np.random.default_rng(seed)
    x = rng.standard_normal(int(sr * seconds))
    spec = np.fft.rfft(x)
    f = np.fft.rfftfreq(len(x), 1 / sr)
    spec *= 1 / np.sqrt(np.maximum(f, 50) / 50)
    if cutoff_khz:
        spec[f > cutoff_khz * 1000] = 0
    y = np.fft.irfft(spec, len(x))
    y = (y / np.abs(y).max() * 0.5 * 32767).astype(np.int16)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(np.repeat(y, 2).tobytes())
    return path


_BITRATE_INDEX = {32: 1, 64: 5, 128: 9, 192: 11, 256: 13, 320: 14}


def fake_mp3(path: Path, kbps: int = 320, frames: int = 200) -> Path:
    """Valid MPEG-1 Layer III frames of silence-like zeros: enough for mutagen to read the
    bitrate and length (and to hold ID3 tags). Not decodable as real music."""
    header = bytes([0xFF, 0xFB, (_BITRATE_INDEX[kbps] << 4) | 0x00, 0x44])
    size = 144 * kbps * 1000 // 44100
    frame = header + b"\x00" * (size - 4)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(frame * frames)
    return path


def fake_flac(path: Path, seconds: int = 30, sr: int = 44100) -> Path:
    """A FLAC container with only a STREAMINFO block: mutagen reads format and holds tags."""
    total = seconds * sr
    info = struct.pack(">HH", 4096, 4096) + b"\x00\x00\x00" + b"\x00\x00\x00"
    packed = (sr << 44) | ((2 - 1) << 41) | ((16 - 1) << 36) | total
    info += packed.to_bytes(8, "big") + b"\x00" * 16
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"fLaC" + bytes([0x80]) + len(info).to_bytes(3, "big") + info)
    return path


def tag_mp3(path: Path, **fields) -> Path:
    from mutagen.easyid3 import EasyID3
    from mutagen.id3 import ID3, ID3NoHeaderError

    try:
        tags = EasyID3(path)
    except ID3NoHeaderError:
        ID3().save(path)
        tags = EasyID3(path)
    for k, v in fields.items():
        tags[k] = v
    tags.save()
    return path


# --- Rekordbox XML ------------------------------------------------------------------------

def rekordbox_xml(path: Path, tracks: list[dict], playlists: dict[str, list[int]] | None = None) -> Path:
    """tracks: dicts of TRACK attributes (TrackID, Name, Artist, Location as a plain path, ...),
    plus optional 'cues': [(num, start, end_or_None)]."""
    from xml.sax.saxutils import quoteattr

    from urllib.parse import quote

    lines = ['<?xml version="1.0" encoding="UTF-8"?>', '<DJ_PLAYLISTS Version="1.0.0">',
             '<PRODUCT Name="rekordbox" Version="7.1.0" Company="AlphaTheta"/>',
             f'<COLLECTION Entries="{len(tracks)}">']
    for t in tracks:
        t = dict(t)
        cues = t.pop("cues", [])
        # Exactly as Rekordbox writes it: file://localhost/Users/... (one slash).
        t["Location"] = "file://localhost" + quote(str(t["Location"]))
        attrs = " ".join(f"{k}={quoteattr(str(v))}" for k, v in t.items())
        lines.append(f"<TRACK {attrs}>")
        for num, start, end in cues:
            end_attr = f' End="{end}"' if end is not None else ""
            lines.append(f'<POSITION_MARK Name="" Type="{4 if end is not None else 0}" Start="{start}"{end_attr} Num="{num}"/>')
        lines.append("</TRACK>")
    lines.append("</COLLECTION><PLAYLISTS>")
    pls = playlists or {}
    lines.append(f'<NODE Type="0" Name="ROOT" Count="{len(pls)}">')
    for name, ids in pls.items():
        lines.append(f'<NODE Name={quoteattr(name)} Type="1" KeyType="0" Entries="{len(ids)}">')
        lines += [f'<TRACK Key="{i}"/>' for i in ids]
        lines.append("</NODE>")
    lines.append("</NODE></PLAYLISTS></DJ_PLAYLISTS>")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines))
    return path


# --- HTTP ---------------------------------------------------------------------------------

class FakeHttp:
    """Answers get_json from a routing function; counts calls and caches like the real one."""

    def __init__(self, route, cache=None):
        self.route = route
        self.calls: list[str] = []
        self.cache = cache

    def get_json(self, url, params=None, headers=None, cache_ns=None, retries=0):
        key = url + "?" + json.dumps(sorted((params or {}).items()))
        if cache_ns and self.cache is not None:
            hit = self.cache.get(cache_ns, key)
            if hit is not None:
                return hit
        self.calls.append(url)
        data = self.route(url, params or {})
        if cache_ns and self.cache is not None:
            self.cache.set(cache_ns, key, data)
        return data


def mb_recording(rid, title, artist, artist_id="a1", **extra):
    return {"id": rid, "title": title, "artist-credit": [{"name": artist, "artist": {"id": artist_id, "name": artist}}],
            **extra}


def standard_routes(db: dict):
    """db = {"<title lower>": {"artist":..., "genres": [...], "styles": [...], "country": "JP",
    "language": "jpn", "isrc": "...", "lastfm_tags": [...], "label": "...", "year": 1999,
    "discogs_country": "Japan"}}"""

    def find(title):
        return db.get((title or "").lower().strip('"').replace("\\", ""))

    def route(url, params):
        if "musicbrainz.org/ws/2/recording/" in url:
            rid = url.rsplit("/", 1)[1]
            for title, d in db.items():
                if f"rec-{title}" == rid:
                    return {**mb_recording(rid, d.get("mb_title", title.title()), d["artist"], f"art-{title}"),
                            "genres": [{"name": g, "count": 5} for g in d.get("genres", [])],
                            "tags": [], "isrcs": [d["isrc"]] if d.get("isrc") else [],
                            "first-release-date": str(d.get("year", "")),
                            "relations": [{"work": {"language": d["language"]}}] if d.get("language") else [],
                            "releases": []}
            return {"_not_found": True}
        if "musicbrainz.org/ws/2/artist/" in url:
            title = url.rsplit("/", 1)[1].removeprefix("art-")
            d = db.get(title, {})
            return {"country": d.get("country", ""), "area": {"name": d.get("country", "")}}
        if "musicbrainz.org/ws/2/isrc/" in url:
            code = url.rsplit("/", 1)[1]
            for title, d in db.items():
                if d.get("isrc") == code:
                    return {"isrc": code, "recordings": [mb_recording(f"rec-{title}", title.title(), d["artist"])]}
            return {"_not_found": True}
        if "musicbrainz.org/ws/2/recording" in url:
            q = params.get("query", "")
            title = q.split('recording:"', 1)[1].split('"', 1)[0] if 'recording:"' in q else ""
            d = find(title)
            if not d:
                return {"recordings": []}
            return {"recordings": [mb_recording(f"rec-{title.lower()}", d.get("mb_title", title.title()), d["artist"])]}
        if "api.discogs.com" in url:
            d = find(params.get("track", ""))
            if not d:
                return {"results": []}
            return {"results": [{"id": 1, "title": f"{d['artist']} - Some Release", "genre": d.get("discogs_genres", ["Electronic"]),
                                 "style": d.get("styles", []), "label": [d.get("label", "Label (2)")],
                                 "year": str(d.get("year", "")), "country": d.get("discogs_country", ""),
                                 "uri": "/release/1"}]}
        if "audioscrobbler" in url:
            d = find(params.get("track", ""))
            if not d:
                return {"error": 6, "message": "Track not found"}
            return {"track": {"name": params["track"], "artist": {"name": d["artist"]},
                              "toptags": {"tag": [{"name": t} for t in d.get("lastfm_tags", [])]}, "url": "https://last.fm/x"}}
        if "api.deezer.com/search" in url:
            q = fold_q(params.get("q", ""))
            hits = [(title, d) for title, d in db.items() if d.get("deezer") and fold_q(title) in q
                    and fold_q(d["artist"].split(",")[0]) in q]
            return {"data": [{"id": f"dz-{title}", "title": title.title(), "artist": {"name": d["artist"]},
                              "album": {"id": f"al-{title}"}, "link": "https://deezer.com/track/1"} for title, d in hits]}
        if "api.deezer.com/track/" in url:
            title = url.rsplit("/", 1)[1].removeprefix("dz-")
            d = db[title]
            return {"id": f"dz-{title}", "title": title.title(), "isrc": d.get("isrc", ""), "release_date": f"{d.get('year', 2020)}-01-01",
                    "contributors": [{"name": n.strip()} for n in d["artist"].split(",")], "album": {"id": f"al-{title}"},
                    "link": "https://deezer.com/track/1"}
        if "api.deezer.com/album/" in url:
            title = url.rsplit("/", 1)[1].removeprefix("al-")
            d = db[title]
            return {"genres": {"data": [{"name": g} for g in d.get("deezer_genres", ["Dance"])]}, "label": d.get("label", "")}
        if "itunes.apple.com" in url:
            q = fold_q(params.get("term", ""))
            return {"results": [{"artistName": d["artist"], "trackName": title.title(), "primaryGenreName": d["itunes_genre"],
                                 "releaseDate": "2019-05-01T07:00:00Z", "trackViewUrl": "https://music.apple.com/x"}
                                for title, d in db.items() if d.get("itunes_genre") and fold_q(title) in q]}
        raise AssertionError(f"unexpected URL {url}")

    return route


def fold_q(text):
    from crate.matching import fold

    return fold(text)


# --- Spotify ------------------------------------------------------------------------------

def spotify_get(me="me1", owner="me1", items=None, page=50, forbidden=False, collaborative=False):
    """A fake SpotifyApi.get: /me, playlist meta and paged /items using `next` links."""
    items = items or []
    calls = []

    def get(url):
        calls.append(url)
        u = urlparse(url)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path.endswith("/me"):
            return 200, {"id": me}
        if u.path.endswith("/items"):
            if forbidden:
                return 403, {"error": {"status": 403, "message": "Forbidden"}}
            off, lim = int(q.get("offset", 0)), min(int(q.get("limit", page)), page)
            chunk = items[off:off + lim]
            nxt = (f"https://api.spotify.com/v1{u.path}?offset={off + lim}&limit={lim}"
                   if off + lim < len(items) else None)
            return 200, {"items": [{"item": it, "is_local": False} for it in chunk], "total": len(items), "next": nxt,
                         "offset": off, "limit": lim}
        if "/playlists/" in u.path:
            return 200, {"id": u.path.rsplit("/", 1)[1], "name": "dj export - test", "owner": {"id": owner},
                         "collaborative": collaborative}
        return 404, {}

    get.calls = calls
    return get


def sp_track(i, name, artist, isrc=None):
    t = {"id": f"id{i}", "type": "track", "name": name, "artists": [{"name": a} for a in artist.split(", ")],
         "album": {"name": "Album"}, "external_urls": {"spotify": f"https://open.spotify.com/track/id{i}"}}
    if isrc:
        t["external_ids"] = {"isrc": isrc}
    return t


# --- a small library scene ------------------------------------------------------------------

def build_scene(project: Path) -> dict:
    """Two folders + a Rekordbox export:
    Main:    Kerri Chandler - Rain.wav        (cutoff 16 kHz; RB id 1, 12 plays, 4*, 2 hot cues + loop, "Deep")
             Fisher - Losing It (Extended Mix).mp3  (128 kbps; RB id 2, 6 plays, unrated, "Peak")
             Bad Bunny - Titi Me Pregunto.wav (full band; RB id 3, 1 play, 5*)
             Disclosure - Latch.wav           (cutoff 17.5 kHz; RB id 4, never played, "Peak")
             Hikaru Utada - First Love.mp3    (320 kbps, tagged, not in Rekordbox)
    HD:      Kerri Chandler - Rain.flac       (format change -> no Relocate)
             Disclosure - Latch.wav           (same format -> Relocate)"""
    root = project.resolve()
    ini, hd = root / "music" / "main", root / "music" / "hd"
    p = {
        "rain": noise_wav(ini / "Kerri Chandler - Rain.wav", 16.0, seed=1),
        "fisher": fake_mp3(ini / "Fisher - Losing It (Extended Mix).mp3", 128),
        "bunny": noise_wav(ini / "Bad Bunny - Titi Me Pregunto.wav", None, seed=2),
        "latch": noise_wav(ini / "Disclosure - Latch.wav", 17.5, seed=3),
        "utada": fake_mp3(ini / "Hikaru Utada - First Love.mp3", 320),
        "rain_hq": fake_flac(hd / "Kerri Chandler - Rain.flac"),
        "latch_hq": noise_wav(hd / "Disclosure - Latch.wav", None, seed=4),
    }
    tag_mp3(p["utada"], artist="宇多田ヒカル", title="First Love", genre="J-Pop")
    tag_mp3(p["fisher"], artist="Fisher", title="Losing It (Extended Mix)", genre="Tech House")
    rekordbox_xml(root / "private" / "rekordbox.xml", [
        {"TrackID": 1, "Name": "Rain", "Artist": "Kerri Chandler", "Mix": "Original Mix", "Genre": "Deep House",
         "Comments": "my fave", "PlayCount": 12, "Rating": 204, "Location": str(p["rain"]), "AverageBpm": "124.00",
         "Tonality": "Am", "cues": [(0, 1.0, None), (1, 30.0, None), (-1, 60.0, 68.0)]},
        {"TrackID": 2, "Name": "Losing It", "Artist": "Fisher", "Mix": "Extended Mix", "Genre": "Tech House",
         "PlayCount": 6, "Rating": 0, "Location": str(p["fisher"])},
        {"TrackID": 3, "Name": "Tití Me Preguntó", "Artist": "Bad Bunny", "Genre": "Reggaeton", "PlayCount": 1,
         "Rating": 255, "Location": str(p["bunny"])},
        {"TrackID": 4, "Name": "Latch", "Artist": "Disclosure feat. Sam Smith", "Genre": "", "PlayCount": 0,
         "Rating": 0, "Location": str(p["latch"])},
    ], {"Deep": [1], "Peak": [2, 4]})
    return p


LOOKUP_DB = {
    "rain": {"artist": "Kerri Chandler", "genres": ["deep house"], "styles": ["Deep House"], "country": "US",
             "isrc": "USABC0000001", "lastfm_tags": ["deep house", "house"], "label": "Madhouse Records (2)",
             "year": 1998, "discogs_country": "US"},
    "losing it": {"artist": "Fisher", "genres": ["tech house"], "styles": ["Tech House"], "country": "AU",
                  "lastfm_tags": ["tech house"], "label": "Catch & Release", "year": 2018, "discogs_country": "Australia"},
    "titi me pregunto": {"artist": "Bad Bunny", "genres": ["reggaeton"], "styles": ["Reggaeton"], "country": "PR",
                         "language": "spa", "lastfm_tags": ["reggaeton", "latin"], "year": 2022},
    "first love": {"artist": "宇多田ヒカル", "genres": ["j-pop"], "country": "JP", "language": "jpn",
                   "lastfm_tags": ["j-pop", "japanese", "city pop vibes"], "year": 1999, "discogs_country": "Japan",
                   "isrc": "JPTO09900001"},
}
