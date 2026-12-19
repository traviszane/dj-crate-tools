from crate.library import Track, load_library
from crate.playlists import build_groups, write_playlists_xml

from fakes import build_scene


def info_for(origin_country="", lang="", conf="high", bucket="House / Dance", status="matched", energy=None):
    return {"bucket": bucket, "status": status, "unmapped": [], "energy": energy,
            "origin": {"country": origin_country, "language": lang, "confidence": conf}}


def test_groups_min_size_and_other(config):
    tracks = [Track(key=f"jp{i}", path=f"/m/jp{i}.mp3") for i in range(8)] + \
             [Track(key=f"mx{i}", path=f"/m/mx{i}.mp3") for i in range(3)] + \
             [Track(key="filed", path="/m/f.mp3", playlists=["My Sets/Friday"]),
              Track(key="ours", path="/m/o.mp3", playlists=["crate/To Sort"]),
              Track(key="rated", path="/m/r.mp3", rating=3)]
    info = {f"jp{i}": info_for("JP", "jpn") for i in range(8)}
    info |= {f"mx{i}": info_for("MX", "spa", conf="low", bucket="Latin / Afro") for i in range(3)}
    info["filed"] = info_for(status="needs_review", bucket="")
    info["rated"] = info_for(energy=4)
    info["ours"] = info_for(energy=4)
    g = build_groups(tracks, info, config, upgrade_keys={"jp0"})
    assert g["By Country"] == {"Japan": [f"jp{i}" for i in range(8)], "Other Countries": ["mx0", "mx1", "mx2"]}
    assert set(g["By Language"]) == {"Japanese", "Other Languages"}
    assert g["Check Origin"] == ["mx0", "mx1", "mx2"]
    assert "filed" not in g["To Sort"] and "ours" in g["To Sort"]  # our own playlists don't count as filed
    assert g["Genres"]["Latin / Afro"] == ["mx0", "mx1", "mx2"]
    assert g["Needs Review"] == ["filed"]
    assert g["HQ Upgrade List"] == ["jp0"]
    assert g["Suggested Energy"]["4 stars"] == ["ours"]  # the rated track is left alone


def test_min_size_from_config(project, config):
    from conftest import write_config
    from crate.config import load_config

    write_config(project, min_group=2)
    tracks = [Track(key=f"mx{i}", path=f"/m/{i}.mp3") for i in range(3)]
    g = build_groups(tracks, {t.key: info_for("MX", "spa") for t in tracks}, load_config(), set())
    assert list(g["By Country"]) == ["Mexico"]


def test_xml_is_playlists_only_and_readable(project, config, cache):
    from pyrekordbox.rbxml import RekordboxXml

    build_scene(project)
    lib = load_library(config, cache)
    info = {t.key: info_for("US", "eng") for t in lib}
    g = build_groups(lib, info, config, set())
    out = project / "private" / "output" / "pl.xml"
    counts = write_playlists_xml(lib, g, out)
    assert counts["Genres/House / Dance"] == len(lib) and counts["To Sort"] == 4
    xml = RekordboxXml(str(out))
    text = out.read_text()
    assert "POSITION_MARK" not in text and "TEMPO" not in text
    assert "PlayCount" not in text and "Rating" not in text
    crate = xml.get_playlist("crate")
    assert {n.name for n in crate.get_playlists()} >= {"To Sort", "Genres", "HQ Upgrade List", "Needs Review",
                                                       "By Language", "By Country", "Check Origin"}
    assert len(xml.get_playlist("crate", "Genres", "House / Dance").get_tracks()) == len(lib)
    other = xml.get_playlist("crate", "By Country", "Other Countries")
    assert len(other.get_tracks()) == len(lib)  # 7 tracks < 8, so grouped as other


def test_playlists_by_import_date(project, config):
    root = config.folders()["main"]
    tracks = [Track(key="a", path=f"{root}/Import 4_21_26/a.mp3"), Track(key="b", path=f"{root}/Import 11_28_26/x/b.mp3")]
    assert build_groups(tracks, {}, config, set())["By Import Date"] == {"2026-11-28": ["b"], "2026-04-21": ["a"]}


def test_playlists_by_style_and_decade(config):
    tracks = [Track(key="a", path="/m/a.mp3"), Track(key="b", path="/m/b.mp3", year=1965)]
    info = {"a": info_for() | {"styles": ["#nu-disco", "#contemporary-r-and-b"], "year": 2024}}
    g = build_groups(tracks, info, config, set())
    assert g["By Style"] == {"Disco": ["a"], "R&B": ["a"]}
    assert list(g["By Decade"].items()) == [("2020s", ["a"]), ("Before 1970", ["b"])]
