"""Which language someone sings in, for songs where listen.py heard singing it couldn't call English.

Uses Whisper (MIT, runs only on this Mac) through the optional `pywhispercpp` package and one model file in
private/models/. Only the language and how sure it is are saved. Without them this step is skipped."""

from __future__ import annotations

from pathlib import Path

import numpy as np

NS, VERSION = "sung_language", 1
MODEL = "ggml-large-v3-turbo-q5_0.bin"
MODEL_URL = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/" + MODEL
RATE, SECONDS = 16000, 28  # Whisper hears 30 seconds at a time
SURE = 0.6  # below this it is only a hint
# Whisper's two-letter codes -> ISO 639-3. The ones left out are never sung in a DJ library, only misheard.
CODES = {
    "en": "eng", "zh": "zho", "de": "deu", "es": "spa", "ru": "rus", "ko": "kor", "fr": "fra", "ja": "jpn", "pt": "por", "tr": "tur", "pl": "pol",
    "ca": "cat", "nl": "nld", "ar": "ara", "sv": "swe", "it": "ita", "id": "ind", "hi": "hin", "fi": "fin", "vi": "vie", "he": "heb", "uk": "ukr",
    "el": "ell", "ms": "msa", "cs": "ces", "ro": "ron", "da": "dan", "hu": "hun", "ta": "tam", "no": "nor", "th": "tha", "ur": "urd", "hr": "hrv",
    "bg": "bul", "sk": "slk", "te": "tel", "fa": "fas", "bn": "ben", "sr": "srp", "sl": "slv", "et": "est", "eu": "eus", "is": "isl", "mn": "mon",
    "sw": "swa", "gl": "glg", "pa": "pan", "yo": "yor", "ka": "kat", "am": "amh", "ht": "hat", "tl": "tgl", "ln": "lin", "ha": "hau", "yue": "yue",
}


def model_file(config) -> Path:
    return config.path("cache").parent / "models" / MODEL


def why_not(config) -> str:
    """Why this step is skipped, or ""."""
    import importlib.util

    if importlib.util.find_spec("pywhispercpp") is None or not model_file(config).is_file():
        return "To tell other languages apart, add Whisper (see README)."
    return ""


def load(config):
    """A function: samples -> {two-letter code: probability}."""
    from pywhispercpp.model import Model

    model = Model(str(model_file(config)), print_progress=False, print_realtime=False, redirect_whispercpp_logs_to=None, n_threads=4)
    return lambda audio: {k: float(v) for k, v in model.auto_detect_language(audio)[1].items()}


def tell(path: Path, at: float, ask, decode=None) -> dict:
    """{"language", "p", "eng"} from two stretches where the voice is strongest. {} = couldn't be read."""
    if decode is None:
        from .quality import decode
    heard = []
    for start in (at, at + 17):
        audio = np.asarray(decode(path, start, SECONDS, RATE)[0], dtype=np.float32)
        if len(audio) >= 5 * RATE:
            heard.append(ask(audio))
    if not heard:
        return {}
    mean = {code: float(np.mean([h.get(code, 0) for h in heard])) for code in CODES}
    best = max(mean, key=mean.get)
    return {"v": VERSION, "language": CODES[best], "p": round(mean[best], 3), "eng": round(mean["en"], 3)}


def tell_all(tracks, config, cache, on_step=lambda d, t: None, should_stop=lambda: False, ask=None, decode=None) -> dict:
    """One song at a time, since the model takes about 1 GB of memory. Saved as it goes."""
    from .listen import NS as HEARD

    todo = [t for t in tracks if t.path and (cache.get(NS, t.key) or {}).get("v") != VERSION and Path(t.path).is_file()]
    if not todo:
        return {"told": 0, "note": ""}
    if ask is None:
        if note := why_not(config):
            return {"told": 0, "note": note}
        ask = load(config)
    told = 0
    for n, t in enumerate(todo, 1):
        if should_stop():
            break
        try:
            got = tell(Path(t.path), (cache.get(HEARD, t.key) or {}).get("at", 0), ask, decode)
        except Exception as e:  # noqa: BLE001 - one unreadable file doesn't stop the rest
            print(f"tongue: {type(e).__name__}: {e}", flush=True)
            got = {}
        if got:
            cache.set(NS, t.key, got)
            told += 1
        on_step(n, len(todo))
    return {"told": told, "note": ""}
