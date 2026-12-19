import json

import mutagen
import pytest

from crate.buckets import Buckets
from crate.library import Track, load_library
from crate.tagger import (apply_plan, merge_comments, pending, plan_track, process, results_for,
                          summarize, write_review)
from crate.tagio import backups_for, restore_tags

from fakes import LOOKUP_DB, FakeHttp, build_scene, fake_mp3, standard_routes, tag_mp3


@pytest.fixture
def keys(monkeypatch):
    monkeypatch.setenv("DISCOGS_TOKEN", "t")
    monkeypatch.setenv("LASTFM_API_KEY", "k")


@pytest.fixture
def scene(project, config, cache, keys):
    p = build_scene(project)
    lib = load_library(config, cache)
    return p, lib


def buckets(config):
    return Buckets(config.settings("buckets"))


def test_full_run_results(scene, config, cache):
    p, lib = scene
    http = FakeHttp(standard_routes(LOOKUP_DB), cache)
    process(lib, config, cache, http, log=lambda *a: None)
    res = results_for(lib, cache)
    by = {t.path: res[t.key] for t in lib}
    rain = by[str(p["rain"])]
    assert rain["status"] == "matched" and rain["bucket"] == "House / Dance"
    assert rain["label"] == "Madhouse Records" and rain["year"] == 1998
    assert "#deep-house" in rain["genre_tags"]
    utada = by[str(p["utada"])]
    assert utada["bucket"] == "Throwbacks / Classics"  # 1999 pop and utada["origin"]["country"] == "JP"
    assert utada["origin"]["language"] == "jpn" and utada["origin"]["confidence"] == "high"
    assert by[str(p["bunny"])]["origin"]["language"] == "spa"
    latch = by[str(p["latch"])]
    assert latch["status"] == "not_found"


def test_incremental_only_new_or_changed(scene, config, cache):
    p, lib = scene
    http = FakeHttp(standard_routes(LOOKUP_DB), cache)
    process(lib, config, cache, http, log=lambda *a: None)
    assert pending(lib, cache) == []
    lib2 = load_library(config, cache)
    assert pending(lib2, cache) == []
    tag_mp3(p["utada"], title="First Love (Extended Mix)")  # identity changed
    lib3 = load_library(config, cache)
    assert [t.path for t in pending(lib3, cache)] == [str(p["utada"])]


def test_resumable_after_a_crash(scene, config, cache):
    _, lib = scene
    route = standard_routes(LOOKUP_DB)
    seen = []

    def crashing(url, params):
        seen.append(url)
        if len(seen) > 6:
            raise KeyboardInterrupt
        return route(url, params)

    with pytest.raises(KeyboardInterrupt):
        process(lib, config, cache, FakeHttp(crashing, cache), log=lambda *a: None)
    done_first = cache.count("tag_state")
    assert 0 < done_first < len(lib)
    process(lib, config, cache, FakeHttp(route, cache), log=lambda *a: None)
    assert cache.count("tag_state") == len(lib) and pending(lib, cache) == []


def test_limit_for_samples(scene, config, cache):
    _, lib = scene
    process(lib, config, cache, FakeHttp(standard_routes(LOOKUP_DB), cache), limit=2, log=lambda *a: None)
    assert cache.count("tag_state") == 2


def test_source_errors_are_retried_next_run(scene, config, cache):
    _, lib = scene
    route = standard_routes(LOOKUP_DB)

    def flaky(url, params):
        if "discogs" in url:
            raise RuntimeError("HTTP 500")
        return route(url, params)

    process(lib[:1], config, cache, FakeHttp(flaky, cache), log=lambda *a: None)
    assert results_for(lib[:1], cache)[lib[0].key]["errors"]
    assert pending(lib[:1], cache) == lib[:1]


# --- never overwrite my fields --------------------------------------------------------------

