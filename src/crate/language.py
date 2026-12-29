"""What language every song is sung in ("zxx" = no words).

Best evidence first, and `origin_with` picks the winner:
1. The owner's own choice (always wins, applied in tagger.py).
2. Lyrics from LRCLIB (lrclib.net: free, open, no key). Only the language is kept, never the lyrics.
3. What MusicBrainz lists for the song.
4. Listening on this Mac: is anyone singing, and is it English (listen.py)? If not, which language (tongue.py)?
5. An AI that knows the song. It says how sure it is, and unsure answers are marked as guesses.
LRCLIB's "instrumental" flag is often wrong, so clear singing or an AI that is sure of a language beats it."""

from __future__ import annotations

import json
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import Lock

from .listen import NS as HEARD_NS
from .listen import listen_all, verdict
from .matching import fold, parse, similarity
from .origin import LANGUAGE_NAMES, NATIONALITIES, _norm_lang
from .tongue import NS as TOLD_NS
from .tongue import CODES, SURE, tell_all

NS, AI_NS = "lyrics_language", "ai_language"
LRCLIB = "https://lrclib.net/api/search"
NO_WORDS = re.compile(r"\b(instrumental|inst\.?|karaoke|acapella version instrumental|beats? only)\b", re.I)
_SUNG_IN = re.compile(r"\b(english|spanish|japanese|korean|chinese|mandarin|french|german|italian|portuguese) ver(?:sion|\b)", re.I)
_VERSION = re.compile(r"\s*[\(\[].*?[\)\]]|\s+-\s+.*$|\s+(?:feat|ft|featuring)\b.*$", re.I)

# Short everyday words that give a language away. Words two languages share cancel out in the count.
_WORDS = {
    "eng": "the and you i my me it to in is of that your we be on all don't i'm with for this what just know can got no so like when up get "
           "love now baby yeah let out it's do have are if but she he was they not never want feel come go one see oh time",
    "spa": "que de no la el y en mi tu te me lo yo es un una por con para se si los las amor quiero como más pero cuando estoy eres esta porque "
           "corazón nada muy todo vida soy tú ya al del hay sin voy quién mí noche",
    "por": "que não eu você de o a e meu minha com um uma pra me te se é do da no na mais amor quando tudo vou ser por mim são tá aqui ela ele "
           "coração seu sua isso bem só vem gente",
    "fra": "je tu le la les de et des un une est pas mon ma dans que qui pour sur avec moi toi mais nous vous on c'est j'ai plus tout ton ta "
           "ne du au elle il suis comme quand sans amour l'amour jamais",
    "ita": "che di non la il e un una per mi ti sono è con ma te io tu come più amore se lo le quando perché solo cosa della nel sei questo "
           "senza ho hai gli mio mia notte cuore",
    "deu": "ich du und die der das nicht ist wir in ein mir mich dich es sie mit auf zu den so was wie für bin wenn hast nur auch dein mein "
           "kein doch noch immer nie alles liebe",
    "nld": "ik je het een en de van niet dat is in met voor mij jij wij maar op als wat zijn heb naar ben jou mijn nog ook geen altijd",
    "swe": "jag du och är det att en inte som på vi med för mig dig har när så min din kan ett men vill aldrig bara från här nu",
    "nor": "jeg du og er det at en ikke som på vi med for meg deg har når så min din kan et men vil aldri bare fra her nå",
    "dan": "jeg du og er det at en ikke som på vi med for mig dig har når så min din kan et men vil aldrig bare fra her nu af",
    "fin": "minä sinä on ja ei se en mä sä kun niin mun sun että oon vaan kuin hän me nyt mitä jos koskaan",
    "pol": "nie to się w na że i jest ja ty mnie jak co z do mam tak ale już mi cię kiedy tylko wszystko",
    "tur": "bir bu ben sen ve ne beni seni gibi için var yok çok ama bana sana her aşk benim senin gel değil",
    "ind": "aku kamu yang dan di ini itu tak kau ku untuk cinta dengan tidak ada akan bila hati saat mu",
    "tgl": "ang ng sa na ako ikaw mo ko ay hindi mga kung ka lang pa di at naman puso mahal",
    "vie": "anh em không là và của một yêu có cho đi về trong người những khi mà như đã tình",
    "ron": "nu eu tu și sa în pe de că mă te mai ce o un la din când cu ești sunt iubire",
    "cat": "que no el la i de en un una amb els per és em jo tu mi quan però més tot sóc",
    "pcm": "dey no go wey una dem don say abeg make wetin oga na sef pikin",
    "yor": "mo ti ni wa mi fun kan se owo ko oluwa omo gbogbo lo ati je",
    "zul": "ngi wena yami mina ukuthi uthando ngiyakuthanda bona sengathi lapho nawe thina khona",
    "xho": "ndi wena yam mna ukuba uthando ndiyakuthanda apha thina bonke",
    "swa": "na wa ya ni mimi wewe kwa yangu nini si moyo mapenzi kama sana nakupenda",
}
_WORD_SETS = {k: {unicodedata.normalize("NFC", w) for w in v.split()} for k, v in _WORDS.items()}
_SCRIPTS = (("jpn", r"[\u3040-\u30ff]"), ("kor", r"[\uac00-\ud7af]"), ("zho", r"[\u4e00-\u9fff]"), ("rus", r"[\u0400-\u04ff]"),
            ("tha", r"[\u0e00-\u0e7f]"), ("ara", r"[\u0600-\u06ff]"), ("heb", r"[\u0590-\u05ff]"), ("ell", r"[\u0370-\u03ff]"),
            ("hin", r"[\u0900-\u097f]"), ("pan", r"[\u0a00-\u0a7f]"))


