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


def ears(voice=0.8, voiced=0.5, speech=0.2, spoken=0.0, words=0, clear=0, reads_as="", english=True):
    return {"v": 1, "voice": voice, "voiced": voiced, "speech": speech, "spoken": spoken, "words": words, "clear": clear, "reads_as": reads_as, "english": english}


SILENT, ENGLISH, BITS = ears(0.1, 0, 0.1), ears(words=60, clear=30, reads_as="eng"), ears(0.5, 0.05)
FOREIGN, SPANISH = ears(words=3), ears(words=30, clear=2, reads_as="spa")


def test_what_was_heard():
    from crate.listen import verdict

    assert [verdict(h) for h in (SILENT, ENGLISH, BITS, FOREIGN, SPANISH, {})] == ["none", "eng", "bits", "other", "other", ""]
    assert verdict(ears(words=20, clear=3, reads_as="eng")) == "other"  # blurred English-looking words aren't English
    assert verdict(ears(english=False)) == "unclear"  # no English model on this Mac: it can only tell that someone sings


def test_listening_beats_a_guess():
    def best(ai, heard, origin=None, lyrics=None):
        o = L.origin_with(origin or {}, lyrics or {}, ai, heard)
        return o.get("language", ""), o["language_from"]

    def ai(code, sure="guess"):
        return {"language": code, "sure": sure}

    assert best(ai("eng"), SILENT) == ("zxx", "heard")
    assert best(ai("zxx", "likely"), ENGLISH) == ("eng", "heard")
    assert best(ai("kor", "know"), ENGLISH) == ("kor", "ai")  # bilingual
    assert best(ai("zxx"), BITS) == ("zxx", "heard") and best(ai("eng", "likely"), BITS) == ("eng", "ai")
    assert best(ai("spa"), SPANISH) == ("spa", "heard")
    assert best(ai("eng"), ears(words=20, clear=3, reads_as="eng")) == ("eng", "heard")
    assert best(ai("jpn", "likely"), FOREIGN) == ("jpn", "ai")
    assert best(ai("eng", "likely"), FOREIGN) == ("eng", "guess")  # the two disagree
    flag = {"language": "zxx", "from": "lyrics"}
    assert best({}, ENGLISH, lyrics=flag) == ("eng", "heard") and best({}, None, lyrics=flag) == ("zxx", "lyrics")
    assert best(ai("eng"), SILENT, lyrics={"language": "spa", "from": "lyrics"}) == ("spa", "lyrics")


def test_whisper_settles_what_isnt_plain_english():
    def best(heard, code, p, ai=None):
        o = L.origin_with({}, {}, ai or {"language": "zxx", "sure": "guess"}, heard, {"v": 1, "language": code, "p": p, "eng": 0})
        return o["language"], o["language_from"]

    assert best(FOREIGN, "jpn", 0.9) == ("jpn", "heard") and best(FOREIGN, "eng", 0.9) == ("eng", "heard")
    assert best(FOREIGN, "jpn", 0.4)[1] == "guess" and best(FOREIGN, "eng", 0.7)[1] == "guess"
    assert best(FOREIGN, "eng", 0.7, {"language": "eng", "sure": "guess"}) == ("eng", "heard")  # it agrees with the AI
    assert best(SILENT, "eng", 0.99) == ("zxx", "heard") and best(BITS, "eng", 0.99) == ("zxx", "heard")
    korean = {"language": "kor", "sure": "know"}
    assert best(ENGLISH, "eng", 0.95, korean) == ("eng", "heard") and best(ENGLISH, "kor", 0.7, korean) == ("kor", "heard")
    assert best(FOREIGN, "kor", 0.7)[1] == "guess" and best(FOREIGN, "kor", 0.7, {"language": "kor", "sure": "guess"}) == ("kor", "heard")
    assert best(FOREIGN, "zho", 0.95, {"language": "nan", "sure": "know"}) == ("nan", "ai")  # Whisper doesn't know Taiwanese
    assert L.origin_with({"country": "JP"}, {}, {}, FOREIGN, {"language": "jpn", "p": 0.7})["language"] == "jpn"
    assert best(BITS, "spa", 0.9, {"language": "spa", "sure": "guess"}) == ("spa", "heard")


