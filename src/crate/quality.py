"""Quality audit: format, bitrate, sample rate, duration, plus a spectral cutoff check that
catches files labeled 320 or lossless which were made from a low-bitrate source.

Decoding uses ffmpeg (installed separately). WAV files can also be read without it, which the
tests use. Results are cached per file (size + mtime), so re-runs only check new files."""

from __future__ import annotations

import csv
import shutil
import subprocess
import wave
from pathlib import Path

import numpy as np

from .config import Config

LOSSLESS = {"wav", "aiff", "flac", "alac"}
GRADES = ["Lossless", "True 320", "Suspect: check manually", "Low bitrate", "Likely transcode", "Unreadable"]
GOOD_GRADES = {"Lossless", "True 320"}
RANK = {"Lossless": 5, "True 320": 4, "Suspect: check manually": 2, "Low bitrate": 1, "Likely transcode": 1, "Unreadable": 0}


class FfmpegMissing(RuntimeError):
    pass


def ffmpeg_path() -> str | None:
    """ffmpeg on PATH, or where Homebrew puts it: background apps (launchd) get a bare PATH."""
    return shutil.which("ffmpeg") or shutil.which("ffmpeg", path="/opt/homebrew/bin:/usr/local/bin")


def expand_grades(names: list[str] | str) -> set[str]:
    """Accept prefixes: "Suspect" -> "Suspect: check manually"."""
    if isinstance(names, str):
        names = [n for n in names.split(",")]
    out = set()
    for n in names:
        n = n.strip().lower()
        if not n:
            continue
        hits = [g for g in GRADES if g.lower().startswith(n)]
        if not hits:
            raise ValueError(f"Unknown grade {n!r}. Grades: {', '.join(GRADES)}")
        out.update(hits)
    return out


# --- decoding -------------------------------------------------------------------------------

def _read_wav(path: Path, start: float, seconds: float) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as w:
        sr, ch, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
        w.setpos(min(int(start * sr), max(w.getnframes() - 1, 0)))
        raw = w.readframes(int(seconds * sr))
    dtype = {1: np.uint8, 2: np.int16, 4: np.int32}.get(width)
    if dtype is None:  # 24-bit
        b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3)
        data = (b[:, 0].astype(np.int32) << 8 | b[:, 1].astype(np.int32) << 16 | b[:, 2].astype(np.int32) << 24) >> 8
        scale = 2**23
    else:
        data = np.frombuffer(raw, dtype=dtype).astype(np.int64)
        if dtype is np.uint8:
            data = data - 128
        scale = float(2 ** (8 * width - 1))
    data = data.reshape(-1, ch).mean(axis=1) / scale
    return data.astype(np.float32), sr


def decode(path: Path, start: float, seconds: float, sample_rate: int) -> tuple[np.ndarray, int]:
    """Mono float samples from `start` for `seconds`."""
    ff = ffmpeg_path()
    if ff is None:
        if path.suffix.lower() == ".wav":
            return _read_wav(path, start, seconds)
        raise FfmpegMissing("ffmpeg is not installed")
    cmd = [ff, "-v", "error", "-nostdin", "-ss", f"{start:.2f}", "-t", f"{seconds:.2f}", "-i", str(path),
           "-ac", "1", "-ar", str(sample_rate), "-f", "f32le", "-"]
    out = subprocess.run(cmd, capture_output=True, check=False, timeout=120)
    if out.returncode != 0:
        raise RuntimeError(out.stderr.decode(errors="replace").strip()[:300] or "ffmpeg failed")
    return np.frombuffer(out.stdout, dtype=np.float32), sample_rate


# --- spectrum -----------------------------------------------------------------------------

def cutoff_khz(samples: np.ndarray, sr: int, fft_size: int = 4096, drop_db: float = 50.0,
               floor_db: float = -110.0) -> float | None:
    """Highest frequency (kHz) whose average level is within drop_db of the 2-8 kHz reference.
    None if the segment is silent."""
    if len(samples) < fft_size:
        return None
    hop = fft_size // 2
    window = np.hanning(fft_size).astype(np.float32)
    frames = np.lib.stride_tricks.sliding_window_view(samples, fft_size)[::hop]
    power = (np.abs(np.fft.rfft(frames * window, axis=1)) ** 2).mean(axis=0)
    db = 10 * np.log10(power / (window.sum() ** 2) + 1e-20)
    freqs = np.fft.rfftfreq(fft_size, 1 / sr)
    # Smooth over ~100 Hz so single noisy bins don't count.
    k = max(int(100 / (freqs[1] - freqs[0])), 1)
    smooth = np.convolve(db, np.ones(k) / k, mode="same")
    band = (freqs >= 2000) & (freqs <= 8000)
    ref = float(np.median(smooth[band]))
    if ref < floor_db:
        return None
    threshold = max(ref - drop_db, floor_db)
    above = np.nonzero((smooth > threshold) & (freqs < sr / 2 - 100))[0]
    return round(float(freqs[above[-1]]) / 1000, 2) if len(above) else None


def measure_cutoff(path: Path, duration: float, spec: dict) -> float | None:
    seconds = float(spec.get("segment_seconds", 10))
    best = None
    for point in spec.get("segments", [0.25, 0.5, 0.75]):
        start = max(min(duration * point, duration - seconds), 0) if duration else 0
        samples, sr = decode(path, start, seconds, int(spec.get("sample_rate", 44100)))
        c = cutoff_khz(samples, sr, int(spec.get("fft_size", 4096)), float(spec.get("drop_db", 50)),
                       float(spec.get("floor_db", -110)))
        if c is not None and (best is None or c > best):
            best = c
    return best


