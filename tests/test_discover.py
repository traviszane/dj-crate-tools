import datetime as dt

import pytest

from crate import discover as dc
from crate import discover_sources as src
from crate.cache import open_cache
from crate.http import HttpError
from crate.library import Track

from fakes import FakeHttp

TODAY = dt.date.today().isoformat()


def lib():
    """Three house songs, one pop song, one holiday song."""
    def t(i, artist, title, label=""):
        return Track(key=f"file:{i}", artist=artist, title=title, label=label, path=f"/x/{i}.mp3")

    tracks = [t(1, "Kerri Chandler", "Rain", "Madhouse"), t(2, "Kerri Chandler & Jerome Sydenham", "Atmosphere", "Madhouse"),
              t(3, "Peggy Gou", "Starry Night (Original Mix)", "Columbia"), t(4, "Robyn", "Dancing On My Own"), t(5, "Wham!", "Last Christmas")]
    bins = ["House / Dance"] * 3 + ["Pop / Open Format", "Holiday"]
    results = {x.key: {"status": "matched", "bucket": b, "label": x.label, "genre_tags": ["#deep-house", "#electronic"], "candidates": {}}
               for x, b in zip(tracks, bins, strict=True)}
    return tracks, results


def me(config, votes=None, bins=None):
    return dc.profile(*lib(), config, dc.Likes(votes or {}), bins)


def dz(i, artist, title, **extra):
    return {"id": i, "title": title, "artist": {"id": 100 + len(artist), "name": artist}, "link": f"https://www.deezer.com/track/{i}", **extra}


SONGS = {
    1: dz(1, "Moodymann", "Shades Of Jae"), 2: dz(2, "Kerri Chandler", "Rain (Extended Mix)"), 3: dz(3, "Larry Heard", "The Sun Can't Compare"),
    4: dz(4, "Moodymann", "Shades of Jae (Karaoke Version)"), 5: dz(5, "Kerri Chandler", "Bar A Thym"), 6: dz(6, "Larry Heard", "Winterflower"),
}


def route(url, params):
    if url.endswith("/search"):
        q = params["q"]
        return {"data": [t for t in SONGS.values() if t["artist"]["name"].lower() in q.lower() and dc.fold(t["title"].split("(")[0]) in dc.fold(q)]}
    if url.endswith("/search/artist"):
        return {"data": [{"id": 9, "name": params["q"], "nb_fan": 9000}]}
    if "/artist/" in url:
        what = url.rsplit("/", 1)[1]
        if what == "related":
            return {"data": [{"id": 77, "name": "Larry Heard"}]}
        if what == "radio":
            return {"data": [SONGS[1], SONGS[2]]}
        return {"data": [SONGS[3], SONGS[6]] if "/77/" in url else [SONGS[2], SONGS[5]]}
    if url.endswith("/search/playlist"):
        return {"data": []}
    if "/track/" in url:
        t = SONGS[int(url.rsplit("/", 1)[1])]
        return {**t, "contributors": [t["artist"]], "duration": 300, "release_date": TODAY if t["id"] == 5 else "1998-05-01", "isrc": f"X{t['id']}",
                "preview": "https://cdnt-preview.dzcdn.net/a.mp3"}
    raise AssertionError(url)


@pytest.fixture
def go(config, cache):
    def go(route=route, **kw):
        tracks, results = lib()
        return dc.run(tracks, results, config, cache, make_http=lambda: FakeHttp(route, open_cache(config)), seed=1, **kw)
    return go


# --- the library profile ---

def test_profile_splits_artists_and_leaves_out_what_says_nothing(config):
    p = me(config)
    assert set(p.artists) == {"kerri chandler", "jerome sydenham", "peggy gou", "robyn"}  # Holiday isn't a taste
    assert p.artists["kerri chandler"].strength == 1 and p.bin_of("Robyn feat. X") == "Pop / Open Format"
    assert [s.name for s in p.labels] == ["Madhouse"]  # Columbia is too big to mean anything
    assert p.styles["House / Dance"][0][0] == "deep house"  # "electronic" is too broad
    assert set(me(config, bins=["Pop / Open Format"]).artists) == {"robyn"}
    assert "wham!" not in p.artists and me(config, bins=["Holiday"]).artists