RESULT = {"status": "matched", "bucket": "House / Dance", "label": "New Label", "year": 2001, "isrc": "USX",
          "genre_tags": ["#deep-house"], "origin": {"country": "US", "language": "eng", "confidence": "high",
                                                  "clues": [], "agreed": [], "needs_ai": False}}


def test_fills_empty_fields_only(config):
    t = Track(key="k", genre="", label="", year=0, comments="")
    plan = plan_track(t, RESULT, None, {}, buckets(config), set())
    assert plan["set"]["genre"] == "House / Dance" and plan["set"]["label"] == "New Label"
    assert plan["set"]["comments"] == "#deep-house #from-usa #lang-english"


def test_keeps_my_values_unless_overwrite(config):
    t = Track(key="k", genre="Deep House", label="My Label", year=1999, rating=2, comments="keep this #mine")
    vibe = {"vibes": ["late night"], "energy": 5, "set_moment": "peak-time"}
    plan = plan_track(t, RESULT, vibe, {}, buckets(config), set())
    assert "genre" not in plan["set"] and plan["kept"]["genre"] == ("Deep House", "House / Dance")
    assert "label" not in plan["set"] and "year" not in plan["set"]
    assert "rating" not in plan["set"] and plan["kept"]["rating"] == (2, 5)  # my rating stays
    assert plan["set"]["comments"].startswith("keep this #mine ")
    forced = plan_track(t, RESULT, vibe, {}, buckets(config), {"genre", "label"})
    assert forced["set"]["genre"] == "House / Dance" and forced["set"]["label"] == "New Label"
    assert "rating" not in forced["set"]


def test_rating_only_for_unrated(config):
    vibe = {"vibes": ["a"], "energy": 4, "set_moment": "peak-time"}
    assert plan_track(Track(key="k"), RESULT, vibe, {}, buckets(config), set())["set"]["rating"] == 4
    # Our own earlier suggestion may be updated; a rating you set may not.
    state = {"written": {"rating": 3}}
    assert plan_track(Track(key="k", rating=3), RESULT, vibe, state, buckets(config), set())["set"]["rating"] == 4


def test_my_own_bin_is_never_replaced(config):
    t = Track(key="k", genre="Pop / Open Format")  # a bin you picked yourself
    for overwrite in (set(), {"genre"}):
        plan = plan_track(t, RESULT, None, {}, buckets(config), overwrite)
        assert "genre" not in plan["set"] and plan["kept"]["genre"] == ("Pop / Open Format", "House / Dance")
    # A bin this tool wrote earlier may be updated.
    state = {"written": {"genre": "Pop / Open Format"}}
    assert plan_track(t, RESULT, None, state, buckets(config), set())["set"]["genre"] == "House / Dance"


def test_needs_review_writes_no_metadata(config):
    t = Track(key="k")
    r = {**RESULT, "status": "needs_review", "bucket": ""}
    plan = plan_track(t, r, None, {}, buckets(config), set())
    assert not {"genre", "label", "year"} & set(plan["set"])


def test_comment_merge_replaces_only_our_old_tags():
    text = merge_comments("great tune #deep-house #mine", ["#deep-house"], ["#tech-house", "#mine"])
    assert text == "great tune #mine #tech-house"


# --- writing, backups, WAV ----------------------------------------------------------------------

