"""`crate tag`: look up metadata, map genres to buckets, work out origin and language, optionally
add vibes, then plan (and with --write, apply) tag changes in the audio files.

- Incremental and resumable: each track's result is saved as soon as it is done, keyed by a
  fingerprint of its identity (artist, title, mix, remixer, ISRC, path). Unchanged tracks are
  skipped next time; a stopped run picks up where it was.
- Never writes to the Rekordbox database. Writes only to audio files, only with --write, after
  backing up each file's tags. Fields you filled in are kept unless --overwrite names them.
"""

from __future__ import annotations

import csv
import hashlib
import re
import shutil
import time
from pathlib import Path

from .buckets import Buckets, collect_tags, hashtag
from .cache import Cache
from .library import Track
from .language import AI_NS, origin_with
from .language import NS as LYRICS_NS
from .listen import NS as HEARD_NS
from .tongue import NS as TOLD_NS
from .origin import Clue, Origin, apply_ai, combine, gather_clues
from .matching import fixed_tags, readings
from .sources import deezer, discogs, itunes, lastfm, musicbrainz

OVERWRITABLE = {"genre", "label", "year", "rating", "isrc"}
_HASHTAG = re.compile(r"(?<!\S)#[\w\-]+")


# Bump when lookup/analysis logic changes, so every track is looked up again (HTTP responses
# stay cached, so unchanged queries cost nothing).
ANALYSIS_VERSION = "7"


def fingerprint(t: Track) -> str:
    raw = "|".join([ANALYSIS_VERSION, t.artist, t.title, t.mix, t.remixer, t.isrc, t.path])
    return hashlib.sha1(raw.encode()).hexdigest()


def pending(tracks: list[Track], cache: Cache) -> list[Track]:
    out = []
    for t in tracks:
        hit = cache.get("tag_state", t.key)
        if not hit or hit.get("fp") != fingerprint(t) or hit.get("result", {}).get("errors"):
            out.append(t)
    return out


# --- per-track analysis --------------------------------------------------------------------

def _ask(found: dict, errors: list[str], name: str, fn, *args):
    try:
        return fn(*args)
    except Exception as exc:  # noqa: BLE001 - one source failing must not stop the run
        errors.append(f"{name}: {type(exc).__name__}: {str(exc)[:150]}")
        return None


def _has_genre(found: dict, lo: float) -> bool:
    return any(v.get("genres") or v.get("styles") or v.get("tags") for v in found.values() if v and v.get("score", 0) >= lo)


def _score(v) -> float:
    return (v or {}).get("score", 0.0)


def lookup(t: Track, http, hi: float = 0.85, lo: float = 0.6) -> tuple[dict, list[str]]:
    """MusicBrainz, Discogs and Last.fm with the tags as they are. If none is sure, the tags
    are read other ways (see matching.readings) and Deezer resolves them into the real
    artist/title/ISRC, which the three are then asked again with. iTunes is the genre of last
    resort. A score from the second round never exceeds Deezer's own match score."""
    found, errors = {}, []
    for name, fn, args in (
        ("musicbrainz", musicbrainz, (t.artist, t.title, t.mix, t.isrc)),
        ("discogs", discogs, (t.artist, t.title, t.mix)),
        ("lastfm", lastfm, (t.artist, t.title, t.mix)),
    ):
        found[name] = _ask(found, errors, name, fn, http, *args)
    matched = max(map(_score, found.values()), default=0) >= hi
    if matched and _has_genre(found, lo):
        return found, errors
    # Matched but genreless: Deezer/iTunes only for a genre, with the tags as they are.
    rd = readings(t.artist, t.title, t.mix)[: 1 if matched else None]
    dz = _ask(found, errors, "deezer", deezer, http, rd)
    if dz:
        found["deezer"] = dz
        if dz["score"] >= lo and not matched:
            for name, fn, args in (
                ("musicbrainz", musicbrainz, (dz["artist"], dz["title"], "", dz["isrc"])),
                ("discogs", discogs, (dz["artist"], dz["title"], "")),
                ("lastfm", lastfm, (dz["artist"], dz["title"], "")),
            ):
                r = _ask(found, errors, name, fn, http, *args)
                if r:
                    r["score"] = min(r["score"], dz["score"])
                    r["found_as"] = dz.get("found_as", "")
                    if r["score"] > _score(found.get(name)):
                        found[name] = r
    if not _has_genre(found, lo):
        it = _ask(found, errors, "itunes", itunes, http, rd)
        if it:
            found["itunes"] = it
    return found, errors
    rd = readings(t.artist, t.title, t.mix)
    dz = _ask(found, errors, "deezer", deezer, http, rd)
    if dz:
        found["deezer"] = dz
        if dz["score"] >= lo:
            for name, fn, args in (
                ("musicbrainz", musicbrainz, (dz["artist"], dz["title"], "", dz["isrc"])),
                ("discogs", discogs, (dz["artist"], dz["title"], "")),
                ("lastfm", lastfm, (dz["artist"], dz["title"], "")),
            ):
                r = _ask(found, errors, name, fn, http, *args)
                if r:
                    r["score"] = min(r["score"], dz["score"])
                    r["found_as"] = dz.get("found_as", "")
                    if r["score"] > _score(found.get(name)):
                        found[name] = r
    sure = [v for v in found.values() if v and v.get("score", 0) >= lo]
    if not any(v.get("genres") or v.get("styles") or v.get("tags") for v in sure):
        it = _ask(found, errors, "itunes", itunes, http, rd)
        if it:
            found["itunes"] = it
    return found, errors