# --- grading ----------------------------------------------------------------------------

def grade(kind: str, bitrate: int, cutoff: float | None, rules: dict) -> str:
    g = rules.get("grades", rules)
    low = float(g.get("transcode_below_khz", 16.5))
    high = float(g.get("true_above_khz", 19.0))
    min_kbps = int(g.get("min_lossy_kbps", 315))
    lossless = kind in LOSSLESS
    if not lossless and bitrate and bitrate < min_kbps:
        return "Low bitrate"
    if cutoff is None:
        return "Unreadable"
    if cutoff < low:
        return "Likely transcode"
    if cutoff < high:
        return "Suspect: check manually"
    return "Lossless" if lossless else "True 320"


def audit_file(path: Path, config: Config, info: dict | None = None) -> dict:
    from .library import read_file_tags

    info = info or read_file_tags(path)
    rules = config.settings("quality")
    result = {
        "path": str(path),
        "kind": info.get("kind", ""),
        "bitrate": info.get("bitrate", 0),
        "sample_rate": info.get("sample_rate", 0),
        "duration": round(info.get("duration", 0.0), 1),
        "cutoff_khz": None,
        "grade": "Unreadable",
        "error": info.get("error", ""),
    }
    lossy_low = result["kind"] not in LOSSLESS and result["bitrate"] and result["bitrate"] < int(
        rules.get("grades", {}).get("min_lossy_kbps", 315)
    )
    try:
        if not lossy_low:  # no need to decode: the bitrate alone decides
            result["cutoff_khz"] = measure_cutoff(path, result["duration"], rules.get("spectrum", {}))
    except FfmpegMissing:
        raise
    except Exception as exc:  # noqa: BLE001
        result["error"] = f"{type(exc).__name__}: {exc}"[:300]
    result["grade"] = grade(result["kind"], result["bitrate"], result["cutoff_khz"], rules)
    if result["error"] and result["cutoff_khz"] is None and not lossy_low:
        result["grade"] = "Unreadable"
    return result


def _stamp(path: Path) -> str:
    st = path.stat()
    return f"{st.st_size}:{st.st_mtime_ns}"


def regrade(result: dict, rules: dict) -> dict:
    """Re-apply the current quality.toml thresholds to a cached measurement (no decoding), so
    changing a threshold takes effect at once."""
    if result.get("grade") == "Unreadable" and result.get("cutoff_khz") is None:
        return result
    return {**result, "grade": grade(result.get("kind", ""), int(result.get("bitrate") or 0),
                                     result.get("cutoff_khz"), rules)}


def cached_result(cache, path: str | Path, rules: dict | None = None) -> dict | None:
    """The cached audit of an unchanged file, regraded with `rules` (quality.toml) if given."""
    p = Path(path)
    hit = cache.get("audit", str(p))
    if not hit or not p.exists() or hit.get("stamp") != _stamp(p):
        return None
    return regrade(hit["result"], rules) if rules else hit["result"]


def audit_paths(paths: list[Path], config: Config, cache, label: str = "audit", on_step=None,
                should_stop=None) -> dict[str, dict]:
    """Audit files not already in the audit cache (with a progress bar). Returns all results."""
    from .progress import progress

    results: dict[str, dict] = {}
    todo = []
    for p in paths:
        hit = cached_result(cache, p, config.settings("quality"))
        if hit:
            results[str(p)] = hit
        elif p.exists():
            todo.append(p)
    if todo:
        # Without ffmpeg, decoding a non-WAV file raises FfmpegMissing on the first one that
        # needs it (low-bitrate files are graded without decoding). Finished files stay cached.
        for i, p in enumerate(progress(todo, label=label), 1):
            if should_stop and should_stop():
                break
            r = audit_file(p, config)
            cache.set("audit", str(p), {"stamp": _stamp(p), "result": r})
            results[str(p)] = r
            if on_step:
                on_step(i, len(todo))
    return results


def folder_files(config: Config, which: str = "both") -> list[Path]:
    exts = {e.lower() for e in config.section("library").get("audio_extensions", [])}
    out = []
    for name, folder in config.folders().items():
        if which in ("both", name) and folder.is_dir():
            out += [p for p in sorted(folder.rglob("*")) if p.is_file() and p.suffix.lower() in exts
                    and not p.name.startswith("._")]
    return out


def write_report(results: list[dict], config: Config, stamp: str) -> tuple[Path, Path]:
    from .report import html_page, table

    out = config.path("output")
    out.mkdir(parents=True, exist_ok=True)
    csv_path = out / f"audit-{stamp}.csv"
    cols = ["grade", "cutoff_khz", "kind", "bitrate", "sample_rate", "duration", "path", "error"]
    with csv_path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(sorted(results, key=lambda r: (RANK.get(r["grade"], 0), r["path"])))
    counts = grade_counts(results)
    summary = "".join(f"<div class=stat><b>{counts[g]}</b><span>{g}</span></div>" for g in GRADES if counts.get(g))
    body = (
        f"<p>{len(results)} files checked. Cutoff = highest frequency with real content; "
        "under 16.5 kHz is a likely transcode, 16.5-19 kHz needs a listen. Thresholds are in quality.toml.</p>"
        f"<div class=stats>{summary}</div>"
        + table(cols[:-1], [[r.get(c, "") for c in cols[:-1]] for r in results], sort_col=1)
    )
    html_path = out / f"audit-{stamp}.html"
    html_path.write_text(html_page("Quality audit", body))
    return html_path, csv_path


def grade_counts(results) -> dict[str, int]:
    counts: dict[str, int] = {}
    for r in results:
        counts[r["grade"]] = counts.get(r["grade"], 0) + 1
    return counts
