from crate.origin import Clue, Origin, apply_ai, combine, gather_clues, isrc_country, script_clues


def test_isrc_country_codes():
    assert isrc_country("JPTO09900001") == "JP"
    assert isrc_country("QMABC1200001") == "US"  # QM/QZ are US ranges
    assert isrc_country("GBAYE0601498") == "GB"
    assert isrc_country("ZZXXX0000001") == ""  # not a country
    assert isrc_country("") == ""


def test_script_detection():
    assert [c.language for c in script_clues("ファーストラブ 宇多田ヒカル")] == ["jpn"]
    assert script_clues("사랑해")[0].country == "KR"
    assert script_clues("我爱你")[0].language == "zho"
    assert script_clues("Привет")[0].language == "rus"
    assert script_clues("Mañana")[0].language == "spa"
    assert script_clues("Coração")[0].language == "por"
    assert script_clues("Plain English") == []


def test_clues_agree_high_confidence():
    found = {"musicbrainz": {"artist_country": "JP", "languages": ["jpn"], "isrcs": ["JPTO09900001"]},
             "lastfm": {"tags": ["j-pop", "japanese"]}, "discogs": {"country": "Japan"}}
    o = combine(gather_clues(found, "宇多田ヒカル", "First Love"))
    assert (o.country, o.language, o.confidence) == ("JP", "jpn", "high")
    assert {"musicbrainz", "isrc", "lastfm", "script"} <= set(o.agreed)
    assert not o.needs_ai
    assert o.hashtags() == ["#from-japan", "#lang-japanese"]


def test_clues_disagree_low_confidence_needs_ai():
    clues = [Clue("isrc", "US", "", 1.5), Clue("discogs", "MX", "", 1.0), Clue("script", "", "spa", 1.0)]
    o = combine(clues)
    assert o.confidence == "low" and o.needs_ai


def test_missing_clues_need_ai():
    o = combine([])
    assert (o.country, o.language, o.confidence, o.needs_ai) == ("", "", "low", True)


def test_ai_breaks_the_tie():
    o = combine([Clue("isrc", "US", "", 1.5), Clue("discogs", "MX", "", 1.0), Clue("script", "", "spa", 1.0)])
    o2 = apply_ai(o, "MX", "spa")
    assert (o2.country, o2.language) == ("MX", "spa")
    assert "gemini" in o2.agreed and not o2.needs_ai
    assert o2.hashtags() == ["#from-mexico", "#lang-spanish"]


def test_instrumental_and_mandarin_hashtags():
    assert Origin(country="CN", language="zho").hashtags() == ["#from-china", "#lang-mandarin"]
    assert Origin(language="zxx").hashtags() == ["#lang-instrumental"]


def test_a_kanji_title_from_japan_is_japanese_not_mandarin():
    from crate.origin import Clue, combine

    kanji = Clue("script", "", "zho", 1.5, "han characters")
    assert combine([Clue("musicbrainz-artist", "JP", "", 3.0), kanji]).language == "jpn"
    assert combine([Clue("musicbrainz-artist", "TW", "", 3.0), kanji]).language == "zho" and combine([kanji]).language == "zho"
    assert combine([Clue("musicbrainz-artist", "JP", "", 3.0), kanji, Clue("musicbrainz-work", "", "zho", 3.0)]).language == "zho"  # really sung in it
