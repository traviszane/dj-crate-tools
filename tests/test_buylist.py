import csv

import pytest

from crate.buylist import build, buy_items, parse_source, rules_from, write_outputs
from crate.library import load_library
from crate.spotify import NotOwnedPlaylist, SpotifyApi, playlist_id, read_csv_playlist, read_spotify_playlist
from crate.stores import STORES, search_query, store_links

from fakes import build_scene, sp_track, spotify_get


@pytest.fixture
def lib(project, config, cache, decoder):
    p = build_scene(project)
    decoder["Hikaru Utada - First Love.mp3"] = 20.0
    return p, load_library(config, cache)


def cats(result):
    return {(i["artist"], i["title"]): i["category"] for i in result["items"]}


def test_parse_source():
    assert parse_source('rekordbox:"HQ Upgrade List"') == ("rekordbox", "HQ Upgrade List")
    assert parse_source("rules") == ("rules", "")
    assert parse_source("spotify:https://open.spotify.com/playlist/abc123XYZ")[0] == "spotify"
    with pytest.raises(ValueError):
        parse_source("youtube:x")
    assert playlist_id("https://open.spotify.com/playlist/6b7Tq9gMTS5GMMzFQqixPG?si=x") == "6b7Tq9gMTS5GMMzFQqixPG"
    assert playlist_id("spotify:playlist:6b7Tq9gMTS5GMMzFQqixPG") == "6b7Tq9gMTS5GMMzFQqixPG"


def test_rules_source_and_audit_on_demand(lib, config, cache):
    p, tracks = lib
    assert cache.count("audit") == 0
    rules = rules_from(config, played_min=5, rating_min=4, grades="Likely transcode,Suspect,Low bitrate")
    r = build(["rules"], config, cache, rules, library=tracks, log=lambda *a: None)
    c = cats(r)
    # Rain: 12 plays, transcode, but an HQ FLAC copy exists -> owned in HQ.
    assert c[("Kerri Chandler", "Rain")] == "own_hq"
    assert c[("Fisher", "Losing It")] == "upgrade"  # 6 plays, 128 kbps
    assert c[("Bad Bunny", "Tití Me Preguntó")] == "own_hq"  # 5* but lossless: not on the buy list
    assert ("Disclosure feat. Sam Smith", "Latch") not in c  # never played, unrated
    assert [i["artist"] for i in buy_items(r)] == ["Fisher"]
    assert cache.count("audit") >= 4  # matched files were graded and cached


def test_rule_flags(lib, config, cache):
    _, tracks = lib
    r = build(["rules"], config, cache, rules_from(config, played_min=0, rating_min=None, grades="Suspect"),
              library=tracks, log=lambda *a: None)
    # Latch's old copy is Suspect, but an HQ WAV copy exists in the HD folder: nothing to buy.
    assert cats(r)[("Disclosure feat. Sam Smith", "Latch")] == "own_hq"
    assert buy_items(r) == []
    r2 = build(["rules"], config, cache, rules_from(config, played_min=1, grades="Low bitrate"),
               library=tracks, log=lambda *a: None)
    assert [(i["artist"], i["category"]) for i in buy_items(r2)] == [("Fisher", "upgrade")]


def test_rekordbox_playlist_source(lib, config, cache):
    _, tracks = lib
    r = build(['rekordbox:"Peak"'], config, cache, library=tracks, log=lambda *a: None)
    assert cats(r) == {("Fisher", "Losing It"): "upgrade", ("Disclosure feat. Sam Smith", "Latch"): "own_hq"}
    r = build(['rekordbox:"Nope"'], config, cache, library=tracks, log=lambda *a: None)
    assert r["items"] == [] and "not found" in r["notes"][0]


def test_csv_source(lib, project, config, cache):
    _, tracks = lib
    f = project / "exportify.csv"
    f.write_text('"Track URI","Track Name","Artist Name(s)","Album Name"\n'
                 '"spotify:track:1","Losing It - Extended Mix","FISHER","x"\n'
                 '"spotify:track:2","First Love","Hikaru Utada,宇多田ヒカル","x"\n'
                 '"spotify:track:3","Rain - Atjazz Remix","Kerri Chandler","x"\n'
                 '"spotify:track:4","Brand New Tune","Somebody","x"\n')
    rows = read_csv_playlist(f)
    assert rows[0].url == "https://open.spotify.com/track/1"
    r = build([f"csv:{f}"], config, cache, library=tracks, log=lambda *a: None)
    c = cats(r)
    assert c[("FISHER", "Losing It - Extended Mix")] == "upgrade"
    assert c[("Hikaru Utada,宇多田ヒカル", "First Love")] == "own_hq"  # True 320
    assert c[("Kerri Chandler", "Rain - Atjazz Remix")] == "maybe"  # we own the original only
    assert c[("Somebody", "Brand New Tune")] == "missing"
    plain = project / "plain.csv"
    plain.write_text("artist,title,mix\nKerri Chandler,Rain,Original Mix\n")
    assert read_csv_playlist(plain)[0].mix == "Original Mix"


