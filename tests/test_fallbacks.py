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


# --- fixing scrambled Artist/Title ------------------------------------------------------------

from crate.matching import fixed_tags  # noqa: E402
from crate.tagger import apply_decision, plan_track  # noqa: E402


def test_fixed_tags_keep_the_mix_from_the_file():
    assert fixed_tags("DeLacy", "Hideaway", "Deep Dish Radio Edit") == ("DeLacy", "Hideaway (Deep Dish Radio Edit)")
    assert fixed_tags("Cookie, Dave Lee", "Choose Me (Joey Negro Club Mix)", "Joey Negro Club Mix") == \
        ("Cookie, Dave Lee", "Choose Me (Joey Negro Club Mix)")
    assert fixed_tags("Overmono", "Gunk", "") == ("Overmono", "Gunk")


def test_fix_is_offered_but_written_only_when_accepted(config):
    t = Track(key="k", title="Gunk - Overmono")
    r, _ = find(t, config)
    assert r["tag_fix"] == {"artist": "Overmono", "title": "Gunk"}
    b = Buckets(config.settings("buckets"))
    plan = plan_track(t, r, None, {}, b, set())
    assert plan["fix"] == r["tag_fix"] and "artist" not in plan["set"] and "title" not in plan["set"]
    plan = plan_track(t, apply_decision(r, {"fix_tags": True}), None, {}, b, set())
    assert plan["set"]["artist"] == "Overmono" and plan["set"]["title"] == "Gunk"
    # Written already, Rekordbox not reloaded yet: not proposed again.
    state = {"written": {"artist": "Overmono", "title": "Gunk"}}
    plan = plan_track(t, apply_decision(r, {"fix_tags": True}), None, state, b, set())
    assert "artist" not in plan["set"] and "title" not in plan["set"]


def test_no_fix_for_well_tagged_or_rejected_tracks(config):
    http = FakeHttp(standard_routes({"rain": {"artist": "Kerri Chandler", "genres": ["deep house"], "lastfm_tags": ["deep house"]}}))
    t = Track(key="k", artist="Kerri Chandler", title="Rain")
    found, errors = lookup(t, http)
    assert "tag_fix" not in analyze(t, found, config, Buckets(config.settings("buckets")), errors)
    r, _ = find(Track(key="k", title="Gunk - Overmono"), config)
    rejected = apply_decision(r, {"match": "reject", "fix_tags": True})
    assert "artist" not in plan_track(Track(key="k", title="Gunk - Overmono"), rejected, None, {},
                                      Buckets(config.settings("buckets")), set())["set"]


def test_artist_title_written_and_restorable(tmp_path):
    import mutagen

    from crate.tagio import backup_tags, restore_tags, write_tags
    from fakes import fake_mp3, tag_mp3

    f = tag_mp3(fake_mp3(tmp_path / "x.mp3"), title="Gunk - Overmono")
    backup_tags(f, tmp_path / "b")
    write_tags(f, {"artist": "Overmono", "title": "Gunk"})
    tags = mutagen.File(f).tags
    assert str(tags["TPE1"]) == "Overmono" and str(tags["TIT2"]) == "Gunk"
    restore_tags(f, tmp_path / "b")
    tags = mutagen.File(f).tags
    assert str(tags["TIT2"]) == "Gunk - Overmono" and "TPE1" not in tags


def test_fixed_title_has_only_the_version_the_file_names():
    assert fixed_tags("Kerri Chandler", "Bar A Thym (Extended Mix)", "") == ("Kerri Chandler", "Bar A Thym")
    assert fixed_tags("X", "Song (Original Mix)", "Extended Mix") == ("X", "Song (Extended Mix)")
    assert fixed_tags("X", "Song (feat. Y)", "") == ("X", "Song (feat. Y)")


def test_lastfm_pro_paywall_is_not_an_error(config, monkeypatch):
    from crate import sources
    from crate.http import HttpError

    monkeypatch.setenv("LASTFM_API_KEY", "k")
    monkeypatch.setitem(sources._LASTFM_OFF, "why", "")
    calls = []

    class Paywalled:
        def get_json(self, url, params=None, **kw):
            calls.append(url)
            raise HttpError(403, url, '{"message":"Pro Required","error":33}')

    assert sources.lastfm(Paywalled(), "Overmono", "Gunk") is None
    assert sources.lastfm(Paywalled(), "Overmono", "Gunk") is None
    assert len(calls) == 1  # not asked again this run
    monkeypatch.setitem(sources._LASTFM_OFF, "why", "")


def test_rekordbox_locations_get_their_leading_slash_back():
    from crate.library import _abs_location

    assert _abs_location("Users/me/Music/DJ Library/a.mp3") == "/Users/me/Music/DJ Library/a.mp3"
    assert _abs_location("/Users/me/a.mp3") == "/Users/me/a.mp3"
    assert _abs_location("C:/Music/a.mp3") == "C:/Music/a.mp3"
