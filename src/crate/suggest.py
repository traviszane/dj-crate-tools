"""Suggest a bin for each unmapped genre. Nothing is applied until the owner picks it in the app.

Evidence per genre: how a few songs tagged with it actually sound (tempo, bass, brightness, how
busy the beat is, measured locally with ffmpeg), their BPM in Rekordbox, and the bins of all songs
that carry it. One AI request covers a batch of genres; audio never leaves this computer. Without
an AI provider the suggestion is the bin most of those songs are already in."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import numpy as np

from .ai import ask
from .matching import fold
from .vibes import CapReached, Usage

IGNORE = "Ignore"
SAMPLE_SONGS = 4  # songs measured and named per genre
BATCH = 35  # genres per AI request
RATE, SECONDS = 11025, 30.0
HOP, WIN = 256, 1024


# --- sound ----------------------------------------------------------------------------------

def measure(x: np.ndarray, sr: int) -> dict:
    """Tempo, bass share, brightness and beat density from mono samples ({} if near silent)."""
    if len(x) < sr * 5 or float(np.sqrt(np.mean(x**2))) < 1e-4:
        return {}
    frames = np.lib.stride_tricks.sliding_window_view(x, WIN)[::HOP]
    spec = np.abs(np.fft.rfft(frames * np.hanning(WIN), axis=1))
    freqs = np.fft.rfftfreq(WIN, 1 / sr)
    power = (spec**2).sum(axis=0)
    flux = np.maximum(np.diff(np.log1p(spec), axis=0), 0).sum(axis=1)
    onset = flux - flux.mean()
    fps = sr / HOP
    ac = np.correlate(onset, onset, "full")[len(onset) - 1:]
    lags = np.arange(int(fps * 60 / 180), int(fps * 60 / 70) + 1)
    # Prefer the octave nearest 120 BPM: half and double tempo fit almost equally well.
    weight = np.exp(-0.5 * (np.log2((60 * fps / lags) / 120) / 0.6) ** 2)
    lag = int(lags[np.argmax(ac[lags] * weight)])
    peaks = (flux[1:-1] > flux[:-2]) & (flux[1:-1] >= flux[2:]) & (flux[1:-1] > flux.mean() + flux.std())
    return {
        "bpm": int(round(60 * fps / lag)),
        "beat_strength": round(float(max(ac[lag], 0) / (ac[0] or 1)), 2),  # 0 = free, 1 = machine-steady
        "bass_share": round(float(power[freqs < 150].sum() / (power.sum() or 1)), 2),
        "brightness_hz": int((freqs * spec.sum(axis=0)).sum() / (spec.sum() or 1)),
        "hits_per_second": round(float(peaks.sum() / (len(flux) / fps)), 1),
    }


def sound_of(track, cache) -> dict:
    """Measured once per file, then cached. Never raises: an unreadable file has no profile."""
    from .quality import decode

    path = Path(track.path) if track.path else None
    if not path or not path.is_file():
        return {}
    stamp = str(path.stat().st_size)
    hit = cache.get("sound", str(path))
    if hit and hit.get("stamp") == stamp:
        return hit["sound"]
    try:
        start = max((track.duration or 0) / 2 - SECONDS / 2, 0)
        sound = measure(*decode(path, start, SECONDS, RATE))
    except Exception:  # noqa: BLE001 - any broken file, or no ffmpeg
        return {}
    cache.set("sound", str(path), {"stamp": stamp, "sound": sound})
    return sound


# --- suggestions -------------------------------------------------------------------------------

def unmapped_genres(tracks, results: dict) -> dict[str, list]:
    """{genre: [tracks that carry it]}, most common first."""
    out: dict[str, list] = {}
    spelled: dict[str, str] = {}  # "Ambient House" and "ambient house" are one genre
    for t in tracks:
        for g in results.get(t.key, {}).get("unmapped", []):
            out.setdefault(spelled.setdefault(fold(g), g), []).append(t)
    return dict(sorted(out.items(), key=lambda kv: (-len(kv[1]), kv[0].lower())))


def from_neighbours(bins: Counter) -> dict | None:
    """No AI: the bin most songs with this genre are already in, if there is a clear one."""
    total = sum(bins.values())
    if total < 2:
        return None
    name, n = bins.most_common(1)[0]
    if n / total < 0.6:
        return None
    return {"bin": name, "confidence": "low", "reason": f"{n} of the {total} songs with this tag are already in this bin.",
            "by": "songs"}


def suggest(tracks, results: dict, config, cache, on_step=lambda done, total: None,
            should_stop=lambda: False) -> dict:
    """Fill the `genre_suggestions` cache. Genres already suggested for the same bins are skipped."""
    names = [b["name"] for b in config.settings("buckets").get("bucket", [])]
    bins_id = json.dumps(names)
    use_ai = config.provider != "fake"
    todo = {g: ts for g, ts in unmapped_genres(tracks, results).items()
            if (old := cache.get("genre_suggestions", g)) is None or old.get("bins_id") != bins_id
            or (use_ai and not (old.get("by") == "ai" and old.get("heard")))}
    usage = Usage(cache, config.section("vibes").get("daily_request_cap", 50))
    items, tallies, note, heard = [], {}, "", 0
    for i, (genre, ts) in enumerate(todo.items()):
        if should_stop():
            break
        tallies[genre] = Counter(results[t.key]["bucket"] for t in ts if results[t.key].get("bucket"))
        songs = [{"artist": t.artist, "title": t.title, "other_genres": results[t.key].get("genre_tags", [])[:6],
                  "rekordbox_bpm": round(t.bpm) if t.bpm else None, "sound": sound_of(t, cache)}
                 for t in ts[:SAMPLE_SONGS]] if use_ai else []
        heard += any(s["sound"] for s in songs)
        items.append({"genre": genre, "songs_with_it": len(ts), "bins_of_those_songs": dict(tallies[genre]), "songs": songs})
        on_step(i + 1, len(todo))

    saved = 0

    def save(genre: str, s: dict) -> None:
        nonlocal saved
        cache.set("genre_suggestions", genre, s | {"bins_id": bins_id})
        saved += 1

    answered: set[str] = set()
    if use_ai:
        for start in range(0, len(items), BATCH):
            if should_stop():
                break
            batch = items[start:start + BATCH]
            try:
                reply = ask("genre_bins", {"bins": json.dumps(_describe(config), ensure_ascii=False),
                                           "genres": json.dumps(batch, ensure_ascii=False)},
                            "genre_bins", on_attempt=usage.take)
            except CapReached as exc:
                note = str(exc)
                break
            wanted = {x["genre"] for x in batch}
            for s in reply["genres"]:
                # Only real bins and genres we asked about: the model can't invent either.
                if s["genre"] in wanted and s["bin"] in [*names, IGNORE]:
                    save(s["genre"], {"bin": s["bin"], "confidence": s["confidence"], "reason": s["reason"], "by": "ai",
                                      "heard": any(x["sound"] for i in batch if i["genre"] == s["genre"] for x in i["songs"])})
                    answered.add(s["genre"])
    for x in items:
        if x["genre"] not in answered and (s := from_neighbours(tallies[x["genre"]])):
            save(x["genre"], s)
    return {"suggested": saved, "asked": len(items), "heard": heard, "ai": use_ai, "note": note}


def _describe(config) -> list[dict]:
    return [{"bin": b["name"], "about": b.get("about", ""), "examples": b.get("genres", [])[:14]}
            for b in config.settings("buckets").get("bucket", [])]


def current(cache, genres: list[str], names: list[str]) -> dict[str, dict]:
    """Stored suggestions for these genres that still point at an existing bin."""
    out = {}
    for g in genres:
        s = cache.get("genre_suggestions", g)
        if s and s.get("bin") in [*names, IGNORE]:
            out[g] = {k: s[k] for k in ("bin", "confidence", "reason", "by")}
    return out
