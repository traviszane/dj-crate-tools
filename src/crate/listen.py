"""Listens to songs on this Mac to tell whether anyone sings and whether the words are English.

It uses what macOS 26 and later already has (sound recognition and English speech to text), through the
small program in native/listen.swift. Nothing is downloaded or sent anywhere, and only numbers are saved,
never the words it heard. `evals/run_language_eval.py` measures it on songs whose language is known."""

from __future__ import annotations

import hashlib
import json
import platform
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from statistics import mean

NS, VERSION = "heard", 1
SOURCE = Path(__file__).parent / "native" / "listen.swift"
SWIFTC = "/usr/bin/swiftc"
PATIENCE = 180  # seconds for one song; a file that gets stuck is skipped


def why_not() -> str:
    """Why this Mac can't listen, or ""."""
    if platform.system() != "Darwin" or int(platform.mac_ver()[0].split(".")[0] or 0) < 26:
        return "Listening to songs needs macOS 26 or later."
    if subprocess.run(["/usr/bin/xcode-select", "-p"], capture_output=True).returncode:
        return "Listening to songs needs Apple's command line tools. In Terminal: xcode-select --install"
    return ""


def program(config) -> Path:
    """The compiled listener, built again only when its source changes."""
    out = config.path("cache") / f"listen-{hashlib.sha256(SOURCE.read_bytes()).hexdigest()[:10]}"
    if not out.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
        done = subprocess.run([SWIFTC, "-O", "-parse-as-library", str(SOURCE), "-o", str(out)], capture_output=True, text=True)
        if done.returncode:
            raise RuntimeError("Couldn't build the listener: " + done.stderr.strip()[-300:])
    return out


class Ear:
    """One running listener: a path in, what it heard out. Apple's models load once, so keep it for many songs."""

    def __init__(self, binary: Path):
        self.binary, self.proc = binary, None

    def hear(self, path: str) -> dict:
        if "\n" in path:
            return {"error": "unusual file name"}
        if self.proc is None or self.proc.poll() is not None:
            self.proc = subprocess.Popen(["/usr/bin/nice", "-n", "10", str(self.binary)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        watchdog = threading.Timer(PATIENCE, self.proc.kill)
        watchdog.start()
        try:
            self.proc.stdin.write(path + "\n")
            self.proc.stdin.flush()
            line = self.proc.stdout.readline()
            return json.loads(line) if line else {"error": "stopped answering"}
        except (OSError, ValueError) as e:
            return {"error": f"{type(e).__name__}: {e}"}
        finally:
            watchdog.cancel()

    def close(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.stdin.close()
            self.proc.wait(10)


def numbers(heard: dict) -> dict:
    """What is worth keeping of one answer: how much voice, and how well it read as English."""
    from .language import detect

    rows = heard.get("voice") or []
    if heard.get("error") or not rows:
        return {}
    sung, spoken = [r[1] for r in rows], [r[2] for r in rows]
    words = [(w.strip(), sure) for w, sure in heard.get("words") or [] if w.strip()]
    text = " ".join(w for w, _ in words)
    return {"v": VERSION, "voice": max(sung), "voiced": round(mean(x > 0.3 for x in sung), 3), "speech": max(spoken),
            "spoken": round(mean(x > 0.4 for x in spoken), 3), "at": heard.get("at", 0), "words": len(text.split()),
            "clear": sum(sure > 0.5 for _, sure in words), "sure": round(mean(s for _, s in words), 3) if words else 0,
            "reads_as": detect(text), "english": "words" in heard or "at" not in heard}


def verdict(h: dict) -> str:
    """"none" (nobody sings), "eng", "other" (clear singing that isn't plain English), "bits" (a few vocal sounds), or "" (not heard)."""
    if not h:
        return ""
    if h["voice"] < 0.25 and h["speech"] < 0.4:
        return "none"
    if h["reads_as"] == "eng" and h["words"] >= 12 and h["clear"] >= max(12, 0.3 * h["words"]):
        return "eng"
    if h["voiced"] < 0.12 and h["spoken"] < 0.05 and h["words"] < 6:
        return "bits"
    return "other" if h["english"] and h["clear"] < 12 and (h["voiced"] >= 0.2 or h["spoken"] >= 0.1) else "unclear"


def listen_all(tracks, config, cache, on_step=lambda d, t: None, should_stop=lambda: False, workers: int = 2, make_ear=None) -> dict:
    """Listen to every song not heard yet. Saved as it goes; about 2 to 3 seconds a song."""
    todo = [t for t in tracks if t.path and (cache.get(NS, t.key) or {}).get("v") != VERSION and Path(t.path).is_file()]
    if not todo:
        return {"heard": 0, "failed": 0, "note": ""}
    if make_ear is None:
        if note := why_not():
            return {"heard": 0, "failed": len(todo), "note": note}
        binary = program(config)
        make_ear = lambda: Ear(binary)  # noqa: E731
    count, lock = {"heard": 0, "failed": 0, "done": 0}, threading.Lock()

    def work(part):
        ear = make_ear()
        try:
            for t in part:
                if should_stop():
                    return
                got = numbers(ear.hear(t.path))
                if got:
                    cache.set(NS, t.key, got)
                with lock:
                    count["heard" if got else "failed"] += 1
                    count["done"] += 1
                    done = count["done"]
                on_step(done, len(todo))
        finally:
            ear.close()

    with ThreadPoolExecutor(workers) as pool:
        for job in as_completed([pool.submit(work, todo[i::workers]) for i in range(workers)]):
            job.result()
    return {"heard": count["heard"], "failed": count["failed"], "note": ""}
