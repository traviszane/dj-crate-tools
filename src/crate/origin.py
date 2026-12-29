"""Country of origin and vocal language, from several clues that vote:

1. MusicBrainz artist country/area, and the lyrics language on the linked work
2. ISRC country code (where the recording was registered)
3. Discogs release country (fallback)
4. Unicode script of title/artist (Kana, Han, Hangul, Cyrillic, Spanish/Portuguese accents)
5. Last.fm tags ("japanese", "city pop", "k-pop", "latin", ...)
6. Gemini, only as a tiebreaker when the clues disagree or are missing (inside --vibes)

Countries are ISO 3166-1 alpha-2 ("JP"); languages ISO 639-3 ("jpn"; "zxx" = instrumental)."""

from __future__ import annotations

import unicodedata
from dataclasses import asdict, dataclass, field

COUNTRY_NAMES = {
    "US": "usa", "GB": "uk", "CA": "canada", "MX": "mexico", "BR": "brazil", "AR": "argentina",
    "CO": "colombia", "CL": "chile", "PE": "peru", "VE": "venezuela", "PR": "puerto-rico",
    "DO": "dominican-republic", "CU": "cuba", "JM": "jamaica", "TT": "trinidad", "ES": "spain",
    "PT": "portugal", "FR": "france", "DE": "germany", "NL": "netherlands", "BE": "belgium",
    "IT": "italy", "CH": "switzerland", "AT": "austria", "SE": "sweden", "NO": "norway",
    "DK": "denmark", "FI": "finland", "IS": "iceland", "IE": "ireland", "PL": "poland",
    "CZ": "czechia", "HU": "hungary", "RO": "romania", "GR": "greece", "TR": "turkey",
    "RU": "russia", "UA": "ukraine", "IL": "israel", "LB": "lebanon", "EG": "egypt",
    "MA": "morocco", "NG": "nigeria", "GH": "ghana", "ZA": "south-africa", "KE": "kenya",
    "AO": "angola", "CI": "ivory-coast", "SN": "senegal", "IN": "india", "PK": "pakistan",
    "CN": "china", "HK": "hong-kong", "TW": "taiwan", "JP": "japan", "KR": "korea",
    "TH": "thailand", "VN": "vietnam", "PH": "philippines", "ID": "indonesia", "MY": "malaysia",
    "SG": "singapore", "AU": "australia", "NZ": "new-zealand", "AE": "uae", "SA": "saudi-arabia",
    "IR": "iran", "CR": "costa-rica", "PA": "panama", "GT": "guatemala", "UY": "uruguay",
    "EC": "ecuador", "BO": "bolivia", "PY": "paraguay", "SV": "el-salvador", "HN": "honduras",
    "NI": "nicaragua", "XW": "worldwide",
}
LANGUAGE_NAMES = {
    "eng": "english", "spa": "spanish", "por": "portuguese", "fra": "french", "deu": "german",
    "ita": "italian", "jpn": "japanese", "kor": "korean", "zho": "mandarin", "cmn": "mandarin",
    "yue": "cantonese", "rus": "russian", "ukr": "ukrainian", "ara": "arabic", "heb": "hebrew",
    "hin": "hindi", "pan": "punjabi", "urd": "urdu", "tur": "turkish", "nld": "dutch",
    "swe": "swedish", "nor": "norwegian", "dan": "danish", "fin": "finnish", "pol": "polish",
    "ces": "czech", "ell": "greek", "tha": "thai", "vie": "vietnamese", "ind": "indonesian",
    "msa": "malay", "tgl": "tagalog", "yor": "yoruba", "ibo": "igbo", "zul": "zulu",
    "xho": "xhosa", "swa": "swahili", "fas": "persian", "ron": "romanian", "hun": "hungarian",
    "cat": "catalan", "pcm": "pidgin", "lin": "lingala", "twi": "twi", "hau": "hausa", "wol": "wolof", "bam": "bambara", "sot": "sotho",
    "tsn": "tswana", "amh": "amharic", "kea": "cape-verdean-creole", "hat": "haitian-creole", "lat": "latin", "isl": "icelandic",
    "gle": "irish", "hrv": "croatian", "srp": "serbian", "bul": "bulgarian", "slk": "slovak", "slv": "slovenian", "est": "estonian",
    "kat": "georgian", "ben": "bengali", "tam": "tamil", "tel": "telugu", "mon": "mongolian", "eus": "basque", "glg": "galician", "dua": "duala", "nus": "nuer", "gur": "frafra", "nan": "taiwanese-hokkien", "ami": "amis", "pwn": "paiwan", "tsu": "tsou",
    "zxx": "instrumental", "mul": "multilingual",
}
# How people name where music is from: (countries, languages it is sung in). "Japanese house" means either.
NATIONALITIES = {
    "japanese": (["JP"], ["jpn"]), "korean": (["KR"], ["kor"]), "chinese": (["CN", "TW", "HK"], ["zho", "yue"]), "taiwanese": (["TW"], []),
    "spanish": (["ES"], ["spa"]), "mexican": (["MX"], []), "colombian": (["CO"], []), "argentinian": (["AR"], []), "argentine": (["AR"], []),
    "cuban": (["CU"], []), "chilean": (["CL"], []), "peruvian": (["PE"], []), "venezuelan": (["VE"], []), "puerto rican": (["PR"], []),
    "dominican": (["DO"], []), "brazilian": (["BR"], ["por"]), "portuguese": (["PT"], ["por"]), "french": (["FR"], ["fra"]),
    "german": (["DE"], ["deu"]), "italian": (["IT"], ["ita"]), "dutch": (["NL"], ["nld"]), "belgian": (["BE"], []), "swiss": (["CH"], []),
    "austrian": (["AT"], []), "swedish": (["SE"], ["swe"]), "norwegian": (["NO"], ["nor"]), "danish": (["DK"], ["dan"]),
    "finnish": (["FI"], ["fin"]), "icelandic": (["IS"], []), "irish": (["IE"], []), "polish": (["PL"], ["pol"]), "greek": (["GR"], ["ell"]),
    "turkish": (["TR"], ["tur"]), "russian": (["RU"], ["rus"]), "ukrainian": (["UA"], ["ukr"]), "israeli": (["IL"], ["heb"]),
    "lebanese": (["LB"], []), "egyptian": (["EG"], []), "moroccan": (["MA"], []), "nigerian": (["NG"], []), "ghanaian": (["GH"], []),
    "south african": (["ZA"], []), "kenyan": (["KE"], []), "senegalese": (["SN"], []), "indian": (["IN"], []), "pakistani": (["PK"], []),
    "thai": (["TH"], ["tha"]), "vietnamese": (["VN"], ["vie"]), "filipino": (["PH"], ["tgl"]), "indonesian": (["ID"], ["ind"]),
    "malaysian": (["MY"], []), "australian": (["AU"], []), "jamaican": (["JM"], []), "canadian": (["CA"], []), "american": (["US"], []),
    "british": (["GB"], []), "english": ([], ["eng"]),
    # Not a nationality, but asked for the same way: songs with no words.
    "instrumental": ([], ["zxx"]), "instrumentals": ([], ["zxx"]), "no vocals": ([], ["zxx"]), "no lyrics": ([], ["zxx"]), "no words": ([], ["zxx"]),
    "without vocals": ([], ["zxx"]), "without lyrics": ([], ["zxx"]), "without words": ([], ["zxx"]),
}
# Discogs uses country names.
_DISCOGS = {"us": "US", "usa": "US", "uk": "GB", "japan": "JP", "germany": "DE", "france": "FR",
            "mexico": "MX", "brazil": "BR", "spain": "ES", "italy": "IT", "netherlands": "NL",
            "canada": "CA", "south korea": "KR", "korea": "KR", "china": "CN", "taiwan": "TW",
            "hong kong": "HK", "russia": "RU", "australia": "AU", "argentina": "AR",
            "colombia": "CO", "puerto rico": "PR", "jamaica": "JM", "nigeria": "NG",
            "south africa": "ZA", "sweden": "SE", "belgium": "BE", "portugal": "PT", "india": "IN"}
