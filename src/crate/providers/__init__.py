"""Provider adapters. Each adapter is one function:

    complete(prompt: str, *, config: Config, prompt_name: str, schema: dict | None) -> str

To add a provider: write providers/<name>.py with a `complete` function,
register it in PROVIDERS below, and set `provider = "<name>"` in config.toml.
Adapters raise RateLimitError for retryable errors; crate.ai.ask() handles retries.
"""

from __future__ import annotations

from collections.abc import Callable

from . import fake, gemini
from .errors import RateLimitError

Adapter = Callable[..., str]

PROVIDERS: dict[str, Adapter] = {
    "fake": fake.complete,
    "gemini": gemini.complete,
}


def get_provider(name: str) -> Adapter:
    try:
        return PROVIDERS[name]
    except KeyError:
        raise ValueError(f"Unknown provider {name!r}. Known: {sorted(PROVIDERS)}") from None


__all__ = ["PROVIDERS", "RateLimitError", "get_provider"]
