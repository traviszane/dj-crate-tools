"""Read the library: Rekordbox (XML export, or the master database read-only from a copy) plus
the audio files' own tags in the scanned folders. Nothing here writes to Rekordbox or moves files.

The result is one list of Track objects, one per audio file (Rekordbox entries are merged with
the folder file at the same path)."""

from __future__ import annotations

import re
import shutil
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .config import Config
from .matching import Parsed, parse

LOSSLESS_KINDS = {"wav", "aiff", "aif", "flac", "alac"}


@dataclass
class Track:
    key: str  # stable id: "rb:<TrackID>" for Rekordbox entries, "file:<path>" otherwise
    artist: str = ""
    title: str = ""
    mix: str = ""
    remixer: str = ""
    album: str = ""
    label: str = ""
    genre: str = ""
    comments: str = ""
    year: int = 0
    isrc: str = ""
    path: str = ""  # local audio file, if any
    folder: str = ""  # "main", "hd" or "" (outside the scanned folders)
    in_rekordbox: bool = False
    rb_id: str = ""
    rating: int = 0  # 0-5 stars, the owner's own rating
    play_count: int = 0
    bpm: float = 0.0
    tonality: str = ""
    kind: str = ""  # file format: mp3, wav, aiff, flac, m4a ...
    bitrate: int = 0  # kbps
    sample_rate: int = 0
    duration: float = 0.0
    playlists: list[str] = field(default_factory=list)
    hot_cues: int = 0
    memory_cues: int = 0
    loops: int = 0
    tags_from: str = ""  # "rekordbox", "file", "filename"
    url: str = ""  # e.g. a Spotify link, for playlist input tracks

    @property
    def parsed(self) -> Parsed:
        return parse(self.artist, self.title, self.mix, self.remixer, self.isrc)

    @property
    def has_cues(self) -> bool:
        return bool(self.hot_cues or self.memory_cues or self.loops)

    @property
    def is_wav(self) -> bool:
        return self.kind == "wav"

    def label_text(self) -> str:
        mix = f" ({self.mix})" if self.mix and self.mix.lower() not in self.title.lower() else ""
        return f"{self.artist} - {self.title}{mix}"

    def to_dict(self) -> dict:
        return asdict(self)


# --- Rekordbox XML ------------------------------------------------------------------------

def _kind_from_path(path: str) -> str:
    ext = Path(path).suffix.lower().lstrip(".")
    return {"aif": "aiff", "mp4": "m4a"}.get(ext, ext)


def _playlist_map(root) -> dict[str, list[str]]:
    """{TrackID or Location: ["Folder/Playlist", ...]} for every playlist in the export."""
    out: dict[str, list[str]] = {}

    def walk(node, prefix: str) -> None:
        for child in node.get_playlists():
            name = f"{prefix}/{child.name}" if prefix else child.name
            if child.is_folder:
                walk(child, name)
            else:
                for key in child.get_tracks():
                    out.setdefault(str(key), []).append(name)

    walk(root, "")
    return out


def read_rekordbox_xml(path: Path) -> list[Track]:
    from pyrekordbox.rbxml import RekordboxXml

    xml = RekordboxXml(str(path))
    playlists = _playlist_map(xml.root_playlist_folder)
    tracks = []
    for t in xml.get_tracks():
        location = _abs_location(t.get("Location") or "")
        tid = str(t.get("TrackID"))
        hot = mem = loops = 0
        for mark in t.marks:
            raw = mark.get("Num")
            num = int(raw) if raw not in (None, "") else -1
            if mark.get("End") not in (None, ""):
                loops += 1
            elif num >= 0:
                hot += 1
            else:
                mem += 1
        tracks.append(
            Track(
                key=f"rb:{tid}",
                artist=t.get("Artist") or "",
                title=t.get("Name") or "",
                mix=t.get("Mix") or "",
                remixer=t.get("Remixer") or "",
                album=t.get("Album") or "",
                label=t.get("Label") or "",
                genre=t.get("Genre") or "",
                comments=t.get("Comments") or "",
                year=int(t.get("Year") or 0),
                path=location,
                in_rekordbox=True,
                rb_id=tid,
                rating=int(t.get("Rating") or 0),
                play_count=int(t.get("PlayCount") or 0),
                bpm=float(t.get("AverageBpm") or 0),
                tonality=t.get("Tonality") or "",
                kind=_kind_from_path(location),
                bitrate=int(t.get("BitRate") or 0),
                sample_rate=int(float(t.get("SampleRate") or 0)),
                duration=float(t.get("TotalTime") or 0),
                playlists=sorted(set(playlists.get(tid, []) + playlists.get(location, []))),
                hot_cues=hot,
                memory_cues=mem,
                loops=loops,
                tags_from="rekordbox",
            )
        )
    return tracks


# --- Rekordbox master database (optional, read-only) -----------------------------------------

