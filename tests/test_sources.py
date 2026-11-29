from crate.sources import discogs, lastfm, musicbrainz

from fakes import LOOKUP_DB, FakeHttp, standard_routes


def test_musicbrainz_search_recording_work_and_artist(project, cache):
    http = FakeHttp(standard_routes(LOOKUP_DB), cache)
    r = musicbrainz(http, "宇多田ヒカル", "First Love")
    assert r["score"] >= 0.85 and r["artist_country"] == "JP" and r["languages"] == ["jpn"]
    assert r["genres"] == ["j-pop"] and r["year"] == 1999 and r["isrcs"] == ["JPTO09900001"]
    n = len(http.calls)
    musicbrainz(http, "宇多田ヒカル", "First Love")
    assert len(http.calls) == n  # every lookup is cached


def test_musicbrainz_by_isrc(project, cache):
    http = FakeHttp(standard_routes(LOOKUP_DB), cache)
    r = musicbrainz(http, "Wrong Name", "Wrong Title", isrc="USABC0000001")
    assert r["score"] >= 0.95 and "isrc/USABC0000001" in http.calls[0]


def test_musicbrainz_not_found(project, cache):
    assert musicbrainz(FakeHttp(standard_routes(LOOKUP_DB), cache), "Nobody", "Nothing") is None


def test_discogs_needs_token_and_strips_label_numbers(project, cache, monkeypatch):
    http = FakeHttp(standard_routes(LOOKUP_DB), cache)
    assert discogs(http, "Kerri Chandler", "Rain") is None  # no token: skipped
    monkeypatch.setenv("DISCOGS_TOKEN", "test")
    r = discogs(http, "Kerri Chandler feat. X", "Rain (Original Mix)")
    assert r["styles"] == ["Deep House"] and r["labels"] == ["Madhouse Records"] and r["year"] == 1998
    assert 0.85 <= r["score"] <= 0.9


def test_lastfm_tags(project, cache, monkeypatch):
    monkeypatch.setenv("LASTFM_API_KEY", "test")
    http = FakeHttp(standard_routes(LOOKUP_DB), cache)
    r = lastfm(http, "Bad Bunny", "Titi Me Pregunto")
    assert r["tags"] == ["reggaeton", "latin"] and r["score"] >= 0.85
    assert lastfm(http, "Bad Bunny", "Unknown Song") is None


def test_primary_artist_for_searches():
    from crate.sources import primary_artist

    assert primary_artist("Fred again.., I. JORDAN") == "Fred again.."
    assert primary_artist("CLIPZ, Jaykae, Ms Banks, ") == "CLIPZ"
    assert primary_artist("Disclosure feat. Sam Smith") == "Disclosure"
    assert primary_artist("Above & Beyond") == "Above & Beyond"
    assert primary_artist("Skrillex x Fred again..") == "Skrillex"


def test_lastfm_entry_without_tags_is_weak(project, cache, monkeypatch):
    monkeypatch.setenv("LASTFM_API_KEY", "test")
    http = FakeHttp(lambda url, params: {"track": {"name": params["track"], "artist": {"name": params["artist"]},
                                                   "toptags": {"tag": []}}}, cache)
    r = lastfm(http, "Anyone", "Anything")
    assert r["score"] <= 0.75  # never "matched" on Last.fm's say-so alone