def test_write_backs_up_then_writes_and_restores(scene, config, cache):
    p, lib = scene
    process(lib, config, cache, FakeHttp(standard_routes(LOOKUP_DB), cache), log=lambda *a: None)
    res = results_for(lib, cache)
    plans = {t.key: plan_track(t, res[t.key], None, {}, buckets(config), set()) for t in lib}
    stats = apply_plan(lib, plans, config, cache, log=lambda *a: None)
    assert stats["skipped_wav"] >= 2 and stats["written"] >= 2 and not stats["errors"]
    tags = mutagen.File(p["utada"]).tags
    assert str(tags["TCON"]) == "J-Pop"  # the file's own genre is kept (no --overwrite)
    assert str(tags["TSRC"]) == "JPTO09900001"  # empty field filled
    assert "#from-japan" in str(tags.getall("COMM")[0]) and "#lang-japanese" in str(tags.getall("COMM")[0])
    assert backups_for(p["utada"], config.path("backups"))
    # WAV files untouched
    assert not backups_for(p["rain"], config.path("backups"))
    fisher = mutagen.File(p["fisher"]).tags
    assert str(fisher["TCON"]) == "Tech House" and str(fisher["TPUB"]) == "Catch & Release"
    restore_tags(p["utada"], config.path("backups"))
    assert "TSRC" not in mutagen.File(p["utada"]).tags and not mutagen.File(p["utada"]).tags.getall("COMM")


def test_flac_tags_backup_and_restore(project, config):
    from crate.tagio import backup_tags, write_tags

    from fakes import fake_flac

    f = fake_flac(project / "x.flac")
    audio = mutagen.File(f)
    audio.add_tags()
    audio.tags["GENRE"] = ["Original"]
    audio.save()
    backup_tags(f, config.path("backups"))
    write_tags(f, {"genre": "House / Dance", "comments": "#x", "rating": 3})
    assert mutagen.File(f).tags["GENRE"] == ["House / Dance"] and mutagen.File(f).tags["RATING"] == ["60"]
    restore_tags(f, config.path("backups"))
    assert mutagen.File(f).tags["GENRE"] == ["Original"] and "RATING" not in mutagen.File(f).tags


def test_review_report_and_summary(scene, config, cache):
    p, lib = scene
    process(lib, config, cache, FakeHttp(standard_routes(LOOKUP_DB), cache), log=lambda *a: None)
    res = results_for(lib, cache)
    plans = {t.key: plan_track(t, res[t.key], None, {}, buckets(config), set()) for t in lib}
    html, plan_csv = write_review(lib, res, plans, config, "t")
    text = html.read_text()
    assert "Unmapped genres" in text and "WAV files" in text and "Kerri Chandler - Rain.wav" in text
    s = summarize(lib, res, plans)
    assert s["processed"] == len(lib) and s["wav"] == 4 and s["with_language"] >= 2
    assert s["matched"] + s["needs_review"] + s["not_found"] == len(lib)


def test_cli_dry_run_writes_nothing_and_warns_about_wav(scene, config, cache, monkeypatch, capsys):
    from crate import cli

    p, _ = scene
    monkeypatch.setattr("crate.http.Http", lambda config, cache=None: FakeHttp(standard_routes(LOOKUP_DB), cache))
    before = p["utada"].read_bytes()
    assert cli.main(["tag"]) == 0
    out = capsys.readouterr().out
    assert "WARNING: 4 WAV files" in out and "Dry run" in out
    assert p["utada"].read_bytes() == before
    assert list((config.path("backups")).glob("rekordbox-*.xml"))  # export backed up first


def test_overwritten_genre_is_kept_as_hashtag(config):
    t = Track(key="k", genre="J-Pop / City Pop", comments="love it")
    plan = plan_track(t, RESULT, None, {}, buckets(config), {"genre"})
    assert plan["set"]["genre"] == "House / Dance"
    assert plan["set"]["comments"].startswith("love it #j-pop #city-pop ")
    # Next run: Genre now holds the bucket, and the old genre hashtags stay in Comments.
    state = {"written": {"genre": "House / Dance", "tags": plan["tags"],
                         "original_genre_tags": plan["original_genre_tags"]}}
    again = Track(key="k", genre="House / Dance", comments=plan["set"]["comments"])
    plan2 = plan_track(again, RESULT, None, state, buckets(config), {"genre"})
    assert "comments" not in plan2["set"] or "#j-pop" in plan2["set"]["comments"]


