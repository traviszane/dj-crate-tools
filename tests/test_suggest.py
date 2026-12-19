import json
from pathlib import Path

import numpy as np
import pytest

from crate import suggest as sg
from crate.library import Track, import_batch


def test_import_batch_uses_only_the_top_folder():
    folders = {"main": Path("/m/DJ Library"), "hd": Path("/m/DJ Library - HD")}
    b = lambda p: import_batch(p, folders)  # noqa: E731
    assert b("/m/DJ Library/Import 4_21_26/a.mp3") == ("2026-04-21", "Apr 21, 2026")
    # A dated subfolder never changes the date.
    assert b("/m/DJ Library/Import 11_28_26/missing 12_16_26/a.mp3") == ("2026-11-28", "Nov 28, 2026")
    assert b("/m/DJ Library - HD/2026_12_19 Import/a.wav")[0] == "2026-12-19"
    assert b("/m/DJ Library/Edits/a.mp3") == ("Edits", "Edits")
    assert b("/m/DJ Library/Import 13_45_26/a.mp3") == ("Import 13_45_26", "Import 13_45_26")
    assert b("/m/DJ Library/a.mp3") == ("", "") and b("/elsewhere/a.mp3") == ("", "") and b("") == ("", "")


def test_measure_hears_tempo_and_bass():
    sr = sg.RATE
    t = np.arange(sr * 20) / sr
    kick = np.sin(2 * np.pi * 60 * t) * np.exp(-((t % 0.5) * 18))  # 120 BPM
    m = sg.measure((kick + 1e-4 * np.random.default_rng(0).standard_normal(len(t))).astype(np.float32), sr)
    assert abs(m["bpm"] - 120) <= 3 and m["bass_share"] > 0.7
    assert sg.measure(np.zeros(sr * 20, dtype=np.float32), sr) == {}


@pytest.fixture
def scene():
    tracks = [Track(key=str(i), artist=f"A{i}", title="T") for i in range(4)]
    results = {"0": {"unmapped": ["Zouk Bass"], "bucket": "Latin / Afro", "genre_tags": []},
               "1": {"unmapped": ["zouk bass"], "bucket": "Latin / Afro", "genre_tags": []},
               "2": {"unmapped": ["Chart"], "bucket": "", "genre_tags": []},
               "3": {"unmapped": [], "bucket": "House / Dance", "genre_tags": []}}
    return tracks, results


def test_without_ai_the_songs_decide(scene, config, cache):
    tracks, results = scene
    assert list(sg.unmapped_genres(tracks, results)) == ["Zouk Bass", "Chart"]  # spellings merged
    out = sg.suggest(tracks, results, config, cache)
    assert out["ai"] is False and out["suggested"] == 1
    s = sg.current(cache, ["Zouk Bass", "Chart"], ["Latin / Afro"])
    assert s["Zouk Bass"]["bin"] == "Latin / Afro" and "Chart" not in s


def test_ai_answers_are_checked_capped_and_cached(scene, config, cache, monkeypatch):
    tracks, results = scene
    monkeypatch.setenv("APP_PROVIDER", "gemini")
    monkeypatch.setattr(sg, "sound_of", lambda t, cache: {"bpm": 124})
    calls = []

    def fake_ask(prompt, inputs, schema, on_attempt=None):
        on_attempt()
        calls.append(json.loads(inputs["genres"]))
        ans = [("Zouk Bass", "Latin / Afro"), ("Chart", "Made Up Bin"), ("Not Asked", "House / Dance")]
        return {"genres": [{"genre": g, "bin": b, "confidence": "high", "reason": "r"} for g, b in ans]}

    monkeypatch.setattr(sg, "ask", fake_ask)
    out = sg.suggest(tracks, results, config, cache)
    assert out["suggested"] == 1 and out["heard"] == 2 and calls[0][0]["songs"][0]["sound"] == {"bpm": 124}
    assert not cache.has("genre_suggestions", "Not Asked") and not cache.has("genre_suggestions", "Chart")
    sg.suggest(tracks, results, config, cache)
    assert [x["genre"] for x in calls[1]] == ["Chart"]  # the answered genre is not sent again
    cache.set("ai_usage", sg.Usage(cache, 1).day, 10**6)
    assert "cap" in sg.suggest(tracks, results, config, cache)["note"].lower()
