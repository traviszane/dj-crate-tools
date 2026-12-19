from crate.buckets import Buckets, collect_tags, hashtag
from crate.config import load_config

from conftest import REPO

B = Buckets(load_config(REPO / "config.toml").settings("buckets"))


def test_subgenres_map_to_one_bucket():
    for tag, bucket in [("Melodic House & Techno", "House / Dance"), ("Deep House", "House / Dance"),
                        ("UK Garage", "House / Dance"), ("Alternative R&B", "Hip-Hop / R&B"),
                        ("Reggaeton", "Latin / Afro"), ("Drum and Bass", "Electronic / Bass"),
                        ("Downtempo", "Chill / Downtempo"), ("Indie Rock", "Rock / Indie"), ("K-Pop", "Pop / Open Format")]:
        assert B.classify([(tag, 1.0)]).bucket == bucket, tag


def test_weights_decide_and_unmapped_reported():
    r = B.classify([("Afro House", 3.0), ("Deep House", 1.0), ("Gqom-ish Weird", 1.0), ("seen live", 5.0)])
    assert r.bucket == "Latin / Afro"
    assert r.unmapped == ["Gqom-ish Weird"]  # "seen live" is in [ignore]
    assert "Afro House" in r.mapped


def test_no_match_means_no_bucket():
    r = B.classify([("Vaporwave", 1.0)])
    assert r.bucket == "" and r.unmapped == ["Vaporwave"]


def test_throwbacks_by_year():
    assert B.classify([("Pop", 1.0)], year=1987).bucket == "Throwbacks / Classics"
    assert B.classify([("Pop", 1.0)], year=2015).bucket == "Pop / Open Format"
    assert B.classify([("Deep House", 1.0)], year=1992).bucket == "House / Dance"  # not in from_buckets


def test_collect_tags_order_and_existing_genre():
    found = {"discogs": {"styles": ["Deep House"], "genres": ["Electronic"]},
             "musicbrainz": {"genres": ["house"], "tags": []}, "lastfm": {"tags": ["chill"]}}
    tags = collect_tags(found, "Garage / Soulful House")
    assert tags[0] == ("Deep House", 3.0)
    assert ("Garage", 1.5) in tags and ("Soulful House", 1.5) in tags


def test_hashtags():
    assert hashtag("Melodic House & Techno") == "#melodic-house-and-techno"
    assert hashtag("Japan", "from-") == "#from-japan"


def test_techno_has_its_own_bin_but_competes_with_house_as_one_family():
    assert B.classify([("Techno", 3.0)]).bucket == "Techno / Trance"
    assert B.classify([("Melodic Techno", 3.0)]).bucket == "House / Dance"
    assert B.classify([("House", 3.0), ("Techno", 3.0)]).bucket == "House / Dance"  # a tie stays melodic
    # House and techno votes add up, so a dance track isn't lost to a third bin.
    r = B.classify([("Tech House", 3.0), ("Minimal", 3.0), ("Jazzdance", 3.0), ("Jazz", 1.5)])
    assert r.bucket == "House / Dance"


def test_holiday_songs_in_any_language():
    yes = [("Mariah Carey", "All I Want for Christmas Is You", ""), ("José Feliciano", "Feliz Navidad", ""),
           ("Dean Martin", "Baby, It's Cold Outside", ""), ("Dean Martin", "Let It Snow! Let It Snow!", ""),
           ("Elvis Presley", "O Little Town of Bethlehem", "Elvis' Christmas Album"), ("稲垣潤一", "クリスマスキャロルの頃には", ""),
           ("松任谷由実", "恋人がサンタクロース", "")]
    no = [("Some Band", "Santa Catarina", ""), ("Madonna", "Holiday", ""), ("Holiday99", "Some Song", ""),
          ("Billie Holiday", "Blue Moon", ""), ("Some Singer", "Some Song - Christmas Advert", "")]
    assert [s for s in yes if not B.is_holiday(*s)] == []
    assert [s for s in no if B.is_holiday(*s)] == []
    assert B.is_holiday("Some Band", "Some Song", "", ["jazz", "Christmas"])
    assert not Buckets({}).is_holiday("x", "Christmas")


def test_your_own_holiday_songs_come_from_local_settings(config):
    config.raw["holiday"] = {"songs": ["Some Band - Snowed In"]}
    assert Buckets(config.settings("buckets")).is_holiday("Some Band", "Snowed In")
    assert not B.is_holiday("Some Band", "Snowed In")


def test_holiday_wins_over_genre_and_year(config):
    from crate.library import Track
    from crate.tagger import bucketing

    t = Track(key="a", artist="Wham!", title="Last Christmas")
    assert bucketing([("Pop", 3.0)], 1984, B, config, t)["bucket"] == "Holiday"
