"""Score the track matcher against labeled pairs.

Each line of examples.jsonl:
  {"a": {"artist": "...", "title": "...", "mix": "", "isrc": ""}, "b": {...}, "expected": "match" | "maybe" | "different"}
"match" = same recording (score >= match_threshold), "maybe" = review band, "different" = below it.

Run: make eval   or   python evals/run_eval.py [examples.jsonl] [--min-score 0.9]
Add a line whenever you find a pair the matcher gets wrong, then tune src/crate/matching.py.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from crate.config import load_config
from crate.matching import parse, score


def label(value: float, hi: float, lo: float) -> str:
    return "match" if value >= hi else "maybe" if value >= lo else "different"


def run(path: Path, hi: float = 0.85, lo: float = 0.60) -> dict:
    results = []
    for n, line in enumerate(path.read_text().splitlines(), 1):
        if not line.strip():
            continue
        ex = json.loads(line)
        s = score(parse(**ex["a"]), parse(**ex["b"]))
        got = label(s, hi, lo)
        results.append({"line": n, "passed": got == ex["expected"], "expected": ex["expected"], "got": got, "score": s})
    passed = sum(r["passed"] for r in results)
    return {"passed": passed, "total": len(results), "score": passed / len(results) if results else 0.0, "results": results}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("examples", nargs="?", type=Path)
    parser.add_argument("--min-score", type=float, default=0.0)
    args = parser.parse_args(argv)
    config = load_config()
    m = config.section("matching")
    path = args.examples or config.path("evals")
    report = run(path, float(m.get("match_threshold", 0.85)), float(m.get("review_threshold", 0.6)))
    for r in report["results"]:
        mark = "PASS" if r["passed"] else "FAIL"
        print(f"{mark} line {r['line']}: expected {r['expected']}, got {r['got']} ({r['score']:.2f})")
    print(f"\nScore: {report['passed']}/{report['total']} = {report['score']:.0%}")
    return 0 if report["score"] >= args.min_score else 1


if __name__ == "__main__":
    sys.exit(main())