def analyze(t: Track, found: dict, config, buckets: Buckets, errors: list[str] | None = None) -> dict:
    m = config.section("matching")
    hi, lo = float(m.get("match_threshold", 0.85)), float(m.get("review_threshold", 0.6))
    scores = {k: (v or {}).get("score", 0.0) for k, v in found.items()}
    confidence = max(scores.values(), default=0.0)
    status = "matched" if confidence >= hi else "needs_review" if confidence >= lo else "not_found"
    trusted = {k: v for k, v in found.items() if v and v.get("score", 0) >= hi}
    data = _evidence(t, trusted)
    result = {
        "status": status,
        "confidence": round(confidence, 3),
        "scores": scores,
        "candidates": {k: {x: (v or {}).get(x) for x in ("artist", "title", "url", "score", "found_as")}
                       for k, v in found.items() if v},
        "found_as": next((v["found_as"] for v in sorted((v for v in found.values() if v), key=_score, reverse=True)
                          if v.get("found_as") and v["found_as"] != "as tagged" and v.get("score", 0) >= lo), ""),
        **data,
        "errors": errors or [],
        "time": time.strftime("%Y-%m-%d %H:%M"),
    }
    dz = found.get("deezer") or {}
    if result["found_as"] and dz.get("found_as") == result["found_as"] and dz.get("score", 0) >= lo:
        # Scrambled Artist/Title tags: the fix to offer (written only if you accept it).
        artist, title = fixed_tags(dz.get("artist", ""), dz.get("title", ""), (dz.get("reading") or ["", "", ""])[2])
        if artist and title and (artist, title) != (t.artist, t.title):
            result["tag_fix"] = {"artist": artist, "title": title}
    if status == "needs_review":
        # What the track would get if you accept the match in the review app.
        considered = {k: v for k, v in found.items() if v and v.get("score", 0) >= lo}
        result["if_accepted"] = _evidence(t, considered)
    return result | bucketing(result["genre_inputs"], result["bucket_year"], buckets, config, t)


def _evidence(t: Track, sources: dict) -> dict:
    mb, dg = sources.get("musicbrainz") or {}, sources.get("discogs") or {}
    dz, it = sources.get("deezer") or {}, sources.get("itunes") or {}
    year = mb.get("year") or dg.get("year") or dz.get("year") or it.get("year") or 0
    isrc = t.isrc or (mb.get("isrcs")[0] if len(mb.get("isrcs") or []) == 1 else "") or dz.get("isrc", "")
    return {
        "year": year,
        "label": (dg.get("labels") or [""])[0] or dz.get("label", ""),
        "isrc": isrc,
        "genre_inputs": [list(x) for x in collect_tags(sources, t.genre)],
        "bucket_year": year or t.year,
        "origin": combine(gather_clues(sources, t.artist, t.title, isrc)).to_dict(),
    }


