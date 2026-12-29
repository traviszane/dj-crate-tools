import json
import xml.etree.ElementTree as ET

import numpy as np

import pytest

from crate import beatkey as bk
from crate import setbuilder as sb
from crate.library import Track

ANY = {"genres": [], "decades": [], "countries": [], "languages": [], "both": False, "share": 1.0}
GENRES = ["House / Dance", "Pop / Open Format", "Holiday", "house", "disco", "pop", "melodic-house"]


def song(i, **kw):
    d = dict(key=f"s{i}", artist=f"Artist {i}", title=f"Song {i}", bin="House / Dance", styles=["#house"], year=2020, bpm=120 + i % 8,
             camelot=f"{i % 12 + 1}A", energy=float(i * 37 % 100), role=["opener", "maintainer", "booster", "reset", "peak"][i % 5], also=[],
             role_from="ai", duration=240.0, in_rekordbox=True) | kw
    d.setdefault("sound", d["energy"])
    return sb.Song(**d, artists=frozenset({d["artist"].lower()}), name=d["title"].lower())


@pytest.fixture
def crate_songs():
    return [song(i) for i in range(300)]


def brief(config, **kw):
    return sb.clean_brief(kw, GENRES, config)


def build(songs, b, config, cache, **kw):
    return sb.build_set(songs, b, config, cache, use_ai=False, **kw)


# --- tempo and key ---

def test_camelot_wheel():
    assert [bk.parse_key(k) for k in ("Am", "C", "Abm", "G#m", "F#", "Gb", "Dm", "8a", "12B", "E minor", "")] == \
        ["8A", "8B", "1A", "1A", "2B", "2B", "7A", "8A", "12B", "9A", ""]
    assert bk.key_distance("8A", "8B") == 1 and bk.key_distance("12A", "1A") == 1 and bk.key_distance("8A", "2A") == 6


@pytest.mark.parametrize("bpm", [88, 124, 127.5, 140])
def test_tempo_of_a_drum_loop(bpm):
    t = np.arange(bk.RATE * 60) / bk.RATE
    beat = t * bpm / 60
    rng = np.random.default_rng(1)
    kick = np.sin(2 * np.pi * 55 * t) * np.exp(-(beat % 1) * 9)
    hat = rng.normal(size=len(t)) * np.exp(-((beat + 0.5) % 1) * 25) * 0.3
    snare = rng.normal(size=len(t)) * np.exp(-((beat + 1) % 2) * 12) * 0.5
    got, clear = bk.tempo((kick + hat + snare).astype(np.float32))
    assert abs(got - bpm) < 0.3 and clear > 0.3


def test_key_of_a_chord_progression():
    t = np.arange(bk.RATE * 4) / bk.RATE

    def chord(*midi):
        return sum(np.sin(2 * np.pi * 440 * 2 ** ((m - 69) / 12) * t) / (h + 1) for h in range(1) for m in midi)
    x = np.concatenate([chord(57, 60, 64), chord(62, 65, 69), chord(64, 68, 71), chord(57, 60, 64)] * 2)  # Am Dm E Am
    assert bk.find_key(bk.chroma(x.astype(np.float32)))[0] == "8A"


def test_rekordbox_values_win(cache):
    cache.set("beatkey", "/m/a.mp3", {"bpm": 90.0, "key": "1A"})
    t = Track(key="a", path="/m/a.mp3")
    assert bk.beatkey_of(t, cache) == {"bpm": 90.0, "key": "1A", "from": "measured"}
    t.bpm, t.tonality = 124.0, "Am"
    assert bk.beatkey_of(t, cache) == {"bpm": 124.0, "key": "8A", "from": "rekordbox"}


# --- the brief ---

def test_a_brief_is_always_safe(config):
    b = sb.clean_brief({"minutes": 99999, "shape": "<script>", "place": 5, "legs": [{"genres": ["Disco", "made up"], "decades": ["1980s", "x"], "share": "?"}, 3],
                        "avoid": "pop", "energy": "loud", "bpm_min": 130, "bpm_max": 120, "evil": 1, "include": [None, "x" * 500]}, GENRES, config)
    assert b["minutes"] == 480 and b["shape"] == "journey" and b["place"] == "" and b["avoid"] == [] and b["energy"] == 0
    assert b["legs"] == [ANY | {"genres": ["disco"], "decades": ["1980s"]}]
    assert (b["bpm_min"], b["bpm_max"]) == (120, 130) and "evil" not in b and max(map(len, b["include"])) <= 80
    assert sb.clean_brief({}, GENRES, config)["legs"] == [ANY]


