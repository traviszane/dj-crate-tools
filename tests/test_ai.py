import json

import jsonschema
import pytest

from crate import ai
from crate.providers import PROVIDERS, RateLimitError

from conftest import write_config


# --- prompt filling ---------------------------------------------------------

def test_fill_replaces_placeholders():
    assert ai._fill("Hi {name}, {n} items", {"name": "Ana", "n": 3}) == "Hi Ana, 3 items"


def test_fill_json_encodes_non_strings_and_leaves_json_braces():
    out = ai._fill('Data: {data}\nShape: {"a": 1}', {"data": {"x": [1, 2]}})
    assert out == 'Data: {"x": [1, 2]}\nShape: {"a": 1}'


def test_fill_missing_input_raises():
    with pytest.raises(KeyError, match="name"):
        ai._fill("Hi {name}", {})


def test_missing_prompt_file_raises(project):
    with pytest.raises(FileNotFoundError):
        ai.ask("does_not_exist", {})


# --- fake provider ----------------------------------------------------------

def test_fake_provider_text(project):
    assert ai.ask("hello", {"name": "world"}).strip() == "Hello from the fake provider!"


def test_fake_provider_json_validated(project):
    result = ai.ask("vibes", {"tracks": "[]", "energy_scale": "1 = low"}, "vibes")
    assert isinstance(result["tracks"], list)


def test_unknown_provider(project, monkeypatch):
    monkeypatch.setenv("APP_PROVIDER", "nope")
    with pytest.raises(ValueError, match="Unknown provider"):
        ai.ask("hello", {"name": "x"})


# --- schema validation ------------------------------------------------------

@pytest.fixture
def reply(monkeypatch):
    """Make the provider return whatever text the test sets."""
    box = {"text": ""}
    monkeypatch.setitem(PROVIDERS, "canned", lambda prompt, **kw: box["text"])
    monkeypatch.setenv("APP_PROVIDER", "canned")
    return box


VIBE = {"id": "x", "vibes": ["a", "b", "c"], "set_moment": "groove", "energy": 3, "country": "", "language": ""}
INPUTS = {"tracks": "[]", "energy_scale": ""}


def test_valid_json_passes(project, reply):
    reply["text"] = json.dumps({"tracks": [VIBE]})
    assert ai.ask("vibes", INPUTS, "vibes")["tracks"][0]["energy"] == 3


def test_json_in_code_fence_is_accepted(project, reply):
    reply["text"] = "```json\n" + json.dumps({"tracks": [VIBE]}) + "\n```"
    assert ai.ask("vibes", INPUTS, "vibes")["tracks"][0]["set_moment"] == "groove"


@pytest.mark.parametrize(
    "bad",
    [
        {**VIBE, "vibes": ["a", "b"]},  # too few descriptors
        {**VIBE, "vibes": ["a", "b", "c", "d", "e", "f"]},  # too many
        {**VIBE, "set_moment": "party"},  # not in enum
        {**VIBE, "energy": 6},  # out of range
        {**VIBE, "extra": 1},  # extra field
    ],
)
def test_invalid_json_rejected(project, reply, bad):
    reply["text"] = json.dumps({"tracks": [bad]})
    with pytest.raises(jsonschema.ValidationError):
        ai.ask("vibes", INPUTS, "vibes")


def test_non_json_rejected(project, reply):
    reply["text"] = "Sure! Here are some vibes."
    with pytest.raises(json.JSONDecodeError):
        ai.ask("vibes", INPUTS, "vibes")


def test_on_attempt_runs_before_every_try(flaky):
    state, sleeps = flaky
    state["fail"] = 2
    seen = []
    assert ai.ask("hello", {"name": "x"}, on_attempt=lambda: seen.append(1)) == "ok"
    assert len(seen) == 3  # first try + 2 retries all counted


# --- retries ----------------------------------------------------------------

@pytest.fixture
def flaky(project, monkeypatch):
    write_config(project, provider="flaky", max_retries=3, base_delay=1.0, max_delay=3.0)
    sleeps: list[float] = []
    monkeypatch.setattr(ai, "_sleep", sleeps.append)
    state = {"fail": 0, "calls": 0}

    def provider(prompt, **kw):
        state["calls"] += 1
        if state["calls"] <= state["fail"]:
            raise RateLimitError("429")
        return "ok"

    monkeypatch.setitem(PROVIDERS, "flaky", provider)
    return state, sleeps


def test_retries_with_exponential_backoff(flaky):
    state, sleeps = flaky
    state["fail"] = 3
    assert ai.ask("hello", {"name": "x"}) == "ok"
    assert state["calls"] == 4
    assert sleeps == [1.0, 2.0, 3.0]  # doubles, capped at max_delay


def test_gives_up_after_max_retries(flaky):
    state, sleeps = flaky
    state["fail"] = 99
    with pytest.raises(RateLimitError):
        ai.ask("hello", {"name": "x"})
    assert state["calls"] == 4
    assert len(sleeps) == 3


def test_other_errors_are_not_retried(project, monkeypatch):
    calls = []

    def broken(prompt, **kw):
        calls.append(1)
        raise RuntimeError("bad request")

    monkeypatch.setitem(PROVIDERS, "broken", broken)
    monkeypatch.setenv("APP_PROVIDER", "broken")
    with pytest.raises(RuntimeError):
        ai.ask("hello", {"name": "x"})
    assert len(calls) == 1


def test_gemini_without_key_fails_fast(project, monkeypatch):
    monkeypatch.setenv("APP_PROVIDER", "gemini")
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        ai.ask("hello", {"name": "x"})
