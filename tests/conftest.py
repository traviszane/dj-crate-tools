"""Every test runs against a temporary config: real prompts/schemas, temp data folder, fake provider."""

from __future__ import annotations

from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


def write_config(folder: Path, provider: str = "fake", **retry: float) -> Path:
    retry_lines = "\n".join(f"{k} = {v}" for k, v in retry.items())
    config = folder / "config.toml"
    config.write_text(
        f"""
[ai]
provider = "{provider}"
model = "test-model"
temperature = 0.0
batch_size = 2

[ai.retry]
{retry_lines}

[paths]
prompts = "{REPO / 'prompts'}"
schemas = "{REPO / 'schemas'}"
fake_responses = "{REPO / 'prompts' / 'fake'}"
data = "data"
input = "data/input/items.jsonl"
output = "data/output"
evals = "{REPO / 'evals' / 'examples.jsonl'}"
"""
    )
    return config


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.delenv("APP_PROVIDER", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    config = write_config(tmp_path)
    monkeypatch.setenv("APP_CONFIG", str(config))
    (tmp_path / "data" / "input").mkdir(parents=True)
    return tmp_path