def test_default_overwrite_from_config(project, config, cache, monkeypatch, capsys):
    from crate import cli

    (project / "private" / "local.toml").write_text('[tagging]\noverwrite = ["genre"]\n')
    seen = {}
    real = plan_track

    def spy(t, result, vibe, state, b, overwrite, role=None):
        seen["overwrite"] = overwrite
        return real(t, result, vibe, state, b, overwrite, role)

    monkeypatch.setattr("crate.tagger.plan_track", spy)
    monkeypatch.setattr("crate.http.Http", lambda config, cache=None: FakeHttp(standard_routes(LOOKUP_DB), cache))
    build_scene(project)
    assert cli.main(["tag"]) == 0 and seen["overwrite"] == {"genre"}
    assert cli.main(["tag", "--overwrite", ""]) == 0 and seen["overwrite"] == set()


def test_bucket_edits_apply_without_new_lookups(scene, config, cache, monkeypatch):
    from crate.config import load_config

    p, lib = scene
    process(lib, config, cache, FakeHttp(standard_routes(LOOKUP_DB), cache), log=lambda *a: None)
    rain = next(t for t in lib if t.path == str(p["rain"]))
    assert results_for(lib, cache, config)[rain.key]["bucket"] == "House / Dance"
    custom = config.root / "my-buckets.toml"
    custom.write_text('[[bucket]]\nname = "Deep Stuff"\ngenres = ["deep house"]\n')
    (config.root / "private" / "local.toml").write_text(f'[paths]\nbuckets = "{custom}"\n')
    cfg2 = load_config()
    assert pending(lib, cache) == []  # no new lookups needed
    r = results_for(lib, cache, cfg2)[rain.key]
    assert r["bucket"] == "Deep Stuff" and "house" in r["unmapped"]


def test_review_decisions_win(config):
    from crate.tagger import apply_decision

    t = Track(key="k", genre="Deep House")
    r = apply_decision(RESULT, {"bucket": "Latin / Afro", "country": "MX", "language": "spa"})
    plan = plan_track(t, r, None, {}, buckets(config), set())
    assert plan["set"]["genre"] == "Latin / Afro"  # chosen in the app, so written without --overwrite
    assert "#from-mexico" in plan["tags"] and "#lang-spanish" in plan["tags"]
    rejected = apply_decision(RESULT, {"match": "reject"})
    plan = plan_track(Track(key="k"), rejected, None, {}, buckets(config), set())
    assert not {"genre", "label", "year", "isrc"} & set(plan["set"])
    skipped = plan_track(Track(key="k"), apply_decision(RESULT, {"skip": True}), None, {}, buckets(config), set())
    assert skipped["set"] == {} and skipped["skipped"]
    review = {**RESULT, "status": "needs_review"}
    assert apply_decision(review, {"match": "accept"})["status"] == "matched"


def test_accepting_a_review_match_uses_its_data(scene, config, cache, monkeypatch):
    p, lib = scene
    db = {k: dict(v) for k, v in LOOKUP_DB.items()}
    db["rain"]["mb_title"] = "Rain (Atjazz Remix)"  # MusicBrainz only knows a remix: "maybe"
    monkeypatch.delenv("DISCOGS_TOKEN")
    monkeypatch.delenv("LASTFM_API_KEY")
    rain = next(t for t in lib if t.path == str(p["rain"]))
    process([rain], config, cache, FakeHttp(standard_routes(db), cache), log=lambda *a: None)
    r = results_for([rain], cache, config)[rain.key]
    assert r["status"] == "needs_review" and r["bucket"] == "House / Dance"  # from the file's own genre only
    assert r["year"] == 0 and r["if_accepted"]["year"] == 1998
    cache.set("decisions", rain.key, {"match": "accept"})
    accepted = results_for([rain], cache, config)[rain.key]
    assert accepted["status"] == "matched" and accepted["year"] == 1998
    assert accepted["origin"]["country"] == "US"