def content_to_track(c, playlists: dict[str, list[str]] | None = None) -> Track:
    """Convert a pyrekordbox DjmdContent row (or any object with the same fields)."""
    cid = str(getattr(c, "ID", ""))
    cues = list(getattr(c, "Cues", None) or [])
    def is_loop(q) -> bool:
        return getattr(q, "OutMsec", -1) not in (None, -1, 0)

    loops = sum(1 for q in cues if is_loop(q))
    hot = sum(1 for q in cues if not is_loop(q) and (getattr(q, "Kind", 0) or 0) > 0)
    mem = len(cues) - hot - loops
    rating = int(getattr(c, "Rating", 0) or 0)
    path = getattr(c, "FolderPath", "") or ""
    return Track(
        key=f"rb:{cid}",
        artist=getattr(c, "ArtistName", "") or "",
        title=getattr(c, "Title", "") or "",
        remixer=getattr(c, "RemixerName", "") or "",
        label=getattr(c, "LabelName", "") or "",
        genre=getattr(c, "GenreName", "") or "",
        comments=getattr(c, "Commnt", "") or "",
        year=int(getattr(c, "ReleaseYear", 0) or 0),
        isrc=getattr(c, "ISRC", "") or "",
        path=path,
        in_rekordbox=True,
        rb_id=cid,
        rating=rating if rating <= 5 else round(rating / 51),
        play_count=int(getattr(c, "DJPlayCount", 0) or 0),
        bpm=(getattr(c, "BPM", 0) or 0) / 100,
        tonality=getattr(c, "KeyName", "") or "",
        kind=_kind_from_path(path),
        bitrate=int(getattr(c, "BitRate", 0) or 0),
        playlists=sorted((playlists or {}).get(cid, [])),
        hot_cues=hot,
        memory_cues=mem,
        loops=loops,
        tags_from="rekordbox",
    )


def read_rekordbox_db(config: Config) -> list[Track]:
    """Copy master.db into private/cache and read the copy, so the real database is never
    opened for writing."""
    from pyrekordbox.masterdb import MasterDatabase

    src = config.section("library").get("rekordbox_db") or ""
    if not src:
        from pyrekordbox.config import get_config

        rb = get_config("rekordbox7") or get_config("rekordbox6")
        src = rb.get("db_path", "")
    src_path = Path(src).expanduser()
    if not src_path.is_file():
        raise FileNotFoundError(f"Rekordbox database not found at {src_path}")
    work = config.path("cache") / "rekordbox-db-copy"
    work.mkdir(parents=True, exist_ok=True)
    copy = work / "master.db"
    shutil.copy2(src_path, copy)
    db = MasterDatabase(path=copy, db_dir=work)
    try:
        playlists: dict[str, list[str]] = {}
        for pl in db.get_playlist():
            if getattr(pl, "is_folder", False) or getattr(pl, "Attribute", 0) == 1:
                continue
            for song in db.get_playlist_songs(PlaylistID=pl.ID):
                playlists.setdefault(str(song.ContentID), []).append(pl.Name)
        return [content_to_track(c, playlists) for c in db.get_content()]
    finally:
        db.close()


# --- Folder scan -------------------------------------------------------------------------------

_FILENAME = re.compile(r"^(?:\d{1,3}[\s.\-_]+)?(?P<artist>.+?)\s+-\s+(?P<title>.+)$")


def _first(tags, *keys) -> str:
    if not tags:
        return ""
    for key in keys:
        try:
            value = tags.get(key)
        except (KeyError, ValueError):
            value = None
        if value:
            v = value[0] if isinstance(value, list) else value
            return str(v).strip()
    return ""


def read_file_tags(path: Path) -> dict:
    """Read format info and tags with mutagen. Never raises: unreadable files come back with
    an "error" key. WAV tags are ignored (unreliable); the filename is used instead."""
    import mutagen

    info: dict = {"kind": _kind_from_path(str(path))}
    try:
        audio = mutagen.File(path, easy=True)
    except Exception as exc:  # noqa: BLE001 - any broken file
        audio, info["error"] = None, f"{type(exc).__name__}: {exc}"
    if audio is not None:
        i = audio.info
        info["bitrate"] = int(getattr(i, "bitrate", 0) or 0) // 1000
        info["sample_rate"] = int(getattr(i, "sample_rate", 0) or 0)
        info["duration"] = float(getattr(i, "length", 0) or 0)
        codec = str(getattr(i, "codec", "") or "")
        if info["kind"] == "m4a" and "alac" in codec.lower():
            info["kind"] = "alac"
        tags = audio.tags if info["kind"] != "wav" else None
        info.update(
            artist=_first(tags, "artist"),
            title=_first(tags, "title"),
            mix=_first(tags, "version", "subtitle"),
            remixer=_first(tags, "remixer", "mixartist"),
            album=_first(tags, "album"),
            label=_first(tags, "organization", "label", "publisher"),
            genre=_first(tags, "genre"),
            comments=_first(tags, "comment", "description"),
            isrc=_first(tags, "isrc"),
            year=_year(_first(tags, "date", "originaldate", "year")),
        )
        info["tags_from"] = "file"
    if not info.get("title") or not info.get("artist"):
        m = _FILENAME.match(path.stem.replace("_", " "))
        if m:
            info.setdefault("artist", "")
            info["artist"] = info.get("artist") or m.group("artist").strip()
            info["title"] = info.get("title") or m.group("title").strip()
        else:
            info["title"] = info.get("title") or path.stem
        info["tags_from"] = "filename"
    return info