def detect(text: str) -> str:
    """The language most of the lyrics are in, or "" when it can't be told."""
    text = unicodedata.normalize("NFC", re.sub(r"\[[^\]]*\]", " ", text or ""))
    latin = len(re.findall(r"[^\W\d_]+(?:['’][^\W\d_]+)*", re.sub(r"[^\u0000-\u024f\u1e00-\u1eff’\s]", " ", text)))
    marks = {lang: len(re.findall(pattern, text)) for lang, pattern in _SCRIPTS}
    if marks["jpn"] >= 5 and marks["jpn"] > 0.05 * marks["zho"]:
        marks["jpn"] += marks["zho"]  # kana and kanji together are Japanese
        marks["zho"] = 0
    lang = max(marks, key=marks.get)
    # About two characters make a word. A verse in another script outweighs an English hook.
    if marks[lang] >= 4 and marks[lang] / 2.5 >= 0.3 * latin:
        if lang == "rus" and re.search(r"[іїєґ]", text, re.I):
            return "ukr"
        if lang == "ara" and re.search(r"[پچژگ]", text):
            return "fas"
        if lang == "zho" and len(re.findall(r"[嘅咗唔係喺嘢冇佢哋啲]", text)) >= 3:
            return "yue"
        return lang
    words = [w.replace("’", "'") for w in re.findall(r"[^\W\d_]+(?:['’][^\W\d_]+)*", text.lower())]
    words = [w for i, w in enumerate(words) if w not in words[max(i - 1, 0):i]]  # "na na na" is no language's word
    if len(words) < 3:
        return ""
    score = {k: sum(w in ws for w in words) / len(words) for k, ws in _WORD_SETS.items()}
    best, second = sorted(score, key=score.get, reverse=True)[:2]
    # A few words that happen to exist in Polish don't make an English hook Polish: several different ones must.
    if score[best] < 0.12 or len({w for w in words if w in _WORD_SETS[best]}) < (2 if best == "eng" else 3):
        return ""
    if {best, second} == {"nor", "dan"} and score[best] == score[second]:
        return best
    return best if score[best] >= 1.08 * score[second] else ""


def lead(artist: str) -> str:
    return re.split(r",|&| x | feat\.? | ft\.? |;|/", artist)[0].strip()


def bare(title: str) -> str:
    return _VERSION.sub("", title).strip() or title.strip()


