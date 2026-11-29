from crate.library import load_library, read_file_tags, read_rekordbox_xml, content_to_track

from fakes import build_scene, fake_mp3, noise_wav, tag_mp3


def test_rekordbox_xml_play_counts_ratings_cues_playlists(project):
    build_scene(project)
    tracks = {t.rb_id: t for t in read_rekordbox_xml(project / "private" / "rekordbox.xml")}
    rain = tracks["1"]
    assert (rain.artist, rain.title, rain.mix, rain.genre) == ("Kerri Chandler", "Rain", "Original Mix", "Deep House")
    assert (rain.play_count, rain.rating) == (12, 4)
    assert (rain.hot_cues, rain.memory_cues, rain.loops) == (2, 0, 1)
    assert rain.playlists == ["Deep"] and tracks["2"].playlists == ["Peak"]
    assert tracks["3"].rating == 5 and tracks["4"].rating == 0


def test_library_merges_rekordbox_and_folders(project, config, cache):
    p = build_scene(project)
    lib = load_library(config, cache)
    by_path = {t.path: t for t in lib}
    assert len(lib) == 7  # 4 Rekordbox (all in the main folder) + 1 folder-only + 2 HQ
    rain = by_path[str(p["rain"])]
    assert rain.in_rekordbox and rain.folder == "main" and rain.kind == "wav"
    utada = by_path[str(p["utada"])]
    assert not utada.in_rekordbox and utada.artist == "宇多田ヒカル" and utada.bitrate == 320
    assert by_path[str(p["rain_hq"])].folder == "hd"


def test_file_tags_and_filename_fallback(tmp_path):
    mp3 = tag_mp3(fake_mp3(tmp_path / "x.mp3"), artist="A", title="B", version="Extended Mix", organization="Lbl")
    info = read_file_tags(mp3)
    assert (info["artist"], info["title"], info["mix"], info["label"], info["tags_from"]) == ("A", "B", "Extended Mix", "Lbl", "file")
    info = read_file_tags(fake_mp3(tmp_path / "01 - Some Artist - Some Title (Dub).mp3"))
    assert (info["artist"], info["title"], info["tags_from"]) == ("Some Artist", "Some Title (Dub)", "filename")


def test_wav_tags_are_not_relied_on(tmp_path):
    info = read_file_tags(noise_wav(tmp_path / "Real Artist - Real Title.wav", None, seconds=0.5))
    assert (info["artist"], info["title"], info["tags_from"]) == ("Real Artist", "Real Title", "filename")


def test_folder_scan_is_read_only_and_cached(project, config, cache):
    p = build_scene(project)
    before = {k: v.stat().st_mtime_ns for k, v in p.items()}
    load_library(config, cache)
    assert cache.count("filetags") == 7
    load_library(config, cache)
    assert {k: v.stat().st_mtime_ns for k, v in p.items()} == before


def test_database_rows_convert(project):
    class Cue:
        def __init__(self, kind, out):
            self.Kind, self.OutMsec = kind, out

    class Row:
        ID, Title, ArtistName, Commnt, GenreName, LabelName, RemixerName = 7, "T", "A", "c", "House", "L", ""
        FolderPath, Rating, DJPlayCount, ISRC, BitRate, ReleaseYear, BPM, KeyName = "/m/x.mp3", 3, "9", "US1", 320, 2001, 12400, "Am"
        Cues = [Cue(1, -1), Cue(0, -1), Cue(0, 5000)]

    t = content_to_track(Row(), {"7": ["Peak"]})
    assert (t.key, t.rating, t.play_count, t.bpm, t.playlists) == ("rb:7", 3, 9, 124.0, ["Peak"])
    assert (t.hot_cues, t.memory_cues, t.loops) == (1, 1, 1)


def test_dated_import_subfolders_scanned_recursively_and_untouched(project, config, cache):
    main = project.resolve() / "music" / "main"
    a = fake_mp3(main / "2026_04_21 Import" / "Artist A - Song A.mp3")
    b = fake_mp3(main / "2026_05_02 Import" / "Deeper" / "Artist B - Song B.mp3")
    tree_before = sorted(str(p) for p in main.rglob("*"))
    lib = load_library(config, cache)
    assert {t.path for t in lib} == {str(a), str(b)}
    assert all(t.folder == "main" for t in lib)
    assert {t.title for t in lib} == {"Song A", "Song B"}
    assert sorted(str(p) for p in main.rglob("*")) == tree_before
