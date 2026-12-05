"""Write cleaned tags into audio files, after backing up each file's original tags.

Rekordbox keeps cue points and beatgrids in its own database, keyed to the file, so changing
a file's tags and then using "Reload Tags" in Rekordbox leaves them alone.

Backups: private/backups/tags/<sha1 of path>/<timestamp>.<id3|json>, plus index.jsonl.
`crate restore-tags` puts the oldest (original) backup back.

WAV files are skipped: their tag support is unreliable across apps (Rekordbox included)."""

from __future__ import annotations

import base64
import hashlib
import json
import time
from pathlib import Path

ID3_KINDS = {"mp3", "aiff"}
VORBIS_KINDS = {"flac", "ogg"}
MP4_KINDS = {"m4a", "alac", "aac"}
WRITABLE = ID3_KINDS | VORBIS_KINDS | MP4_KINDS
POPM_EMAIL = "crate"
POPM_VALUES = {1: 1, 2: 64, 3: 128, 4: 196, 5: 255}


def kind_of(path: Path) -> str:
    ext = path.suffix.lower().lstrip(".")
    return {"aif": "aiff", "mp4": "m4a"}.get(ext, ext)


def _dir(backups: Path, path: Path) -> Path:
    return backups / "tags" / hashlib.sha1(str(path).encode()).hexdigest()[:16]


# --- backup / restore -------------------------------------------------------------------------

def _enc(v):
    from mutagen.mp4 import MP4Cover, MP4FreeForm

    if isinstance(v, MP4Cover):
        return {"cover": base64.b64encode(bytes(v)).decode(), "fmt": v.imageformat}
    if isinstance(v, MP4FreeForm):
        return {"ff": base64.b64encode(bytes(v)).decode(), "fmt": v.dataformat}
    if isinstance(v, bytes):
        return {"b64": base64.b64encode(v).decode()}
    if isinstance(v, tuple):
        return {"tuple": [_enc(x) for x in v]}
    if isinstance(v, list):
        return [_enc(x) for x in v]
    return v


def _dec(v):
    from mutagen.mp4 import MP4Cover, MP4FreeForm

    if isinstance(v, list):
        return [_dec(x) for x in v]
    if isinstance(v, dict):
        if "cover" in v:
            return MP4Cover(base64.b64decode(v["cover"]), imageformat=v["fmt"])
        if "ff" in v:
            return MP4FreeForm(base64.b64decode(v["ff"]), dataformat=v["fmt"])
        if "b64" in v:
            return base64.b64decode(v["b64"])
        if "tuple" in v:
            return tuple(_dec(x) for x in v["tuple"])
    return v


def backup_tags(path: Path, backups: Path) -> Path:
    """Save the file's current tags. Returns the backup file. Never modifies the audio file."""
    import mutagen
    from mutagen.id3 import ID3, ID3NoHeaderError

    kind = kind_of(path)
    folder = _dir(backups, path)
    folder.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{time.time_ns() % 1_000_000:06d}"
    if kind in ID3_KINDS:
        out = folder / f"{stamp}.id3"
        try:
            tags = ID3(path) if kind == "mp3" else mutagen.File(path).tags
        except ID3NoHeaderError:
            tags = None
        if tags is None:
            out = folder / f"{stamp}.none"
            out.write_text("")
        else:
            out.write_bytes(b"")
            ID3.save(tags, out, v2_version=tags.version[1] if tags.version[1] in (3, 4) else 4)
    else:
        audio = mutagen.File(path)
        data = {k: _enc(v) for k, v in (audio.tags or {}).items()} if audio is not None else {}
        out = folder / f"{stamp}.json"
        out.write_text(json.dumps({"kind": kind, "tags": data}))
    with (backups / "tags" / "index.jsonl").open("a") as f:
        f.write(json.dumps({"path": str(path), "backup": str(out), "time": stamp}) + "\n")
    return out


def backups_for(path: Path, backups: Path) -> list[Path]:
    folder = _dir(backups, path)
    return sorted(p for p in folder.iterdir()) if folder.is_dir() else []