def pick(hits: list[dict], artist: str, title: str, duration: float = 0) -> dict:
    """{"language", "from"} from LRCLIB's answers, using only those that are this song."""
    votes: dict[str, float] = {}
    silent, seen = 0, set()
    for h in hits[:20]:
        a, t = h.get("artistName") or "", h.get("trackName") or ""
        if similarity(fold(bare(t)), fold(bare(title))) < 0.8:
            continue
        mine, theirs = parse(artist, title), parse(a, t)
        if not (mine.artists & theirs.artists or similarity(fold(lead(a)), fold(lead(artist))) >= 0.8):
            continue
        near = 2.0 if duration and abs((h.get("duration") or 0) - duration) <= 4 else 1.0
        words = h.get("plainLyrics") or ""
        if lang := detect(words):
            # Anyone can upload: the same words count once, and words that hold the title count for more.
            if (text := fold(words)[:200]) not in seen:
                seen.add(text)
                votes[lang] = votes.get(lang, 0) + near + (2 if f" {fold(bare(title))} " in f" {fold(words)} " else 0)
        elif h.get("instrumental") and not words.strip():
            silent += near
    if votes:
        return {"language": max(votes, key=votes.get), "from": "lyrics"}
    return {"language": "zxx", "from": "lyrics"} if silent else {}


def look_up(t, http, fix: dict | None = None) -> dict:
    """One song's language from lyrics. {} = LRCLIB doesn't have it."""
    if NO_WORDS.search(f"{t.title} {t.mix}"):
        return {"language": "zxx", "from": "title"}
    if m := _SUNG_IN.search(f"{t.title} {t.mix}"):  # "Night Song - English ver."
        return {"language": {"chinese": "zho"}.get(name := m[1].lower()) or next(c for c, n in LANGUAGE_NAMES.items() if n == name), "from": "title"}
    artist, title = t.artist, t.title
    if not artist and fix:
        artist, title = fix["artist"], fix["title"]
    elif not artist and " - " in title:  # "Night Song - Some Singer": the artist slipped into the title
        title, artist = title.split(" - ", 1)[0], title.rsplit(" - ", 1)[1]
    for params in ({"artist_name": lead(artist), "track_name": bare(title)}, {"q": f"{bare(title)} {artist}"}):
        if not artist or not bare(title):
            return {}
        hits = http.get_json(LRCLIB, params)
        if got := pick(hits if isinstance(hits, list) else [], artist, title, t.duration or 0):
            return got
    return {}


def strong(origin: dict) -> bool:
    """MusicBrainz knows the language of the words: nothing more to find out."""
    return bool(origin.get("language")) and any(c.get("language") == origin["language"] and c["source"].startswith("musicbrainz") for c in origin.get("clues") or [])


def unsure(lyrics: dict) -> bool:
    return lyrics.get("language") == "zxx" and lyrics.get("from") == "lyrics"


def needs_ears(origin: dict, lyrics: dict) -> bool:
    """No lyrics and no MusicBrainz: only listening (or an AI) can tell. "No words" is checked too, since it is often wrong."""
    if strong(origin):
        return origin["language"] == "zxx"
    return (not lyrics.get("language") or unsure(lyrics))


def _home(country: str) -> set[str]:
    """Languages people sing in there, besides English: "JP" -> {"jpn"}."""
    return {x for places, tongues in NATIONALITIES.values() if country in places for x in tongues}


def settled(heard: dict, told: dict, said: str = "", country: str = "") -> str:
    """The language Whisper named, if that is sure enough for this song, or ""."""
    lang, p, ears = told.get("language", ""), told.get("p", 0), verdict(heard)
    if not lang or said not in ("", "zxx", *CODES.values()):  # it calls Taiwanese or Amis "Mandarin": it doesn't know them
        return ""
    if lang == "eng":  # it also says English when there is hardly any voice, so that needs clear singing or a second opinion
        agrees = said == "eng" or heard["reads_as"] == "eng" and heard["words"] >= 5
        return "eng" if ears != "bits" and p >= (0.55 if agrees else 0.85) else ""
    return lang if p >= (SURE if ears != "bits" and (lang == said or lang in _home(country)) else 0.8) else ""


def needs_whisper(heard: dict, ai: dict, country: str = "") -> bool:
    """Singing that isn't plainly English, or that comes from somewhere with its own language."""
    said = ai.get("language") or ""
    return verdict(heard) in ("other", "unclear", "bits") or verdict(heard) == "eng" and (said not in ("", "eng", "zxx") or bool(_home(country)))


