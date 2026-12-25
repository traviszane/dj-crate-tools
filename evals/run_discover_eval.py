"""Does Find new music suggest songs the owner really likes? Hides a fifth of the library's artists,
asks for suggestions from the rest, and counts how many suggestions are by hidden artists: music the
owner chose, that the tool wasn't told about. The same count for current hits is the baseline.

    .venv/bin/python evals/run_discover_eval.py [--seed 1]

Uses real requests to the sources (answers are cached for a few days). Saves nothing to the library."""

from __future__ import annotations

import argparse
import random
import time

from crate import discover as dc
from crate.cache import open_cache
from crate.config import load_config
from crate.http import Http
from crate.library import load_library
from crate.tagger import results_for

GENRES = [0, 113, 106, 116, 132, 165, 152, 85, 197]  # Deezer charts: all, dance, electro, rap, pop, r&b, rock, alternative, latin


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=1)
    args = ap.parse_args()
    config = load_config()
    cache = open_cache(config)
    tracks = load_library(config, cache)
    results = results_for(tracks, cache, config)
    everyone = sorted({n for t in tracks for n in dc.names_in(t.artist)[-1:]})
    hidden = set(random.Random(args.seed).sample(everyone, len(everyone) // 5))
    is_hidden = lambda artist: any(n in hidden for n in dc.names_in(artist))  # noqa: E731
    shown = [t for t in tracks if not is_hidden(t.artist)]
    secret = dc.library_matcher([t for t in tracks if is_hidden(t.artist)], results)
    t0 = time.time()
    out = dc.run(shown, results, config, cache, save=False, seed=args.seed)

    def rate(name: str, songs: list[tuple[str, str]]) -> None:
        n = max(len(songs), 1)
        a = sum(is_hidden(x) for x, _ in songs)
        s = sum(dc.owned(secret, dc.parse(x, y)) for x, y in songs)
        print(f"{name:28} {len(songs):4} songs   by a hidden artist {a:3} ({a / n:5.1%})   exact hidden song {s:3} ({s / n:5.1%})")

    print(f"Hid {len(hidden)} artists, {len(tracks) - len(shown)} songs. {time.time() - t0:.0f} s, {out['requests']} requests.")
    items = sorted(out["items"], key=lambda i: -i["score"])
    new_to_it = [i for i in items if dc.KINDS[i["ev"][0]["kind"]] != "Artists you have"]
    rate("All suggestions", [(i["artist"], i["title"]) for i in items])
    rate("Not by an artist it was shown", [(i["artist"], i["title"]) for i in new_to_it])
    for kind in sorted(set(dc.KINDS.values())):
        rate("  " + kind, [(i["artist"], i["title"]) for i in items if dc.KINDS[i["ev"][0]["kind"]] == kind])
    http, hits = Http(config, cache), []
    for g in GENRES:
        r = http.get_json(f"https://api.deezer.com/chart/{g}/tracks", {"limit": 50}, cache_ns=dc.src.CACHE_NS)
        hits += [(t["artist"]["name"], t["title"]) for t in r.get("data") or []]
    rate("Baseline: current hits", list(dict.fromkeys(hits)))


if __name__ == "__main__":
    main()