def test_spotify_paging_isrc_and_owned(lib, config, cache):
    _, tracks = lib
    items = [sp_track(i, f"Filler {i}", "Nobody") for i in range(120)]
    items[5] = sp_track(5, "Latch", "Disclosure, Sam Smith", isrc="GBUM71204479")
    get = spotify_get(items=items, page=50)
    meta, got = read_spotify_playlist(SpotifyApi(get=get), "https://open.spotify.com/playlist/6b7Tq9gMTS5GMMzFQqixPG")
    assert len(got) == 120 and meta["total"] == 120
    assert sum("/items" in u for u in get.calls) == 3  # 50 + 50 + 20
    assert "limit=50" in [u for u in get.calls if "/items" in u][0]
    assert got[5].isrc == "GBUM71204479" and got[0].isrc == ""  # works with or without external_ids
    r = build(["spotify:6b7Tq9gMTS5GMMzFQqixPG"], config, cache, spotify_api=SpotifyApi(get=get),
              library=tracks, log=lambda *a: None)
    assert r["counts"]["missing"] == 119 and cats(r)[("Disclosure, Sam Smith", "Latch")] == "own_hq"


def test_spotify_not_owned(lib):
    with pytest.raises(NotOwnedPlaylist, match="Add to playlist"):
        read_spotify_playlist(SpotifyApi(get=spotify_get(owner="someone-else")), "abcdefghij12")
    # Collaborative playlists are fine; a 403 on /items is reported the same way.
    read_spotify_playlist(SpotifyApi(get=spotify_get(owner="x", collaborative=True)), "abcdefghij12")
    with pytest.raises(NotOwnedPlaylist):
        read_spotify_playlist(SpotifyApi(get=spotify_get(forbidden=True)), "abcdefghij12")


def test_store_links():
    links = store_links("Kerri Chandler feat. Jerome Sydenham", "Rain (Atjazz Remix)")
    assert list(links) == STORES
    assert links["Bandcamp"] == "https://bandcamp.com/search?q=Kerri+Chandler+Rain+atjazz&item_type=t"
    assert links["Beatport"] == "https://www.beatport.com/search/tracks?q=Kerri+Chandler+Rain+atjazz"
    assert links["Traxsource"] == "https://www.traxsource.com/search/tracks?term=Kerri+Chandler+Rain+atjazz"
    assert links["Volumo"] == "https://volumo.com/releases?search=Kerri+Chandler+Rain+atjazz"
    assert links["Qobuz"] == "https://www.qobuz.com/us-en/search/tracks/Kerri%20Chandler%20Rain%20atjazz"
    assert search_query("Bad Bunny, Chencho Corleone", "Me Porto Bonito - Extended Mix") == "Bad Bunny Me Porto Bonito"
    assert "junodownload" not in str(links)


def test_outputs_html_and_csv(lib, config, cache):
    _, tracks = lib
    r = build(['rekordbox:"Peak"', "rules"], config, cache, library=tracks, log=lambda *a: None)
    fisher = [i for i in r["items"] if i["artist"] == "Fisher"]
    assert len(fisher) == 1 and "rules" in fisher[0]["source"] and "rekordbox:Peak" in fisher[0]["source"]
    html, csv_path = write_outputs(r, config, "t")
    rows = list(csv.reader(csv_path.open()))
    assert rows[0] == ["artist", "title", "mix", "source", "play_count", "rating", "current_grade"]
    assert rows[1][:2] == ["Fisher", "Losing It"] and rows[1][4] == "6" and rows[1][6] == "Low bitrate"
    text = html.read_text()
    assert "Compare" in text and "window.open" in text and "played 6x" in text and "volumo.com" in text
    assert len(buy_items(r)) == len(rows) - 1


def test_cli_buy_list_asks_for_ffmpeg(project, config, cache, capsys):
    from crate import cli

    build_scene(project)
    assert cli.main(["buy-list", "--from", "rules"]) == 3
    assert "brew install ffmpeg" in capsys.readouterr().out


def test_spotify_retries_temporary_errors(monkeypatch):
    import crate.spotify as sp

    monkeypatch.setattr(sp.time, "sleep", lambda s: None)
    base = spotify_get(items=[sp_track(1, "Song", "Artist")])
    flaky = {"n": 0}

    def get(url):
        if "/items" in url and flaky["n"] < 2:
            flaky["n"] += 1
            return 503, {"text": "Turnstile Unavailable"}
        return base(url)

    _, got = read_spotify_playlist(SpotifyApi(get=get), "abcdefghij12")
    assert len(got) == 1 and flaky["n"] == 2
