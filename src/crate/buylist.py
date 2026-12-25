"""`crate buy-list --from <source>`: what to buy (missing) or re-buy in better quality (upgrade).

Sources (repeat --from to combine):
  rekordbox:"Playlist Name"   tracks in a Rekordbox playlist (from the export or read-only DB)
  wants                       songs marked Want under Find new music in the app
  rules                       Rekordbox tracks matching the play-count / rating / grade rules
  spotify:<playlist url>      a playlist you own (Spotify Web API)
  csv:<file>                  artist, title, mix columns (e.g. an Exportify export)

Every track is checked against both folders and Rekordbox with the shared matching code and
sorted into: own in high quality / own but low quality (upgrade) / maybe own / missing.
Grades come from the audit cache; matched files without a grade are audited first."""

from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .library import Track, load_library
from .matching import Matcher
from .quality import GOOD_GRADES, RANK, FfmpegMissing, audit_paths, cached_result, expand_grades
from .stores import STORES, store_links

CATEGORIES = ["own_hq", "upgrade", "maybe", "missing"]
LABELS = {"own_hq": "Own in high quality", "upgrade": "Own but low quality (upgrade)",
          "maybe": "Maybe own", "missing": "Missing"}


@dataclass
class Rules:
    played_min: int | None = None
    rating_min: int | None = None
    grades: set[str] = field(default_factory=set)
    combine: str = "any"

    def wants(self, t: Track) -> bool:
        checks = []
        if self.played_min is not None:
            checks.append(t.play_count >= self.played_min)
        if self.rating_min is not None:
            checks.append(t.rating >= self.rating_min)
        if not checks:
            return True
        return any(checks) if self.combine == "any" else all(checks)


def rules_from(config, played_min=None, rating_min=None, grades=None, combine=None) -> Rules:
    d = config.settings("buylist").get("rules", {})
    return Rules(
        played_min=played_min if played_min is not None else d.get("played_min"),
        rating_min=rating_min if rating_min is not None else d.get("rating_min"),
        grades=expand_grades(grades if grades is not None else d.get("grades", [])),
        combine=combine or d.get("combine", "any"),
    )


def parse_source(spec: str) -> tuple[str, str]:
    spec = spec.strip()
    if spec in ("rules", "wants"):
        return spec, ""
    kind, _, value = spec.partition(":")
    kind = kind.lower()
    if kind not in {"rekordbox", "spotify", "csv"} or not value:
        raise ValueError(f"Unknown source {spec!r}. Use rekordbox:\"Name\", rules, wants, spotify:<url> or csv:<file>.")
    return kind, value.strip().strip('"').strip("'")


def in_playlist(t: Track, name: str) -> bool:
    name = name.lower()
    return any(p.lower() == name or p.lower().rsplit("/", 1)[-1] == name for p in t.playlists)


@dataclass
class Entry:
    track: Track  # the wanted track (from the source)
    source: str
    copies: list[tuple[float, Track]] = field(default_factory=list)  # matched local copies
    maybe: list[tuple[float, Track]] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    grade_filter: set[str] | None = None  # for rules: only these grades go on the list


