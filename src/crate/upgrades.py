"""`crate upgrades`: pair each file in "DJ Library - HQ Purchased" with its old copy in
"DJ Library - Initial", and write a swap checklist. Never deletes or moves anything.

Rekordbox's Relocate only works between files of the same format (an MP3 can't be relocated to
AIFF or WAV), so for a format change the checklist says what to re-create on the HQ copy."""

from __future__ import annotations

import csv
from pathlib import Path

from .library import Track
from .matching import Matcher


def match_upgrades(tracks: list[Track], config, cache=None) -> list[dict]:
    m = config.section("matching")
    hi, lo = float(m.get("match_threshold", 0.85)), float(m.get("review_threshold", 0.6))
    hq = [t for t in tracks if t.folder == "hq"]
    old = [t for t in tracks if t.folder == "initial"]
    matcher = Matcher([(t.parsed, t) for t in old])
    seen = cache.all("upgrades_seen") if cache else {}
    rows = []
    for new in hq:
        best = matcher.best(new.parsed, n=1)
        top = best[0] if best else None
        o: Track | None = top.item if top and top.score >= lo else None  # type: ignore[assignment]
        same = bool(o and o.kind == new.kind)
        status = "match" if top and top.score >= hi else "maybe" if o else "no old copy"
        if o is None:
            action = "New track: add it to Rekordbox."
        elif same:
            action = "Same format: right-click the old track > Relocate > pick the HQ file. Cues and playlists carry over."
        else:
            todo = []
            if o.hot_cues or o.memory_cues or o.loops:
                todo.append(f"re-create {o.hot_cues} hot cues, {o.memory_cues} memory cues, {o.loops} loops")
            if o.playlists:
                todo.append(f"add to {len(o.playlists)} playlist(s)")
            action = (f"Format change ({o.kind} -> {new.kind}): import the HQ file, "
                      + ("; ".join(todo) if todo else "nothing else to re-create")
                      + ". Then remove the old copy from Rekordbox yourself when ready.")
        rows.append({
            "new": new.path not in seen,
            "status": status,
            "score": top.score if top else 0,
            "artist": new.artist,
            "title": new.title,
            "new_path": new.path,
            "new_format": new.kind,
            "old_path": o.path if o else "",
            "old_format": o.kind if o else "",
            "same_format": same,
            "in_rekordbox": bool(o and o.in_rekordbox),
            "playlists": "; ".join(o.playlists) if o else "",
            "hot_cues": o.hot_cues if o else 0,
            "memory_cues": o.memory_cues if o else 0,
            "loops": o.loops if o else 0,
            "action": action,
        })
    rows.sort(key=lambda r: (not r["new"], r["status"] != "match", r["artist"].lower()))
    return rows


def mark_seen(rows: list[dict], cache) -> None:
    for r in rows:
        cache.set("upgrades_seen", r["new_path"], {"old": r["old_path"]})


def write_checklist(rows: list[dict], config, stamp: str) -> tuple[Path, Path]:
    from .report import html_page, table

    out = config.path("output")
    out.mkdir(parents=True, exist_ok=True)
    cols = ["new", "status", "artist", "title", "old_format", "new_format", "same_format", "playlists",
            "hot_cues", "memory_cues", "loops", "action", "old_path", "new_path"]
    csv_path = out / f"upgrades-{stamp}.csv"
    with csv_path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    new = sum(r["new"] for r in rows)
    body = (f"<p>{len(rows)} HQ files, {new} new since the last run. Nothing has been moved or deleted; "
            "you decide what to swap.</p>"
            + table(cols, [["yes" if r["new"] else "", *[r[c] for c in cols[1:]]] for r in rows]))
    html_path = out / f"upgrades-{stamp}.html"
    html_path.write_text(html_page("HQ upgrade checklist", body))
    return html_path, csv_path
