import json

import numpy as np
import pytest

from crate import roles as rl
from crate.library import Track
from crate.playlists import build_groups
from crate.suggest import RATE

ORDER = ["opener", "booster", "maintainer", "reset", "peak", "pivot"]


def ans(reason="r", **scores):
    return {"scores": {r: scores.get(r, 0) for r in ORDER}, "known": True, "reason": reason}


def test_shape_follows_the_song():
    t = np.arange(RATE * 120) / RATE
    kick = np.sin(2 * np.pi * 60 * t) * np.exp(-((t % 0.5) * 12)) + 0.05 * np.sin(2 * np.pi * 900 * t)
    level = np.where(t < 40, 0.05, 1.0)  # quiet first third, then full
    level[(t > 70) & (t < 85)] = 0.02  # a break, then the bass drops back in
    s = rl.shape_of_audio((kick * level).astype(np.float32), RATE)
    assert s["drops"] == 2 and 38 <= s["full_level_after_s"] <= 42 and s["rise"] > 0.3
    assert len(s["energy_curve"]) == 12 and s["energy_curve"][0] < s["energy_curve"][-1]
    assert rl.shape_of_audio(np.zeros(RATE * 5, dtype=np.float32), RATE) == {}


def test_intensity_is_judged_within_the_bin():
    def shape(x):
        return dict.fromkeys(rl.RANKED, x)
    shapes = {f"h{i}": shape(100 + i) for i in range(40)} | {f"r{i}": shape(i) for i in range(40)}
    ranks = rl.intensity_ranks(shapes, {k: "House / Dance" if k[0] == "h" else "Hip-Hop / R&B" for k in shapes})
    assert ranks["r39"]["in_its_bin"] > 95 and ranks["r39"]["in_library"] < 55
    assert rl.intensity_ranks({}, {}) == {}


def test_role_comes_from_both_passes_and_confidence_is_earned():
    d = rl.decide_role([ans("a", peak=9, booster=6), ans("b", peak=10, booster=7)], ORDER)
    assert d == {"role": "peak", "also": [], "confidence": "high", "reason": "b"}
    d = rl.decide_role([ans(peak=8, booster=7), ans(peak=7, booster=8)], ORDER)
    assert d["confidence"] == "low" and d["also"]  # the passes disagree
    assert rl.decide_role([ans(reset=8, opener=7), ans(reset=8, opener=7)], ORDER)["also"] == ["opener"]


@pytest.fixture
def scene(config, cache, monkeypatch):
    monkeypatch.setenv("APP_PROVIDER", "gemini")
    tracks = [Track(key=f"t{i}", artist="A", title=f"S{i}") for i in range(3)]
    results = {t.key: {"status": "matched", "bucket": "House / Dance", "genre_tags": []} for t in tracks[:2]}
    sound = dict.fromkeys(rl.RANKED, 1.0)
    monkeypatch.setattr(rl, "shapes", lambda ts, *a, **k: {t.key: sound for t in ts})
    sent = []

    def fake_ask(prompt, inputs, schema, on_attempt=None):
        on_attempt()
        ids = [x["id"] for x in json.loads(inputs["tracks"])]
        sent.append((ids, inputs["examples"]))
        scores = [{"role": r, "score": 9 if r == "maintainer" else 2} for r in ORDER]
        bad = {"id": "99", "known": False, "reason": "invented", "scores": scores}
        return {"tracks": [{"id": i, "known": False, "reason": "steady", "scores": scores} for i in ids] + [bad]}

    monkeypatch.setattr(rl, "ask", fake_ask)
    return tracks, results, sent


def test_run_roles_asks_twice_caches_and_respects_the_cap(scene, config, cache):
    tracks, results, sent = scene
    cache.set("decisions", "t2", {"role": "peak"})
    out = rl.run_roles(tracks, results, config, cache)
    assert out["tracks"] == 2 and out["waiting_for_lookup"] == 1
    assert [s[0] for s in sent] == [["0", "1"], ["1", "0"]]  # second pass in reverse order
    assert '"role": "peak"' in sent[0][1]  # the owner's own choice is shown as an example
    assert cache.get("roles", "t0")["role"] == "maintainer" and not cache.has("roles", "99")
    rl.run_roles(tracks, results, config, cache)
    assert len(sent) == 2  # never sent again
    cache.delete("roles", "t0")
    cache.set("ai_usage", rl.Usage(cache, 1).day, 49)  # room for one request, but a batch needs two
    assert "tomorrow" in rl.run_roles(tracks, results, config, cache)["note"] and len(sent) == 2


def test_your_role_wins(cache):
    cache.set("roles", "a", {"role": "peak", "also": ["booster"], "confidence": "high", "reason": "x"})
    ids = set(ORDER)
    assert rl.role_of(cache, "a", None, ids)["role"] == "peak"
    assert rl.role_of(cache, "a", {"role": "reset"}, ids) == {"role": "reset", "also": [], "confidence": "you", "reason": ""}
    assert rl.role_of(cache, "a", {"role": "none"}, ids) == {}


