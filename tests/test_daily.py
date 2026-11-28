import json
from datetime import date

from app import daily


def test_daily_writes_dated_file(project):
    items = [{"text": f"note {i}"} for i in range(5)]
    (project / "data" / "input" / "items.jsonl").write_text(
        "\n".join(json.dumps(i) for i in items) + "\n"
    )
    out = daily.run(today=date(2026, 1, 2))

    assert out == project / "data" / "output" / "2026-01-02.json"
    payload = json.loads(out.read_text())
    assert payload["date"] == "2026-01-02"
    assert payload["provider"] == "fake"
    assert payload["item_count"] == 5
    assert len(payload["batches"]) == 3  # batch_size = 2 in the test config
    assert payload["batches"][0]["sentiment"] == "neutral"


def test_daily_with_no_input_still_writes(project):
    payload = json.loads(daily.run(today=date(2026, 1, 3)).read_text())
    assert payload["item_count"] == 0
    assert payload["batches"] == []
