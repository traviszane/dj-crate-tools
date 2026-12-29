"""What language a song is in: made-up lyrics only, no network."""

import types

import pytest

from crate import language as L
from crate.origin import Origin
from crate.vibes import Usage

ES = "te quiero mi amor, no me dejes, que la noche es para ti y yo"
EN = "love me baby all night and I know that you want it"


def track(key="k", artist="Some Singer", title="Night Song", **kw):
    base = {"key": key, "artist": artist, "title": title, "mix": "", "duration": 200, "in_rekordbox": True, "playlists": [], "rating": 0, "play_count": 0}
    return types.SimpleNamespace(**(base | kw))


def hit(words="", artist="Some Singer", title="Night Song", duration=200, instrumental=False):
    return {"artistName": artist, "trackName": title, "duration": duration, "instrumental": instrumental, "plainLyrics": words}


@pytest.mark.parametrize("text, code", [
    (EN, "eng"), (ES, "spa"), ("je t'aime mon amour et toi tu es la vie", "fra"), ("você não sabe que eu te amo meu bem", "por"),
    ("ich liebe dich und du bist nicht allein", "deu"), ("夜の街で君を待っている", "jpn"), ("오늘 밤 너와 함께 춤을", "kor"), ("我想和你一起跳舞", "zho"),
    ("唔好走 我嘅心係你嘅 佢冇嘢", "yue"), ("я люблю тебя всегда", "rus"), ("la la la la", ""), ("", ""), ("oh oh", ""),
])
def test_detect(text, code):
    assert L.detect(text) == code


def test_filler_is_not_a_language():
    assert L.detect("na na na na na na i like the way you na na na na when you call me") == "eng"


def test_pick_uses_only_this_song():
    assert L.pick([hit(ES, artist="Other Band"), hit(ES, title="Different")], "Some Singer", "Night Song", 200) == {}
    assert L.pick([hit(EN)], "Some Singer", "Night Song (Someone Remix)", 200)["language"] == "eng"
    assert L.pick([hit(instrumental=True)], "Some Singer", "Night Song", 200)["language"] == "zxx"


def test_prank_uploads_dont_outvote_the_real_lyrics():
    prank = [hit(ES) for _ in range(5)]
    assert L.pick([*prank, hit("a night song, " + EN)], "Some Singer", "Night Song", 200)["language"] == "eng"


def test_the_best_evidence_wins():
    known = {"language": "jpn", "clues": [{"source": "musicbrainz-work", "language": "jpn"}]}
    names = {"language": "zho", "clues": [{"source": "title", "language": "zho"}]}
    lyr, flag = {"language": "eng", "from": "lyrics"}, {"language": "zxx", "from": "lyrics"}
    sure, guess = {"language": "spa", "sure": "likely"}, {"language": "spa", "sure": "guess"}

    def best(*a):
        o = L.origin_with(*a)
        return o.get("language", ""), o["language_from"]

    assert best(known, lyr, sure) == ("jpn", "musicbrainz")
    assert best(names, lyr, sure) == ("eng", "lyrics")
    assert best(names, {}, sure) == ("spa", "ai")
    assert best(names, {}, guess) == ("zho", "names")
    assert best({}, {}, guess) == ("spa", "guess")
    assert best({}, flag, sure) == ("spa", "ai")  # the "instrumental" flag is often wrong
    assert best({}, flag, guess) == ("zxx", "lyrics")
    assert best({}, {}, {}) == ("", "")


def test_a_guess_is_never_a_hashtag():
    assert Origin(language="spa", language_from="ai").hashtags() == ["#lang-spanish"]
    assert Origin(language="spa", language_from="guess").hashtags() == []


def test_lyrics_run_saves_misses_but_retries_failures(config, cache):
    class Http:
        def get_json(self, url, params):
            if "Broken" in str(params):
                raise OSError("offline")
            return [hit(EN)] if "Night" in str(params) else []

    tracks = [track("a"), track("b", title="Unknown"), track("c", title="Broken"), track("d", title="Beat (Instrumental)")]
    out = L.run_lyrics(tracks, {}, config, cache, Http)
    assert out == {"asked": 3, "found": 2, "failed": 1}
    assert cache.get(L.NS, "a") == {"language": "eng", "from": "lyrics"} and cache.get(L.NS, "b") == {}
    assert cache.get(L.NS, "d")["language"] == "zxx" and not cache.has(L.NS, "c")


@pytest.fixture
def gemini(config, monkeypatch):
    monkeypatch.setattr(type(config), "provider", property(lambda self: "gemini"))
    config.raw.setdefault("vibes", {}).update(language_batch_size=2, daily_request_cap=50)
    asked = []

    def ask(name, inputs, schema, on_attempt):
        import json
        on_attempt()
        rows = [json.loads(x) for x in inputs["tracks"].splitlines()]
        asked.extend(r["title"] for r in rows)
        return {"tracks": [{"id": r["id"], "language": "cmn" if r["title"] == "t0" else "eng", "sure": "know"} for r in rows]
                + [{"id": 99, "language": "eng", "sure": "know"}]}

    monkeypatch.setattr("crate.ai.ask", ask)
    return asked


def test_ai_is_asked_once_and_only_when_needed(config, cache, gemini):
    tracks = [track(f"k{i}", title=f"t{i}") for i in range(5)]
    cache.set(L.NS, "k3", {"language": "spa", "from": "lyrics"})
    cache.set(L.NS, "k4", {"language": "zxx", "from": "lyrics"})  # the flag needs a second opinion
    assert L.run_ai(tracks, {}, config, cache) == {"asked": 4, "left": 0, "note": ""}
    assert sorted(gemini) == ["t0", "t1", "t2", "t4"] and cache.get(L.AI_NS, "k0")["language"] == "zho"
    assert L.run_ai(tracks, {}, config, cache)["asked"] == 0 and len(gemini) == 4


def test_ai_leaves_requests_for_sets_and_says_what_waits(config, cache, gemini):
    config.raw["vibes"]["daily_request_cap"] = 12
    out = L.run_ai([track(f"k{i}", title=f"t{i}") for i in range(10)], {}, config, cache, keep=10)
    assert out["asked"] == 4 and out["left"] == 6 and "tomorrow" in out["note"]
    assert Usage(cache, 12).used == 2


def test_an_artist_hidden_in_the_title_is_still_looked_up():
    asked = []
    http = types.SimpleNamespace(get_json=lambda url, params: asked.append(params) or [hit(EN)])
    assert L.look_up(track(artist="", title="Night Song - Some Singer"), http)["language"] == "eng"
    assert L.look_up(track(artist="", title="Nite Sng"), http, {"artist": "Some Singer", "title": "Night Song"})["language"] == "eng"
    assert asked[0] == asked[1] == {"artist_name": "Some Singer", "track_name": "Night Song"}


def test_the_cache_can_be_shared_by_threads(cache):
    from concurrent.futures import ThreadPoolExecutor

    def work(i):
        cache.set("x", str(i % 7), i)
        return cache.get("x", str(i % 7)) is not None and len(cache.all("x")) > 0

    with ThreadPoolExecutor(8) as pool:
        assert all(pool.map(work, range(400)))