def test_no_gemini_is_said_plainly(config, cache):
    with pytest.raises(RuntimeError, match="Gemini"):
        rl.run_roles([], {}, config, cache)


def test_role_playlists(config):
    tracks = [Track(key="a", path="/m/a.mp3"), Track(key="b", path="/m/b.mp3")]
    info = {"a": {"role": {"role": "peak", "also": ["booster"], "confidence": "high"}},
            "b": {"role": {"role": "peak", "also": [], "confidence": "low"}}}
    g = build_groups(tracks, info, config, set())["By Set Role"]
    assert g["Peak energy"] == ["a"] and "Opener" in g and g["Not sure yet"] == ["b"]


def test_role_hashtag_is_written_and_replaced(config):
    from crate.buckets import Buckets
    from crate.tagger import plan_track

    b = Buckets(config.settings("buckets"))
    r = {"status": "matched", "bucket": "House / Dance", "genre_tags": [], "origin": {}}
    t = Track(key="a", comments="mine #role-peak")
    plan = plan_track(t, r, None, {"written": {"tags": ["#role-peak"]}}, b, set(), role={"role": "opener", "also": [], "confidence": "high"})
    assert plan["set"]["comments"] == "mine #role-opener"
    low = plan_track(Track(key="a"), r, None, {}, b, set(), role={"role": "opener", "also": [], "confidence": "low"})
    assert low["tags"] == []  # guesses stay in the app until you confirm them


def test_an_agent_can_answer_batches_from_the_end_of_the_queue(config, cache, monkeypatch):
    tracks = [Track(key=f"t{i}", artist="A", title=f"S{i}", path=f"/m/{i}.mp3") for i in range(5)]
    results = {t.key: {"status": "matched", "bucket": "House / Dance", "genre_tags": []} for t in tracks}
    monkeypatch.setattr(rl, "shapes", lambda ts, *a, **k: {t.key: dict.fromkeys(rl.RANKED, 1.0) for t in ts})
    cache.set("roles", "t4", {"role": "peak"})  # already has one
    made = rl.export_handoff(tracks, results, config, cache, batches=5, size=2)
    assert len(made) == 2 and "Opener" not in made[0].read_text() and "patient" in made[0].read_text()
    assert rl.export_handoff(tracks, results, config, cache) == []  # handed off once, not twice
    first = json.loads(made[0].with_name(made[0].name.replace("prompt.md", "request.json")).read_text())
    assert first["keys"] == ["t3", "t2"]  # from the end: Gemini works from the front
    scores = [{"role": r, "score": 9 if r == "opener" else 1} for r in ORDER]
    made[0].with_name(made[0].name.replace("prompt.md", "answer.json")).write_text(json.dumps(
        {"tracks": [{"id": i, "known": True, "reason": "slow start", "scores": scores} for i in ("0", "1")]}))
    made[1].with_name(made[1].name.replace("prompt.md", "answer.json")).write_text('{"tracks": "oops"}')
    out = rl.import_handoff(config, cache, by="claude")
    assert out["saved"] == 2 and out["open"] == 1 and len(out["problems"]) == 1
    assert cache.get("roles", "t3") | {} == {"role": "opener", "also": [], "confidence": "high", "reason": "slow start", "by": "claude"}


def test_agent_guesses_on_unknown_songs_are_never_trusted(config, cache):
    folder = rl._handoff_dir(config)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "x.request.json").write_text(json.dumps({"keys": ["a"], "items": [{"id": "0"}]}))
    scores = [{"role": r, "score": 9 if r == "opener" else 0} for r in ORDER]
    (folder / "x.answer.json").write_text(json.dumps({"tracks": [{"id": "0", "known": False, "reason": "r", "scores": scores}]}))
    rl.import_handoff(config, cache, tested=True)
    assert cache.get("roles", "a")["confidence"] == "low"


def test_tested_agent_keeps_close_calls_only_on_songs_it_knows(config, cache):
    folder = rl._handoff_dir(config)
    scores = [{"role": r, "score": {"opener": 8, "maintainer": 7}.get(r, 1)} for r in ORDER]
    for tested, expected in ((False, ["low", "low"]), (True, ["medium", "low"])):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "x.request.json").write_text(json.dumps({"keys": ["a", "b"], "items": [{"id": "0"}, {"id": "1"}]}))
        (folder / "x.answer.json").write_text(json.dumps({"tracks": [
            {"id": str(i), "known": i == 0, "reason": "r", "scores": scores} for i in range(2)]}))
        rl.import_handoff(config, cache, tested=tested)
        assert [cache.get("roles", k)["confidence"] for k in "ab"] == expected