def test_owned_covers_other_plain_versions_but_not_remixes(config):
    p = me(config)
    assert p.owns("Kerri Chandler", "Rain - Extended Mix") and p.owns("Peggy Gou", "Starry Night")
    assert not p.owns("Kerri Chandler", "Rain (Atjazz Remix)") and not p.owns("Kerri Chandler", "Bar A Thym")


# --- a run ---

def test_run_suggests_only_new_songs_with_reasons(go):
    out = go()
    got = {i["title"]: i for i in out["items"]}
    assert set(got) == {"Shades Of Jae", "The Sun Can't Compare", "Bar A Thym", "Winterflower"}  # no Rain, no karaoke
    assert all(i["preview"] and i["ev"][0]["why"] for i in out["items"])
    assert got["Bar A Thym"]["bin"] == "House / Dance" and got["Winterflower"]["bin"] == "House / Dance"  # most artists pointing to it are house
    assert got["Bar A Thym"]["new"] and not got["Shades Of Jae"]["new"]
    assert out["sources"]["deezer"]["found"] and "youtube" not in out["sources"]  # no key, not asked


def test_votes_hide_songs_and_teach(go, config, cache):
    items = {i["title"]: i for i in go()["items"]}
    dc.vote(cache, items["Bar A Thym"], "want")
    dc.vote(cache, items["Shades Of Jae"], "no")
    tracks, results = lib()
    st = dc.state(dc.Owned(tracks, results), config, cache)
    assert {i["title"] for i in st["items"]} == {"The Sun Can't Compare", "Winterflower"} and st["no"] == 1
    assert st["wants"][0]["title"] == "Bar A Thym" and "bandcamp.com" in st["wants"][0]["links"]["Bandcamp"]
    assert {i["title"] for i in go()["items"]} == {"The Sun Can't Compare", "Winterflower"}
    likes = dc.Likes(dc.votes(cache))
    assert likes.of_artist("Moodymann") < 1 < likes.of_artist("Kerri Chandler") and likes.of_artist("Someone Else") == 1
    # Bought: the want list says so, and it leaves the suggestions.
    tracks.append(Track(key="file:9", artist="Kerri Chandler", title="Bar A Thym (Original Mix)"))
    assert dc.state(dc.Owned(tracks, results), config, cache)["wants"][0]["have"]
    dc.vote(cache, items["Shades Of Jae"], "")
    assert dc.state(dc.Owned(tracks, results), config, cache)["no"] == 0
    with pytest.raises(ValueError):
        dc.vote(cache, {"artist": "x"}, "want")


def test_a_broken_source_never_stops_the_others(go, monkeypatch):
    monkeypatch.setenv("DISCOGS_TOKEN", "t")

    def flaky(url, params):
        if "discogs" in url:
            raise HttpError(500, url)
        return route(url, params)

    out = go(flaky)
    assert out["items"] and out["sources"]["discogs"]["error"] and not out["sources"]["deezer"]["error"]


def test_old_unseen_suggestions_fade_instead_of_vanishing(go, cache):
    first = {i["id"]: i["score"] for i in go()["items"]}
    cache.forget(src.CACHE_NS, -1)
    empty = go(lambda url, params: {"data": []})
    assert {i["id"] for i in empty["items"]} == set(first)
    assert all(i["score"] < first[i["id"]] for i in empty["items"])


def test_same_song_from_two_places_scores_higher():
    seed = dc.Seed("a", "A", "House / Dance")
    one = src._find("Moodymann", "Shades Of Jae", "deezer", src._ev("mix", "w1", seed, 0.3))
    two = src._find("Moodymann, X", "Shades of Jae (Original Mix)", "spotify", src._ev("label", "w2", seed, 0.3), date="2026-02-01")
    alone, both = dc.merge([dict(one, ev=list(one["ev"]))]), dc.merge([one, two])
    assert len(both) == 1 and both[0]["sources"] == ["deezer", "spotify"] and both[0]["date"] == "2026-02-01"
    for s in alone + both:
        dc.rate(s, dc.Likes({}))
    assert both[0]["score"] > alone[0]["score"]


