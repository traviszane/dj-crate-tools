"""Set roles: opener, booster, maintainer, reset, peak, pivot (defined in roles.toml).

1. Measure the whole song locally: its energy curve, drops, how long until it is at full level,
   tempo, loudness and rhythm. Audio never leaves this computer.
2. Rank its intensity against songs in the same bin, since a peak R&B track is not as loud as a
   peak techno track.
3. Gemini picks the role from those facts plus what it knows about the song and how crowds know it.

Each track is sent once; your own choice in the app always wins, and your corrections are shown to
the model as examples. The daily request cap in config.toml applies."""

from __future__ import annotations

import json
import time
from bisect import bisect_left, bisect_right
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from .ai import ask
from .suggest import RATE, measure
from .vibes import CapReached, Usage, queue_order

SHAPE_VERSION = 1
MAX_SECONDS = 720.0
MIN_PEERS = 30  # fewer measured songs than this in a bin: rank against the whole library
RANKED = ("loudness_db", "hits_per_second", "brightness_hz", "beat_strength")


# --- the shape of a song ----------------------------------------------------------------------

def shape_of_audio(x: np.ndarray, sr: int) -> dict:
    """Energy over the whole song plus the measurements of its middle 30 seconds."""
    if len(x) < sr * 20:
        return {}
    mid = len(x) // 2
    out = measure(x[max(mid - 15 * sr, 0):mid + 15 * sr], sr)
    if not out:
        return {}
    step = sr  # one-second blocks
    n = len(x) // step
    blocks = x[:n * step].reshape(n, step)
    db = 10 * np.log10((blocks**2).mean(axis=1) + 1e-9)
    full = float(np.percentile(db, 90))
    level = np.clip(1 + (db - full) / 24, 0, 1)  # 1 = as loud as the song gets, 0 = 24 dB below
    spec = np.abs(np.fft.rfft(blocks, axis=1)) ** 2
    bass = np.sqrt(spec[:, 20:150].sum(axis=1))  # 1 Hz per bin
    high = float(np.percentile(bass, 80)) or 1.0
    quiet = bass < 0.35 * high
    drops, run = 0, 0
    for q, b in zip(quiet, bass, strict=True):
        if q:
            run += 1
        elif b > 0.7 * high:
            drops += run >= 6  # the bass comes back after 6+ seconds without it
            run = 0
    third = max(n // 3, 1)
    loud = np.flatnonzero(level > 0.75)
    return out | {
        "loudness_db": round(full, 1),
        "seconds": n,
        "energy_curve": "".join(str(int(round(9 * float(part.mean())))) for part in np.array_split(level, 12)),
        "full_level_after_s": int(loud[0]) if len(loud) else n,
        "drops": int(drops),
        "rise": round(float(level[-third:].mean() - level[:third].mean()), 2),
        "steadiness": round(float(1 - min(level[5:-5].std() * 3, 1)), 2) if n > 20 else 0.0,
    }


def _stamp(path: Path) -> str:
    return f"{SHAPE_VERSION}:{path.stat().st_size}"


def still_good(hit: dict | None, version: int) -> bool:
    """Measured by this version of the code. The file size is only noted: writing tags changes it, and
    the song at one path stays the same song."""
    return bool(hit) and str(hit.get("stamp", "")).split(":")[0] == str(version)


def _measure_file(path: Path) -> dict:
    from .quality import decode

    try:
        return shape_of_audio(*decode(path, 0.0, MAX_SECONDS, RATE))
    except Exception:  # noqa: BLE001 - unreadable file or no ffmpeg: no shape
        return {}


def shapes(tracks, cache, on_step=lambda d, t: None, should_stop=lambda: False, workers: int = 4,
           measure_missing: bool = True) -> dict[str, dict]:
    """{track key: shape}. Measured once per file and cached."""
    out, todo = {}, []
    for t in tracks:
        p = Path(t.path) if t.path else None
        if p is None or not p.is_file():
            continue
        hit = cache.get("shape", str(p))
        if still_good(hit, SHAPE_VERSION):
            out[t.key] = hit["shape"]
        else:
            todo.append((t.key, p))
    if not measure_missing:
        return out
    with ThreadPoolExecutor(workers) as pool:
        for start in range(0, len(todo), workers * 4):
            if should_stop():
                break
            part = todo[start:start + workers * 4]
            for (key, p), shape in zip(part, pool.map(lambda kp: _measure_file(kp[1]), part), strict=True):
                if shape:
                    cache.set("shape", str(p), {"stamp": _stamp(p), "shape": shape})
                    out[key] = shape
            on_step(min(start + len(part), len(todo)), len(todo))
    return out


def intensity_ranks(all_shapes: dict[str, dict], bins: dict[str, str]) -> dict[str, dict]:
    """How intense each song sounds, 0-100, against its own bin and against the whole library."""
    def ranker(keys):
        cols = {f: sorted(all_shapes[k][f] for k in keys) for f in RANKED}

        def rank(shape: dict) -> int:
            part = [(bisect_left(c, shape[f]) + bisect_right(c, shape[f])) / 2 / len(c) for f, c in cols.items()]
            return round(100 * sum(part) / len(part))
        return rank

    if not all_shapes:
        return {}
    everyone = ranker(list(all_shapes))
    groups: dict[str, list[str]] = {}
    for k in all_shapes:
        groups.setdefault(bins.get(k, ""), []).append(k)
    by_bin = {b: ranker(ks) for b, ks in groups.items() if b and len(ks) >= MIN_PEERS}
    out = {}
    for k, s in all_shapes.items():
        out[k] = {"in_library": everyone(s)}
        if bins.get(k, "") in by_bin:
            out[k]["in_its_bin"] = by_bin[bins[k]](s)
    return out


# --- asking ------------------------------------------------------------------------------------

def role_list(config) -> list[dict]:
    return config.settings("roles").get("role", [])


def payload(i: int, t, result: dict, shape: dict, rank: dict) -> dict:
    p = {"id": str(i), "artist": t.artist, "title": t.title, "mix": t.mix or None,
         "bin": result.get("bucket") or None, "styles": [s.lstrip("#") for s in result.get("genre_tags", [])[:5]],
         "year": result.get("bucket_year") or t.year or None}
    if shape:
        p["sound"] = {k: v for k, v in shape.items() if k != "bass_share"}
        if t.bpm:
            p["sound"]["bpm"] = round(t.bpm)  # Rekordbox's own analysis is better than ours
        p["intensity"] = rank
    return {k: v for k, v in p.items() if v not in (None, [], {})}


def corrections(tracks, cache, limit: int = 20) -> list[dict]:
    """Roles the owner set by hand, as examples of their taste."""
    out = [{"artist": t.artist, "title": t.title, "role": d["role"]} for t in tracks
           if (d := cache.get("decisions", t.key)) and d.get("role")]
    return out[-limit:]


def score_once(batch: list[dict], examples: list[dict], config, on_attempt=None) -> dict[str, dict]:
    """One request: every role scored 0-10 for every track. {id: {"scores": {...}, "known", "reason"}}"""
    roles = role_list(config)
    ids = [r["id"] for r in roles]
    reply = ask("roles", prompt_inputs(batch, examples, config), "roles", on_attempt=on_attempt)
    return read_scores(reply, batch, ids)


def prompt_inputs(batch: list[dict], examples: list[dict], config) -> dict:
    roles = role_list(config)
    return {"roles": json.dumps([{k: r[k] for k in ("id", "about")} for r in roles], ensure_ascii=False),
            "examples": json.dumps(examples, ensure_ascii=False) if examples else "(none yet)",
            "tracks": json.dumps(batch, ensure_ascii=False)}


def read_scores(reply: dict, batch: list[dict], ids: list[str]) -> dict[str, dict]:
    wanted = {b["id"] for b in batch}
    out = {}
    for x in reply["tracks"]:
        scores = {s["role"]: s["score"] for s in x["scores"] if s["role"] in ids}
        if x["id"] in wanted and len(scores) == len(ids):
            out[x["id"]] = {"scores": scores, "known": x["known"], "reason": x["reason"]}
    return out


def decide_role(answers: list[dict], order: list[str]) -> dict:
    """Combine the passes: the best average score wins. Confidence comes from how clear the win is
    and whether the passes agree, not from what the model claims."""
    mean = {r: sum(a["scores"][r] for a in answers) / len(answers) for r in order}
    ranked = sorted(order, key=lambda r: -mean[r])
    top, gap = ranked[0], mean[ranked[0]] - mean[ranked[1]]
    agree = all(max(order, key=lambda r: a["scores"][r]) == top for a in answers)
    confidence = "high" if agree and gap >= 2 else "medium" if agree or gap >= 1 else "low"
    also = [r for r in ranked[1:] if mean[r] >= 6 and mean[top] - mean[r] <= 2.5][:2]
    reason = max(answers, key=lambda a: a["scores"][top])["reason"]
    return {"role": top, "also": also, "confidence": confidence, "reason": reason}


def classify(batch: list[dict], examples: list[dict], config, on_attempt=None) -> dict[str, dict]:
    """Two independent passes over the batch, the second in reverse order, combined per track."""
    order = [r["id"] for r in role_list(config)]
    passes = [score_once(b, examples, config, on_attempt) for b in (batch, batch[::-1])]
    return {b["id"]: decide_role(got, order) for b in batch if (got := [p[b["id"]] for p in passes if b["id"] in p])}


def run_roles(tracks, results: dict, config, cache, limit: int | None = None, on_step=lambda d, t: None,
              should_stop=lambda: False, say=lambda text: None) -> dict:
    """Give queued tracks a role. Only songs with a looked-up genre and a measured sound are sent."""
    if config.provider == "fake":
        raise RuntimeError('Set roles need Gemini. Put provider = "gemini" under [ai] in private/local.toml.')
    cfg = config.section("roles")
    size = int(cfg.get("batch_size", 40))
    usage = Usage(cache, config.section("vibes").get("daily_request_cap", 50))
    queue = [t for t in queue_order(tracks) if t.key in results and not results[t.key].get("skip")
             and not cache.has("roles", t.key)]
    waiting = sum(1 for t in tracks if t.key not in results)
    if limit is not None:
        queue = queue[:limit]
    say("Measuring how each song sounds from start to finish...")
    measured = shapes([t for t in tracks if t.key in results], cache, on_step, should_stop)
    ranks = intensity_ranks(measured, {k: results[k].get("bucket", "") for k in measured})
    queue = [t for t in queue if t.key in measured]
    examples = corrections(tracks, cache)
    say("Choosing a role for each song...")
    done, note = 0, ""
    for start in range(0, len(queue), size):
        if should_stop():
            break
        if usage.left < 2 + int(config.section("sets").get("keep_requests", 0)):  # a batch takes two requests: never spend one on half an answer
            note = f"Today's AI limit is used up. {len(queue) - start} songs are left: run it again tomorrow."
            break
        batch = queue[start:start + size]
        items = [payload(i, t, results[t.key], measured[t.key], ranks[t.key]) for i, t in enumerate(batch)]
        try:
            answers = classify(items, examples, config, usage.take)
        except CapReached:
            note = f"Today's AI limit is used up. {len(queue) - start} songs are left: run it again tomorrow."
            break
        for i, t in enumerate(batch):
            if str(i) in answers:
                cache.set("roles", t.key, answers[str(i)])
                done += 1
        on_step(min(start + size, len(queue)), len(queue))
    return {"tracks": done, "note": note, "waiting_for_lookup": waiting}


def role_of(cache, key: str, decision: dict | None, ids: set[str]) -> dict:
    """The role to use: yours if you set one ("none" removes it), else the suggested one."""
    mine = (decision or {}).get("role")
    if mine:
        return {} if mine == "none" else {"role": mine, "also": [], "confidence": "you", "reason": ""} if mine in ids else {}
    r = cache.get("roles", key) or {}
    return r if r.get("role") in ids else {}


# --- handing batches to a coding agent -----------------------------------------------------------
# When Gemini's daily cap runs out, a coding agent (Claude Code, Codex, ...) working in this folder can
# answer batches instead: `crate roles-handoff export` writes each batch as a ready prompt, the agent
# writes the JSON answer next to it, `crate roles-handoff import` checks it and saves the roles.
# Batches come from the END of the queue, so a Gemini run going at the same time never overlaps.

def _handoff_dir(config) -> Path:
    return config.root / "private" / "handoff" / "roles"


def export_handoff(tracks, results: dict, config, cache, batches: int = 1, size: int = 40) -> list[Path]:
    from .ai import _fill, _read

    folder = _handoff_dir(config)
    folder.mkdir(parents=True, exist_ok=True)
    taken = {k for f in folder.glob("*.request.json") for k in json.loads(f.read_text())["keys"]}
    known = [t for t in tracks if t.key in results and not results[t.key].get("skip")]
    measured = shapes(known, cache, measure_missing=False)
    ranks = intensity_ranks(measured, {k: results[k].get("bucket", "") for k in measured})
    queue = [t for t in reversed(queue_order(known)) if t.key in measured and t.key not in taken
             and not cache.has("roles", t.key)]
    examples = corrections(tracks, cache)
    template = _read(config.path("prompts") / "roles.md")
    schema = _read(config.path("schemas") / "roles.json")
    made = []
    for n in range(batches):
        batch = queue[n * size:(n + 1) * size]
        if not batch:
            break
        items = [payload(i, t, results[t.key], measured[t.key], ranks[t.key]) for i, t in enumerate(batch)]
        name = f"{int(time.time())}-{n:02d}"
        (folder / f"{name}.prompt.md").write_text(
            _fill(template, prompt_inputs(items, examples, config))
            + f"\n\nWrite your JSON answer, matching this schema, to {name}.answer.json in this folder:\n{schema}")
        (folder / f"{name}.request.json").write_text(json.dumps({"keys": [t.key for t in batch], "items": items}))
        made.append(folder / f"{name}.prompt.md")
    return made


def import_handoff(config, cache, by: str = "agent", tested: bool = False) -> dict:
    """Save every answered batch. Only clear wins on songs the agent knows count; the rest go
    under "Not sure yet". `tested` (the model scored 90%+ on evals/run_roles_eval.py) also trusts its
    close calls on songs it knows. Answers are checked against the schema and the batch's own ids;
    each batch file is removed once it is saved."""
    import jsonschema

    folder = _handoff_dir(config)
    order = [r["id"] for r in role_list(config)]
    schema = json.loads((config.path("schemas") / "roles.json").read_text())
    saved, problems = 0, []
    for answer in sorted(folder.glob("*.answer.json")):
        name = answer.name.removesuffix(".answer.json")
        request = folder / f"{name}.request.json"
        try:
            req = json.loads(request.read_text())
            reply = json.loads(answer.read_text())
            jsonschema.validate(reply, schema)
        except (OSError, ValueError, jsonschema.ValidationError) as e:
            problems.append(f"{answer.name}: {str(e).splitlines()[0]}")
            continue
        got = read_scores(reply, req["items"], order)
        for item in req["items"]:
            if item["id"] in got:
                role = decide_role([got[item["id"]]], order) | {"by": by}
                # With names hidden, even clear wins were right only 66% of the time (35/53).
                if not got[item["id"]]["known"] or (role["confidence"] == "medium" and not tested):
                    role["confidence"] = "low"
                cache.set("roles", req["keys"][int(item["id"])], role)
                saved += 1
        missing = len(req["items"]) - len(got)
        if missing:
            problems.append(f"{answer.name}: {missing} song(s) had no usable answer; export again to retry them")
        for f in (answer, request, folder / f"{name}.prompt.md"):
            f.unlink(missing_ok=True)
    return {"saved": saved, "problems": problems, "open": len(list(folder.glob("*.request.json"))) if folder.is_dir() else 0}
