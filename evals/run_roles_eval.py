"""Score the set-role AI on well-known songs from your own library (needs their files and Gemini).

The song lists are library data, so they live in private/evals/ (never committed).
Each line of roles.jsonl: {"artist": "...", "title": "...", "accept": ["peak", "booster"]}. `accept`
lists every main role an experienced DJ could defend. Songs you don't own are left out. Your own
corrections are not shown to the model here, so the score is for songs it has no help with.

Run: .venv/bin/python evals/run_roles_eval.py [--times 2] [--no-sound]
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from collections import Counter

from crate.cache import open_cache
from crate.config import load_config
from crate.library import load_library
from crate.matching import fold
from crate.roles import classify, intensity_ranks, payload, shapes
from crate.tagger import results_for
from crate.vibes import Usage


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--times", type=int, default=1, help="ask more than once, to see if answers hold")
    ap.add_argument("--holdout", action="store_true", help="songs kept aside: never tune the prompt on these")
    ap.add_argument("--write-prompt", help="write the whole set as one prompt file for an agent to answer, then stop")
    ap.add_argument("--answers", nargs="+", help="score an agent's answer files (from --write-prompt), one per independent pass, instead of asking Gemini")
    ap.add_argument("--no-sound", action="store_true", help="leave out the measurements, to compare")
    args = ap.parse_args()
    config = load_config()
    cache = open_cache(config)
    gold = [json.loads(x) for x in (config.root / "private" / "evals" / ("roles_holdout.jsonl" if args.holdout else "roles.jsonl")).read_text().splitlines() if x.strip()]
    library = load_library(config, cache)
    picked = []
    for g in gold:
        hits = [t for t in library if fold(g["artist"]) in fold(t.artist) and fold(t.title).startswith(fold(g["title"]))]
        if hits:
            picked.append((g, min(hits, key=lambda t: len(t.title))))
    results = results_for(library, cache, config)
    others = [t for t in library if t.key in results][::8]  # peers to rank against
    measured = shapes(others, cache, measure_missing=False) | shapes([t for _, t in picked], cache)
    bins = {k: results.get(k, {}).get("bucket", "") for k in measured}
    ranks = intensity_ranks(measured, bins)
    size = int(config.section("roles").get("batch_size", 40))
    usage = Usage(cache, config.section("vibes").get("daily_request_cap", 50))
    runs = []
    items = [payload(i, t, results.get(t.key, {}), {} if args.no_sound else measured.get(t.key, {}), ranks.get(t.key, {}))
             for i, (_, t) in enumerate(picked)]
    if args.write_prompt:
        from crate.ai import _fill, _read
        from crate.roles import prompt_inputs

        text = _fill(_read(config.path("prompts") / "roles.md"), prompt_inputs(items, [], config))
        Path(args.write_prompt).write_text(text + "\n\nJSON schema:\n" + _read(config.path("schemas") / "roles.json"))
        print(f"Wrote {len(items)} songs to {args.write_prompt}")
        return 0
    if args.answers:
        from crate.roles import decide_role, read_scores, role_list

        order = [r["id"] for r in role_list(config)]
        passes = [read_scores(json.loads(Path(f).read_text()), items, order) for f in args.answers]
        runs.append({picked[int(b["id"])][1].key: decide_role(got, order) for b in items
                     if (got := [p[b["id"]] for p in passes if b["id"] in p])})
        args.times = 0
    for _ in range(args.times):
        got = {}
        for s in range(0, len(picked), size):
            part = picked[s:s + size]
            items = [payload(i, t, results.get(t.key, {}), {} if args.no_sound else measured.get(t.key, {}), ranks.get(t.key, {}))
                     for i, (_, t) in enumerate(part)]
            began = time.time()
            ans = classify(items, [], config, usage.take)
            print(f"  batch of {len(part)}: {time.time() - began:.0f}s, {len(ans)} answered", flush=True)
            got |= {part[int(i)][1].key: a for i, a in ans.items()}
        runs.append(got)
    got, right, conf = runs[0], 0, Counter()
    for g, t in picked:
        a = got.get(t.key)
        ok = bool(a) and a["role"] in g["accept"]
        right += ok
        if a:
            conf[a["confidence"], ok] += 1
        if not ok:
            print(f"MISS {t.artist[:24]} - {t.title[:34]}: wanted {'/'.join(g['accept'])}, got {a and (a['role'], a['also'], a['confidence'], a['reason'])}")
    print(f"\nRight: {right}/{len(picked)} = {right / len(picked):.0%}   picked: {dict(Counter(a['role'] for a in got.values()))}")
    print("By confidence:", {c: f"{conf[c, True]}/{conf[c, True] + conf[c, False]}" for c in ("high", "medium", "low")})
    base = Counter(r for g, _ in picked for r in g["accept"]).most_common(1)[0]
    print(f"Always answering {base[0]!r} would get {base[1] / len(picked):.0%}.")
    if len(runs) > 1:
        same = sum(runs[0].get(k, {}).get("role") == runs[1].get(k, {}).get("role") for k in runs[0])
        print(f"Same answer when asked again: {same}/{len(runs[0])} = {same / len(runs[0]):.0%}")
    print(f"Requests left today: {usage.left}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
