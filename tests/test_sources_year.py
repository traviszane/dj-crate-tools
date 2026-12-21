from crate.matching import parse
from crate.sources import first_year


def rec(title, date, artist="Stevie Wonder"):
    return {"title": title, "first-release-date": date, "artist-credit": [{"name": artist}]}


def test_first_year_is_the_original_not_a_reissue():
    recs = [rec("Superstition", "2000-12-06"), rec("Superstition", None), rec("Superstition", "1974"), rec("Superstition", "1950", "Someone Else"),
            rec("Superstition (DJ X remix)", "1960")]
    assert first_year(parse("Stevie Wonder", "Superstition"), recs) == 1974
    assert first_year(parse("Stevie Wonder", "Superstition", "DJ X remix"), recs) == 1960
    assert first_year(parse("Nobody", "Nothing"), recs) == 0
