"""Tempo and musical key measured from the audio, for songs Rekordbox hasn't analyzed yet.

Rekordbox's own values always win (`beatkey_of`). Runs locally; nothing is sent anywhere."""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

VERSION = 1
RATE = 11025
SECONDS = 110.0
HOP = 64
WIN = 512
NOTES = ["C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B"]
# Where each bin's tempo usually sits, to tell 70 from 140 (both fit the same beat).
TEMPO_CENTER = {"Hip-Hop / R&B": 98, "Chill / Downtempo": 98, "Techno / Trance": 133}
# How strongly each note sounds in a major and a minor key (Ibrahim Sha'ath's KeyFinder profile). Of the
# four tried it did best on 50 songs with known keys: 64% exact, 88% exact or one step away.
MAJOR = np.array([6.6, 2.0, 3.5, 2.3, 4.6, 4.0, 2.5, 5.2, 2.4, 3.7, 2.3, 3.4])
MINOR = np.array([6.5, 2.7, 3.5, 5.4, 2.6, 3.5, 2.5, 5.2, 4.0, 2.7, 4.3, 3.2])


# --- keys ---------------------------------------------------------------------------------------

def camelot(tonic: int, minor: bool) -> str:
    """Camelot wheel code. A minor = 8A, C major = 8B; +1 is a fifth up."""
    n = ((tonic + 3) if minor else tonic) % 12  # minor keys sit with their relative major
    return f"{(n * 7 + 7) % 12 + 1}{'A' if minor else 'B'}"


def parse_key(text: str) -> str:
    """Camelot code from 'Abm', 'F#', 'C# minor', '8A' ... ("" if unreadable)."""
    text = (text or "").strip().replace("♯", "#").replace("♭", "b")
    if m := re.fullmatch(r"(1[0-2]|0?[1-9])\s*([ABab])", text):
        return f"{int(m[1])}{m[2].upper()}"
    m = re.fullmatch(r"([A-Ga-g])([#b]?)\s*(m|min|minor|maj|major)?", text)
    if not m:
        return ""
    tonic = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}[m[1].upper()] + {"#": 1, "b": -1, "": 0}[m[2]]
    return camelot(tonic % 12, (m[3] or "").startswith("m") and not (m[3] or "").startswith("maj"))


def key_distance(a: str, b: str) -> int:
    """Steps on the Camelot wheel: 0 same key, 1 mixes well, 2 a stretch, 3+ clashes."""
    if not a or not b:
        return 2
    step = abs(int(a[:-1]) - int(b[:-1]))
    return min(step, 12 - step) + (a[-1] != b[-1])


# --- measuring ----------------------------------------------------------------------------------

