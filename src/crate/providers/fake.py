"""Offline provider: returns canned responses from prompts/fake/<prompt_name>.json or .txt.

Free, deterministic, no network. Used by tests, CI and offline development.
"""

from __future__ import annotations

import json
from typing import Any


def complete(prompt: str, *, config: Any, prompt_name: str, schema: dict | None = None) -> str:
    folder = config.path("fake_responses")
    for suffix in (".json", ".txt"):
        file = folder / f"{prompt_name}{suffix}"
        if file.is_file():
            return file.read_text()
    if schema is not None:
        raise FileNotFoundError(
            f"No canned response for {prompt_name!r}. Add {folder / (prompt_name + '.json')}"
        )
    return json.dumps({"fake": True, "prompt_chars": len(prompt)})
