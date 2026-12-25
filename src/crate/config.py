"""Load config.toml, the editable settings files (buckets/energy/quality/buylist), the personal
override private/local.toml, and .env. Standard library only."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PACKAGE_ROOT = Path(__file__).resolve().parents[2]


def find_config_file() -> Path:
    """APP_CONFIG env var, else config.toml in cwd or a parent, else the repo root."""
    if env := os.environ.get("APP_CONFIG"):
        return Path(env).resolve()
    here = Path.cwd().resolve()
    for folder in (here, *here.parents):
        candidate = folder / "config.toml"
        if candidate.is_file():
            return candidate
    return PACKAGE_ROOT / "config.toml"


def _merge(base: dict, extra: dict) -> dict:
    out = dict(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


@dataclass(frozen=True)
class Config:
    root: Path
    raw: dict[str, Any]
    _settings: dict[str, dict] = field(default_factory=dict, compare=False, repr=False)

    @property
    def ai(self) -> dict[str, Any]:
        return self.raw.get("ai", {})

    @property
    def provider(self) -> str:
        return os.environ.get("APP_PROVIDER") or self.ai.get("provider", "fake")

    @property
    def model(self) -> str:
        return self.ai["model"]

    def model_for(self, prompt_name: str) -> str:
        """The model for one prompt: APP_MODEL, else [ai.models] <prompt>, else the default."""
        return os.environ.get("APP_MODEL") or self.ai.get("models", {}).get(prompt_name) or self.model

    @property
    def temperature(self) -> float:
        return float(self.ai.get("temperature", 0.2))

    @property
    def batch_size(self) -> int:
        return int(self.ai.get("batch_size", 10))

    @property
    def retry(self) -> dict[str, float]:
        return {"max_retries": 5, "base_delay": 2.0, "max_delay": 60.0, **self.ai.get("retry", {})}

    def section(self, name: str) -> dict[str, Any]:
        return self.raw.get(name, {})

    def path(self, key: str) -> Path:
        """Resolve a [paths] entry relative to the config file's folder."""
        return (self.root / self.raw["paths"][key]).resolve()

    def resolve(self, value: str | Path) -> Path:
        """Resolve a user path: ~ expanded, relative paths from the config folder."""
        p = Path(str(value)).expanduser()
        return p if p.is_absolute() else (self.root / p).resolve()

    def settings(self, name: str) -> dict[str, Any]:
        """Load one of the editable settings files named in [paths] (buckets, energy, ...)."""
        if name not in self._settings:
            file = self.path(name)
            data = tomllib.loads(file.read_text()) if file.is_file() else {}
            if name == "buckets" and "holiday" in data:  # the owner's own songs stay out of the repo
                for key in ("words", "except", "songs"):
                    data["holiday"][key] = data["holiday"].get(key, []) + self.section("holiday").get(key, [])
            self._settings[name] = data
        return self._settings[name]

    def folders(self) -> dict[str, Path]:
        """The scanned library folders that are set: {"main": Path, "hd": Path}."""
        lib = self.section("library")
        out = {}
        for name in ("main", "hd"):
            value = lib.get(f"{name}_folder", "")
            if value:
                out[name] = self.resolve(value)
        return out


def load_env(path: Path) -> None:
    """Minimal .env reader: KEY=VALUE lines. Real environment variables win."""
    if not path.is_file():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip().strip('"').strip("'")
        # An empty line isn't a value: a key filled in later is picked up without a restart.
        if value and not os.environ.get(key):
            os.environ[key] = value


def load_config(path: Path | str | None = None) -> Config:
    file = Path(path).resolve() if path else find_config_file()
    with file.open("rb") as f:
        raw = tomllib.load(f)
    local = file.parent / raw.get("paths", {}).get("local", "private/local.toml")
    if local.is_file():
        raw = _merge(raw, tomllib.loads(local.read_text()))
    load_env(file.parent / ".env")
    return Config(root=file.parent, raw=raw)