# ISRC prefixes that are not countries, or that map to another code.
_ISRC_SPECIAL = {"QM": "US", "QZ": "US", "QT": "US", "UK": "GB", "ZZ": "", "CP": "", "DG": "", "TC": ""}
# Last.fm (and other community) tags -> (country, language)
TAG_CLUES = {
    "japanese": ("JP", "jpn"), "j-pop": ("JP", "jpn"), "jpop": ("JP", "jpn"), "city pop": ("JP", "jpn"),
    "anime": ("JP", "jpn"), "j-rock": ("JP", "jpn"), "japan": ("JP", "jpn"), "shibuya-kei": ("JP", "jpn"),
    "k-pop": ("KR", "kor"), "kpop": ("KR", "kor"), "korean": ("KR", "kor"), "k-hip-hop": ("KR", "kor"),
    "c-pop": ("CN", "zho"), "mandopop": ("TW", "zho"), "chinese": ("CN", "zho"), "cantopop": ("HK", "yue"),
    "latin": ("", "spa"), "reggaeton": ("PR", "spa"), "spanish": ("ES", "spa"), "latin pop": ("", "spa"),
    "mexican": ("MX", "spa"), "regional mexicano": ("MX", "spa"), "corridos": ("MX", "spa"),
    "corridos tumbados": ("MX", "spa"), "cumbia": ("CO", "spa"), "dembow": ("DO", "spa"),
    "bachata": ("DO", "spa"), "salsa": ("", "spa"), "brazilian": ("BR", "por"), "mpb": ("BR", "por"),
    "funk carioca": ("BR", "por"), "baile funk": ("BR", "por"), "bossa nova": ("BR", "por"),
    "brazilian funk": ("BR", "por"), "sertanejo": ("BR", "por"), "french": ("FR", "fra"),
    "chanson": ("FR", "fra"), "german": ("DE", "deu"), "italian": ("IT", "ita"),
    "afrobeats": ("NG", ""), "nigerian": ("NG", ""), "amapiano": ("ZA", ""), "gqom": ("ZA", ""),
    "russian": ("RU", "rus"), "turkish": ("TR", "tur"), "arabic": ("", "ara"), "bollywood": ("IN", "hin"),
    "punjabi": ("IN", "pan"), "uk garage": ("GB", ""), "grime": ("GB", "eng"), "uk drill": ("GB", "eng"),
    "instrumental": ("", "zxx"),
}