def origin_with(origin: dict, lyrics: dict, ai: dict, heard: dict | None = None, told: dict | None = None) -> dict:
    """The song's origin with the best language OCDJ has. `language_from` says where it came from."""
    def is_(language: str, source: str) -> dict:
        return origin | {"language": language, "language_from": source}

    heard = heard or {}
    if strong(origin) and lyrics.get("from") != "title":
        if origin["language"] == "zxx" and verdict(heard) == "eng" and heard["clear"] >= 20:
            return is_("eng", "heard")  # listed as having no words, but they are plain to hear
        return origin | {"language_from": "musicbrainz"}
    if lyrics.get("language") and not unsure(lyrics):
        return is_(lyrics["language"], lyrics["from"])
    said, sure = ai.get("language") or "", ai.get("sure") or "guess"
    foreign = said not in ("", "eng", "zxx")
    ears = verdict(heard)
    if ears == "none":
        return is_("zxx", "heard")
    if needs_whisper(heard, ai, origin.get("country", "")) and (lang := settled(heard, told or {}, said, origin.get("country", ""))):
        return is_(lang, "heard")
    # Bilingual songs are common, so an AI that places the song elsewhere needs a lot of clear English to be overruled.
    if ears == "eng" and not (foreign and (sure == "know" or sure == "likely" and heard["clear"] < 20)):
        return is_("eng", "heard")
    if ears in ("other", "unclear") and said in ("eng", heard["reads_as"]) and said == heard["reads_as"] and heard["words"] >= 12:
        return is_(said, "heard")  # two weak clues that agree
    if ears == "bits" and (sure == "guess" or said in ("", "zxx")):
        return is_("zxx", "heard")
    if ears == "other" and not foreign:  # someone sings, but not in clear English: the AI may well be wrong
        sure = "guess"
        said = origin.get("language") or said
    if unsure(lyrics) and not (said and said != "zxx" and sure != "guess") and ears != "other":
        return is_("zxx", lyrics["from"])
    if said and (sure != "guess" or not origin.get("language")):
        return is_(said, "guess" if sure == "guess" else "ai")
    return origin | {"language_from": ("guess" if ears == "other" and not foreign else "names") if origin.get("language") else ""}


def run_lyrics(tracks, results: dict, config, cache, make_http=None, on_step=lambda d, t: None, should_stop=lambda: False, workers: int = 6) -> dict:
    from .http import Http

    todo = [t for t in tracks if not strong((results.get(t.key) or {}).get("origin") or {}) and not cache.has(NS, t.key)]
    http = (make_http or (lambda: Http(config)))()
    found, done, failed = 0, 0, 0

    def one(t):
        if should_stop():
            return t, None
        try:
            r = results.get(t.key) or {}
            return t, look_up(t, http, r.get("tag_fix") if r.get("status") == "matched" else None)
        except Exception as e:  # noqa: BLE001 - one song's trouble doesn't stop the rest; it's asked again next time
            print(f"lyrics: {type(e).__name__}: {e}", flush=True)
            return t, None

    with ThreadPoolExecutor(workers) as pool:
        for t, got in pool.map(one, todo):
            done += 1
            if got is None:
                failed += 1
            else:
                cache.set(NS, t.key, got)
                found += bool(got)
            on_step(done, len(todo))
    return {"asked": done - failed, "found": found, "failed": failed}


def ask_batch(items: list[dict], on_attempt=lambda: None) -> dict[str, dict]:
    from .ai import ask

    reply = ask("languages", {"tracks": "\n".join(json.dumps(x, ensure_ascii=False) for x in items)}, "languages", on_attempt=on_attempt)
    ids = {x["id"] for x in items}
    return {x["id"]: {"language": lang, "sure": x["sure"]} for x in reply["tracks"]
            if x["id"] in ids and re.fullmatch(r"[a-z]{3}", lang := _norm_lang(x["language"])) and lang not in ("und", "mis")}