def test_plain_reading_without_ai(config, cache):
    b, ai = sb.read_prompt("2 hour warm up for a club, house into disco, 80s, 118-124 bpm", None, GENRES, config, cache)
    assert not ai and b["minutes"] == 120 and b["shape"] == "warmup" and b["place"] == "club"
    assert [x["genres"] for x in b["legs"]] == [["House / Dance"], ["disco"]] and b["legs"][0]["decades"] == ["1980s"]
    assert (b["bpm_min"], b["bpm_max"]) == (118, 124)
    changed, _ = sb.read_prompt("make it 90 minutes", b, GENRES, config, cache)
    assert changed["minutes"] == 90 and changed["legs"] == b["legs"] and changed["place"] == "club"


# --- the set ---

@pytest.mark.parametrize("shape", ["journey", "warmup", "build", "peak", "steady", "closing"])
@pytest.mark.parametrize("minutes", [30, 90, 240])
def test_every_shape_fills_the_time_and_keeps_the_rules(shape, minutes, crate_songs, config, cache):
    out = build(crate_songs, brief(config, shape=shape, minutes=minutes), config, cache)
    keys = [s["key"] for s in out["songs"]]
    assert len(set(keys)) == len(keys) and abs(out["minutes"] - minutes) <= 4
    assert out["smooth"] >= 0.85 * out["moves"]
    got, want = [s["energy"] for s in out["songs"]], [s["target"] for s in out["songs"]]
    assert np.mean(np.abs(np.subtract(got, want))) < 14


def test_energy_follows_the_shape(crate_songs, config, cache):
    e = [s["energy"] for s in build(crate_songs, brief(config, shape="build", minutes=90), config, cache)["songs"]]
    assert np.mean(e[-4:]) > np.mean(e[:4]) + 35
    dinner = build(crate_songs, brief(config, shape="steady", place="dinner"), config, cache)["songs"]
    assert np.mean([s["energy"] for s in dinner]) < 40


def test_genres_play_in_order(config, cache):
    songs = [song(i, styles=["#house"] if i % 2 else ["#nu-disco"]) for i in range(300)]
    out = build(songs, brief(config, minutes=90, legs=[{"genres": ["house"], "share": 1}, {"genres": ["disco"], "share": 1}]), config, cache)
    kinds = [songs[int(s["key"][1:])].styles[0] for s in out["songs"]]
    flip = kinds.index("#nu-disco")
    assert set(kinds[:flip]) == {"#house"} and set(kinds[flip:]) == {"#nu-disco"} and 0.35 < flip / len(kinds) < 0.65


def test_one_artist_does_not_take_over(config, cache):
    songs = [song(i, artist="Same Star" if i < 200 else f"Other {i}") for i in range(300)]
    out = build(songs, brief(config, minutes=90), config, cache)
    at = [i for i, s in enumerate(out["songs"]) if s["artist"] == "Same Star"]
    assert len(at) <= 2 and all(b - a > 8 for a, b in zip(at, at[1:], strict=False))


def test_two_versions_of_a_song_never_both_play(config, cache):
    songs = [song(i, artist="Duo", title="Only Song" if i % 2 else f"Song {i}") for i in range(40)]
    songs += [song(i) for i in range(100, 140)]
    out = build(songs, brief(config, minutes=120), config, cache)
    assert sum(s["title"] == "Only Song" for s in out["songs"]) <= 1


def test_locked_songs_stay_and_removed_songs_go(crate_songs, config, cache):
    b = brief(config, minutes=60)
    out = build(crate_songs, b, config, cache)
    gone = out["songs"][2]["key"]
    again = build(crate_songs, b, config, cache, locked={0: "s42", 5: "s7"}, avoid_keys=[gone], seed=3)
    keys = [s["key"] for s in again["songs"]]
    assert keys[0] == "s42" and keys[5] == "s7" and gone not in keys and len(set(keys)) == len(keys)