@dataclass
class Clue:
    source: str
    country: str = ""
    language: str = ""
    weight: float = 1.0
    detail: str = ""


@dataclass
class Origin:
    country: str = ""
    language: str = ""
    confidence: str = "low"  # high | medium | low
    clues: list[dict] = field(default_factory=list)
    agreed: list[str] = field(default_factory=list)  # sources that support the result
    needs_ai: bool = False  # clues disagree or are missing
    language_from: str = ""  # lyrics | title | musicbrainz | heard | ai | guess | names | you (language.py)

    def to_dict(self) -> dict:
        return asdict(self)

    def hashtags(self) -> list[str]:
        tags = []
        if self.country:
            tags.append("#from-" + COUNTRY_NAMES.get(self.country, self.country.lower()))
        if self.language and self.language_from != "guess":  # guesses are shown in the app, never written
            tags.append("#lang-" + LANGUAGE_NAMES.get(self.language, self.language))
        return tags


def _norm_lang(code: str) -> str:
    code = (code or "").lower()
    return {"cmn": "zho", "chi": "zho", "ger": "deu", "fre": "fra", "jap": "jpn"}.get(code, code)


def isrc_country(isrc: str) -> str:
    cc = (isrc or "").strip().upper()[:2]
    if len(cc) != 2 or not cc.isalpha():
        return ""
    return _ISRC_SPECIAL.get(cc, cc)


def script_clues(text: str) -> list[Clue]:
    """Instant, offline: what writing system / accents appear in title + artist."""
    kana = hangul = han = cyrillic = thai = arabic = hebrew = 0
    for ch in text:
        try:
            name = unicodedata.name(ch)
        except ValueError:
            continue
        if "HIRAGANA" in name or "KATAKANA" in name:
            kana += 1
        elif "HANGUL" in name:
            hangul += 1
        elif "CJK UNIFIED" in name:
            han += 1
        elif "CYRILLIC" in name:
            cyrillic += 1
        elif "THAI" in name:
            thai += 1
        elif "ARABIC" in name:
            arabic += 1
        elif "HEBREW" in name:
            hebrew += 1
    out = []
    if kana:
        out.append(Clue("script", "JP", "jpn", 2.5, "kana"))
    elif hangul:
        out.append(Clue("script", "KR", "kor", 2.5, "hangul"))
    elif han:
        out.append(Clue("script", "", "zho", 1.5, "han characters"))
    if cyrillic:
        out.append(Clue("script", "", "rus", 1.0, "cyrillic"))
    if thai:
        out.append(Clue("script", "TH", "tha", 2.0, "thai"))
    if arabic:
        out.append(Clue("script", "", "ara", 1.5, "arabic"))
    if hebrew:
        out.append(Clue("script", "IL", "heb", 2.0, "hebrew"))
    low = text.lower()
    if any(c in low for c in "ñ¿¡"):
        out.append(Clue("script", "", "spa", 1.0, "spanish characters"))
    elif any(c in low for c in "ãõ"):
        out.append(Clue("script", "", "por", 1.0, "portuguese characters"))
    return out


