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