def collect(sources: list[str], config, library: list[Track], rules: Rules, spotify_api=None,
            log=print, cache=None) -> tuple[list[Entry], list[str]]:
    from .spotify import read_csv_playlist, read_spotify_playlist

    m = config.section("matching")
    hi, lo = float(m.get("match_threshold", 0.85)), float(m.get("review_threshold", 0.6))
    local = [t for t in library if t.path]
    matcher = Matcher([(t.parsed, t) for t in local])
    hq = Matcher([(t.parsed, t) for t in local if t.folder == "hd"])
    entries: list[Entry] = []
    notes: list[str] = []

    def local_entry(t: Track, src: str, reason: str, grade_filter=None) -> Entry:
        e = Entry(track=t, source=src, copies=[(1.0, t)], reasons=[reason], grade_filter=grade_filter)
        if t.folder != "hd":  # an HQ copy may already be bought
            e.copies += [(x.score, x.item) for x in hq.best(t.parsed, 2) if x.score >= hi]
        return e

    for spec in sources:
        kind, value = parse_source(spec)
        if kind == "rekordbox":
            hits = [t for t in library if t.in_rekordbox and in_playlist(t, value)]
            if not hits:
                notes.append(f'Rekordbox playlist "{value}" not found or empty in the export.')
            entries += [local_entry(t, f"rekordbox:{value}", f'in "{value}"') for t in hits]
        elif kind == "rules":
            for t in library:
                if t.in_rekordbox and t.path and rules.wants(t):
                    why = []
                    if rules.played_min is not None and t.play_count >= rules.played_min:
                        why.append(f"played {t.play_count}x")
                    if rules.rating_min is not None and t.rating >= rules.rating_min:
                        why.append(f"rated {t.rating}*")
                    entries.append(local_entry(t, "rules", ", ".join(why) or "rules", rules.grades or None))
        else:
            if kind == "spotify":
                meta, wanted = read_spotify_playlist(
                    spotify_api, value, on_page=lambda n, total: log(f"  Spotify: {n}/{total} tracks read"))
                label = f"spotify:{meta.get('name') or meta['id']}"
            elif kind == "wants":
                from .discover import wanted_tracks

                wanted, label = wanted_tracks(cache), "wants"
            else:
                wanted = read_csv_playlist(Path(value).expanduser())
                label = f"csv:{Path(value).name}"
            for w in wanted:
                best = matcher.best(w.parsed, 5)
                e = Entry(track=w, source=label, reasons=["on your want list" if kind == "wants" else "in playlist"])
                e.copies = [(b.score, b.item) for b in best if b.score >= hi]
                if not e.copies:
                    e.maybe = [(b.score, b.item) for b in best if b.score >= lo][:2]
                entries.append(e)
    return entries, notes


def grade_of(path: str, grades: dict[str, dict], cache, rules: dict | None = None) -> str:
    r = grades.get(path) or cached_result(cache, path, rules)
    return r["grade"] if r else ""


def build(sources: list[str], config, cache, rules: Rules | None = None, spotify_api=None,
          library: list[Track] | None = None, audit: bool = True, log=print) -> dict:
    rules = rules or rules_from(config)
    library = library if library is not None else load_library(config, cache)
    entries, notes = collect(sources, config, library, rules, spotify_api, log, cache)

    paths = sorted({c.path for e in entries for _, c in e.copies if c.path and Path(c.path).exists()})
    grades: dict[str, dict] = {}
    if audit:
        missing = [Path(p) for p in paths if not cached_result(cache, p)]
        if missing:
            log(f"Auditing {len(missing)} matched files not yet graded (cached for next time)...")
        grades = audit_paths([Path(p) for p in paths], config, cache, label="audit")
    else:
        notes.append("Files without a cached grade were not audited (run `crate audit` or the CLI buy-list).")

    region = config.section("stores").get("qobuz_region", "us-en")
    items: dict[str, dict] = {}
    counts = {c: 0 for c in CATEGORIES}
    owned_grades: dict[str, int] = {}
    for e in entries:
        t = e.track
        best_copy, best_grade, best_rank = None, "", -1
        for score, c in e.copies:
            g = grade_of(c.path, grades, cache, config.settings("quality")) if c.path else ""
            rank = RANK.get(g, 0) if g else 0.5
            if rank > best_rank:
                best_copy, best_grade, best_rank = (score, c), g, rank
        if e.copies:
            # Unknown grade (file not reachable, or audit skipped): owned, not put on the list.
            cat = "upgrade" if best_grade and best_grade not in GOOD_GRADES else "own_hq"
            if e.grade_filter is not None and best_grade not in e.grade_filter:
                cat = "own_hq" if best_grade in GOOD_GRADES else "skip"
            owned_grades[best_grade or "Not graded"] = owned_grades.get(best_grade or "Not graded", 0) + 1
        elif e.maybe:
            cat = "maybe"
        else:
            cat = "missing"
        if cat == "skip":
            continue
        copy = best_copy[1] if best_copy else (e.maybe[0][1] if e.maybe else None)
        ident = t.url or t.key
        if ident in items:  # same track from two sources: merge reasons
            items[ident]["reasons"] = sorted(set(items[ident]["reasons"]) | set(e.reasons))
            items[ident]["source"] = " + ".join(sorted({*items[ident]["source"].split(" + "), e.source}))
            continue
        counts[cat] += 1
        items[ident] = {
            "category": cat,
            "artist": t.artist,
            "title": t.title,
            "mix": t.mix,
            "source": e.source,
            "play_count": (copy.play_count if copy else 0) or t.play_count,
            "rating": (copy.rating if copy else 0) or t.rating,
            "grade": best_grade if e.copies else "",
            "reasons": e.reasons,
            "match_score": round(best_copy[0], 3) if best_copy else (round(e.maybe[0][0], 3) if e.maybe else 0),
            "owned_path": copy.path if copy else "",
            "owned_as": copy.label_text() if copy else "",
            "spotify": t.url,
            "links": store_links(t.artist, t.title, t.mix, region),
        }
    return {"items": list(items.values()), "counts": counts, "owned_grades": owned_grades, "notes": notes,
            "sources": sources}