def item(i: int, t, result: dict) -> dict:
    out = {"id": i, "artist": t.artist, "title": " ".join(x for x in (t.title, f"({t.mix})" if t.mix else "") if x), "genre": result.get("bucket", ""),
           "country": (result.get("origin") or {}).get("country", "")}
    return {k: v for k, v in out.items() if v != ""}


def run_ai(tracks, results: dict, config, cache, on_step=lambda d, t: None, should_stop=lambda: False, keep: int = 0) -> dict:
    """Ask about songs no lyrics were found for. Saved as it goes; a song is never sent twice."""
    from .vibes import CapReached, Usage

    if config.provider == "fake":
        return {"asked": 0, "left": 0, "note": "Gemini is off, so songs without lyrics online have no language yet."}
    todo = [t for t in tracks if not cache.has(AI_NS, t.key) and not strong((results.get(t.key) or {}).get("origin") or {}) and needs_ears((results.get(t.key) or {}).get("origin") or {}, cache.get(NS, t.key) or {})
            and verdict(cache.get(HEARD_NS, t.key) or {}) not in ("none", "eng")]
    usage, lock = Usage(cache, config.section("vibes").get("daily_request_cap", 50)), Lock()
    size = int(config.section("vibes").get("language_batch_size", 180))
    saved, full, errors = 0, False, 0

    def take() -> None:
        with lock:  # batches run side by side: each request is counted before it is sent
            if usage.left <= keep:
                raise CapReached("kept for sets")
            usage.take()

    def one(batch):
        return {} if full or should_stop() else ask_batch([item(i, t, results.get(t.key) or {}) for i, t in enumerate(batch)], take)

    batches = [todo[i:i + size] for i in range(0, len(todo), size)]
    with ThreadPoolExecutor(3) as pool:
        jobs = {pool.submit(one, batch): batch for batch in batches}
        for n, job in enumerate(as_completed(jobs), 1):
            try:
                got = job.result()
            except CapReached:
                full = True
                continue
            except Exception as e:  # noqa: BLE001 - one bad answer doesn't lose the others; those songs are asked again next time
                print(f"languages: {type(e).__name__}: {e}", flush=True)
                errors += 1
                continue
            for i, t in enumerate(jobs[job]):
                if i in got:
                    cache.set(AI_NS, t.key, got[i])
                    saved += 1
            on_step(min(n * size, len(todo)), len(todo))
    left, note = len(todo) - saved, ""
    if left and full:
        note = f"Today's Gemini limit is used up, so {left:,} songs wait. Click Find languages again tomorrow."
    elif left and errors:
        note = f"Gemini didn't answer for {left:,} songs. Click Find languages again to retry."
    return {"asked": saved, "left": left, "note": note}


def run(tracks, results: dict, config, cache, make_http=None, on_step=lambda d, t: None, should_stop=lambda: False, say=lambda text: None) -> dict:
    """Give every song a language: lyrics first, then listening, then the AI for what is still open."""
    from .vibes import queue_order

    tracks = [t for t in queue_order(tracks) if t.key in results]
    say("Looking for lyrics to see what language each song is in...")
    lyrics = run_lyrics(tracks, results, config, cache, make_http, on_step, should_stop)
    say("Listening on this Mac to songs with no lyrics online...")
    ears = listen_all([t for t in tracks if needs_ears(results[t.key].get("origin") or {}, cache.get(NS, t.key) or {})], config, cache, on_step, should_stop)
    say("Asking Gemini about songs with no lyrics online...")
    ai = run_ai(tracks, results, config, cache, on_step, should_stop, int(config.section("sets").get("keep_requests", 0)))
    say("Listening again to songs that aren't sung in clear English...")
    told = tell_all([t for t in tracks if needs_ears(results[t.key].get("origin") or {}, cache.get(NS, t.key) or {})
                     and needs_whisper(cache.get(HEARD_NS, t.key) or {}, cache.get(AI_NS, t.key) or {}, (results[t.key].get("origin") or {}).get("country", ""))], config, cache, on_step, should_stop)
    return {"lyrics": lyrics["found"], "heard": ears["heard"], "ai": ai["asked"], "left": ai["left"], "note": " ".join(x for x in (ears["note"], told["note"], ai["note"]) if x)}
