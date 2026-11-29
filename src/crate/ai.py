"""The single entry point for every AI call in this project: ask().

    ask("summarize", {"items": "..."}, "summary")  -> dict validated against schemas/summary.json
    ask("summarize", {"items": "..."})             -> str

Run from the command line:  python -m crate.ai <prompt_name> '<json inputs>' [schema_name]
"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

import jsonschema

from .config import Config, load_config
from .providers import RateLimitError, get_provider

_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
_sleep = time.sleep  # replaced in tests


def ask(prompt_name: str, inputs: dict, schema_name: str | None = None, on_attempt=None) -> dict | str:
    """on_attempt: optional callable run before every provider request (retries included);
    it may raise to stop, which is how daily request caps are enforced."""
    config = load_config()
    prompt = _fill(_read(config.path("prompts") / f"{prompt_name}.md"), inputs)
    schema = (
        json.loads(_read(config.path("schemas") / f"{schema_name}.json")) if schema_name else None
    )
    adapter = get_provider(config.provider)
    def call() -> str:
        if on_attempt is not None:
            on_attempt()
        return adapter(prompt, config=config, prompt_name=prompt_name, schema=schema)

    text = _with_retries(call, config)
    if schema is None:
        return text
    data = json.loads(_strip_fences(text))
    jsonschema.validate(data, schema)
    return data


def _read(path: Path) -> str:
    if not path.is_file():
        raise FileNotFoundError(path)
    return path.read_text()


def _fill(template: str, inputs: dict) -> str:
    """Replace {name} with inputs[name]. Unknown placeholders are an error; JSON braces are left alone."""
    missing = sorted({m for m in _PLACEHOLDER.findall(template) if m not in inputs})
    if missing:
        raise KeyError(f"Missing inputs for placeholders: {missing}")

    def value(match: re.Match) -> str:
        v = inputs[match.group(1)]
        return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)

    return _PLACEHOLDER.sub(value, template)


def _with_retries(call, config: Config) -> str:
    retry = config.retry
    attempt = 0
    while True:
        try:
            return call()
        except RateLimitError:
            if attempt >= retry["max_retries"]:
                raise
            _sleep(min(retry["base_delay"] * 2**attempt, retry["max_delay"]))
            attempt += 1


def _strip_fences(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        text = text.rsplit("```", 1)[0]
    return text.strip()


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit("usage: python -m crate.ai <prompt_name> '<json inputs>' [schema_name]")
    result = ask(sys.argv[1], json.loads(sys.argv[2]), sys.argv[3] if len(sys.argv) > 3 else None)
    print(json.dumps(result, indent=2) if isinstance(result, dict) else result)