def buy_items(result: dict) -> list[dict]:
    return [i for i in result["items"] if i["category"] in ("upgrade", "missing")]


def write_outputs(result: dict, config, stamp: str) -> tuple[Path, Path]:
    from .report import esc, html_page, table

    out = config.path("output")
    out.mkdir(parents=True, exist_ok=True)
    buy = buy_items(result)
    csv_path = out / f"buy-list-{stamp}.csv"
    with csv_path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["artist", "title", "mix", "source", "play_count", "rating", "current_grade"])
        for i in sorted(buy, key=lambda i: (i["category"] != "upgrade", -i["play_count"], -i["rating"])):
            w.writerow([i["artist"], i["title"], i["mix"], i["source"], i["play_count"], i["rating"],
                        i["grade"] or "missing"])

    def why(i: dict) -> str:
        bits = list(i["reasons"])
        if i["play_count"]:
            bits.append(f"played {i['play_count']}x")
        if i["rating"]:
            bits.append(f"{i['rating']}*")
        bits.append(f"grade: {i['grade']}" if i["grade"] else "not owned")
        return ", ".join(dict.fromkeys(bits))

    def rows(items: list[dict], compare: bool) -> list[list]:
        out_rows = []
        for i in items:
            links = " ".join(f'<a href="{esc(u)}" target="_blank" rel="noopener">{esc(n)}</a>' for n, u in i["links"].items())
            btn = (f"<button onclick='compare(this)' data-links='{esc(json.dumps(list(i['links'].values())))}'>Compare</button>"
                   if compare else "")
            sp = f'<a href="{esc(i["spotify"])}" target="_blank" rel="noopener">Spotify</a>' if i["spotify"] else ""
            out_rows.append([btn, esc(i["artist"]), esc(i["title"]), esc(i["mix"]), esc(why(i)),
                             f'<span class=links>{links} {sp}</span>', esc(i["owned_as"]), esc(i["owned_path"])])
        return out_rows

    headers = ["", "Artist", "Title", "Mix", "Why", "Stores", "Your copy", "Path"]
    raw = set(range(7))
    c = result["counts"]
    body = "<div class=stats>" + "".join(
        f"<div class=stat><b>{c[k]}</b><span>{LABELS[k]}</span></div>" for k in CATEGORIES) + "</div>"
    if result.get("owned_grades"):
        body += "<p>Grades of the copies you own: " + esc(", ".join(f"{k}: {v}" for k, v in
                                                                 sorted(result["owned_grades"].items()))) + "</p>"
    for n in result.get("notes", []):
        body += f"<p>Note: {esc(n)}</p>"
    body += ("<p>Compare opens all five store searches in new tabs. If only one opens, allow pop-ups "
             "for this page once (address bar icon), then click again.</p>")
    for key, compare in (("upgrade", True), ("missing", True), ("maybe", False), ("own_hq", False)):
        items = [i for i in result["items"] if i["category"] == key]
        items.sort(key=lambda i: (-i["play_count"], -i["rating"], i["artist"].lower()))
        body += f"<h2>{LABELS[key]} ({len(items)})</h2>"
        if key == "maybe":
            body += "<p>Low-confidence matches: check whether your copy is the same version.</p>"
        body += table(headers, rows(items, compare), raw_cols=raw)
    js = "function compare(b){JSON.parse(b.dataset.links).forEach(u=>window.open(u,'_blank','noopener'))}"
    html_path = out / f"buy-list-{stamp}.html"
    html_path.write_text(html_page("Buy list", body, js))
    return html_path, csv_path


def default_sources(config) -> list[str]:
    return list(config.settings("buylist").get("default", {}).get("sources", ["rules"]))


def safe_name(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-")[:40] or "list"


__all__ = ["build", "write_outputs", "rules_from", "Rules", "FfmpegMissing", "STORES"]