def test_who_gets_a_second_opinion():
    english = {"language": "eng", "sure": "likely"}
    assert not L.needs_whisper(ENGLISH, english, "US") and L.needs_whisper(ENGLISH, english, "JP")
    assert not L.needs_whisper(SILENT, english, "JP") and L.needs_whisper(BITS, english, "US") and not L.needs_whisper({}, {}, "")
    weak = ears(words=60, clear=14, reads_as="eng")  # mostly blurred: not plain English yet
    assert L.needs_whisper(weak, english, "US")
    assert L.origin_with({}, {}, {}, weak, {"language": "eng", "p": 0.6})["language_from"] == "heard"


def test_no_words_on_musicbrainz_can_be_overheard():
    listed = {"language": "zxx", "clues": [{"source": "musicbrainz-work", "language": "zxx"}]}
    assert L.needs_ears(listed, {}) and L.origin_with(listed, {}, {}, SILENT)["language_from"] == "musicbrainz"
    assert L.origin_with(listed, {}, {}, ENGLISH)["language"] == "eng"


def test_whisper_hears_two_stretches_and_is_optional(config, cache, tmp_path, capsys):
    import numpy as np

    from crate import tongue

    f = tmp_path / "song"
    f.write_bytes(b"x")
    starts, answers = [], [{"ja": 0.9, "en": 0.1}, {"ja": 0.5, "en": 0.5, "xx": 1}]

    def decode(path, start, seconds, rate):
        starts.append(start)
        return np.zeros(rate * 10), rate

    tracks = [track("a", path=str(f)), track("gone", path=str(tmp_path / "gone"))]
    cache.set("heard", "a", ears() | {"at": 60})
    assert "README" in tongue.tell_all(tracks, config, cache)["note"]  # no model file here
    assert tongue.tell_all(tracks, config, cache, ask=lambda audio: answers.pop(0), decode=decode)["told"] == 1
    assert starts == [60, 77] and cache.get(tongue.NS, "a") == {"v": 1, "language": "jpn", "p": 0.7, "eng": 0.3}
    assert set(tongue.CODES.values()) <= set(L.LANGUAGE_NAMES)


def test_listening_saves_numbers_never_words(config, cache, tmp_path):
    import json

    from crate import listen

    class Ear:
        def hear(self, path):
            if "broken" in path:
                return {"error": "can't open"}
            return {"voice": [[0, 0.8, 0.1], [3, 0.7, 0.1]], "at": 0, "words": [[w + " ", 0.9] for w in EN.split()]}

        def close(self):
            pass

    tracks = []
    for name in ("one", "two", "broken"):
        (tmp_path / name).write_bytes(b"x")
        tracks.append(track(name, path=str(tmp_path / name)))
    tracks.append(track("gone", path=str(tmp_path / "gone")))
    steps = []
    assert listen.listen_all(tracks, config, cache, lambda d, n: steps.append((d, n)), make_ear=Ear) == {"heard": 2, "failed": 1, "note": ""}
    assert max(steps) == (3, 3) and listen.verdict(cache.get(listen.NS, "one")) == "eng"
    assert "baby" not in json.dumps(cache.all(listen.NS))
    assert listen.listen_all(tracks[:2], config, cache, make_ear=Ear)["heard"] == 0  # heard once is enough


def test_a_stuck_listener_is_given_up_on(tmp_path, monkeypatch):
    from crate import listen

    stuck = tmp_path / "stuck"
    stuck.write_text("#!/bin/sh\nexec sleep 30\n")
    stuck.chmod(0o755)
    monkeypatch.setattr(listen, "PATIENCE", 0.3)
    ear = listen.Ear(stuck)
    assert "error" in ear.hear("/a") and "error" in ear.hear("a\nb")
    ear.close()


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


def test_the_title_can_name_the_language():
    assert L.look_up(track(title="Night Song - English ver."), None) == {"language": "eng", "from": "title"}
    assert L.look_up(track(title="Night Song (Spanish Version)"), None)["language"] == "spa"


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
