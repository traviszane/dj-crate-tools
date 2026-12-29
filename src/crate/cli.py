"""Command line: crate <command>. Run `crate --help` or `crate <command> --help`."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from .cache import open_cache
from .config import load_config


def _stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def _say(*a) -> None:
    print(*a, flush=True)


def _need_ffmpeg_msg() -> str:
    return ("ffmpeg is not installed, and it is needed to decode MP3/AIFF/FLAC/M4A for the spectral check.\n"
            "Install it with Homebrew (outside this folder, so only if you agree):  brew install ffmpeg")


# --- audit -----------------------------------------------------------------------------------

def cmd_audit(args, config, cache) -> int:
    import random

    from .quality import FfmpegMissing, audit_paths, folder_files, grade_counts, write_report

    if not config.folders():
        _say("No folders set. Add main_folder / hd_folder to private/local.toml (see config.toml).")
        return 2
    files = folder_files(config, args.folder)
    if args.sample and args.sample < len(files):
        files = sorted(random.Random(args.seed).sample(files, args.sample))
    _say(f"Auditing {len(files)} files (cached results are reused).")
    try:
        results = audit_paths(files, config, cache)
    except FfmpegMissing:
        _say(_need_ffmpeg_msg())
        return 3
    rows = list(results.values())
    html, csv_path = write_report(rows, config, _stamp())
    _say(json.dumps(grade_counts(rows), indent=2))
    _say(f"Report: {html}\nCSV:    {csv_path}")
    return 0


# --- tag --------------------------------------------------------------------------------------

def cmd_tag(args, config, cache) -> int:
    from .buckets import Buckets
    from .http import Http
    from .library import load_library
    from .tagger import (apply_plan, backup_rekordbox_export, plan_track, process, results_for, summarize,
                         write_review)
    from .vibes import run_vibes

    if args.overwrite is None:
        overwrite = set(config.section("tagging").get("overwrite", []))
    else:
        overwrite = {f.strip() for f in args.overwrite.split(",") if f.strip()}
    if args.overwrite == "all":
        from .tagger import OVERWRITABLE
        overwrite = set(OVERWRITABLE)
    backup = backup_rekordbox_export(config)
    if backup:
        _say(f"Backed up the Rekordbox export to {backup}")
    tracks = load_library(config, cache, source=args.source)
    if args.rekordbox_only:
        tracks = [t for t in tracks if t.in_rekordbox]
    if not tracks:
        _say("No tracks found. Put your export at private/rekordbox.xml and/or set your folders in private/local.toml.")
        return 2
    from .roles import role_list, role_of
    from .vibes import queue_order

    ordered = queue_order(tracks)
    process(ordered, config, cache, Http(config, cache), limit=args.limit, log=_say)
    results = results_for(tracks, cache, config)
    sample = None
    if args.limit is not None:
        # Report on the tracks this sample covers (in queue order), not the whole library.
        sample = [t for t in ordered if t.key in results][: max(args.limit, 0)]
    if args.vibes:
        run_vibes(sample or tracks, results, config, cache, limit=args.vibes_limit, log=_say)
    view = sample or tracks
    buckets = Buckets(config.settings("buckets"))
    role_ids = {r["id"] for r in role_list(config)}
    plans = {}
    for t in view:
        if t.key in results:
            state = cache.get("write_state", t.key, {"written": {}})
            plans[t.key] = plan_track(t, results[t.key], cache.get("vibes", t.key), state, buckets, overwrite,
                                       role_of(cache, t.key, results[t.key].get("decision"), role_ids))
    html, csv_path = write_review(view, results, plans, config, _stamp())
    s = summarize(view, results, plans)
    _say(json.dumps(s, indent=2, ensure_ascii=False))
    wavs = [t for t in view if t.is_wav]
    if wavs:
        _say(f"WARNING: {len(wavs)} WAV files. Their tags are unreliable, so crate won't write to them or rely on "
             "them. They are listed in the review report.")
    _say(f"Review: {html}\nPlan:   {csv_path}")
    if args.write:
        stats = apply_plan(view, plans, config, cache, log=_say)
        _say(json.dumps(stats, indent=2))
        _say("Done. In Rekordbox: select the changed tracks, right-click > Reload Tag.")
    else:
        _say(f"Dry run: {s['files_to_change']} files would change. Nothing was written. Re-run with --write to apply.")
    return 0


def cmd_restore(args, config, cache) -> int:
    from .tagio import restore_tags

    paths = [Path(p) for p in args.paths]
    if args.all:
        index = config.path("backups") / "tags" / "index.jsonl"
        paths = sorted({Path(json.loads(l)["path"]) for l in index.read_text().splitlines()}) if index.is_file() else []
    for p in paths:
        src = restore_tags(p, config.path("backups"), args.which)
        _say(f"Restored {p.name} from {src.name}")
    return 0


# --- playlists ------------------------------------------------------------------------------

def make_playlists(config, cache, source=None, tracks=None):
    """Build the playlists-only Rekordbox XML. Returns (path, counts)."""
    from .buckets import Buckets
    from .buylist import rules_from
    from .library import load_library
    from .playlists import build_groups, write_playlists_xml
    from .quality import cached_result
    from .roles import role_list, role_of
    from .tagger import final_origin, results_for

    tracks = tracks if tracks is not None else load_library(config, cache, source=source)
    results = results_for(tracks, cache, config)
    rules = rules_from(config)
    buckets = Buckets(config.settings("buckets"))
    role_ids = {r["id"] for r in role_list(config)}
    info, upgrade_keys = {}, set()
    for t in tracks:
        r = results.get(t.key)
        vibe = cache.get("vibes", t.key)
        if r:
            info[t.key] = {"bucket": r.get("bucket"), "status": r["status"], "unmapped": r.get("unmapped", []),
                           "styles": r.get("genre_tags", []), "year": r.get("bucket_year") or 0,
                           "role": role_of(cache, t.key, r.get("decision"), role_ids),
                           "origin": final_origin(r, vibe).to_dict(), "energy": (vibe or {}).get("energy")}
        elif buckets.is_holiday(t.artist, t.title, t.album):
            info[t.key] = {"bucket": buckets.holiday_bucket, "status": "not_looked_up"}
        a = cached_result(cache, t.path, config.settings("quality")) if t.path else None
        if a and a["grade"] in rules.grades and rules.wants(t) and t.in_rekordbox:
            upgrade_keys.add(t.key)
    groups = build_groups(tracks, info, config, upgrade_keys)
    out = config.path("output") / f"crate-playlists-{_stamp()}.xml"
    root = config.section("playlists").get("root_folder", "crate")
    return out, write_playlists_xml(tracks, groups, out, root)


def cmd_playlists(args, config, cache) -> int:
    out, counts = make_playlists(config, cache, args.source)
    _say(json.dumps(counts, indent=2, ensure_ascii=False))
    _say(f"Playlists XML: {out}\nImport PLAYLISTS ONLY (see README: 'Import the playlists'). "
         "Never import the whole collection from this file.")
    return 0


# --- upgrades -------------------------------------------------------------------------------

def cmd_upgrades(args, config, cache) -> int:
    from .library import load_library
    from .upgrades import mark_seen, match_upgrades, write_checklist

    tracks = load_library(config, cache)
    rows = match_upgrades(tracks, config, cache)
    html, csv_path = write_checklist(rows, config, _stamp())
    mark_seen(rows, cache)
    _say(f"{len(rows)} HQ files, {sum(r['new'] for r in rows)} new. Checklist: {html}\nCSV: {csv_path}")
    return 0


# --- buy list --------------------------------------------------------------------------------

def cmd_buy(args, config, cache) -> int:
    from .buylist import build, default_sources, rules_from, write_outputs
    from .quality import FfmpegMissing
    from .spotify import NotLoggedIn, NotOwnedPlaylist, SpotifyApi, SpotifyError

    rules = rules_from(config, args.played_min, args.rating_min, args.grade)
    sources = args.sources or default_sources(config)
    try:
        result = build(sources, config, cache, rules, SpotifyApi(config), audit=not args.no_audit, log=_say)
    except FfmpegMissing:
        _say(_need_ffmpeg_msg())
        return 3
    except NotOwnedPlaylist as exc:
        _say(str(exc))
        return 4
    except (NotLoggedIn, SpotifyError) as exc:
        _say(str(exc))
        return 5
    html, csv_path = write_outputs(result, config, _stamp())
    _say(json.dumps({"counts": result["counts"], "owned_grades": result["owned_grades"],
                     "notes": result["notes"]}, indent=2))
    _say(f"Buy list: {html}\nCSV:      {csv_path}")
    if args.open:
        import subprocess

        subprocess.run(["open", str(html)], check=False)
    return 0


def cmd_app(args, config, cache) -> int:
    from .app import serve
    from .service import is_up

    cache.close()  # the app opens its own connections
    if is_up(args.port):  # already running (e.g. `crate service install`): just open it
        url = f"http://127.0.0.1:{args.port}/"
        _say(f"OCDJ app is already running at {url}")
        if not args.no_browser:
            import webbrowser

            webbrowser.open(url)
        return 0
    serve(port=args.port, open_browser=not args.no_browser)
    return 0


def cmd_service(args, config, cache) -> int:
    from . import service

    project = Path(config.root)
    if args.action == "install":
        path = service.install(project, args.port)
        for _ in range(30):
            if service.is_up(args.port):
                break
            time.sleep(0.5)
        _say(f"Installed {path}\nThe app now starts at login. Open http://127.0.0.1:{args.port}/ "
             "(in Chrome: menu → Cast, save and share → Install page as app, for a dock icon).")
        if not service.is_up(args.port):
            _say(f"It isn't answering yet; see {service.log_path(project)}")
    elif args.action == "uninstall":
        _say("Removed the background app." if service.uninstall() else "The background app wasn't installed.")
    else:
        _say(json.dumps(service.status(args.port), indent=2))
    return 0


def cmd_spotify_login(args, config, cache) -> int:
    from .spotify import login

    login(config)
    return 0


def cmd_status(args, config, cache) -> int:
    from .vibes import Usage

    u = Usage(cache, config.section("vibes").get("daily_request_cap", 50))
    _say(json.dumps({
        "folders": {k: str(v) for k, v in config.folders().items()},
        "rekordbox_source": config.section("library").get("source"),
        "tracks_tagged": cache.count("tag_state"),
        "tracks_with_vibes": cache.count("vibes"),
        "files_audited": cache.count("audit"),
        "gemini_requests_today": f"{u.used}/{u.cap}",
        "keys_present": {k: bool(__import__("os").environ.get(k)) for k in
                         ("GEMINI_API_KEY", "DISCOGS_TOKEN", "LASTFM_API_KEY", "SPOTIFY_CLIENT_ID", "SPOTIFY_CLIENT_SECRET",
                          "YOUTUBE_API_KEY", "SOUNDCLOUD_CLIENT_ID", "SOUNDCLOUD_CLIENT_SECRET")},
    }, indent=2))
    return 0


def cmd_roles_handoff(args, config, cache) -> int:
    from .library import load_library
    from .roles import export_handoff, import_handoff
    from .tagger import results_for

    if args.action == "import":
        out = import_handoff(config, cache, by=args.by, tested=args.tested)
        _say(f"Saved roles for {out['saved']} song(s). {out['open']} batch(es) still waiting for an answer.")
        for p in out["problems"]:
            _say("  " + p)
        return 1 if out["problems"] else 0
    tracks = load_library(config, cache)
    made = export_handoff(tracks, results_for(tracks, cache, config), config, cache, args.batches, args.size)
    _say(f"Wrote {len(made)} batch(es) to answer:" if made else "Nothing to hand off: every measured song has a role or is already handed off.")
    for p in made:
        _say(f"  {p}")
    return 0


def cmd_languages(args, config, cache) -> int:
    from .language import run
    from .library import load_library
    from .tagger import results_for

    tracks = load_library(config, cache)
    out = run(tracks, results_for(tracks, cache, config), config, cache, say=lambda text: print(text, flush=True),
              on_step=lambda d, t: print(f"  {d:,} of {t:,}", flush=True) if d % 200 == 0 or d == t else None)
    print(f"{out['lyrics']:,} from lyrics, {out['heard']:,} listened to, {out['ai']:,} from Gemini. {out['note']}")
    return 0


def cmd_discover(args, config, cache) -> int:
    from .buckets import Buckets
    from .discover import Owned, run, state
    from .library import load_library
    from .tagger import results_for

    names = Buckets(config.settings("buckets")).names
    if wrong := [b for b in args.bins or [] if b not in names]:
        _say(f"No bin called {wrong[0]!r}. Yours are: {', '.join(names)}.")
        return 1
    tracks = load_library(config, cache)
    results = results_for(tracks, cache, config)
    if not args.list:
        out = run(tracks, results, config, cache, args.bins, say=_say)
        for s in out["sources"].values():
            if s["error"]:
                _say(f"  {s['error']}")
    now = state(Owned(tracks, results), config, cache)
    for name in dict.fromkeys(i["bin"] for i in now["items"]):
        if args.bins and name not in args.bins:
            continue
        _say(f"\n{name}")
        for i in [i for i in now["items"] if i["bin"] == name][: args.top]:
            _say(f"  {i['artist']} - {i['title']}{'  [new]' if i['new'] else ''}\n      {i['ev'][0]['why']}")
    _say(f"\n{len(now['items'])} suggestions, {len(now['wants'])} on your want list. Listen and choose in the app: Find new music.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="crate", description="Organize, quality-check and grow a DJ library.")
    sub = p.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("audit", help="Spectral quality audit of both folders")
    a.add_argument("--sample", type=int, help="Only check a random sample of N files")
    a.add_argument("--seed", type=int, default=1, help="Random seed for --sample")
    a.add_argument("--folder", choices=["both", "main", "hd"], default="both")
    a.set_defaults(fn=cmd_audit)

    t = sub.add_parser("tag", help="Look up metadata, buckets, origin/language; plan or write tags")
    t.add_argument("--limit", type=int, help="Only look up N new/changed tracks this run (samples, overnight chunks)")
    t.add_argument("--vibes", action="store_true", help="Add Gemini vibes + energy (daily cap applies)")
    t.add_argument("--vibes-limit", type=int, help="Send at most N tracks to Gemini this run")
    t.add_argument("--write", action="store_true", help="Write tags into the audio files (after backing them up)")
    t.add_argument("--overwrite", help="Replace your own values for these fields: genre,label,year,rating,isrc or 'all' "
                        "(default: [tagging] overwrite in config; '' for none)")
    t.add_argument("--source", choices=["xml", "db"], help="Rekordbox source (default from config.toml)")
    t.add_argument("--rekordbox-only", action="store_true", help="Skip folder files not in Rekordbox")
    t.set_defaults(fn=cmd_tag)

    r = sub.add_parser("restore-tags", help="Put back the tags backed up before a --write")
    r.add_argument("paths", nargs="*")
    r.add_argument("--all", action="store_true", help="Every file that has a backup")
    r.add_argument("--which", choices=["original", "latest"], default="original")
    r.set_defaults(fn=cmd_restore)

    pl = sub.add_parser("playlists", help="Write a playlists-only Rekordbox XML")
    pl.add_argument("--source", choices=["xml", "db"])
    pl.set_defaults(fn=cmd_playlists)

    u = sub.add_parser("upgrades", help="Swap checklist for new files in the HD folder")
    u.set_defaults(fn=cmd_upgrades)

    b = sub.add_parser("buy-list", help="Build a buy list from Rekordbox, rules, Spotify or CSV")
    b.add_argument("--from", dest="sources", action="append",
                   help='rekordbox:"Playlist", rules, wants, spotify:<url>, csv:<file> (repeatable)')
    b.add_argument("--played-min", type=int)
    b.add_argument("--rating-min", type=int)
    b.add_argument("--grade", help='e.g. "Likely transcode,Suspect,Low bitrate"')
    b.add_argument("--no-audit", action="store_true", help="Use cached grades only")
    b.add_argument("--open", action="store_true", help="Open the HTML buy list when done")
    b.set_defaults(fn=cmd_buy)

    la = sub.add_parser("languages", help="Find what language each song is in, from lyrics, listening and Gemini")
    la.set_defaults(fn=cmd_languages)

    dc = sub.add_parser("discover", help="Suggest songs you don't have, from Deezer, Spotify, Discogs, YouTube sets and SoundCloud")
    dc.add_argument("--bin", dest="bins", action="append", help='Only for this bin, e.g. "House / Dance" (repeatable)')
    dc.add_argument("--top", type=int, default=10, help="How many to print per bin")
    dc.add_argument("--list", action="store_true", help="Show the last suggestions without asking the sources again")
    dc.set_defaults(fn=cmd_discover)

    ap = sub.add_parser("app", help="Open the review app in your browser (local only)")
    ap.add_argument("--port", type=int, default=8770)
    ap.add_argument("--no-browser", action="store_true", help="Don't open a browser window")
    ap.set_defaults(fn=cmd_app)

    sv = sub.add_parser("service", help="Keep the review app running in the background (starts at login)")
    sv.add_argument("action", choices=["install", "uninstall", "status"])
    sv.add_argument("--port", type=int, default=8770)
    sv.set_defaults(fn=cmd_service)

    s = sub.add_parser("spotify-login", help="Log in to Spotify once (opens your browser)")
    s.set_defaults(fn=cmd_spotify_login)

    rh = sub.add_parser("roles-handoff", help="Let a coding agent choose set roles when Gemini's daily cap is used up")
    rh.add_argument("action", choices=["export", "import"])
    rh.add_argument("--batches", type=int, default=1, help="export: how many batches to write")
    rh.add_argument("--size", type=int, default=40, help="export: songs per batch")
    rh.add_argument("--by", default="agent", help="import: who answered, saved with each role")
    rh.add_argument("--tested", action="store_true",
                    help="import: this model scored 90%%+ on evals/run_roles_eval.py, so trust close calls on songs it knows")
    rh.set_defaults(fn=cmd_roles_handoff)

    st = sub.add_parser("status", help="What is cached, today's Gemini usage, which keys are set (not their values)")
    st.set_defaults(fn=cmd_status)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    config = load_config()
    cache = open_cache(config)
    try:
        return args.fn(args, config, cache) or 0
    except KeyboardInterrupt:
        _say("\nStopped. Progress is saved; run the same command again to continue.")
        return 130
    finally:
        cache.close()


if __name__ == "__main__":
    sys.exit(main())