def _year(text: str) -> int:
    m = re.search(r"(19|20)\d{2}", text or "")
    return int(m.group(0)) if m else 0


def scan_folder(folder: Path, name: str, config: Config, cache=None) -> list[Track]:
    """Read every audio file under `folder` (read-only). Tag reads are cached by size+mtime."""
    exts = {e.lower() for e in config.section("library").get("audio_extensions", [])}
    tracks = []
    for path in sorted(folder.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in exts or path.name.startswith("._"):
            continue
        stat = path.stat()
        stamp = f"{stat.st_size}:{stat.st_mtime_ns}"
        cached = cache.get("filetags", str(path)) if cache else None
        if cached and cached.get("stamp") == stamp:
            info = cached["info"]
        else:
            info = read_file_tags(path)
            if cache:
                cache.set("filetags", str(path), {"stamp": stamp, "info": info})
        fields = {k: v for k, v in info.items() if k in Track.__dataclass_fields__}
        tracks.append(Track(key=f"file:{path}", path=str(path), folder=name, **fields))
    return tracks


# --- Everything together -------------------------------------------------------------------

def read_rekordbox(config: Config, source: str | None = None) -> list[Track]:
    source = source or config.section("library").get("source", "xml")
    if source == "db":
        return read_rekordbox_db(config)
    xml = config.resolve(config.section("library").get("rekordbox_xml", "private/rekordbox.xml"))
    if not xml.is_file():
        return []
    return read_rekordbox_xml(xml)


def load_library(config: Config, cache=None, source: str | None = None, rekordbox: list[Track] | None = None) -> list[Track]:
    """Rekordbox tracks merged with the folder files at the same path, plus folder files that
    are not in Rekordbox yet. Rekordbox values win for tags; the file adds format info."""
    rb = read_rekordbox(config, source) if rekordbox is None else rekordbox
    folders = config.folders()
    files: dict[str, Track] = {}
    for name, folder in folders.items():
        if folder.is_dir():
            for t in scan_folder(folder, name, config, cache):
                files[_norm_path(t.path)] = t
    out = []
    for t in rb:
        if is_rekordbox_sample(t):
            continue
        f = files.pop(_norm_path(t.path), None) if t.path else None
        if f:
            t.folder = f.folder
            t.kind = f.kind or t.kind
            t.bitrate = f.bitrate or t.bitrate
            t.sample_rate = f.sample_rate or t.sample_rate
            t.duration = f.duration or t.duration
            t.isrc = t.isrc or f.isrc
        else:
            for name, folder in folders.items():
                if t.path and _norm_path(t.path).startswith(_norm_path(str(folder)) + "/"):
                    t.folder = name
        out.append(t)
    out.extend(files.values())
    return out


def _abs_location(location: str) -> str:
    """pyrekordbox strips "file://localhost/" from Location, leaving "Users/you/Music/..." on a
    Mac: put the leading "/" back. Windows paths ("C:/...") are left as they are."""
    if location and not location.startswith("/") and not re.match(r"^[A-Za-z]:[\\/]", location):
        return "/" + location
    return location


def is_rekordbox_sample(t: Track) -> bool:
    """Rekordbox's own sampler loops (Music/rekordbox/Sampler, artist "rekordbox"): not tracks."""
    return "/rekordbox/sampler/" in (t.path or "").lower() or (
        (t.artist or "").strip().lower() == "rekordbox" and (t.genre or "").strip().lower() == "loop samples")


_DATE = re.compile(r"(?<!\d)(\d{4}|\d{1,2})[_\-. ](\d{1,2})[_\-. ](\d{4}|\d{2})(?!\d)")


def import_batch(path: str, folders: dict[str, Path]) -> tuple[str, str]:
    """(sort key, label) of the import a file belongs to, from the folder directly inside the
    library folder: "Import 4_21_26" -> ("2026-04-21", "Apr 21, 2026"). Deeper folders never
    count. A folder without a date keeps its name; ("", "") when there is no such folder."""
    from datetime import date

    p = _norm_path(path)
    for root in folders.values():
        base = _norm_path(str(root)) + "/"
        if not p.startswith(base) or "/" not in p[len(base):]:
            continue
        name = p[len(base):].split("/")[0]
        if m := _DATE.search(name):
            a, b, c = (int(x) for x in m.groups())
            y, mo, d = (a, b, c) if a > 31 else (c + 2000 if c < 100 else c, a, b)  # else US order
            try:
                day = date(y, mo, d)
                return day.isoformat(), f"{day:%b} {day.day}, {day.year}"
            except ValueError:
                pass
        return name, name
    return "", ""


def _norm_path(p: str) -> str:
    import unicodedata

    return unicodedata.normalize("NFC", str(p)).rstrip("/")