def test_one_artist_cannot_fill_a_bin():
    songs = [{"artist": "A", "title": str(i), "bin": "b", "score": 1 - i / 100} for i in range(9)] + [{"artist": "B", "title": "x", "bin": "b", "score": 0.1}]
    assert [s["title"] for s in dc.best_per_bin(songs, 5, 2)] == ["0", "1", "x"]


# --- tracklists ---

SET = """Subscribe for more! Follow DJ X - https://instagram.com/x
Tracklist:
[00:00] Kerri Chandler - Rain (Original Mix) [Madhouse]
04:12 Peggy Gou – Starry Night
3. Moodymann - Shades Of Jae
01:10:05 - Larry Heard - The Sun Can't Compare (Dub Mix)
05) ID - ID
12:00 Robyn & Kleerup - With Every Heartbeat
Booking - agent@x.com
Recorded at Printworks - London"""


def test_tracklist_text_is_read_and_noise_is_not():
    want = [("Kerri Chandler", "Rain (Original Mix)"), ("Peggy Gou", "Starry Night"), ("Moodymann", "Shades Of Jae"),
            ("Larry Heard", "The Sun Can't Compare (Dub Mix)"), ("Robyn & Kleerup", "With Every Heartbeat")]
    assert src.parse_tracklist(SET, strict=True) == want
    assert src.parse_tracklist("Moodymann - Shades Of Jae 12:31\n2 Bad Mice - Bombscare\n808 State - Pacific") == [
        ("Moodymann", "Shades Of Jae"), ("2 Bad Mice", "Bombscare"), ("808 State", "Pacific")]
    assert src.parse_tracklist("Just a comment - nice one https://x.y") == []


def test_check_tracklist_says_what_you_have(config):
    tracks, results = lib()
    out = dc.check_tracklist(SET, dc.Owned(tracks, results), config)
    assert {s["title"]: s["have"] for s in out["songs"]} == {
        "Rain (Original Mix)": "yes", "Starry Night": "yes", "Shades Of Jae": "no", "The Sun Can't Compare (Dub Mix)": "no", "With Every Heartbeat": "no"}
    assert out["songs"][0]["yours"]["key"] == "file:1"
    with pytest.raises(ValueError, match="YouTube key"):
        dc.check_tracklist("https://youtu.be/abcdefghijk", dc.Owned(tracks, results), config)
    with pytest.raises(ValueError, match="No songs"):
        dc.check_tracklist("hello", dc.Owned(tracks, results), config)


# --- the sources that need a key ---

def web(config, route):
    return src.Web(lambda: FakeHttp(route, open_cache(config)), workers=1)


OPTS = dc.DEFAULTS | {"youtube_searches": 4}


def test_youtube_sets_from_descriptions_and_comments(config, monkeypatch):
    monkeypatch.setenv("YOUTUBE_API_KEY", "secret-key")
    seen = []

    def yt(url, params):
        seen.append((url, params))
        if url.endswith("/search"):
            return {"items": [{"id": {"videoId": "vid00000001"}}, {"id": {"videoId": "vid00000002"}}]}
        if url.endswith("/videos"):
            return {"items": [{"id": "vid00000001", "snippet": {"title": "House set", "description": SET}},
                              {"id": "vid00000002", "snippet": {"title": "No list", "description": "enjoy"}}]}
        return {"items": [{"snippet": {"topLevelComment": {"snippet": {"textDisplay": SET.replace("Moodymann", "Theo Parrish")}}}}]}

    p = me(config)
    finds = src.youtube(web(config, yt), p.artist_seeds(5), p, OPTS, lambda: None)
    jae = [f for f in finds if f["title"] == "Shades Of Jae"]
    assert {f["artist"] for f in jae} == {"Moodymann", "Theo Parrish"} and jae[0]["url"].startswith("https://www.youtube.com/watch?v=")
    assert "House set" in jae[0]["ev"][0]["why"] and "2 songs you have" in jae[0]["ev"][0]["why"] and jae[0]["ev"][0]["bin"] == "House / Dance"
    assert "secret-key" not in repr(seen)  # the key never travels in the address


