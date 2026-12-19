"""`crate playlists`: a Rekordbox XML holding PLAYLISTS ONLY, for import through Rekordbox's
"rekordbox xml" sidebar (right-click a playlist > Import Playlist). Never use it to re-import
your whole collection.

Each TRACK entry carries only Location plus the basic text fields, never cue points, beatgrids,
ratings or play counts, so nothing there can overwrite what Rekordbox already stores."""

from __future__ import annotations

from pathlib import Path

from .buckets import MAIN_STYLES, decade, has_style
from .library import Track, import_batch
from .origin import COUNTRY_NAMES, LANGUAGE_NAMES

OWN_PLAYLIST_PREFIX = "crate/"


def _title(code: str, names: dict) -> str:
    return names.get(code, code).replace("-", " ").title()


def build_groups(tracks: list[Track], info: dict[str, dict], config, upgrade_keys: set[str]) -> dict:
    """info[track.key] = {"bucket", "status", "unmapped", "origin": {...}, "energy"}.
    Returns an ordered structure: {playlist name or folder: [keys] or {sub: [keys]}}."""
    min_size = int(config.section("playlists").get("min_group_size", 8))
    bucket_names = [b["name"] for b in config.settings("buckets").get("bucket", [])]
    groups: dict = {}

    def filed(t: Track) -> bool:
        return any(not p.startswith(OWN_PLAYLIST_PREFIX) for p in t.playlists)

    groups["To Sort"] = [t.key for t in tracks if not filed(t)]
    groups["Genres"] = {b: [t.key for t in tracks if info.get(t.key, {}).get("bucket") == b] for b in bucket_names}
    groups["By Style"] = {name: keys for style, name in MAIN_STYLES.items()
                          if (keys := [t.key for t in tracks if has_style(info.get(t.key, {}).get("styles", []), style)])}
    names = {r["id"]: r["name"] for r in config.settings("roles").get("role", [])}
    given = {t.key: r for t in tracks if (r := info.get(t.key, {}).get("role"))}
    groups["By Set Role"] = {name: [k for k, r in given.items() if r["role"] == rid and r["confidence"] != "low"]
                             for rid, name in names.items()}
    groups["By Set Role"]["Not sure yet"] = [k for k, r in given.items() if r["confidence"] == "low"]
    decades: dict[str, list[str]] = {}
    for t in tracks:
        if d := decade(info.get(t.key, {}).get("year") or t.year):
            decades.setdefault(d, []).append(t.key)
    groups["By Decade"] = dict(sorted(decades.items(), key=lambda kv: (kv[0][0] != "B", kv[0]), reverse=True))
    batches: dict[str, list[str]] = {}
    for t in tracks:
        if batch := import_batch(t.path, config.folders())[0]:  # "2026-04-21": sorts by date
            batches.setdefault(batch, []).append(t.key)
    groups["By Import Date"] = dict(sorted(batches.items(), reverse=True))
    groups["HQ Upgrade List"] = [t.key for t in tracks if t.key in upgrade_keys]
    groups["Needs Review"] = [t.key for t in tracks if info.get(t.key, {}).get("status") == "needs_review"
                              or (info.get(t.key) and not info[t.key].get("bucket") and info[t.key].get("unmapped"))]

    def by(field: str, names: dict, other: str) -> dict:
        found: dict[str, list[str]] = {}
        for t in tracks:
            code = (info.get(t.key, {}).get("origin") or {}).get(field)
            if code:
                found.setdefault(code, []).append(t.key)
        out: dict[str, list[str]] = {}
        rest: list[str] = []
        for code, keys in sorted(found.items(), key=lambda kv: _title(kv[0], names)):
            if len(keys) >= min_size:
                out[_title(code, names)] = keys
            else:
                rest += keys
        if rest:
            out[other] = rest
        return out

    groups["By Language"] = by("language", LANGUAGE_NAMES, "Other Languages")
    groups["By Country"] = by("country", COUNTRY_NAMES, "Other Countries")
    groups["Check Origin"] = [t.key for t in tracks if (info.get(t.key, {}).get("origin") or {}).get("confidence") == "low"
                              and info.get(t.key)]
    groups["Suggested Energy"] = {
        f"{n} stars": [t.key for t in tracks if info.get(t.key, {}).get("energy") == n and not t.rating]
        for n in range(1, 6)
    }
    return groups


def write_playlists_xml(tracks: list[Track], groups: dict, path: Path, root_name: str = "crate") -> dict:
    from pyrekordbox.rbxml import RekordboxXml

    xml = RekordboxXml(name="rekordbox", version="6.0.0", company="AlphaTheta")
    by_key = {t.key: t for t in tracks if t.path}
    ids: dict[str, int] = {}
    for i, (key, t) in enumerate(by_key.items(), 1):
        attrs = {"TrackID": i, "Name": t.title, "Artist": t.artist}
        if t.album:
            attrs["Album"] = t.album
        xml.add_track(t.path, **attrs)
        ids[key] = i
    root = xml.root_playlist_folder.add_playlist_folder(root_name)
    counts: dict[str, int] = {}

    def add(folder, name: str, keys: list[str], label: str) -> None:
        pl = folder.add_playlist(name)
        n = 0
        for k in keys:
            if k in ids:
                pl.add_track(ids[k])
                n += 1
        counts[label] = n

    for name, value in groups.items():
        if isinstance(value, dict):
            sub = root.add_playlist_folder(name)
            for child, keys in value.items():
                add(sub, child, keys, f"{name}/{child}")
        else:
            add(root, name, value, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    xml.save(str(path))
    return counts
