"""Example daily job: read input items, summarize them in batches via ask(), write a dated JSON file.

Run: python -m app.daily   (or: make daily)
Uses the provider in config.toml ("fake" by default). APP_PROVIDER=gemini for real calls.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path

from .ai import ask
from .config import load_config


def read_items(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def run(today: date | None = None) -> Path:
    config = load_config()
    today = today or date.today()
    items = read_items(config.path("input"))
    size = max(config.batch_size, 1)

    batches = []
    for start in range(0, len(items), size):
        chunk = items[start : start + size]
        text = "\n".join(f"- {item.get('text', '')}" for item in chunk)
        batches.append(ask("summarize", {"items": text}, "summary"))

    out_dir = config.path("output")
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"{today.isoformat()}.json"
    payload = {
        "date": today.isoformat(),
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "provider": config.provider,
        "item_count": len(items),
        "batches": batches,
    }
    out_file.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
    return out_file


if __name__ == "__main__":
    print(f"Wrote {run()}")
