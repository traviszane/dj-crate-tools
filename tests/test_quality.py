import csv

import numpy as np
import pytest

from crate import quality
from crate.quality import audit_paths, cutoff_khz, expand_grades, grade, write_report

from fakes import fake_flac, fake_mp3, noise_wav

RULES = {"grades": {"transcode_below_khz": 16.5, "true_above_khz": 19.0, "min_lossy_kbps": 315}}


@pytest.mark.parametrize("cut,lo,hi", [(16.0, 15.8, 16.3), (17.5, 17.3, 17.8), (20.0, 19.8, 20.3)])
def test_cutoff_detected_on_test_tones(tmp_path, cut, lo, hi):
    path = noise_wav(tmp_path / f"{cut}.wav", cut)
    samples, sr = quality._read_wav(path, 0.5, 2.0)
    assert lo <= cutoff_khz(samples, sr) <= hi


def test_full_band_and_silence(tmp_path):
    samples, sr = quality._read_wav(noise_wav(tmp_path / "full.wav", None), 0, 2)
    assert cutoff_khz(samples, sr) > 21
    assert cutoff_khz(np.zeros(44100, dtype=np.float32), 44100) is None


@pytest.mark.parametrize("kind,kbps,cut,expected", [
    ("mp3", 320, 15.9, "Likely transcode"),
    ("mp3", 320, 16.5, "Suspect: check manually"),
    ("mp3", 320, 18.9, "Suspect: check manually"),
    ("mp3", 320, 19.0, "True 320"),
    ("mp3", 192, 19.5, "Low bitrate"),
    ("m4a", 256, 20.0, "Low bitrate"),
    ("wav", 1411, 21.9, "Lossless"),
    ("flac", 900, 16.0, "Likely transcode"),  # lossless container, lossy source
    ("aiff", 1411, 17.5, "Suspect: check manually"),
    ("mp3", 320, None, "Unreadable"),
])
def test_grades_and_thresholds(kind, kbps, cut, expected):
    assert grade(kind, kbps, cut, RULES) == expected


def test_thresholds_come_from_settings():
    looser = {"grades": {"transcode_below_khz": 15.0, "true_above_khz": 17.0, "min_lossy_kbps": 315}}
    assert grade("mp3", 320, 16.0, looser) == "Suspect: check manually"
    assert grade("mp3", 320, 17.5, looser) == "True 320"


def test_grade_prefixes():
    assert expand_grades("Likely transcode, Suspect,Low bitrate") == {
        "Likely transcode", "Suspect: check manually", "Low bitrate"}
    with pytest.raises(ValueError):
        expand_grades("Great")


def test_audit_wav_files_and_cache(project, config, cache):
    ini = project.resolve() / "music" / "main"
    files = [noise_wav(ini / "a.wav", 16.0), noise_wav(ini / "b.wav", 17.5, seed=2),
             noise_wav(ini / "c.wav", None, seed=3), fake_mp3(ini / "low.mp3", 128)]
    results = audit_paths(files, config, cache)
    grades = {p.split("/")[-1]: r["grade"] for p, r in results.items()}
    assert grades == {"a.wav": "Likely transcode", "b.wav": "Suspect: check manually", "c.wav": "Lossless",
                      "low.mp3": "Low bitrate"}  # 128 kbps decided without decoding
    assert results[str(files[0])]["kind"] == "wav"

    calls = []
    original = quality.audit_file
    quality.audit_file = lambda *a, **k: calls.append(a) or original(*a, **k)
    try:
        audit_paths(files, config, cache)
        assert calls == []  # all cached
        noise_wav(files[0], 20.0)  # file changed -> re-checked
        again = audit_paths(files, config, cache)
        assert len(calls) == 1 and again[str(files[0])]["grade"] == "Lossless"
    finally:
        quality.audit_file = original


def test_audit_needs_ffmpeg_for_mp3(project, config, cache):
    mp3 = fake_mp3(project / "music" / "main" / "x.mp3", 320)
    with pytest.raises(quality.FfmpegMissing):
        audit_paths([mp3], config, cache)


def test_audit_mp3_with_decoder(project, config, cache, monkeypatch):
    """320 MP3s are decoded (ffmpeg in real life; a stub here) and graded by cutoff."""
    monkeypatch.setattr(quality, "ffmpeg_path", lambda: "/usr/bin/ffmpeg")
    wav = noise_wav(project / "src.wav", 16.0)
    monkeypatch.setattr(quality, "decode", lambda path, start, seconds, sr: quality._read_wav(wav, 0, seconds))
    mp3 = fake_mp3(project / "music" / "main" / "fake320.mp3", 320)
    r = audit_paths([mp3], config, cache)[str(mp3)]
    assert (r["bitrate"], r["grade"]) == (320, "Likely transcode")


def test_report_html_and_csv(project, config, cache):
    f = noise_wav(project / "music" / "main" / "a.wav", 16.0)
    rows = list(audit_paths([f], config, cache).values())
    html, csv_path = write_report(rows, config, "t")
    assert "Likely transcode" in html.read_text() and "sortable" in html.read_text()
    assert list(csv.DictReader(csv_path.open()))[0]["grade"] == "Likely transcode"
    assert html.parent == project / "private" / "output"


def test_threshold_change_regrades_cache_without_decoding(project, config, cache, monkeypatch):
    f = noise_wav(project / "music" / "main" / "wall.wav", 19.2)
    first = audit_paths([f], config, cache)[str(f)]
    assert first["grade"] == "Suspect: check manually"  # repo quality.toml: True 320 from 19.5 kHz
    monkeypatch.setattr(quality, "audit_file", lambda *a, **k: (_ for _ in ()).throw(AssertionError("decoded")))
    looser = {"grades": {"transcode_below_khz": 16.5, "true_above_khz": 19.0, "min_lossy_kbps": 315}}
    assert quality.cached_result(cache, f, looser)["grade"] == "Lossless"
    assert quality.cached_result(cache, f, config.settings("quality"))["grade"] == "Suspect: check manually"