def bucketing(genre_inputs, year: int, buckets: Buckets, config, t: Track | None = None) -> dict:
    """Bucket, unmapped genres and genre hashtags from stored genre evidence. Cheap, so it is
    recomputed whenever results are read: edits to buckets.toml apply without new lookups."""
    b = buckets.classify([(g, float(w)) for g, w in genre_inputs], year)
    max_tags = int(config.section("lookups").get("max_genre_tags", 6))
    genre_tags: list[str] = []
    for g in b.mapped + b.unmapped:
        h = hashtag(g)
        if h and not buckets.is_bucket(g) and h not in genre_tags:
            genre_tags.append(h)
    if t is not None and buckets.is_holiday(t.artist, t.title, t.album, b.mapped):
        b.bucket = buckets.holiday_bucket
    return {"bucket": b.bucket, "bucket_weights": b.weights, "unmapped": b.unmapped,
            "genre_tags": genre_tags[:max_tags]}


def process(tracks: list[Track], config, cache: Cache, http, limit: int | None = None,
            log=print, on_step=None, should_stop=None) -> dict[str, dict]:
    """Look up and analyze pending tracks; saves each result as it goes. Returns new results."""
    from .progress import progress

    buckets = Buckets(config.settings("buckets"))
    m = config.section("matching")
    hi, lo = float(m.get("match_threshold", 0.85)), float(m.get("review_threshold", 0.6))
    todo = pending(tracks, cache)
    if limit is not None:
        todo = todo[:limit]
    log(f"{len(tracks)} tracks, {len(todo)} new or changed to look up"
        + (f" (limited to {limit})" if limit is not None else "") + ".")
    done = {}
    for i, t in enumerate(progress(todo, label="tag"), 1):
        if should_stop and should_stop():
            break
        found, errors = lookup(t, http, hi, lo)
        result = analyze(t, found, config, buckets, errors)
        cache.set("tag_state", t.key, {"fp": fingerprint(t), "result": result})
        done[t.key] = result
        if on_step:
            on_step(i, len(todo))
    return done


DECISION_FIELDS = {"match", "bucket", "country", "language", "skip", "fix_tags", "role"}


def apply_decision(result: dict, decision: dict | None) -> dict:
    """Your review decisions (from `crate app`) always win over lookups:
    match "accept"/"reject", bucket, country, language, skip (never write this track),
    fix_tags (write the found Artist/Title over scrambled ones)."""
    if not decision:
        return result
    r = dict(result)
    r["decision"] = decision
    if decision.get("match") == "reject":
        r.update(status="rejected", label="", year=0, isrc="", bucket="", genre_tags=[], unmapped=[], tag_fix=None)
    elif decision.get("match") == "accept":
        r["status"] = "matched"
    if decision.get("bucket"):
        r["bucket"] = decision["bucket"]
    if decision.get("country") is not None or decision.get("language") is not None:
        o = dict(r.get("origin") or {})
        if decision.get("country") is not None:
            o["country"] = decision["country"]
        if decision.get("language") is not None:
            o.update(language=decision["language"], language_from="you")
        o.update(confidence="high", needs_ai=False, agreed=["you"])
        r["origin"] = o
    if decision.get("skip"):
        r["skip"] = True
    return r


def results_for(tracks: list[Track], cache: Cache, config=None) -> dict[str, dict]:
    """Saved results for unchanged tracks. With config, buckets are recomputed from the current
    buckets.toml and your review decisions are applied."""
    buckets = Buckets(config.settings("buckets")) if config is not None else None
    lyrics, asked, heard, told = (cache.all(ns) for ns in (LYRICS_NS, AI_NS, HEARD_NS, TOLD_NS))
    out = {}
    for t in tracks:
        hit = cache.get("tag_state", t.key)
        if hit and hit.get("fp") == fingerprint(t):
            r = hit["result"]
            decision = cache.get("decisions", t.key) if config is not None else None
            if decision and decision.get("match") == "accept" and r.get("if_accepted"):
                r = r | r["if_accepted"]  # use the candidate's genres, label, year and origin
            o = r.get("origin") or {}
            if o.get("country") == "JP" and o.get("language") == "zho" and o.get("clues"):  # saved before kanji titles were understood
                r = r | {"origin": combine([Clue(**c) for c in o["clues"]]).to_dict()}
            if r.get("origin") is not None:
                r = r | {"origin": origin_with(r["origin"], lyrics.get(t.key) or {}, asked.get(t.key) or {}, heard.get(t.key), told.get(t.key))}
            if buckets is not None and "genre_inputs" in r:
                r = r | bucketing(r["genre_inputs"], r.get("bucket_year", 0), buckets, config, t)
            if config is not None:
                r = apply_decision(r, decision)
            out[t.key] = r
    return out