def test_youtube_limit_is_reported_plainly(config, monkeypatch):
    monkeypatch.setenv("YOUTUBE_API_KEY", "k")

    def full(url, params):
        raise HttpError(403, url, '{"reason": "quotaExceeded"}')

    p = me(config)
    with pytest.raises(src.SourceStopped, match="limit is used up"):
        src.youtube(web(config, full), p.artist_seeds(5), p, OPTS, lambda: None)


def test_youtube_links():
    for u in ("https://www.youtube.com/watch?v=abcdefghijk&t=3", "https://youtu.be/abcdefghijk?si=1", "https://www.youtube.com/watch?app=x&v=abcdefghijk"):
        assert src.youtube_id(u) == "abcdefghijk"
    assert src.youtube_id("https://evil.example/abcdefghijk") == ""


def test_soundcloud_related_and_mixes(config, monkeypatch):
    monkeypatch.setenv("SOUNDCLOUD_CLIENT_ID", "a")
    monkeypatch.setenv("SOUNDCLOUD_CLIENT_SECRET", "b")
    monkeypatch.setattr(src, "_app_token", lambda source: "tok")

    def sc(url, params):
        if url.endswith("/related"):
            return {"collection": [{"title": "Theo Parrish - Falling Up", "duration": 300_000, "permalink_url": "https://soundcloud.com/a/b", "user": {"username": "u"}},
                                   {"title": "2 hour mix", "duration": 7_200_000}, {"title": "Solo", "duration": 200_000, "user": {"username": "Someone"}}]}
        if "duration[from]" in params:
            return {"collection": [{"title": "Boiler", "description": SET, "permalink_url": "https://soundcloud.com/mix"}]}
        return {"collection": [{"urn": "soundcloud:tracks:1", "title": "Kerri Chandler - Rain", "user": {}}]}

    p = me(config)
    finds = src.soundcloud(web(config, sc), [p.artists["kerri chandler"]], p, OPTS, lambda: None)
    names = {(f["artist"], f["title"], f["ev"][0]["kind"]) for f in finds}
    assert {("Theo Parrish", "Falling Up", "related"), ("Someone", "Solo", "related"), ("Moodymann", "Shades Of Jae", "set")} <= names
    assert not any("mix" in f["title"] for f in finds)


def test_spotify_new_on_your_labels(config, monkeypatch):
    monkeypatch.setenv("SPOTIFY_CLIENT_ID", "a")
    monkeypatch.setenv("SPOTIFY_CLIENT_SECRET", "b")
    monkeypatch.setattr(src, "_app_token", lambda source: "tok")

    def sp(url, params):
        name = "Theo Parrish" if params["q"].startswith("label:") else "Somebody Else"
        return {"tracks": {"items": [{"name": "New One", "artists": [{"name": name}], "album": {"release_date": TODAY},
                                      "external_urls": {"spotify": "https://open.spotify.com/track/1"}, "external_ids": {"isrc": "Q"}}]}}

    p = me(config)
    finds = src.spotify(web(config, sp), p.artist_seeds(5), p, OPTS, lambda: None)
    assert [(f["artist"], f["ev"][0]["kind"], f["date"]) for f in finds] == [("Theo Parrish", "label", TODAY)]  # wrong artist dropped