def test_holiday_songs_only_when_asked(config, cache):
    songs = [song(i, bin="Holiday" if i % 3 == 0 else "House / Dance") for i in range(200)]
    assert all(s["bin"] != "Holiday" for s in build(songs, brief(config), config, cache)["songs"])
    asked = build(songs, brief(config, legs=[{"genres": ["Holiday"]}]), config, cache)
    assert all(s["bin"] == "Holiday" for s in asked["songs"])


def test_small_library_says_so(config, cache):
    songs = [song(i) for i in range(6)] + [song(50 + i, styles=["#disco"]) for i in range(3)]
    out = build(songs, brief(config, minutes=120, legs=[{"genres": ["disco"]}]), config, cache)
    assert len(out["songs"]) == 9 and any("Only 3 songs fit Disco" in n for n in out["notes"]) and any("ran out" in n for n in out["notes"])
    with pytest.raises(ValueError, match="No songs are ready"):
        build([], brief(config), config, cache)


def test_anthems_wait_for_the_end(crate_songs, config, cache):
    out = build(crate_songs, brief(config, minutes=90, peaks="end"), config, cache)
    where = [i / len(out["songs"]) for i, s in enumerate(out["songs"]) if s["role"] == "peak"]
    assert where and min(where) >= 0.7
    assert not [s for s in build(crate_songs, brief(config, peaks="none"), config, cache)["songs"] if s["role"] == "peak"]


def test_songs_asked_for_by_name_are_in(crate_songs, config, cache):
    out = build(crate_songs, brief(config, include=["Artist 77 - Song 77", "Nobody - Nothing"]), config, cache)
    assert "s77" in [s["key"] for s in out["songs"]] and any("Nobody" in n for n in out["notes"])


def test_an_artist_asked_for_gets_a_song(crate_songs, config, cache):
    for seed in range(5):
        out = build(crate_songs, brief(config, include=["Artist 123"], minutes=30), config, cache, seed=seed)
        assert "Artist 123" in [s["artist"] for s in out["songs"]]


def test_transitions_in_words():
    a = song(0, bpm=124, camelot="8A")
    assert sb.transition(a, song(1, bpm=125, camelot="9A"))["grade"] == "smooth"
    assert sb.transition(a, song(1, bpm=125, camelot="2A"))["grade"] == "careful"
    assert sb.transition(a, song(1, bpm=100, camelot="8A"))["grade"] == "cut"
    half = sb.transition(a, song(1, bpm=62, camelot="8A"))
    assert half["tempo"] == "half / double time" and half["gap"] == 0


def test_swaps_fit_between_their_neighbours(crate_songs, config, cache):
    b = brief(config, minutes=60)
    keys = [s["key"] for s in build(crate_songs, b, config, cache)["songs"]]
    alts = sb.alternatives(crate_songs, b, keys, 4, config, cache)
    assert len(alts) == 8 and not {a["key"] for a in alts} & set(keys)
    assert sum(a["into"]["grade"] in ("smooth", "fine") for a in alts) >= 6


# --- the AI's part ---

def test_ai_only_rates_owned_songs(crate_songs, config, cache, monkeypatch):
    monkeypatch.setenv("APP_PROVIDER", "gemini")
    calls = []

    def fake(prompt, inputs, schema, on_attempt=None):
        on_attempt()
        rows = [json.loads(x) for x in inputs["songs"].splitlines()]
        calls.append(len(rows))
        return {"songs": [{"id": r["id"], "year": 0, "lift": 5, "spot": "any", "fit": 10 if int(r["title"].split()[1]) % 2 else 0} for r in rows] + [{"id": 9999, "fit": 10, "lift": 5, "spot": "any", "year": 0}]}

    monkeypatch.setattr(sb, "ask", fake)
    b = brief(config, minutes=60, vibe="odd songs only")
    out = sb.build_set(crate_songs, b, config, cache)
    odd = [int(s["key"][1:]) % 2 for s in out["songs"]]
    assert out["ai"] and np.mean(odd) > 0.85 and calls == [126]
    sb.build_set(crate_songs, b, config, cache, seed=1)
    assert len(calls) == 1  # the same request is not asked twice


