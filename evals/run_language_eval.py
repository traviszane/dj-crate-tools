"""How often listening is right about a song's language, on songs of yours whose lyrics or MusicBrainz entry settle it.

    .venv/bin/python evals/run_language_eval.py --songs 20 --seed 1

Prints counts and the misses. Nothing is sent anywhere. About 2 seconds a song, 3 x --songs in all."""

import argparse
import random
from collections import Counter

from crate.cache import open_cache
from crate.config import load_config
from crate.library import load_library
from crate.language import settled
from crate.listen import NS, listen_all, verdict
from crate.tagger import results_for
from crate.tongue import NS as TOLD
from crate.tongue import tell_all

p = argparse.ArgumentParser()
p.add_argument("--songs", type=int, default=20, help="per group: English, other languages, no words")
p.add_argument("--seed", type=int, default=1)
args = p.parse_args()

config = load_config()
cache = open_cache(config)
tracks = load_library(config, cache)
results = results_for(tracks, cache, config)
groups: dict[str, list] = {"eng": [], "other": [], "zxx": []}
for t in tracks:
    o = (results.get(t.key) or {}).get("origin") or {}
    lang, source = o.get("language"), o.get("language_from")
    if lang and source in ("musicbrainz", "title") or lang not in ("", "zxx", None) and source == "lyrics":
        groups[lang if lang in ("eng", "zxx") else "other"].append(t)
rng = random.Random(args.seed)
picked = [(g, t) for g, ts in groups.items() for t in rng.sample(ts, min(args.songs, len(ts)))]
listen_all([t for _, t in picked], config, cache, on_step=lambda d, n: print(f"  {d} of {n}", flush=True) if d % 10 == 0 or d == n else None)
RIGHT = {"eng": {"eng"}, "other": {"other"}, "zxx": {"none", "bits"}}
table: Counter = Counter()
for group, t in picked:
    heard = cache.get(NS, t.key) or {}
    v = verdict(heard)
    table[group, "right" if v in RIGHT[group] else "not sure" if v in ("", "unclear", "bits", "other") else "wrong"] += 1
    if v not in RIGHT[group]:
        print(f"{group}, heard {v or 'nothing'}: {t.artist} - {t.title}")
for group in groups:
    print(f"{group:6}", {k: table[group, k] for k in ("right", "not sure", "wrong")})

sung = [(results[t.key]["origin"]["language"], t) for g, t in picked if g != "zxx" and verdict(cache.get(NS, t.key) or {}) in ("other", "unclear", "bits")]
if note := tell_all([t for _, t in sung], config, cache)["note"]:
    print(note)
else:
    named: Counter = Counter()
    for true, t in sung:
        got = settled(cache.get(NS, t.key), cache.get(TOLD, t.key) or {}, "", results[t.key]["origin"].get("country", ""))
        named["right" if got == true else "not sure" if not got else "wrong"] += 1
        if got != true:
            print(f"{true}, named {got or 'nothing'}: {t.artist} - {t.title}")
    print("Whisper on singing that isn't plain English:", dict(named))
