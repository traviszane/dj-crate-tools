"""Optional AI step: vibe descriptors, a suggested energy rating, and (only when the origin clues
disagree or are missing) a country/language tiebreak, all in one Gemini request per batch.

- Daily cap on requests (config.toml [vibes] daily_request_cap), retries included. At the cap
  the rest stays queued for the next run.
- Queue order: tracks in Rekordbox or in playlists first, then highly rated/played, then the rest.
- Results are cached per track, so a track is never sent twice."""

from __future__ import annotations

import json
from datetime import date

from .ai import ask
from .library import Track


class CapReached(RuntimeError):
    pass


class Usage:
    """Counts Gemini requests per calendar day in the cache; raises CapReached at the cap."""

    def __init__(self, cache, cap: int, today: date | None = None):
        self.cache, self.cap = cache, int(cap)
        self.day = (today or date.today()).isoformat()

    @property
    def used(self) -> int:
        return int(self.cache.get("ai_usage", self.day, 0))

    @property
    def left(self) -> int:
        return max(self.cap - self.used, 0)

    def take(self) -> None:
        if self.used >= self.cap:
            raise CapReached(f"Daily Gemini cap reached ({self.cap} requests on {self.day}).")
        self.cache.set("ai_usage", self.day, self.used + 1)


def queue_order(tracks: list[Track], in_playlists: set[str] | None = None) -> list[Track]:
    in_playlists = in_playlists or set()

    def key(t: Track):
        first = 0 if (t.in_rekordbox or t.playlists or t.key in in_playlists) else 1
        return (first, -t.rating, -t.play_count, t.key)

    return sorted(tracks, key=key)


def _energy_scale(energy: dict) -> str:
    levels = energy.get("levels", {})
    return "\n".join(f"  {k} = {v}" for k, v in sorted(levels.items(), key=lambda kv: int(kv[0])))


def clamp_energy(value: int, moment: str, energy: dict) -> int:
    lo, hi = energy.get("moments", {}).get(moment, [1, 5])
    return max(int(lo), min(int(hi), int(value)))


def track_payload(t: Track, result: dict) -> dict:
    origin = result.get("origin") or {}
    p = {
        "id": t.key,
        "artist": t.artist,
        "title": t.title,
        "mix": t.mix,
        "genre": result.get("bucket") or t.genre,
        "tags": result.get("genre_tags", [])[:8],
        "bpm": round(t.bpm) if t.bpm else None,
        "key": t.tonality or None,
        "year": result.get("year") or t.year or None,
        "origin_question": bool(origin.get("needs_ai")),
    }
    if p["origin_question"]:
        p["origin_clues"] = [f"{c['source']}: {c.get('country') or ''} {c.get('language') or ''} {c.get('detail') or ''}".strip()
                             for c in origin.get("clues", [])]
    return p


def run_vibes(tracks: list[Track], results: dict[str, dict], config, cache, limit: int | None = None,
              in_playlists: set[str] | None = None, log=print) -> dict[str, dict]:
    """Send queued tracks in batches. Returns {track_key: vibe dict} for tracks done this run."""
    vcfg = config.section("vibes")
    usage = Usage(cache, vcfg.get("daily_request_cap", 50))
    batch_size = int(vcfg.get("batch_size", 50))
    energy = config.settings("energy")
    queue = [t for t in queue_order(tracks, in_playlists) if t.key in results and not cache.has("vibes", t.key)]
    if limit is not None:
        queue = queue[:limit]
    done: dict[str, dict] = {}
    if not queue:
        return done
    log(f"Vibes: {len(queue)} tracks queued, {usage.left} of {usage.cap} Gemini requests left today.")
    for start in range(0, len(queue), batch_size):
        batch = queue[start:start + batch_size]
        if usage.left <= 0:
            log(f"Daily cap reached. {len(queue) - start} tracks stay queued for the next run.")
            break
        payload = [track_payload(t, results[t.key]) for t in batch]
        try:
            reply = ask("vibes", {"tracks": json.dumps(payload, ensure_ascii=False),
                                  "energy_scale": _energy_scale(energy)}, "vibes", on_attempt=usage.take)
        except CapReached:
            log(f"Daily cap reached. {len(queue) - start} tracks stay queued for the next run.")
            break
        wanted = {t.key for t in batch}
        for item in reply.get("tracks", []):
            if item["id"] not in wanted:
                continue
            item["energy"] = clamp_energy(item["energy"], item["set_moment"], energy)
            item["vibes"] = [v.strip().lower() for v in item["vibes"]][:5]
            cache.set("vibes", item["id"], item)
            done[item["id"]] = item
    return done