def test_set_survives_ai_failing(crate_songs, config, cache, monkeypatch):
    monkeypatch.setenv("APP_PROVIDER", "gemini")

    def broken(*a, **k):
        raise TimeoutError("slow")
    monkeypatch.setattr(sb, "ask", broken)
    out = sb.build_set(crate_songs, brief(config), config, cache)
    assert out["songs"] and not out["ai"] and any("Gemini didn't answer" in n for n in out["notes"])
    b, ai = sb.read_prompt("an hour of disco", None, GENRES, config, cache)
    assert not ai and b["legs"][0]["genres"] == ["disco"]


def test_export_keeps_the_order(config):
    tracks = [Track(key=f"k{i}", path=f"/m/{i}.mp3", title=f"T{i}", artist="A") for i in range(5)]
    out = sb.export_set("My / set\n", ["k3", "k0", "k4"], tracks, config)
    assert out["name"] == "My set" and out["songs"] == 3
    root = ET.parse(out["path"]).getroot()
    names = {t.get("TrackID"): t.get("Name") for t in root.iter("TRACK") if t.get("Name")}
    node = next(n for n in root.iter("NODE") if n.get("Name") == "My set")
    assert [names[t.get("Key")] for t in node.iter("TRACK")] == ["T3", "T0", "T4"]
    assert "POSITION_MARK" not in ET.tostring(root, encoding="unicode")


def test_year_learned_from_ai_only_moves_back(crate_songs, config, cache, monkeypatch):
    monkeypatch.setenv("APP_PROVIDER", "gemini")

    def fake(prompt, inputs, schema, on_attempt=None):
        rows = [json.loads(x) for x in inputs["songs"].splitlines()]
        return {"songs": [{"id": r["id"], "fit": 8, "lift": 5, "spot": "any", "year": 1972 if int(r["title"].split()[1]) % 2 else 2030} for r in rows]}
    monkeypatch.setattr(sb, "ask", fake)
    out = sb.build_set(crate_songs, brief(config, minutes=60, legs=[{"genres": [], "decades": ["2020s"]}]), config, cache)
    assert {s["year"] for s in out["songs"]} == {2020}  # the 1972 ones are out, 2030 was ignored


def test_tempo_limits_mean_what_they_say(config, cache):
    songs = [song(i, bpm=60 + i % 90) for i in range(400)]
    top = build(songs, brief(config, bpm_max=126, minutes=120), config, cache)
    assert max(s["bpm"] for s in top["songs"]) <= 126.5
    both = build(songs, brief(config, bpm_min=70, bpm_max=75), config, cache)
    assert all(70 <= s["bpm"] <= 75 or 140 <= s["bpm"] <= 150 for s in both["songs"])


def test_names_with_commas_and_crowds_that_want_hits(config, cache):
    songs = [song(i, fame=float(i % 2)) for i in range(300)] + [song(900, artist="Earth, Wind & Fire, The", title="September", bin="Other", styles=[])]
    b = brief(config, place="wedding", include=["Earth, Wind & Fire - September"], legs=[{"genres": ["house"]}])
    out = build(songs, b, config, cache)
    assert "s900" in [s["key"] for s in out["songs"]]
    famous = [int(s["key"][1:]) % 2 for s in out["songs"] if s["key"] != "s900"]
    assert np.mean(famous) > 0.85


def test_crowd_reaction_beats_loudness():
    quiet_anthem, loud_filler = song(1, energy=30.0, sound=30.0, role="opener", role_from="sound"), song(2, energy=90.0, sound=90.0, role_from="sound")
    sb.learn([quiet_anthem, loud_filler], {"s1": {"lift": 10}, "s2": {"lift": 4, "year": 1999}})
    assert quiet_anthem.energy > loud_filler.energy and quiet_anthem.role == "peak"
    assert loud_filler.role != "peak" and loud_filler.year == 1999
    sb.learn([quiet_anthem], {"s1": {"lift": 10}})
    assert quiet_anthem.energy < 75  # learning twice doesn't push it further


def test_writing_tags_does_not_measure_again(tmp_path, cache, monkeypatch):
    f = tmp_path / "a.mp3"
    f.write_bytes(b"x" * 100)
    monkeypatch.setattr(bk, "_file", lambda *a: {"bpm": 120.0, "key": "8A"})
    t = Track(key="a", path=str(f), duration=200)
    assert bk.measure_all([t], {}, cache) == 1
    f.write_bytes(b"x" * 150)  # new tags
    assert bk.measure_all([t], {}, cache) == 0


