"""Tracks the first three sources miss: scrambled tags read other ways, resolved by Deezer,
iTunes as the genre of last resort, and Rekordbox sampler loops left out."""

from crate.buckets import Buckets
from crate.library import Track, is_rekordbox_sample
from crate.matching import parse, readings, score
from crate.tagger import analyze, lookup

from fakes import FakeHttp, standard_routes

DB = {
    "gunk": {"artist": "Overmono", "isrc": "GBCFB2300001", "genres": ["uk garage"], "deezer": True,
             "deezer_genres": ["Dance"], "year": 2023, "label": "XL Recordings"},
    "choose me": {"artist": "Cookie, Dave Lee", "deezer": True, "deezer_genres": ["Dance"], "year": 2019},
    "obscure tune": {"artist": "Nobody Known", "itunes_genre": "House"},
}


def find(t, config):
    found, errors = lookup(t, FakeHttp(standard_routes(DB)))
    return analyze(t, found, config, Buckets(config.settings("buckets")), errors), found


def test_readings_of_scrambled_tags():
    assert ("title - artist", "Overmono", "Gunk", "") in readings("", "Gunk - Overmono")
    assert readings("", "Hideaway - Deep Dish Radio Edit - DeLacy")[1][1:] == ("DeLacy", "Hideaway", "Deep Dish Radio Edit")
    shifted = readings("Choose Me", "Joey Negro Club Mix - Cookie Dave Lee")
    assert ("artist field is the title", "Cookie Dave Lee", "Choose Me", "Joey Negro Club Mix") in shifted
    assert readings("Ancient Blue", "Iori Wakasa")[1][1:3] == ("Iori Wakasa", "Ancient Blue")
    assert readings("Fisher", "Losing It - Extended Mix") == [("as tagged", "Fisher", "Losing It - Extended Mix", "")]


def test_names_run_together_still_match():
    assert score(parse("Cookie Dave Lee", "Choose Me"), parse("Cookie, Dave Lee", "Choose Me")) >= 0.95


def test_no_artist_tag_found_via_deezer_then_musicbrainz_by_isrc(config):
    r, found = find(Track(key="k", title="Gunk - Overmono"), config)
    assert found["deezer"]["found_as"] == "title - artist" and found["deezer"]["isrc"] == "GBCFB2300001"
    assert found["musicbrainz"]["score"] <= found["deezer"]["score"]  # never surer than the resolver
    assert r["status"] == "matched" and r["found_as"] == "title - artist"
    assert r["isrc"] == "GBCFB2300001" and r["year"] == 2023 and r["label"] == "XL Recordings"
    assert r["bucket"] and "#uk-garage" in r["genre_tags"]


def test_shifted_fields_found(config):
    r, found = find(Track(key="k", artist="Choose Me", title="Joey Negro Club Mix - Cookie Dave Lee"), config)
    assert found["deezer"]["found_as"] == "artist field is the title"
    assert r["status"] in ("matched", "needs_review")


def test_itunes_is_the_genre_of_last_resort(config):
    r, found = find(Track(key="k", artist="Nobody Known", title="Obscure Tune"), config)
    assert found["itunes"]["genres"] == ["House"]
    assert ["House", 1.0] in r["genre_inputs"]


def test_matched_tracks_skip_the_fallbacks(config):
    http = FakeHttp(standard_routes({"rain": {"artist": "Kerri Chandler", "genres": ["deep house"], "lastfm_tags": ["deep house"]}}))
    lookup(Track(key="k", artist="Kerri Chandler", title="Rain"), http)
    assert not any("deezer" in u or "itunes" in u for u in http.calls)


def test_rekordbox_sampler_loops_are_not_tracks():
    assert is_rekordbox_sample(Track(key="k", path="/Users/x/Music/rekordbox/Sampler/GROOVE CIRCUIT/PRESET/Kit/House1.wav"))
    assert is_rekordbox_sample(Track(key="k", artist="rekordbox", genre="Loop Samples"))
    assert not is_rekordbox_sample(Track(key="k", artist="Kerri Chandler", path="/Music/DJ Library/Rain.mp3"))
