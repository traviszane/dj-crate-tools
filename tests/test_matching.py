import pytest

from crate.matching import Matcher, fold, parse, score


def s(a, b):
    return score(parse(*a), parse(*b))


def test_fold_accents_case_and_ampersand():
    assert fold("Tití Me Preguntó") == "titi me pregunto"
    assert fold("Above & Beyond") == "above and beyond"
    assert fold("宇多田ヒカル") == "宇多田ヒカル"


@pytest.mark.parametrize("a,b", [
    (("Kerri Chandler", "Rain (Original Mix)"), ("Kerri Chandler", "Rain - Extended Mix")),
    (("Kerri Chandler", "Rain"), ("KERRI CHANDLER", "Rain (Radio Edit)")),
    (("Beyoncé", "Cuff It"), ("Beyonce", "CUFF IT")),
])
def test_plain_mixes_match(a, b):
    assert s(a, b) >= 0.85


def test_original_vs_remix_is_only_maybe():
    assert 0.6 <= s(("Kerri Chandler", "Rain"), ("Kerri Chandler", "Rain (Atjazz Remix)")) < 0.85


def test_different_remixers_do_not_match():
    assert s(("Kerri Chandler", "Rain (Atjazz Remix)"), ("Kerri Chandler", "Rain (Dennis Ferrer Remix)")) < 0.6


def test_same_remix_in_two_spellings():
    assert s(("Kerri Chandler", "Rain (Atjazz Remix)"), ("Kerri Chandler", "Rain - Atjazz Remix")) >= 0.85


def test_mix_field_is_used():
    a = parse("Kerri Chandler", "Rain", mix="Atjazz Remix")
    assert a.remixers == {"atjazz"} and not a.plain


@pytest.mark.parametrize("artist,title", [
    ("Disclosure feat. Sam Smith", "Latch"),
    ("Disclosure", "Latch (feat. Sam Smith)"),
    ("Disclosure", "Latch [ft. Sam Smith]"),
    ("Disclosure, Sam Smith", "Latch"),
    ("Disclosure & Sam Smith", "Latch - feat. Sam Smith"),
])
def test_features_in_any_position(artist, title):
    p = parse(artist, title)
    assert p.title == "latch"
    assert {"disclosure", "sam smith"} <= set(p.artists)
    assert score(p, parse("Disclosure", "Latch")) >= 0.85


def test_isrc_beats_names():
    assert s(("A", "X", "", "", "GBAYE0601498"), ("B", "Y", "", "", "gb-aye-06-01498")) == 1.0


def test_unrelated_titles():
    assert s(("Drake", "Passionfruit"), ("Drake", "Hotline Bling")) < 0.6


def test_matcher_blocks_and_ranks():
    items = [(parse("Kerri Chandler", "Rain"), "rain"), (parse("Fisher", "Losing It"), "fisher"),
             (parse("Kerri Chandler", "Bar A Thym"), "bar")]
    m = Matcher(items)
    best = m.best(parse("Kerri Chandler", "Rain (Extended Mix)"))
    assert best[0].item == "rain" and best[0].score >= 0.85
    assert all(x.item != "fisher" for x in best)
