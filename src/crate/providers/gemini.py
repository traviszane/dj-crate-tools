"""Gemini adapter (google-genai SDK). Reads GEMINI_API_KEY from the environment."""

from __future__ import annotations

import os
from typing import Any

from .errors import RateLimitError

RETRYABLE_CODES = {429, 500, 503}


def complete(prompt: str, *, config: Any, prompt_name: str, schema: dict | None = None) -> str:
    from google import genai  # imported lazily so the fake provider needs no SDK setup
    from google.genai import errors, types

    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not set. Copy .env.example to .env and add your key.")

    settings: dict[str, Any] = {"temperature": config.temperature}
    if schema is not None:
        settings["response_mime_type"] = "application/json"
        # Gemini accepts a JSON Schema subset; drop meta keys it doesn't need.
        settings["response_json_schema"] = {
            k: v for k, v in schema.items() if k not in ("$schema", "$id", "title")
        }

    client = genai.Client(api_key=api_key)
    try:
        response = client.models.generate_content(
            model=config.model_for(prompt_name),
            contents=prompt,
            config=types.GenerateContentConfig(**settings),
        )
    except errors.APIError as exc:
        if exc.code in RETRYABLE_CODES:
            raise RateLimitError(str(exc)) from exc
        raise
    return response.text or ""