def test_discogs_records_become_songs(config, monkeypatch):
    monkeypatch.setenv("DISCOGS_TOKEN", "t")

    def dg(url, params):
        if url.endswith("/search"):
            return {"results": [{"title": "Moodymann - EP", "resource_url": "https://api.discogs.com/releases/1", "uri": "/release/1", "year": "2026",
                                 "community": {"have": 1200}}, {"title": "Various - Comp", "resource_url": "https://api.discogs.com/releases/2"}]}
        assert url.endswith("/1")
        return {"artists": [{"name": "Moodymann (2)"}], "tracklist": [{"title": "Shades Of Jae", "type_": "track"}, {"title": "Side B", "type_": "heading"}]}

    p = me(config)
    finds = src.discogs(web(config, dg), [], p, OPTS, lambda: None)
    assert [(f["artist"], f["title"], f["url"]) for f in finds] == [("Moodymann", "Shades Of Jae", "https://www.discogs.com/release/1")]


def test_deezer_busy_answers_are_never_saved(config, cache, monkeypatch):
    monkeypatch.setattr(src.time, "sleep", lambda s: None)
    answers = [{"error": {"code": 4}}, {"data": [1]}]
    w = web(config, lambda url, params: answers.pop(0))
    assert w.get(f"{src.DEEZER}/x") == {"data": [1]} == w.get(f"{src.DEEZER}/x") and not answers


def test_preview_links_only_from_deezer():
    def http(url):
        return FakeHttp(lambda u, p: {"preview": url})

    good = "https://cdnt-preview.dzcdn.net/api/1.mp3?x=1"
    assert dc.preview_url(http(good), 5) == good
    for bad in ("http://cdnt-preview.dzcdn.net/1.mp3", "https://dzcdn.net.evil.example/1.mp3", "https://127.0.0.1/", "file:///etc/hosts", ""):
        assert dc.preview_url(http(bad), 5) == ""


def test_want_list_feeds_the_buy_list(config, cache):
    from crate.buylist import build

    dc.vote(cache, {"artist": "Moodymann", "title": "Shades Of Jae"}, "want")
    dc.vote(cache, {"artist": "Kerri Chandler", "title": "Rain"}, "want")
    tracks, _ = lib()
    out = build(["wants"], config, cache, library=tracks, audit=False)
    assert {(i["title"], i["category"]) for i in out["items"]} == {("Shades Of Jae", "missing"), ("Rain", "own_hq")}


def test_artists_that_several_of_yours_point_to_come_first(config):
    p = me(config)
    links = {"kerri chandler": {"id": 1, "related": [[7, "Only One"], [8, "Larry Heard"], [9, "Peggy Gou"]]},
             "peggy gou": {"id": 2, "related": [[8, "Larry Heard"]]}, "robyn": {"id": 3, "related": [[5, "Kleerup"]]}, "unknown": {"id": None, "related": []}}
    got = src.similar_artists(links, p, 10)
    assert [x["name"] for x in got if x["bin"] == "House / Dance"] == ["Larry Heard", "Only One"]  # Peggy Gou is owned
    assert {x["bin"] for x in got} == {"House / Dance", "Pop / Open Format"} and got[0]["w"] > 0.5


def test_clues_about_someone_else_with_the_same_name_are_dropped(config):
    p = me(config)
    p.deezer_ids["robyn"] = 1
    track = {"artist": {"id": 2}, "contributors": [{"id": 2, "name": "Robyn"}], "album": {"id": 4}}
    w = web(config, lambda url, params: {"label": "Another Label", "genres": {"data": [{"name": "Dance"}]}})

    def ev(kind, key):
        return {"kind": kind, "seed": key, "why": "", "bin": "b", "w": 0.3}

    song = {"ev": [ev("new-by-artist", "robyn"), ev("label", "label:madhouse records"), ev("mix", "robyn")]}
    dc.check_clues(w, song, track, p)
    assert [e["kind"] for e in song["ev"]] == ["mix"] and song["genres"] == ["Dance"]
    song = {"ev": [ev("new-by-artist", "robyn"), ev("label", "label:another label records")]}
    dc.check_clues(w, song, {**track, "artist": {"id": 1}}, p)
    assert len(song["ev"]) == 2
