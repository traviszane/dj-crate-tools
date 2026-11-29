"""A dependency-free progress bar on stderr, with rate and ETA. Quiet when not a terminal
(prints a line every 5% instead), so overnight runs piped to a log stay readable."""

from __future__ import annotations

import sys
import time
from typing import Iterable, Iterator, TypeVar

T = TypeVar("T")


def _fmt(seconds: float) -> str:
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}h{m:02d}m" if h else f"{m}m{s:02d}s"


def progress(items: Iterable[T], total: int | None = None, label: str = "", stream=None) -> Iterator[T]:
    stream = stream or sys.stderr
    items = list(items) if total is None else items
    total = len(items) if total is None else total  # type: ignore[arg-type]
    tty = hasattr(stream, "isatty") and stream.isatty()
    start = time.monotonic()
    last_pct = -1
    for i, item in enumerate(items, 1):
        yield item
        elapsed = time.monotonic() - start
        rate = i / elapsed if elapsed > 0 else 0
        eta = (total - i) / rate if rate else 0
        pct = int(i * 100 / total) if total else 100
        if tty:
            bar = "#" * (pct // 4) + "-" * (25 - pct // 4)
            stream.write(f"\r{label} [{bar}] {i}/{total} {pct}%  ETA {_fmt(eta)}   ")
            stream.flush()
        elif pct // 5 != last_pct // 5 or i == total:
            stream.write(f"{label} {i}/{total} ({pct}%) elapsed {_fmt(elapsed)} ETA {_fmt(eta)}\n")
            last_pct = pct
    if tty and total:
        stream.write("\n")
