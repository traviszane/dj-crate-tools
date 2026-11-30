"""Local MCP server (stdio) with read-only tools over your library. Run: make mcp

Tools never write tags, playlists or files, never start a Spotify login and never run the
(slow) spectral audit: they use what `crate tag` and `crate audit` have already cached."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from .cache import open_cache
from .config import load_config
from .library import load_library
from .quality import GOOD_GRADES, GRADES, cached_result

mcp = MCPServer("crate")
READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)


def _context():
    config = load_config()
    cache = open_cache(config)
    return config, cache, load_library(config, cache)


@mcp.tool(annotations=READ_ONLY)
def search_my_library(query: str, limit: int = 25) -> dict:
    """Find tracks in my DJ library (Rekordbox plus both music folders) by artist, title,
    genre bucket, hashtag/vibe, quality grade, country of origin or vocal language.
    Examples: "japanese house", "spanish peak-time", "kerri chandler", "lossless techno",
    "mexico", "transcode". Returns matching tracks with bucket, tags, grade, origin and path."""
    from .search import records, search

    config, cache, tracks = _context()
    try:
        return search(records(tracks, cache, config.settings("quality"), config), query, limit)
    finally:
        cache.close()


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True))
def build_buy_list(source: str = "", rules: dict | None = None) -> dict:
    """Build a buy list: tracks to buy (missing) or re-buy in better quality (upgrade), each
    with search links for Bandcamp, Beatport, Traxsource, Volumo and Qobuz.
    source: 'rekordbox:"Playlist Name"', 'rules', 'spotify:<playlist url>' (a playlist I own;
    needs a prior `crate spotify-login`) or 'csv:<path>'. Several sources can be joined with
    '|'. Empty = my defaults from buylist.toml.
    rules (optional): {"played_min": 5, "rating_min": 4, "grades": "Likely transcode,Suspect,Low bitrate"}.
    Uses cached quality grades only (run `crate audit` for full grades); writes nothing."""
    from .buylist import build, buy_items, default_sources, rules_from
    from .spotify import SpotifyApi

    config, cache, tracks = _context()
    try:
        r = rules or {}
        rl = rules_from(config, r.get("played_min"), r.get("rating_min"), r.get("grades"), r.get("combine"))
        sources = [s.strip() for s in source.split("|") if s.strip()] or default_sources(config)
        result = build(sources, config, cache, rl, SpotifyApi(config), tracks, audit=False, log=lambda *_: None)
        return {"counts": result["counts"], "owned_grades": result["owned_grades"], "notes": result["notes"],
                "buy_list": buy_items(result)}
    finally:
        cache.close()


@mcp.tool(annotations=READ_ONLY)
def quality_report(top: int = 25) -> dict:
    """Quality grades of my audited files (counts per grade), plus the top upgrade candidates:
    the most played / highest rated Rekordbox tracks whose copy is below True 320."""
    config, cache, tracks = _context()
    try:
        counts = {g: 0 for g in GRADES}
        audited = 0
        candidates = []
        for t in tracks:
            r = cached_result(cache, t.path, config.settings("quality")) if t.path else None
            if not r:
                continue
            audited += 1
            counts[r["grade"]] = counts.get(r["grade"], 0) + 1
            if r["grade"] not in GOOD_GRADES and (t.play_count or t.rating):
                candidates.append({"artist": t.artist, "title": t.title, "grade": r["grade"],
                                   "cutoff_khz": r.get("cutoff_khz"), "play_count": t.play_count,
                                   "rating": t.rating, "path": t.path})
        candidates.sort(key=lambda c: (-c["play_count"], -c["rating"]))
        return {"files": len([t for t in tracks if t.path]), "audited": audited,
                "counts": {k: v for k, v in counts.items() if v}, "top_upgrade_candidates": candidates[:top]}
    finally:
        cache.close()


def main() -> None:
    mcp.run()  # stdio transport


if __name__ == "__main__":
    main()