def restore_tags(path: Path, backups: Path, which: str = "original") -> Path:
    import mutagen
    from mutagen.id3 import ID3

    files = backups_for(path, backups)
    if not files:
        raise FileNotFoundError(f"No tag backup for {path}")
    src = files[0] if which == "original" else files[-1]
    kind = kind_of(path)
    if src.suffix == ".none":
        if kind == "mp3":
            from mutagen.id3 import delete

            delete(path)
        else:
            audio = mutagen.File(path)
            if audio is not None and audio.tags is not None:
                audio.tags.clear()
                audio.save()
    elif src.suffix == ".id3":
        tags = ID3(src)
        if kind == "mp3":
            tags.save(path)
        else:
            audio = mutagen.File(path)
            if audio.tags is None:
                audio.add_tags()
            audio.tags.clear()
            for frame in tags.values():
                audio.tags.add(frame)
            audio.save()
    else:
        data = json.loads(src.read_text())
        audio = mutagen.File(path)
        if audio.tags is None:
            audio.add_tags()
        audio.tags.clear()
        for k, v in data["tags"].items():
            audio.tags[k] = _dec(v)
        audio.save()
    return src


# --- writing ----------------------------------------------------------------------------------

def write_tags(path: Path, fields: dict) -> list[str]:
    """fields may hold: genre, comments, label, year, isrc, rating (1-5), and artist/title (only
    when you accepted a fix for scrambled tags in the review app). Returns fields written."""
    import mutagen

    kind = kind_of(path)
    if kind not in WRITABLE:
        return []
    written = []
    if kind in ID3_KINDS:
        from mutagen.id3 import COMM, ID3, POPM, TCON, TDRC, TIT2, TPE1, TPUB, TSRC, ID3NoHeaderError

        if kind == "mp3":
            try:
                tags = ID3(path)
            except ID3NoHeaderError:
                tags = ID3()
            audio = None
        else:
            audio = mutagen.File(path)
            if audio.tags is None:
                audio.add_tags()
            tags = audio.tags
        if "artist" in fields:
            tags.setall("TPE1", [TPE1(encoding=3, text=[fields["artist"]])])
        if "title" in fields:
            tags.setall("TIT2", [TIT2(encoding=3, text=[fields["title"]])])
        if "genre" in fields:
            tags.setall("TCON", [TCON(encoding=3, text=[fields["genre"]])])
        if "label" in fields:
            tags.setall("TPUB", [TPUB(encoding=3, text=[fields["label"]])])
        if "year" in fields:
            tags.setall("TDRC", [TDRC(encoding=3, text=[str(fields["year"])])])
        if "isrc" in fields:
            tags.setall("TSRC", [TSRC(encoding=3, text=[fields["isrc"]])])
        if "comments" in fields:
            for key in [k for k in tags.keys() if k.startswith("COMM") and tags[k].desc == ""]:
                del tags[key]
            tags.add(COMM(encoding=3, lang="eng", desc="", text=[fields["comments"]]))
        if "rating" in fields:
            tags.delall(f"POPM:{POPM_EMAIL}")
            tags.add(POPM(email=POPM_EMAIL, rating=POPM_VALUES[int(fields["rating"])], count=0))
        if audio is None:
            tags.save(path)
        else:
            audio.save()
        written = list(fields)
    elif kind in VORBIS_KINDS:
        audio = mutagen.File(path)
        if audio.tags is None:
            audio.add_tags()
        names = {"artist": "ARTIST", "title": "TITLE", "genre": "GENRE", "label": "LABEL", "year": "DATE", "isrc": "ISRC", "comments": "COMMENT"}
        for k, tag in names.items():
            if k in fields:
                audio.tags[tag] = [str(fields[k])]
        if "label" in fields:
            audio.tags["ORGANIZATION"] = [str(fields["label"])]
        if "rating" in fields:
            audio.tags["RATING"] = [str(int(fields["rating"]) * 20)]
        audio.save()
        written = list(fields)
    elif kind in MP4_KINDS:
        from mutagen.mp4 import MP4, MP4FreeForm

        audio = MP4(path)
        if audio.tags is None:
            audio.add_tags()
        if "artist" in fields:
            audio.tags["\xa9ART"] = [fields["artist"]]
        if "title" in fields:
            audio.tags["\xa9nam"] = [fields["title"]]
        if "genre" in fields:
            audio.tags["\xa9gen"] = [fields["genre"]]
        if "comments" in fields:
            audio.tags["\xa9cmt"] = [fields["comments"]]
        if "year" in fields:
            audio.tags["\xa9day"] = [str(fields["year"])]
        if "label" in fields:
            audio.tags["----:com.apple.iTunes:LABEL"] = [MP4FreeForm(fields["label"].encode())]
        if "isrc" in fields:
            audio.tags["----:com.apple.iTunes:ISRC"] = [MP4FreeForm(fields["isrc"].encode())]
        audio.save()
        written = [f for f in fields if f != "rating"]
    return written
