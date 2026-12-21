"""Every test runs against a temporary config: real prompts/schemas/settings files, temp private/
folder and library folders, fake provider, no network."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).parent))


def write_config(folder: Path, provider: str = "fake", cap: int = 50, batch: int = 50, min_group: int = 8,
                 **retry: float) -> Path:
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

[vibes]
daily_request_cap = {cap}
batch_size = {batch}

[library]
source = "xml"
rekordbox_xml = "private/rekordbox.xml"
main_folder = "music/main"
hd_folder = "music/hd"
audio_extensions = [".mp3", ".wav", ".aiff", ".flac", ".m4a"]

[matching]
match_threshold = 0.85
review_threshold = 0.60

[lookups]
user_agent = "dj-crate-tools-tests/0 ( https://example.invalid )"
musicbrainz_interval = 0
discogs_interval = 0
lastfm_interval = 0
max_genre_tags = 6

[playlists]
min_group_size = {min_group}
root_folder = "crate"

[stores]
qobuz_region = "us-en"

[spotify]
redirect_uri = "http://127.0.0.1:8888/callback"
scopes = "playlist-read-private"

[paths]
prompts = "{REPO / 'prompts'}"
schemas = "{REPO / 'schemas'}"
fake_responses = "{REPO / 'prompts' / 'fake'}"
private = "private"
cache = "private/cache"
output = "private/output"
backups = "private/backups"
evals = "{REPO / 'evals' / 'examples.jsonl'}"
buckets = "{REPO / 'buckets.toml'}"
energy = "{REPO / 'energy.toml'}"
roles = "{REPO / 'roles.toml'}"
sets = "{REPO / 'sets.toml'}"
quality = "{REPO / 'quality.toml'}"
buylist = "{REPO / 'buylist.toml'}"
local = "private/local.toml"
"""
    )
    return config


@pytest.fixture
def project(tmp_path, monkeypatch):
    for var in ("APP_PROVIDER", "GEMINI_API_KEY", "DISCOGS_TOKEN", "LASTFM_API_KEY", "SPOTIFY_CLIENT_ID",
                "SPOTIFY_CLIENT_SECRET"):
        monkeypatch.delenv(var, raising=False)
    config = write_config(tmp_path)
    monkeypatch.setenv("APP_CONFIG", str(config))
    monkeypatch.setattr("crate.quality.ffmpeg_path", lambda: None)  # tests never need ffmpeg
    (tmp_path / "music" / "main").mkdir(parents=True)
    (tmp_path / "music" / "hd").mkdir(parents=True)
    (tmp_path / "private").mkdir()
    return tmp_path


@pytest.fixture
def config(project):
    from crate.config import load_config

    return load_config()


@pytest.fixture
def cache(config):
    from crate.cache import open_cache

    c = open_cache(config)
    yield c
    c.close()


@pytest.fixture
def decoder(monkeypatch):
    """Stand-in for ffmpeg: WAVs are read for real; other files return noise with the cutoff
    set in the returned dict (by file name), default full band."""
    import numpy as np

    from crate import quality

    cutoffs: dict[str, float | None] = {}
    monkeypatch.setattr(quality, "ffmpeg_path", lambda: "/usr/local/bin/ffmpeg")

    def decode(path, start, seconds, sr):
        if str(path).endswith(".wav"):
            return quality._read_wav(path, start, seconds)
        rng = np.random.default_rng(0)
        x = rng.standard_normal(int(sr * min(seconds, 2)))
        spec = np.fft.rfft(x)
        f = np.fft.rfftfreq(len(x), 1 / sr)
        cut = cutoffs.get(path.name)
        if cut:
            spec[f > cut * 1000] = 0
        y = np.fft.irfft(spec, len(x))
        return (y / np.abs(y).max() * 0.5).astype(np.float32), sr

    monkeypatch.setattr(quality, "decode", decode)
    return cutoffs