def final_origin(result: dict, vibe: dict | None) -> Origin:
    o = Origin(**{k: v for k, v in result["origin"].items() if k in Origin.__dataclass_fields__})
    if vibe and o.needs_ai and (vibe.get("country") or vibe.get("language")):
        best = o.language, o.language_from
        o = apply_ai(o, vibe.get("country", ""), vibe.get("language", ""))
        if best[1] in ("lyrics", "title", "musicbrainz", "heard", "ai", "you"):  # better evidence than the vibes guess
            o.language, o.language_from = best
    return o


# --- planning the write ---------------------------------------------------------------------

def merge_comments(existing: str, ours_before: list[str], ours_now: list[str]) -> str:
    """Keep every word of the user's comment; replace only hashtags this tool wrote before."""
    text = existing or ""
    for tag in ours_before:
        text = re.sub(rf"(?<!\S){re.escape(tag)}(?!\S)", " ", text)
    text = re.sub(r"\s{2,}", " ", text).strip()
    present = set(_HASHTAG.findall(text))
    add = [t for t in ours_now if t not in present]
    return (text + " " + " ".join(add)).strip() if add else text


def plan_track(t: Track, result: dict, vibe: dict | None, state: dict, buckets: Buckets,
               overwrite: set[str], role: dict | None = None) -> dict:
    """Return {"set": {field: value}, "kept": {field: (yours, ours)}, "tags": [...]}."""
    prev = state.get("written", {})
    origin = final_origin(result, vibe)
    # The genre the file had before (not a bucket, not our own earlier write) is kept as hashtags,
    # so replacing Genre with a bucket never loses information.
    original = list(prev.get("original_genre_tags", []))
    if t.genre and not buckets.is_bucket(t.genre) and t.genre != prev.get("genre"):
        original += [hashtag(g) for g in re.split(r"\s*[/,;]\s*", t.genre) if hashtag(g)]
    original = list(dict.fromkeys(original))
    tags = original + list(result.get("genre_tags", [])) + origin.hashtags()
    if vibe:
        tags += [hashtag(v) for v in vibe.get("vibes", []) if hashtag(v)]
    if role and role.get("confidence") != "low":  # guesses are shown in the app, never written
        tags += [hashtag(r, "role-") for r in [role["role"], *role.get("also", [])]]
    tags = list(dict.fromkeys(tags))
    plan: dict = {"set": {}, "kept": {}, "tags": tags, "origin": origin.to_dict(), "original_genre_tags": original}
    if result.get("skip"):
        plan["skipped"] = True
        return plan

    def propose(field: str, current, value, user_value_ok) -> None:
        if value in (None, "", 0) or current == value or prev.get(field) == value:
            return  # nothing to change, or written already (Rekordbox may not show it until Reload Tag)
        mine = current in (None, "", 0) or current == prev.get(field) or user_value_ok
        if mine or field in overwrite:
            plan["set"][field] = value
        else:
            plan["kept"][field] = (current, value)

    chosen = (result.get("decision") or {}).get("bucket")
    if chosen and t.genre != chosen:
        plan["set"]["genre"] = chosen  # your decision in the review app
    elif buckets.is_bucket(t.genre) and t.genre != prev.get("genre") and t.genre != result.get("bucket"):
        # A bin you set yourself (e.g. in Rekordbox) is never replaced, even with --overwrite genre.
        plan["kept"]["genre"] = (t.genre, result.get("bucket"))
    elif result["status"] == "matched" or result.get("bucket"):
        propose("genre", t.genre, result.get("bucket"), False)
    fix = result.get("tag_fix") if result["status"] == "matched" else None
    if fix:
        plan["fix"] = fix
        if (result.get("decision") or {}).get("fix_tags"):
            for f in ("artist", "title"):
                if fix[f] != getattr(t, f) and prev.get(f) != fix[f]:
                    plan["set"][f] = fix[f]
    if result["status"] == "matched":
        propose("label", t.label, result.get("label"), False)
        propose("year", t.year, result.get("year"), False)
        propose("isrc", t.isrc, result.get("isrc"), False)
    if vibe and vibe.get("energy"):
        # Ratings: only for tracks you have not rated (or that only carry our own suggestion).
        if not t.rating or t.rating == prev.get("rating") or "rating" in overwrite:
            if t.rating != vibe["energy"]:
                plan["set"]["rating"] = vibe["energy"]
        else:
            plan["kept"]["rating"] = (t.rating, vibe["energy"])
    new_comments = merge_comments(t.comments, prev.get("tags", []), tags)
    if new_comments != (t.comments or ""):
        plan["set"]["comments"] = new_comments
    return plan


