from datetime import date

import pytest

from crate.library import Track
from crate.providers import PROVIDERS
from crate.vibes import CapReached, Usage, clamp_energy, queue_order, run_vibes

from conftest import write_config


def result(needs_ai=False):
    return {"status": "matched", "bucket": "House / Dance", "genre_tags": ["#deep-house"], "year": 2000,
            "origin": {"country": "", "language": "", "confidence": "low", "needs_ai": needs_ai,
                       "clues": [{"source": "isrc", "country": "US", "language": "", "weight": 1.5, "detail": "US"}]}}


@pytest.fixture
def gemini(monkeypatch):
    """A fake provider that answers every id it is sent, and records each request."""
    import json
    import re

    sent = []

    def provider(prompt, **kw):
        ids = [i for i in re.findall(r'"id": "([^"]+)"', prompt) if i != "..."]
        sent.append(ids)
        return json.dumps({"tracks": [{"id": i, "vibes": ["Late Night", "rolling", "deep"], "set_moment": "warm-up",
                                       "energy": 5, "country": "MX" if i.endswith("ai") else "",
                                       "language": "spa" if i.endswith("ai") else ""} for i in ids]})

    monkeypatch.setitem(PROVIDERS, "gem", provider)
    monkeypatch.setenv("APP_PROVIDER", "gem")
    return sent


def tracks(n, **kw):
    return [Track(key=f"t{i}", artist="A", title=f"S{i}", **kw) for i in range(n)]


def test_queue_order():
    ts = [Track(key="folder-low"), Track(key="folder-rated", rating=5), Track(key="rb", in_rekordbox=True),
          Track(key="pl", playlists=["Peak"]), Track(key="rb-hot", in_rekordbox=True, rating=4, play_count=30)]
    assert [t.key for t in queue_order(ts)] == ["rb-hot", "pl", "rb", "folder-rated", "folder-low"]
    assert queue_order(ts, in_playlists={"folder-low"})[1].key == "folder-low"


def test_energy_clamped_to_set_moment(config):
    energy = config.settings("energy")
    assert clamp_energy(5, "warm-up", energy) == 2
    assert clamp_energy(1, "peak-time", energy) == 4
    assert clamp_energy(3, "groove", energy) == 3


def test_batches_cache_and_never_twice(project, config, cache, gemini):
    write_config(project, cap=50, batch=50)
    ts = tracks(120)
    results = {t.key: result() for t in ts}
    done = run_vibes(ts, results, config, cache, log=lambda *a: None)
    assert len(done) == 120 and [len(b) for b in gemini] == [50, 50, 20]
    assert done["t0"]["energy"] == 2  # warm-up clamps 5 -> 2
    assert done["t0"]["vibes"][0] == "late night"
    run_vibes(ts, results, config, cache, log=lambda *a: None)
    assert len(gemini) == 3  # cached: nothing sent again


def test_daily_cap_queues_the_rest(project, cache, gemini):
    from crate.config import load_config

    write_config(project, cap=2, batch=10)
    config = load_config()
    ts = tracks(45)
    results = {t.key: result() for t in ts}
    done = run_vibes(ts, results, config, cache, log=lambda *a: None)
    assert len(gemini) == 2 and len(done) == 20
    assert Usage(cache, 2).left == 0
    run_vibes(ts, results, config, cache, log=lambda *a: None)
    assert len(gemini) == 2  # still capped today
    tomorrow = Usage(cache, 2, date(2099, 1, 1))
    assert tomorrow.left == 2


def test_retries_count_toward_cap(project, cache, monkeypatch):
    from crate import ai
    from crate.config import load_config
    from crate.providers import RateLimitError

    write_config(project, cap=3, batch=10, max_retries=5, base_delay=0.0, max_delay=0.0)
    monkeypatch.setattr(ai, "_sleep", lambda s: None)
    calls = []

    def always_429(prompt, **kw):
        calls.append(1)
        raise RateLimitError("429")

    monkeypatch.setitem(PROVIDERS, "busy", always_429)
    monkeypatch.setenv("APP_PROVIDER", "busy")
    done = run_vibes(tracks(5), {f"t{i}": result() for i in range(5)}, load_config(), cache, log=lambda *a: None)
    assert done == {} and len(calls) == 3  # stopped at the cap, not after 6 attempts
    with pytest.raises(CapReached):
        Usage(cache, 3).take()


def test_origin_question_only_when_needed(project, config, cache, gemini):
    ts = [Track(key="needs-ai", in_rekordbox=True), Track(key="fine")]
    results = {"needs-ai": result(needs_ai=True), "fine": result()}
    run_vibes(ts, results, config, cache, log=lambda *a: None)
    from crate.vibes import track_payload

    assert track_payload(ts[0], results["needs-ai"])["origin_question"] is True
    assert "origin_clues" in track_payload(ts[0], results["needs-ai"])
    assert track_payload(ts[1], results["fine"])["origin_question"] is False
    assert len(gemini) == 1  # origin tiebreak rides in the same request


def test_tiebreak_applied_in_plan(config, cache):
    from crate.buckets import Buckets
    from crate.tagger import plan_track

    r = result(needs_ai=True)
    plan = plan_track(Track(key="x"), r, {"vibes": ["a", "b", "c"], "energy": 3, "set_moment": "groove",
                                          "country": "MX", "language": "spa"}, {}, Buckets(config.settings("buckets")), set())
    assert "#from-mexico" in plan["tags"] and "#lang-spanish" in plan["tags"]
