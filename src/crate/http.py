"""HTTP for the metadata APIs: one throttle per host, a proper User-Agent, retries on 429/503,
and every successful response cached in private/cache (so a lookup is never repeated).

Tests replace `Http` with a fake that returns canned JSON; nothing here is used offline."""

from __future__ import annotations

import json
import threading
import time
from urllib.parse import urlencode, urlparse


def cache_key(url: str, params: dict | None = None) -> str:
    """The full address, with the parameters in a fixed order."""
    return f"{url}?{urlencode(sorted(params.items()))}" if params else url


class HttpError(RuntimeError):
    def __init__(self, status: int, url: str, body: str = ""):
        super().__init__(f"HTTP {status} for {url.split('?')[0]}")
        self.status = status
        self.body = body


class Http:
    # Shared by every Http in this process, so two jobs at once still keep to each site's limit.
    _next: dict[str, float] = {}
    _lock = threading.Lock()

    def __init__(self, config, cache=None):
        lk = config.section("lookups")
        self.user_agent = lk.get("user_agent", "dj-crate-tools")
        self.timeout = float(lk.get("timeout", 20))
        self.intervals = {
            "musicbrainz.org": float(lk.get("musicbrainz_interval", 1.1)),
            "api.discogs.com": float(lk.get("discogs_interval", 1.1)),
            "ws.audioscrobbler.com": float(lk.get("lastfm_interval", 0.25)),
            "api.deezer.com": float(lk.get("deezer_interval", 0.15)),
            "itunes.apple.com": float(lk.get("itunes_interval", 3.1)),
            "lrclib.net": float(lk.get("lrclib_interval", 0.35)),
            "api.spotify.com": float(lk.get("spotify_interval", 0.35)),
            "api.soundcloud.com": float(lk.get("soundcloud_interval", 0.65)),  # about 100 a minute
        }
        self.cache = cache
        self._client = None

    def _wait(self, host: str) -> None:
        gap = self.intervals.get(host, 0)
        if not gap:
            return
        with self._lock:  # take the next free slot, then wait for it without holding others up
            start = max(time.monotonic(), self._next.get(host, 0))
            self._next[host] = start + gap
        time.sleep(max(start - time.monotonic(), 0))

    def get_json(self, url: str, params: dict | None = None, headers: dict | None = None,
                 cache_ns: str | None = None, retries: int = 4) -> dict:
        full = cache_key(url, params)
        if cache_ns and self.cache is not None:
            hit = self.cache.get(cache_ns, full)
            if hit is not None:
                return hit
        import httpx

        if self._client is None:
            self._client = httpx.Client(timeout=self.timeout, follow_redirects=True)
        host = urlparse(url).netloc
        hdrs = {"User-Agent": self.user_agent, "Accept": "application/json", **(headers or {})}
        for attempt in range(retries + 1):
            self._wait(host)
            try:
                r = self._client.get(full, headers=hdrs)
            except httpx.TransportError:
                if attempt == retries:
                    raise
                time.sleep(2 ** attempt)
                continue
            if r.status_code in (429, 500, 502, 503, 504) and attempt < retries:
                wait = float(r.headers.get("Retry-After", 0) or 0) or 2 ** (attempt + 1)
                time.sleep(min(wait, 60))
                continue
            if r.status_code == 404:
                data: dict = {"_not_found": True}
                break
            if r.status_code >= 400:
                raise HttpError(r.status_code, full, r.text[:500])
            data = r.json()
            break
        if cache_ns and self.cache is not None:
            self.cache.set(cache_ns, full, data)
        return data


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False)
