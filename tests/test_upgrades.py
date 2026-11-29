import csv

from crate.library import load_library
from crate.upgrades import mark_seen, match_upgrades, write_checklist

from fakes import build_scene


def test_swap_checklist(project, config, cache):
    p = build_scene(project)
    before = sorted(x.name for x in (project / "music").rglob("*"))
    rows = match_upgrades(load_library(config, cache), config, cache)
    by = {r["new_path"]: r for r in rows}
    rain = by[str(p["rain_hq"])]
    assert rain["old_path"] == str(p["rain"]) and rain["status"] == "match"
    assert not rain["same_format"] and "Format change (wav -> flac)" in rain["action"]
    assert (rain["hot_cues"], rain["loops"]) == (2, 1) and rain["playlists"] == "Deep"
    assert "re-create 2 hot cues, 0 memory cues, 1 loops" in rain["action"]
    latch = by[str(p["latch_hq"])]
    assert latch["same_format"] and "Relocate" in latch["action"] and latch["playlists"] == "Peak"
    assert all(r["new"] for r in rows)

    html, csv_path = write_checklist(rows, config, "t")
    assert len(list(csv.DictReader(csv_path.open()))) == 2 and "Nothing has been moved" in html.read_text()
    mark_seen(rows, cache)
    assert not any(r["new"] for r in match_upgrades(load_library(config, cache), config, cache))
    assert sorted(x.name for x in (project / "music").rglob("*")) == before  # nothing moved or deleted