def _onsets(x: np.ndarray) -> np.ndarray:
    """How much new sound starts in each 6 ms frame, over 24 frequency bands."""
    frames = np.lib.stride_tricks.sliding_window_view(x, WIN)[::HOP]
    window = np.hanning(WIN).astype(np.float32)
    edges = np.unique(np.geomspace(1, WIN // 2, 25).astype(int))
    bands = np.empty((len(frames), len(edges) - 1), dtype=np.float32)
    for s in range(0, len(frames), 4096):  # in pieces, to keep memory low
        spec = np.abs(np.fft.rfft(frames[s:s + 4096] * window, axis=1))
        bands[s:s + 4096] = np.add.reduceat(spec, edges[:-1], axis=1)
    log = np.log1p(20 * bands / (bands.mean() + 1e-9))
    flux = np.maximum(log[2:] - log[:-2], 0).sum(axis=1)
    k = int(RATE / HOP)
    flux = flux - np.convolve(flux, np.ones(k) / k, "same")
    return np.maximum(flux, 0)


def tempo(x: np.ndarray, center: float = 122.0) -> tuple[float, float]:
    """(BPM, how clear the beat is 0-1)."""
    onset = _onsets(x)
    onset = onset - onset.mean()
    fps = RATE / HOP
    n = len(onset)
    if n < fps * 10 or not onset.any():
        return 0.0, 0.0
    f = np.fft.rfft(onset, 2 * n)
    ac = np.fft.irfft(f * np.conj(f))[:n] / (np.arange(n, 0, -1) / n)
    ac /= ac[0]
    ac = np.convolve(ac, np.hanning(7) / np.hanning(7).sum(), "same")  # forgive a little swing
    bpms = np.arange(60, 200, 0.25)
    periods = fps * 60 / bpms

    def at(lag):
        return np.interp(lag, np.arange(n), ac)

    # A real beat repeats after 1, 2, 3, 4 and 8 beats; a 3:2 mistake fails on half of those.
    repeats = np.array([at(k * periods) for k in (1, 2, 3, 4, 8)])
    comb = repeats.mean(axis=0) + 0.5 * repeats.min(axis=0)
    prior = np.exp(-0.5 * (np.log2(bpms / center) / 0.8) ** 2)
    best = float(bpms[int(np.argmax(np.maximum(comb, 0) * prior))])
    clear = float(np.clip(comb.max(), 0, 1))
    # Fine tune on far-apart beats: 64 beats later the peak shows the tempo to about 0.05 BPM.
    for beats, spread in ((16, 0.012), (64, 0.003)):
        fine = best * np.linspace(1 - spread, 1 + spread, 121)
        if fps * 60 / fine[0] * beats < n * 0.8:
            best = float(fine[int(np.argmax(at(fps * 60 / fine * beats)))])
    if abs(best - round(best)) < 0.12:
        best = float(round(best))
    return round(best, 1), round(clear, 2)


def chroma(x: np.ndarray) -> np.ndarray:
    """How strongly each of the 12 notes sounds, tuned to the recording and ignoring drums."""
    size = 8192
    if len(x) < size:
        return np.zeros(12)
    frames = np.lib.stride_tricks.sliding_window_view(x, size)[::size // 4]
    spec = np.abs(np.fft.rfft(frames * np.hanning(size).astype(np.float32), axis=1))
    freqs = np.fft.rfftfreq(size, 1 / RATE)
    lo, hi = np.searchsorted(freqs, (55, 2200))
    mid = spec[:, lo:hi]
    peak = (mid > spec[:, lo - 1:hi - 1]) & (mid >= spec[:, lo + 1:hi + 1])
    # Notes stand out from their neighbours; drums and noise are broad.
    k = 25
    pad = np.pad(mid, ((0, 0), (k, k)), mode="edge")
    total = np.cumsum(pad, axis=1)
    around = (total[:, 2 * k:] - np.pad(total, ((0, 0), (1, 0)))[:, :total.shape[1] - 2 * k]) / (2 * k + 1)
    strong = np.where(peak & (mid > 2 * around), np.sqrt(mid), 0)
    strong /= strong.sum(axis=1, keepdims=True) + 1e-9
    pitch = 12 * np.log2(freqs[lo:hi] / 440.0) + 69
    weight = strong.sum(axis=0)
    off = np.angle((weight * np.exp(2j * np.pi * pitch)).sum()) / (2 * np.pi)  # tuning, in semitones
    near = pitch - off
    note = np.round(near).astype(int)
    weight = weight * np.exp(-0.5 * ((near - note) / 0.22) ** 2)
    return np.bincount(note % 12, weights=weight, minlength=12)


def find_key(c: np.ndarray) -> tuple[str, float]:
    """(Camelot code, how clearly it beats the next unrelated key)."""
    if not c.any():
        return "", 0.0
    scores = {}
    for minor, profile in ((False, MAJOR), (True, MINOR)):
        for tonic in range(12):
            scores[camelot(tonic, minor)] = float(np.corrcoef(c, np.roll(profile, tonic))[0, 1])
    best = max(scores, key=scores.get)
    rival = max(v for k, v in scores.items() if key_distance(k, best) > 1)
    return best, round(max(scores[best] - rival, 0), 2)


def analyze(x: np.ndarray, center: float = 122.0) -> dict:
    if len(x) < RATE * 15 or float(np.sqrt(np.mean(x**2))) < 1e-4:
        return {}
    bpm, clear = tempo(x, center)
    key, sure = find_key(chroma(x))
    return {"bpm": bpm, "beat_clear": clear, "key": key, "key_clear": sure}


# --- the library ----------------------------------------------------------------------------------

def _file(path: Path, duration: float, center: float) -> dict:
    from .quality import decode

    try:
        start = max(duration / 2 - SECONDS / 2, 0)
        return analyze(decode(path, start, SECONDS, RATE)[0], center)
    except Exception:  # noqa: BLE001 - unreadable file or no ffmpeg
        return {}


def measure_all(tracks, bins: dict[str, str], cache, on_step=lambda d, t: None, should_stop=lambda: False,
                workers: int = 4) -> int:
    """Measure every song that has no saved value yet. Returns how many were measured."""
    from .roles import still_good

    todo = []
    for t in tracks:
        p = Path(t.path) if t.path else None
        if p and p.is_file():
            stamp = f"{VERSION}:{p.stat().st_size}"
            if not still_good(cache.get("beatkey", str(p)), VERSION):
                todo.append((p, t.duration, TEMPO_CENTER.get(bins.get(t.key, ""), 122.0), stamp))
    done = 0
    with ThreadPoolExecutor(workers) as pool:
        for s in range(0, len(todo), workers * 4):
            if should_stop():
                break
            part = todo[s:s + workers * 4]
            for (p, _, _, stamp), got in zip(part, pool.map(lambda a: _file(*a[:3]), part), strict=True):
                cache.set("beatkey", str(p), {"stamp": stamp, **got})
                done += bool(got)
            on_step(min(s + len(part), len(todo)), len(todo))
    return done


def beatkey_of(track, cache) -> dict:
    """{"bpm", "key" (Camelot), "from"}: Rekordbox's values when it has them, else ours."""
    ours = cache.get("beatkey", track.path) or {} if track.path else {}
    key = parse_key(track.tonality)
    return {"bpm": track.bpm or ours.get("bpm", 0.0), "key": key or ours.get("key", ""),
            "from": "rekordbox" if track.bpm and key else "measured" if ours.get("bpm") else ""}