def backup_rekordbox_export(config) -> Path | None:
    xml = config.resolve(config.section("library").get("rekordbox_xml", "private/rekordbox.xml"))
    if not xml.is_file():
        return None
    dest = config.path("backups") / f"rekordbox-{time.strftime('%Y%m%d-%H%M%S')}.xml"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(xml, dest)
    return dest


def apply_plan(tracks: list[Track], plans: dict[str, dict], config, cache: Cache, log=print) -> dict:
    """Back up each file's tags, then write. WAV and missing files are skipped."""
    from .progress import progress
    from .tagio import WRITABLE, backup_tags, kind_of, write_tags

    backups = config.path("backups")
    stats = {"written": 0, "skipped_wav": 0, "missing": 0, "unsupported": 0, "errors": []}
    todo = [t for t in tracks if plans.get(t.key, {}).get("set")]
    for t in progress(todo, label="write"):
        path = Path(t.path)
        if t.is_wav or kind_of(path) == "wav":
            stats["skipped_wav"] += 1
            continue
        if not path.is_file():
            stats["missing"] += 1
            continue
        if kind_of(path) not in WRITABLE:
            stats["unsupported"] += 1
            continue
        plan = plans[t.key]
        try:
            backup_tags(path, backups)
            write_tags(path, plan["set"])
        except Exception as exc:  # noqa: BLE001
            stats["errors"].append(f"{path.name}: {exc}")
            continue
        state = cache.get("write_state", t.key, {"written": {}})
        written = dict(state.get("written", {}))
        written.update({k: v for k, v in plan["set"].items() if k != "comments"})
        written["tags"] = plan["tags"]
        written["original_genre_tags"] = plan.get("original_genre_tags", [])
        cache.set("write_state", t.key, {"written": written, "time": time.strftime("%Y-%m-%d %H:%M")})
        stats["written"] += 1
    return stats


# --- reporting ----------------------------------------------------------------------------

