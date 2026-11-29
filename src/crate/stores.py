"""Store search links (links only: no scraping, no store APIs).

Formats checked 2026-11-28 in a browser:
- Bandcamp:   https://bandcamp.com/search?q=<query>&item_type=t   (t = tracks)
- Beatport:   https://www.beatport.com/search/tracks?q=<query>
- Traxsource: https://www.traxsource.com/search/tracks?term=<query>
- Volumo:     https://volumo.com/releases?search=<query>          (what its search box opens)
- Qobuz:      https://www.qobuz.com/<region>/search/tracks/<query> (region e.g. us-en)
Juno Download shut down in 2026 and is not included.
Beatport and Traxsource show a bot check to automated browsers; a normal browser loads them."""

from __future__ import annotations

from urllib.parse import quote, quote_plus

import re

from .matching import _BRACKETS, _FEAT, _MIX_WORDS, parse

STORES = ["Bandcamp", "Beatport", "Traxsource", "Volumo", "Qobuz"]


def search_query(artist: str, title: str, mix: str = "") -> str:
    """'Kerri Chandler feat. X', 'Rain (Atjazz Remix)' -> 'Kerri Chandler Rain atjazz'."""
    p = parse(artist, title, mix)
    main = re.split(r",|;|\s&\s|\sx\s", _FEAT.split(artist or "", maxsplit=1)[0])[0]
    core = title or ""
    if " - " in core:
        head, tail = core.rsplit(" - ", 1)
        if _MIX_WORDS.search(tail) or _FEAT.match(" " + tail):
            core = head
    core = _FEAT.split(_BRACKETS.sub(" ", core), maxsplit=1)[0]
    query = f"{main} {core}"
    if not p.plain and p.remixers:
        query += " " + " ".join(sorted(p.remixers))
    return " ".join(query.split())


def store_links(artist: str, title: str, mix: str = "", qobuz_region: str = "us-en") -> dict[str, str]:
    q = search_query(artist, title, mix)
    return {
        "Bandcamp": f"https://bandcamp.com/search?q={quote_plus(q)}&item_type=t",
        "Beatport": f"https://www.beatport.com/search/tracks?q={quote_plus(q)}",
        "Traxsource": f"https://www.traxsource.com/search/tracks?term={quote_plus(q)}",
        "Volumo": f"https://volumo.com/releases?search={quote_plus(q)}",
        "Qobuz": f"https://www.qobuz.com/{qobuz_region}/search/tracks/{quote(q, safe='')}",
    }
