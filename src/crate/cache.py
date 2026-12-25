"""A small persistent key-value cache (SQLite) in private/cache/. Every write commits at once,
so a run that is stopped (Ctrl-C, laptop sleep) resumes where it left off."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Iterator


class Cache:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        # Used by one thread at a time; the last user may be another thread than the one that opened it.
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=30)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS kv (ns TEXT, key TEXT, value TEXT, updated REAL, "
            "PRIMARY KEY (ns, key))"
        )
        self.db.commit()

    def get(self, ns: str, key: str, default: Any = None) -> Any:
        row = self.db.execute("SELECT value FROM kv WHERE ns=? AND key=?", (ns, key)).fetchone()
        return json.loads(row[0]) if row else default

    def has(self, ns: str, key: str) -> bool:
        return self.db.execute("SELECT 1 FROM kv WHERE ns=? AND key=?", (ns, key)).fetchone() is not None

    def set(self, ns: str, key: str, value: Any) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO kv VALUES (?, ?, ?, ?)",
            (ns, key, json.dumps(value, ensure_ascii=False), time.time()),
        )
        self.db.commit()

    def delete(self, ns: str, key: str) -> None:
        self.db.execute("DELETE FROM kv WHERE ns=? AND key=?", (ns, key))
        self.db.commit()

    def items(self, ns: str) -> Iterator[tuple[str, Any]]:
        for key, value in self.db.execute("SELECT key, value FROM kv WHERE ns=?", (ns,)):
            yield key, json.loads(value)

    def all(self, ns: str) -> dict[str, Any]:
        return dict(self.items(ns))

    def count(self, ns: str) -> int:
        return self.db.execute("SELECT COUNT(*) FROM kv WHERE ns=?", (ns,)).fetchone()[0]

    def forget(self, ns: str, older_than_days: float) -> None:
        """Drop entries saved more than N days ago."""
        self.db.execute("DELETE FROM kv WHERE ns=? AND updated<?", (ns, time.time() - older_than_days * 86400))
        self.db.commit()

    def close(self) -> None:
        self.db.close()


def open_cache(config) -> Cache:
    return Cache(config.path("cache") / "crate.sqlite")