def test_openers_and_closers_are_placed_on_purpose(crate_songs, config, cache, monkeypatch):
    monkeypatch.setenv("APP_PROVIDER", "gemini")
    seen, picks = [], {}

    def fake(prompt, inputs, schema, on_attempt=None):
        seen.append(inputs["brief"])
        rows = [json.loads(x) for x in inputs["songs"].splitlines()]
        picks.update({r["title"]: "first" if i == 3 else "last" for i, r in enumerate(rows[:8]) if i in (3, 7)})
        return {"songs": [{"id": r["id"], "fit": 8, "lift": 5, "year": 0, "spot": picks.get(r["title"], "any")} for r in rows]}
    monkeypatch.setattr(sb, "ask", fake)
    out = sb.build_set(crate_songs, brief(config, minutes=60, avoid_artists=["Nobody"]), config, cache)
    assert picks[out["songs"][0]["title"]] == "first" and picks[out["songs"][-1]["title"]] == "last"
    assert "Not wanted: " in seen[0]


def test_requested_songs_are_not_burned_first(config, cache):
    songs = [song(i) for i in range(300)] + [song(900, artist="Whitney Houston", title="Dance", energy=20.0, role="opener")]
    for shape in ("journey", "peak"):
        keys = [s["key"] for s in build(songs, brief(config, shape=shape, minutes=90, include=["Whitney Houston"]), config, cache)["songs"]]
        assert 0.2 * len(keys) <= keys.index("s900") < len(keys) - 1


# --- country and language ---

def leg_of(config, **kw):
    return brief(config, legs=[kw])["legs"][0]


def test_countries_and_languages_are_known_codes(config):
    leg = leg_of(config, countries=["JP", "<b>", 3], languages=["jpn", "mul", "klingon"], both=True)
    assert leg["countries"] == ["JP"] and leg["languages"] == ["jpn"] and leg["both"]
    assert not leg_of(config, countries=["JP"], both=True)["both"]  # both needs two sides


@pytest.mark.parametrize("text, genres, countries, languages", [
    ("set of japanese house songs upbeat", ["house"], ["JP"], ["jpn"]),
    ("house sung in Spanish", ["house"], [], ["spa"]),
    ("disco from South Africa", ["disco"], ["ZA"], []),
    ("Brazilian or Korean pop", ["pop"], ["KR", "BR"], ["kor", "por"]),
    ("french house for a club", ["french-house"], [], []),
])
def test_plain_reading_of_where_songs_are_from(config, cache, text, genres, countries, languages):
    b, _ = sb.read_prompt(text, None, [*GENRES, "french-house"], config, cache)
    leg = b["legs"][0]
    assert set(leg["countries"]) == set(countries) and set(leg["languages"]) == set(languages)
    assert set(genres) <= {{"House / Dance": "house", "Pop / Open Format": "pop"}.get(g, g) for g in leg["genres"]}


def test_plain_reading_keeps_places_with_their_part_of_the_set(config, cache):
    b, _ = sb.read_prompt("japanese house into french disco", None, GENRES, config, cache)
    assert [x["countries"] for x in b["legs"]] == [["JP"], ["FR"]]
    changed, _ = sb.read_prompt("make it korean", b, GENRES, config, cache)
    assert [(x["genres"], x["countries"]) for x in changed["legs"]] == [(b["legs"][0]["genres"], ["KR"]), (["disco"], ["KR"])]


def test_where_it_is_from_is_a_rule(config, cache):
    songs = [song(i, country=["JP", "GB", ""][i % 3], language="jpn" if i % 30 == 2 else "") for i in range(300)]
    out = build(songs, brief(config, legs=[{"genres": ["house"], "countries": ["JP"], "languages": ["jpn"]}]), config, cache)
    assert 57 <= out["minutes"] <= 63 and all(r["country"] == "JP" or r["language"] == "jpn" for r in out["songs"]) and not out["notes"]
    keys = [r["key"] for r in out["songs"]]
    by_key = {s.key: s for s in songs}
    swaps = sb.alternatives(songs, out["brief"], keys, 4, config, cache)
    assert swaps and all(by_key[a["key"]].country == "JP" or by_key[a["key"]].language == "jpn" for a in swaps)
    both = build([song(i, country="JP" if i % 2 else "GB", language="jpn" if i % 3 else "eng") for i in range(300)],
                 brief(config, legs=[{"countries": ["JP"], "languages": ["eng"], "both": True}]), config, cache)
    assert all(r["country"] == "JP" and r["language"] == "eng" for r in both["songs"])