def gather_clues(found: dict, artist: str, title: str, isrc: str = "") -> list[Clue]:
    clues: list[Clue] = []
    mb = found.get("musicbrainz") or {}
    if mb.get("artist_country"):
        clues.append(Clue("musicbrainz-artist", mb["artist_country"].upper(), "", 3.0, mb.get("artist_area", "")))
    for lang in mb.get("languages", [])[:1]:
        clues.append(Clue("musicbrainz-work", "", _norm_lang(lang), 3.0, lang))
    codes = [isrc] if isrc else []
    codes += mb.get("isrcs", [])[:1]
    for code in codes[:1]:
        cc = isrc_country(code)
        if cc:
            # Distributors often register abroad (many indie releases get US codes): weaker.
            clues.append(Clue("isrc", cc, "", 1.5, code[:2]))
    d = found.get("discogs") or {}
    if d.get("country"):
        cc = _DISCOGS.get(d["country"].strip().lower(), "")
        if cc:
            clues.append(Clue("discogs", cc, "", 1.0, d["country"]))
    clues += script_clues(f"{title} {artist}")
    lf = found.get("lastfm") or {}
    for tag in [t.lower() for t in lf.get("tags", [])[:8]]:
        if tag in TAG_CLUES:
            cc, lang = TAG_CLUES[tag]
            clues.append(Clue("lastfm", cc, lang, 1.5, tag))
    return clues


def _vote(clues: list[Clue], attr: str) -> tuple[str, float, float, list[str]]:
    scores: dict[str, float] = {}
    sources: dict[str, set[str]] = {}
    for c in clues:
        v = getattr(c, attr)
        if v:
            scores[v] = scores.get(v, 0) + c.weight
            sources.setdefault(v, set()).add(c.source.split("-")[0])
    if not scores:
        return "", 0.0, 0.0, []
    best = max(scores, key=lambda k: scores[k])
    total = sum(scores.values())
    return best, scores[best], total, sorted(sources[best])


def combine(clues: list[Clue]) -> Origin:
    country, c_score, c_total, c_src = _vote(clues, "country")
    language, l_score, l_total, l_src = _vote(clues, "language")

    if country == "JP" and language == "zho" and l_src == ["script"]:
        language = "jpn"  # a kanji-only title by an artist from Japan is Japanese

    def level(best_score: float, total: float, srcs: list[str]) -> str:
        if not best_score:
            return "none"
        share = best_score / total
        if len(srcs) >= 2 and share >= 0.75:
            return "high"
        if share >= 0.6 and best_score >= 2.5:
            return "medium"
        return "low"

    lv = [level(c_score, c_total, c_src), level(l_score, l_total, l_src)]
    present = [x for x in lv if x != "none"]
    if not present:
        conf = "low"
    elif "low" in present or "none" in lv:
        conf = "low" if "low" in present else "medium"
    elif all(x == "high" for x in present):
        conf = "high"
    else:
        conf = "medium"
    return Origin(
        country=country,
        language=language,
        confidence=conf,
        clues=[asdict(c) for c in clues],
        agreed=sorted(set(c_src) | set(l_src)),
        needs_ai=(conf == "low" or not country or not language),
    )


def apply_ai(origin: Origin, ai_country: str, ai_language: str) -> Origin:
    """Gemini's guess breaks ties: it is one more clue, with modest weight."""
    clues = [Clue(**c) for c in origin.clues]
    if ai_country or ai_language:
        clues.append(Clue("gemini", (ai_country or "").upper(), _norm_lang(ai_language), 2.0, "tiebreaker"))
    new = combine(clues)
    new.needs_ai = False
    return new