def write_review(tracks: list[Track], results: dict, plans: dict, config, stamp: str) -> tuple[Path, Path]:
    from .report import esc, html_page, table

    out = config.path("output")
    out.mkdir(parents=True, exist_ok=True)
    by_status: dict[str, list] = {"matched": [], "needs_review": [], "not_found": []}
    unmapped: dict[str, int] = {}
    for t in tracks:
        r = results.get(t.key)
        if not r:
            continue
        by_status[r["status"]].append((t, r))
        for u in r.get("unmapped", []):
            unmapped[u] = unmapped.get(u, 0) + 1
    wavs = [t for t in tracks if t.is_wav]

    def rows(items):
        out_rows = []
        for t, r in items:
            p = plans.get(t.key, {})
            o = p.get("origin") or r.get("origin", {})
            links = " ".join(f'<a href="{esc(c["url"])}">{esc(k)} {c.get("score", 0):.2f}</a>'
                             for k, c in r.get("candidates", {}).items()
                             if str(c.get("url") or "").startswith(("https://", "http://")))
            out_rows.append([esc(t.artist), esc(t.title), esc(t.mix), f"{r['confidence']:.2f}", esc(r.get("bucket", "")),
                             esc(" ".join(p.get("tags", r.get("genre_tags", [])))),
                             esc(f"{o.get('country', '')} {o.get('language', '')} ({o.get('confidence', '')})"),
                             links, esc("; ".join(f"{k}={v}" for k, v in p.get("set", {}).items() if k != "comments")),
                             esc("; ".join(f"{k}: yours {a!r}, suggested {b!r}" for k, (a, b) in p.get("kept", {}).items())),
                             esc(t.path)])
        return out_rows

    headers = ["Artist", "Title", "Mix", "Conf.", "Bucket", "Hashtags", "Origin", "Sources", "Will set",
               "Kept (yours)", "Path"]
    raw = set(range(len(headers) - 1))
    body = "<div class=stats>" + "".join(
        f"<div class=stat><b>{len(v)}</b><span>{k.replace('_', ' ')}</span></div>" for k, v in by_status.items()
    ) + f"<div class=stat><b>{len(unmapped)}</b><span>unmapped genres</span></div>" + \
        f"<div class=stat><b>{len(wavs)}</b><span>WAV files</span></div></div>"
    body += "<h2>Unmapped genres</h2><p>Add these to a bucket in buckets.toml, or to [ignore].</p>"
    body += table(["Genre / tag", "Tracks"], [[k, v] for k, v in sorted(unmapped.items(), key=lambda kv: -kv[1])])
    for key, title in (("needs_review", "Needs review (low confidence)"), ("not_found", "Not found"),
                       ("matched", "Matched")):
        body += f"<h2>{title} ({len(by_status[key])})</h2>" + table(headers, rows(by_status[key]), raw_cols=raw)
    body += ("<h2>WAV files</h2><p>WAV tag support is unreliable, so crate does not write tags to "
             "these files or rely on their tags. Edit them inside Rekordbox, or convert to AIFF.</p>")
    body += table(["Artist", "Title", "Path"], [[t.artist, t.title, t.path] for t in wavs])
    html_path = out / f"tag-review-{stamp}.html"
    html_path.write_text(html_page("Library tagger review", body))

    csv_path = out / f"tag-plan-{stamp}.csv"
    with csv_path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["key", "artist", "title", "status", "confidence", "bucket", "country", "language",
                    "origin_confidence", "set_fields", "new_comments", "kept", "path"])
        for t in tracks:
            r, p = results.get(t.key), plans.get(t.key, {})
            if not r:
                continue
            o = p.get("origin") or r["origin"]
            w.writerow([t.key, t.artist, t.title, r["status"], r["confidence"], r.get("bucket", ""),
                        o.get("country", ""), o.get("language", ""), o.get("confidence", ""),
                        ";".join(f"{k}={v}" for k, v in p.get("set", {}).items() if k != "comments"),
                        p.get("set", {}).get("comments", ""),
                        ";".join(p.get("kept", {}).keys()), t.path])
    return html_path, csv_path


def summarize(tracks: list[Track], results: dict, plans: dict) -> dict:
    s: dict = {"tracks": len(tracks), "processed": 0, "matched": 0, "needs_review": 0, "not_found": 0,
               "with_country": 0, "with_language": 0, "origin_high": 0, "origin_medium": 0, "origin_low": 0,
               "with_bucket": 0, "unmapped": {}, "wav": sum(1 for t in tracks if t.is_wav),
               "files_to_change": sum(1 for p in plans.values() if p.get("set"))}
    for t in tracks:
        r = results.get(t.key)
        if not r:
            continue
        s["processed"] += 1
        s[r["status"]] += 1
        o = plans.get(t.key, {}).get("origin") or r["origin"]
        s["with_country"] += bool(o.get("country"))
        s["with_language"] += bool(o.get("language"))
        s[f"origin_{o.get('confidence', 'low')}"] += 1
        s["with_bucket"] += bool(r.get("bucket"))
        for u in r.get("unmapped", []):
            s["unmapped"][u] = s["unmapped"].get(u, 0) + 1
    s["unmapped"] = dict(sorted(s["unmapped"].items(), key=lambda kv: -kv[1])[:25])
    return s