def test_too_few_songs_make_a_shorter_set_and_say_so(config, cache):
    songs = [song(i, country="KR" if i < 5 else "GB") for i in range(300)]
    out = build(songs, brief(config, legs=[{"genres": ["house"], "countries": ["KR"]}]), config, cache)
    assert len(out["songs"]) == 5 and all(r["country"] == "KR" for r in out["songs"])
    assert any("You have 5 songs" in n and "from Korea" in n for n in out["notes"]) and out["brief"]["minutes"] == 60
    # A short first part doesn't stop the second one from playing.
    two = build(songs, brief(config, legs=[{"countries": ["KR"]}, {"countries": ["GB"]}]), config, cache)
    from_ = [r["country"] for r in two["songs"]]
    assert from_[0] == "KR" and from_.count("GB") >= 7 and from_ == sorted(from_, reverse=True)
    assert len(build(songs, brief(config, legs=[{"countries": ["PE"]}, {"countries": ["GB"]}]), config, cache)["songs"]) >= 8
    with pytest.raises(ValueError, match="Peru"):
        build(songs, brief(config, legs=[{"countries": ["PE"]}]), config, cache)
    one = build([song(0, country="PE"), *songs], brief(config, legs=[{"countries": ["PE"]}]), config, cache)
    assert len(one["songs"]) == 1


def test_a_song_takes_its_artists_country_when_unknown():
    songs = [song(1, artist="Akiko Yano", country="JP"), song(2, artist="Akiko Yano, Someone", language="zho"), song(3, artist="Nobody")]
    sb.fill_countries(songs)
    assert (songs[1].country, songs[1].language) == ("JP", "jpn") and songs[2].country == ""


def test_gaps_are_filled_from_close_genres_only(config, cache):
    techno = [song(i, bin="Techno / Trance", styles=["#techno"], country="GB") for i in range(60)] + [song(60, bin="Pop", styles=["#techno"])]
    there = [song(70 + i, bin="Techno / Trance" if i < 6 else "Pop", styles=["#techno"] if i < 2 else [], country="KR") for i in range(40)]
    b = sb.clean_brief({"legs": [{"genres": ["techno"], "countries": ["KR"]}]}, [*GENRES, "techno"], config)
    out = build(techno + there, b, config, cache)
    assert len(out["songs"]) == 6 and {r["bin"] for r in out["songs"]} == {"Techno / Trance"}


def test_a_nationality_means_from_there_or_sung_in_it_whatever_the_ai_says(config, cache, monkeypatch):
    monkeypatch.setattr(type(config), "provider", property(lambda self: "gemini"))
    reply = {"legs": [{"genres": ["house"], "decades": [], "countries": ["JP"], "languages": [], "both": False, "share": 1}]}
    monkeypatch.setattr(sb, "ask", lambda *a, **k: json.loads(json.dumps(reply)))
    assert sb.read_prompt("japanese house", None, GENRES, config, cache)[0]["legs"][0]["languages"] == ["jpn"]
    assert sb.read_prompt("house from japan", None, GENRES, config, cache)[0]["legs"][0]["languages"] == []


def test_instrumental_sets(config):
    read = lambda text: sb.read_prompt_offline(text, GENRES, config)["legs"][0]
    assert read("instrumental house")["languages"] == ["zxx"] and read("house with no vocals")["languages"] == ["zxx"]
    leg = read("japanese instrumental house")
    assert (leg["countries"], leg["languages"], leg["both"]) == (["JP"], ["zxx"], True)
    assert sb.origin_text(leg) == "from Japan and with no words"
    assert sb.origin_text({"countries": [], "languages": ["spa", "zxx"], "both": False}) == "sung in Spanish or with no words"
