"""`crate app`: a local review app in your browser. Run: crate app  (or: make app)

It shows the whole library with what each track has now next to what OCDJ proposes, lets you
make decisions (accept or reject a match, choose a bin, fix country/language, skip a track,
map a genre to a bin), and runs the lookups, audit, vibes, playlists and the tag write from
buttons. Nothing is written to a file until you confirm a write in the app.

Safety: the server listens on 127.0.0.1 only, checks the Host header, and every change needs a
per-session token that only the app page knows, so other websites can't drive it."""

from __future__ import annotations

import io
import json
import re
import secrets
import threading
import time
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .cache import open_cache
from .config import load_config
from .origin import COUNTRY_NAMES, LANGUAGE_NAMES

APP_HTML = Path(__file__).parent / "app" / "index.html"
MAX_BODY = 5_000_000  # bytes; the biggest real request (a few thousand track keys) is far smaller
# Browsers enforce these on every response: no framing by other sites (clickjacking), scripts only
# from this page (with the per-response nonce), no requests to other hosts, nothing leaks via Referer.
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
}
CSP = ("default-src 'none'; script-src 'nonce-{nonce}'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data:; media-src 'self'; connect-src 'self'; manifest-src 'self'; font-src 'self'; "
       "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
AUDIO_TYPES = {".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".aac": "audio/aac", ".wav": "audio/wav", ".flac": "audio/flac",
               ".aif": "audio/aiff", ".aiff": "audio/aiff", ".ogg": "audio/ogg"}
STATUS_ORDER = ["needs_review", "not_found", "rejected", "matched", "not_looked_up"]


def best_part(shape: dict | None) -> int:
    """Second where the song first gets near its loudest, from its measured energy curve (0 = unknown)."""
    curve = [int(c) for c in (shape or {}).get("energy_curve", "")]
    if not curve:
        return 0
    first = next(i for i, level in enumerate(curve) if level >= max(curve) - 1)
    return round(first * shape.get("seconds", 0) / len(curve))


def byte_range(header: str | None, size: int) -> tuple[int, int] | None:
    """(first, last) byte asked for by a Range header. None = no usable range, send the whole file.
    Raises ValueError when the range starts past the end."""
    m = re.fullmatch(r"bytes=(\d*)-(\d*)", (header or "").strip())
    if not m or not (m[1] or m[2]):
        return None
    if not m[1]:  # the last N bytes
        first, last = max(size - int(m[2]), 0), size - 1
    else:
        first, last = int(m[1]), min(int(m[2]) if m[2] else size - 1, size - 1)
    if first >= size or first > last:
        raise ValueError("Range past the end of the file")
    return first, last


class App:
    """State shared by request threads. Each request opens its own SQLite connection."""

    def __init__(self, config_path: str | None = None):
        self.config_path = config_path
        self.token = secrets.token_urlsafe(24)
        self.lock = threading.Lock()
        self._tracks = None
        self._set_songs = None
        self._owned = None
        self.job: dict = {"name": "", "running": False, "done": 0, "total": 0, "message": "", "error": "",
                          "finished_at": 0, "result": None}
        self._stop = False
        self._previews: dict[int, bytes] = {}

    # --- context -------------------------------------------------------------------------
    def config(self):
        return load_config(self.config_path)

    def tracks(self, config, cache, refresh: bool = False):
        from .library import load_library

        with self.lock:
            if self._tracks is None or refresh:
                self._tracks = load_library(config, cache)
            return self._tracks

    def invalidate(self):
        with self.lock:
            self._tracks = None
            self._set_songs = None
            self._owned = None

    # --- sets ------------------------------------------------------------------------------
    def set_songs(self, config, cache) -> list:
        """Songs the set builder can use, kept until something changes."""
        from .setbuilder import load_songs
        from .tagger import results_for

        tracks = self.tracks(config, cache)
        with self.lock:
            if self._set_songs is None:
                self._set_songs = load_songs(tracks, results_for(tracks, cache, config), config, cache)
            return self._set_songs

    def sets(self, action: str, body: dict) -> dict:
        from . import setbuilder as sb
        from .buckets import MAIN_STYLES

        config = self.config()
        cache = open_cache(config)
        try:
            songs = self.set_songs(config, cache)
            settings = config.settings("sets")
            bins = [b["name"] for b in config.settings("buckets").get("bucket", [])]
            genres = sb.genre_names(songs, bins)
            if action == "options":
                pick = ("id", "name", "about")
                return {"ready": len(songs), "total": len(self.tracks(config, cache)), "genres": [[g, MAIN_STYLES.get(g, g)] for g in genres],
                        "main": len(bins) + len(MAIN_STYLES), "decades": sb.DECADES, **sb.origin_names(songs), "ai": config.provider != "fake",
                        "shapes": [{k: s[k] for k in (*pick, "curve")} for s in settings.get("shape", [])],
                        "places": [{k: s[k] for k in pick} for s in settings.get("place", [])],
                        "roles": {r["id"]: r["name"] for r in config.settings("roles").get("role", [])},
                        "brief": sb.clean_brief({}, genres, config)}
            if action == "brief":
                text = str(body.get("text") or "").strip()[:1500]
                if not text:
                    raise ValueError("Type what you want first.")
                now = sb.clean_brief(body["brief"], genres, config) if body.get("brief") else None
                brief, ai = sb.read_prompt(text, now, genres, config, cache)
                return {"brief": brief, "ai": ai}
            brief = sb.clean_brief(body.get("brief") or {}, genres, config)
            if action == "build":
                locked = {int(i): str(k) for i, k in (body.get("locked") or {}).items()}
                return sb.build_set(songs, brief, config, cache, locked, body.get("avoid") or [], int(body.get("seed") or 0))
            by_key = {s.key: s for s in songs}
            keys = [k for k in body["keys"] if k in by_key]
            if action == "swap":
                return {"songs": sb.alternatives(songs, brief, keys, int(body["at"]), config, cache, body.get("avoid") or [])}
            if action == "check":
                return sb.describe_set([by_key[k] for k in keys], sb.make_plan(brief, max(len(keys), 1), config).slots, brief, config)
            if action == "export":
                return sb.export_set(str(body.get("name") or ""), keys, self.tracks(config, cache), config)
            raise ValueError("Unknown action")
        finally:
            cache.close()

    # --- listening --------------------------------------------------------------------------
    def audio_file(self, key: str) -> Path | None:
        """The file of a track in the library. Only a track key is ever accepted, never a path."""
        config = self.config()
        cache = open_cache(config)
        try:
            path = next((t.path for t in self.tracks(config, cache) if t.key == key), "")
        finally:
            cache.close()
        p = Path(path) if path else None
        return p if p and p.suffix.lower() in AUDIO_TYPES and p.is_file() else None

    # --- new music --------------------------------------------------------------------------
    def discover(self, action: str, body: dict) -> dict:
        from . import discover as dc
        from .tagger import results_for

        config = self.config()
        cache = open_cache(config)
        try:
            if action == "vote":
                song = body.get("song")
                if not isinstance(song, dict):
                    raise ValueError("song must be an object")
                return {"id": dc.vote(cache, song, str(body.get("vote") or ""))}
            if action == "preview":
                from .http import Http

                found = {"artist": str(body.get("artist") or ""), "title": str(body.get("title") or ""), "isrc": "", "dz": None, "date": ""}
                web = dc.src.Web(lambda: Http(config, open_cache(config)))
                try:
                    return {"dz": found["dz"] if dc.details(web, found) and found["preview"] else None}
                finally:
                    web.close()
            tracks = self.tracks(config, cache)
            with self.lock:
                if self._owned is None:
                    self._owned = dc.Owned(tracks, results_for(tracks, cache, config))
                lib = self._owned
            if action == "state":
                return dc.state(lib, config, cache)
            if action == "tracklist":
                from .http import Http

                web = dc.src.Web(lambda: Http(config, open_cache(config)))
                try:
                    return dc.check_tracklist(str(body.get("text") or "")[:60_000], lib, config, web)
                finally:
                    web.close()
            raise ValueError("Unknown action")
        finally:
            cache.close()

    def preview_audio(self, dz: int) -> bytes:
        """Deezer's own 30-second preview, passed through so the page never talks to another site."""
        import httpx

        from .discover import preview_url
        from .http import Http

        if dz not in self._previews:
            url = preview_url(Http(self.config()), dz)
            if not url:
                return b""
            r = httpx.get(url, timeout=15)  # no redirects: only the host that was checked
            if r.status_code != 200 or len(r.content) > 3_000_000:
                return b""
            if len(self._previews) > 40:
                self._previews.clear()
            self._previews[dz] = r.content
        return self._previews[dz]

    # --- library ---------------------------------------------------------------------------
    def library(self) -> dict:
        from .buckets import MAIN_STYLES, Buckets
        from .quality import cached_result
        from .library import import_batch
        from .roles import role_list, role_of
        from .suggest import current, unmapped_genres
        from .tagger import plan_track, results_for

        config = self.config()
        cache = open_cache(config)
        try:
            tracks = self.tracks(config, cache)
            results = results_for(tracks, cache, config)
            buckets = Buckets(config.settings("buckets"))
            overwrite = set(config.section("tagging").get("overwrite", []))
            qrules = config.settings("quality")
            roles = role_list(config)
            role_ids = {x["id"] for x in roles}
            rows, batches, folders = [], {}, config.folders()
            unmapped = {g: len(ts) for g, ts in unmapped_genres(tracks, results).items()}
            for t in tracks:
                r = results.get(t.key)
                vibe = cache.get("vibes", t.key)
                state = cache.get("write_state", t.key, {"written": {}})
                audit = cached_result(cache, t.path, qrules) if t.path else None
                batch, batch_label = import_batch(t.path, folders)
                if batch:
                    batches[batch] = batch_label
                row = {
                    "batch": batch, "album": t.album, "styles": [], "year": t.year or 0,
                    "key": t.key, "artist": t.artist, "title": t.title, "mix": t.mix, "path": t.path,
                    "folder": t.folder, "in_rekordbox": t.in_rekordbox, "rating": t.rating, "plays": t.play_count,
                    "kind": t.kind, "bitrate": t.bitrate, "wav": t.is_wav, "playlists": t.playlists,
                    "grade": audit["grade"] if audit else "", "cutoff": audit.get("cutoff_khz") if audit else None,
                    "current": {"artist": t.artist, "title": t.title, "genre": t.genre, "comments": t.comments, "label": t.label,
                                "year": t.year or "", "isrc": t.isrc, "rating": t.rating or ""},
                    "status": "not_looked_up", "confidence": 0, "bucket": "", "tags": [], "changes": {},
                    "kept": {}, "country": "", "language": "", "origin_confidence": "", "candidates": {},
                    "decision": cache.get("decisions", t.key) or {}, "vibes": (vibe or {}).get("vibes", []),
                    "energy": (vibe or {}).get("energy"), "written_at": state.get("time", ""),
                    "skip": False, "unmapped": [],
                    "listen_from": best_part((cache.get("shape", t.path) or {}).get("shape")) if t.path else 0,
                }
                if not r and buckets.is_holiday(t.artist, t.title, t.album):
                    row["bucket"] = buckets.holiday_bucket  # clear from its name, before any lookup
                row["role"] = role_of(cache, t.key, row["decision"], role_ids)
                if r:
                    plan = plan_track(t, r, vibe, state, buckets, overwrite, row["role"])
                    o = plan["origin"]
                    row.update(
                        status=r["status"], confidence=r.get("confidence", 0), bucket=r.get("bucket", ""),
                        styles=r.get("genre_tags", []), year=r.get("bucket_year") or t.year or 0,
                        tags=plan["tags"], changes=plan["set"],
                        kept={k: list(v) for k, v in plan["kept"].items()},
                        country=o.get("country", ""), language=o.get("language", ""), language_from=o.get("language_from", ""),
                        origin_confidence=o.get("confidence", ""), candidates=r.get("candidates", {}),
                        found_as=r.get("found_as", ""), tag_fix=plan.get("fix"),
                        skip=bool(plan.get("skipped")), unmapped=r.get("unmapped", []),
                    )
                    if r.get("if_accepted") and r["status"] == "needs_review":
                        from .tagger import bucketing

                        ia = r["if_accepted"]
                        row["if_accepted_bucket"] = bucketing(ia["genre_inputs"], ia["bucket_year"], buckets, config, t)["bucket"]
                    # Written already, but Rekordbox (or the export) doesn't show it yet.
                    if state.get("time") and not plan["set"].keys() - {"comments"} and \
                            set(plan["tags"]) <= set(state.get("written", {}).get("tags", [])):
                        row["changes"] = {}
                        row["written_pending_reload"] = t.in_rekordbox
                rows.append(row)
            rows.sort(key=lambda x: (x["artist"].lower(), x["title"].lower()))
            return {
                "rows": rows,
                "buckets": buckets.names,
                "unmapped": sorted(([g, n] for g, n in unmapped.items()), key=lambda x: (-x[1], x[0].lower())),
                "roles": [{k: x[k] for k in ("id", "name", "about")} for x in roles],
                "main_styles": list(MAIN_STYLES.items()),
                "batches": sorted(batches.items(), reverse=True),
                "suggestions": current(cache, list(unmapped), buckets.names),
                "countries": sorted(([c, n.replace("-", " ").title()] for c, n in COUNTRY_NAMES.items()), key=lambda x: x[1]),
                "languages": sorted(([c, n.title()] for c, n in LANGUAGE_NAMES.items()), key=lambda x: x[1]),
                "folders": {k: str(v) for k, v in config.folders().items()},
                "rekordbox_export": config.resolve(config.section("library").get("rekordbox_xml", "private/rekordbox.xml")).is_file(),
                "overwrite": sorted(overwrite),
                "job": self.job,
            }
        finally:
            cache.close()

    # --- decisions ------------------------------------------------------------------------
    def decide(self, keys: list[str], patch: dict) -> int:
        from .tagger import DECISION_FIELDS

        config = self.config()
        cache = open_cache(config)
        try:
            for key in keys:
                d = {} if patch.get("clear") else dict(cache.get("decisions", key) or {})
                for field, value in patch.items():
                    if field not in DECISION_FIELDS:
                        continue
                    if value is None or value == "" and field in ("match", "bucket", "role"):
                        d.pop(field, None)
                    else:
                        d[field] = value
                if d:
                    cache.set("decisions", key, d)
                else:
                    cache.delete("decisions", key)
            with self.lock:
                self._set_songs = None
            return len(keys)
        finally:
            cache.close()

    def map_genre(self, genre: str, bucket: str | None, ignore: bool = False) -> None:
        """Add a genre to a bin (or to [ignore]) in buckets.toml, keeping its comments."""
        config = self.config()
        add_to_buckets(config.path("buckets"), genre, bucket, ignore)

    # --- write ------------------------------------------------------------------------------
    def plan_for(self, keys: list[str]):
        from .buckets import Buckets
        from .roles import role_list, role_of
        from .tagger import plan_track, results_for

        config = self.config()
        cache = open_cache(config)
        tracks = [t for t in self.tracks(config, cache) if t.key in set(keys)]
        results = results_for(tracks, cache, config)
        buckets = Buckets(config.settings("buckets"))
        overwrite = set(config.section("tagging").get("overwrite", []))
        role_ids = {x["id"] for x in role_list(config)}
        plans = {}
        for t in tracks:
            if t.key in results:
                state = cache.get("write_state", t.key, {"written": {}})
                plans[t.key] = plan_track(t, results[t.key], cache.get("vibes", t.key), state, buckets, overwrite,
                                           role_of(cache, t.key, cache.get("decisions", t.key), role_ids))
        return config, cache, tracks, plans

    def preview(self, keys: list[str]) -> dict:
        config, cache, tracks, plans = self.plan_for(keys)
        try:
            fields: dict[str, int] = {}
            files = wav = rb = skipped = 0
            for t in tracks:
                p = plans.get(t.key)
                if not p or p.get("skipped"):
                    skipped += bool(p and p.get("skipped"))
                    continue
                if not p["set"]:
                    continue
                if t.is_wav:
                    wav += 1
                    continue
                files += 1
                rb += t.in_rekordbox
                for f in p["set"]:
                    fields[f] = fields.get(f, 0) + 1
            return {"files": files, "fields": fields, "wav_skipped": wav, "in_rekordbox": rb, "skipped": skipped}
        finally:
            cache.close()

    def write(self, keys: list[str]) -> dict:
        from .tagger import apply_plan

        config, cache, tracks, plans = self.plan_for(keys)
        try:
            stats = apply_plan(tracks, plans, config, cache, log=lambda *a: None)
        finally:
            cache.close()
        self.invalidate()
        return stats

    # --- background jobs ----------------------------------------------------------------------
    def start_job(self, name: str, limit: int | None = None, bins: list[str] | None = None) -> dict:
        if self.job["running"]:
            raise RuntimeError(f"'{self.job['name']}' is still running.")
        if name not in JOBS:
            raise ValueError(f"Unknown job {name!r}")
        self._stop = False
        self._bins = bins or None
        self.job = {"name": name, "running": True, "done": 0, "total": 0, "message": "Starting...",
                    "error": "", "finished_at": 0, "result": None}
        threading.Thread(target=self._run, args=(name, limit), daemon=True).start()
        return self.job

    def stop_job(self) -> None:
        self._stop = True

    def _run(self, name: str, limit: int | None) -> None:
        config = self.config()
        cache = open_cache(config)

        def step(done: int, total: int) -> None:
            self.job.update(done=done, total=total)

        try:
            self.job["result"] = JOBS[name](self, config, cache, limit, step, lambda: self._stop)
            self.job["message"] = "Stopped. Progress is saved." if self._stop else "Done."
        except Exception as exc:  # noqa: BLE001 - shown in the app
            self.job["error"] = f"{type(exc).__name__}: {exc}"
            self.job["message"] = "Failed."
            traceback.print_exc()
        finally:
            cache.close()
            self.invalidate()
            self.job.update(running=False, finished_at=time.time())


def _job_tag(app: App, config, cache, limit, step, stop):
    from .http import Http
    from .tagger import backup_rekordbox_export, process
    from .vibes import queue_order

    backup_rekordbox_export(config)
    tracks = app.tracks(config, cache, refresh=True)
    app.job["message"] = "Looking up new or changed tracks (MusicBrainz allows 1 request/second)..."
    done = process(queue_order(tracks), config, cache, Http(config, cache), limit=limit,
                   log=lambda *a: None, on_step=step, should_stop=stop)
    out = {"looked_up": len(done)}
    if done and not stop():  # new songs get their language right away
        out["languages"] = _job_languages(app, config, cache, None, step, stop)
    return out


def _job_languages(app: App, config, cache, limit, step, stop):
    from .language import run
    from .tagger import results_for

    tracks = app.tracks(config, cache)
    return run(tracks, results_for(tracks, cache, config), config, cache, on_step=step, should_stop=stop,
               say=lambda text: app.job.update(message=text, done=0, total=0))


def _job_audit(app: App, config, cache, limit, step, stop):
    import random

    from .quality import ffmpeg_path, folder_files, grade_counts, audit_paths

    if ffmpeg_path() is None:
        raise RuntimeError("ffmpeg is not installed. In Terminal: brew install ffmpeg")
    files = folder_files(config)
    if limit and limit < len(files):
        files = sorted(random.Random(1).sample(files, limit))
    app.job["message"] = f"Checking {len(files)} files (already-checked files are skipped)..."
    results = audit_paths(files, config, cache, on_step=step, should_stop=stop)
    return grade_counts(list(results.values()))


def _job_vibes(app: App, config, cache, limit, step, stop):
    from .tagger import results_for
    from .vibes import run_vibes

    tracks = app.tracks(config, cache)
    msgs: list[str] = []
    app.job["message"] = "Asking Gemini in batches (daily cap applies)..."
    done = run_vibes(tracks, results_for(tracks, cache, config), config, cache, limit=limit, log=msgs.append)
    return {"tracks": len(done), "notes": msgs}


def _job_suggest(app: App, config, cache, limit, step, stop):
    from .suggest import suggest
    from .tagger import results_for

    tracks = app.tracks(config, cache)
    app.job["message"] = "Listening to example songs, then choosing a bin for each genre..."
    return suggest(tracks, results_for(tracks, cache, config), config, cache, on_step=step, should_stop=stop)


def _job_roles(app: App, config, cache, limit, step, stop):
    from .roles import run_roles
    from .tagger import results_for

    tracks = app.tracks(config, cache)

    def say(text: str) -> None:
        app.job.update(message=text, done=0, total=0)

    return run_roles(tracks, results_for(tracks, cache, config), config, cache, limit, step, stop, say)


def _job_playlists(app: App, config, cache, limit, step, stop):
    from .cli import make_playlists

    out, counts = make_playlists(config, cache, tracks=app.tracks(config, cache))
    return {"path": str(out), "counts": counts}


def _job_rescan(app: App, config, cache, limit, step, stop):
    tracks = app.tracks(config, cache, refresh=True)
    return {"tracks": len(tracks)}


def _job_beatkey(app: App, config, cache, limit, step, stop):
    from .beatkey import measure_all
    from .roles import shapes
    from .tagger import results_for

    tracks = app.tracks(config, cache)
    bins = {k: r.get("bucket", "") for k, r in results_for(tracks, cache, config).items()}
    app.job["message"] = "Measuring BPM and key..."
    done = measure_all(tracks, bins, cache, step, stop)
    app.job.update(message="Measuring how each song sounds from start to finish...", done=0, total=0)
    shapes(tracks, cache, step, stop)
    return {"tracks": done}


def _job_discover(app: App, config, cache, limit, step, stop):
    from .discover import run
    from .tagger import results_for

    tracks = app.tracks(config, cache)
    before = {i["id"] for i in (cache.get("discover", "latest") or {}).get("items", [])}
    out = run(tracks, results_for(tracks, cache, config), config, cache, app._bins, on_step=step, should_stop=stop,
              say=lambda text: app.job.update(message=text, done=0, total=0))
    return {"songs": len(out["items"]), "added": sum(i["id"] not in before for i in out["items"]),
            "problems": [s["error"] for s in out["sources"].values() if s["error"]]}


JOBS = {"languages": _job_languages, "discover": _job_discover, "tag": _job_tag, "audit": _job_audit, "vibes": _job_vibes, "suggest": _job_suggest, "roles": _job_roles, "playlists": _job_playlists, "rescan": _job_rescan, "beatkey": _job_beatkey}


def add_to_buckets(path: Path, genre: str, bucket: str | None, ignore: bool = False) -> None:
    """Append a genre to one bin's `genres` list (or to [ignore] tags) in buckets.toml,
    editing the text in place so comments and layout are kept."""
    import tomllib

    text = path.read_text()
    data = tomllib.loads(text)
    item = json.dumps(genre.strip().lower(), ensure_ascii=False)
    if ignore:
        start = text.index("[ignore]")
        key = "tags"
    else:
        names = [b["name"] for b in data.get("bucket", [])]
        if bucket not in names:
            raise ValueError(f"No bin named {bucket!r}")
        start = text.index(f"name = {json.dumps(bucket, ensure_ascii=False)}")
        key = "genres"
    m = re.compile(rf"^{key}\s*=\s*\[", re.M).search(text, start)
    end = text.index("\n]", m.end())
    body = text[m.end():end].rstrip()
    sep = "" if body.endswith(",") or not body.strip() else ","
    text = text[:m.end()] + body + sep + "\n  " + item + "," + text[end:]
    tomllib.loads(text)  # never save a broken file
    path.write_text(text)


class Handler(BaseHTTPRequestHandler):
    app: App = None  # set by serve()
    server_version = "OCDJ"  # don't advertise the Python version
    sys_version = ""

    def log_message(self, *args):
        pass

    def _send(self, code: int, body: bytes, ctype: str, nonce: str = "") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self._common_headers(len(body), nonce)
        self.wfile.write(body)

    def _common_headers(self, length: int, nonce: str = "") -> None:
        self.send_header("Cache-Control", "no-store")
        for k, v in SECURITY_HEADERS.items():
            self.send_header(k, v)
        self.send_header("Content-Security-Policy", CSP.format(nonce=nonce or secrets.token_urlsafe(8)))
        self.send_header("Content-Length", str(length))
        self.end_headers()

    def _audio(self, f, ctype: str) -> None:
        """Stream one open file, read-only. Ranges let the player jump into the middle of a song."""
        with f:
            size = f.seek(0, 2)
            try:
                part = byte_range(self.headers.get("Range"), size)
            except ValueError:
                return self._send(416, b"", "text/plain")
            first, last = part or (0, size - 1)
            self.send_response(206 if part else 200)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            if part:
                self.send_header("Content-Range", f"bytes {first}-{last}/{size}")
            self._common_headers(last - first + 1)
            f.seek(first)
            left = last - first + 1
            try:
                while left > 0 and (chunk := f.read(min(left, 256 * 1024))):
                    self.wfile.write(chunk)
                    left -= len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass  # the player skipped ahead or moved to another song

    def _json(self, data, code: int = 200) -> None:
        self._send(code, json.dumps(data, ensure_ascii=False, default=str).encode(), "application/json; charset=utf-8")

    def _host_ok(self) -> bool:
        # Blocks DNS-rebinding: a website that points its own name at 127.0.0.1 still sends its name.
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost")

    def _same_origin(self) -> bool:
        """Refuse requests a browser marks as coming from another site (another tab, another
        localhost port). Requests without these headers (curl, tests) still need the Host check
        and, for changes, the token."""
        if self.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
            return False
        origin = self.headers.get("Origin")
        if origin and origin != "null":
            u = urlparse(origin)
            return u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost") and \
                u.port == self.server.server_address[1]
        return origin != "null"

    def _token_ok(self) -> bool:
        return secrets.compare_digest(self.headers.get("X-OCDJ-Token") or "", self.app.token)

    def do_GET(self):  # noqa: N802
        path = urlparse(self.path).path
        if not self._host_ok() or path.startswith("/api/") and not self._same_origin():
            return self._send(403, b"Forbidden", "text/plain")
        if path in ("/", "/index.html"):
            nonce = secrets.token_urlsafe(16)
            html = APP_HTML.read_text().replace("__OCDJ_TOKEN__", self.app.token).replace("<script>", f'<script nonce="{nonce}">')
            return self._send(200, html.encode(), "text/html; charset=utf-8", nonce)
        if path == "/favicon.ico":
            ico = Path(__file__).resolve().parents[2] / "docs" / "favicon.ico"
            return self._send(200, ico.read_bytes(), "image/x-icon") if ico.is_file() else self._send(404, b"", "text/plain")
        if path == "/manifest.webmanifest":
            return self._send(200, (APP_HTML.parent / "manifest.webmanifest").read_bytes(), "application/manifest+json")
        if path == "/icon.png":
            return self._send(200, (APP_HTML.parent / "icon.png").read_bytes(), "image/png")
        if path == "/api/library":
            return self._json(self.app.library())
        if path == "/api/job":
            return self._json(self.app.job)
        if path == "/api/audio":
            file = self.app.audio_file((parse_qs(urlparse(self.path).query).get("key") or [""])[0])
            return self._audio(file.open("rb"), AUDIO_TYPES[file.suffix.lower()]) if file else self._send(404, b"Not found", "text/plain")
        if path == "/api/preview-audio":
            dz = (parse_qs(urlparse(self.path).query).get("dz") or [""])[0]
            try:
                data = self.app.preview_audio(int(dz)) if re.fullmatch(r"[0-9]{1,15}", dz) else b""
            except Exception:  # noqa: BLE001 - offline, or Deezer is down
                data = b""
            return self._audio(io.BytesIO(data), "audio/mpeg") if data else self._send(404, b"Not found", "text/plain")
        return self._send(404, b"Not found", "text/plain")

    def do_OPTIONS(self):  # noqa: N802 - no CORS: other origins never get a go-ahead
        return self._send(403, b"Forbidden", "text/plain")

    def do_POST(self):  # noqa: N802
        if not self._host_ok() or not self._same_origin() or not self._token_ok():
            return self._send(403, b"Forbidden", "text/plain")
        if (self.headers.get("Content-Type") or "").split(";")[0].strip() != "application/json":
            return self._send(415, b"JSON only", "text/plain")
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if not 0 <= length <= MAX_BODY:
                return self._send(413, b"Too large", "text/plain")
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("Expected a JSON object")
            keys = body.get("keys")
            if keys is not None and not (isinstance(keys, list) and all(isinstance(k, str) for k in keys)):
                raise ValueError("keys must be a list of strings")
            if body.get("limit") is not None and not (isinstance(body["limit"], int) and body["limit"] > 0):
                raise ValueError("limit must be a positive whole number")
            bins = body.get("bins")
            if bins is not None and not (isinstance(bins, list) and all(isinstance(b, str) for b in bins)):
                raise ValueError("bins must be a list of strings")
            if not isinstance(body.get("patch", {}), dict):
                raise ValueError("patch must be an object")
            path = urlparse(self.path).path
            if path == "/api/decide":
                return self._json({"updated": self.app.decide(body["keys"], body.get("patch", {}))})
            if path == "/api/map-genre":
                self.app.map_genre(body["genre"], body.get("bucket"), bool(body.get("ignore")))
                return self._json({"ok": True})
            if path == "/api/preview":
                return self._json(self.app.preview(body["keys"]))
            if path == "/api/write":
                return self._json(self.app.write(body["keys"]))
            if path == "/api/run":
                return self._json(self.app.start_job(body["job"], body.get("limit"), bins))
            if path.startswith("/api/discover/"):
                return self._json(self.app.discover(path.removeprefix("/api/discover/"), body))
            if path.startswith("/api/set/"):
                return self._json(self.app.sets(path.removeprefix("/api/set/"), body))
            if path == "/api/stop":
                self.app.stop_job()
                return self._json({"ok": True})
            return self._send(404, b"Not found", "text/plain")
        except Exception as exc:  # noqa: BLE001 - reported to the page
            return self._json({"error": f"{type(exc).__name__}: {exc}"}, 400)


def serve(port: int = 8770, open_browser: bool = True, config_path: str | None = None) -> None:
    app = App(config_path)
    Handler.app = app
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{port}/"
    print(f"OCDJ app running at {url}  (only on this Mac; Ctrl-C to stop)", flush=True)
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
