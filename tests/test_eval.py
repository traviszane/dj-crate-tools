import importlib.util
import json

from conftest import REPO

spec = importlib.util.spec_from_file_location("run_eval", REPO / "evals" / "run_eval.py")
run_eval = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_eval)


def test_label_bands():
    assert run_eval.label(0.9, 0.85, 0.6) == "match"
    assert run_eval.label(0.7, 0.85, 0.6) == "maybe"
    assert run_eval.label(0.2, 0.85, 0.6) == "different"


def test_repo_examples_all_pass(project):
    report = run_eval.run(REPO / "evals" / "examples.jsonl")
    failed = [r for r in report["results"] if not r["passed"]]
    assert not failed, failed


def test_eval_runner_exit_code(project, tmp_path):
    examples = tmp_path / "ex.jsonl"
    rows = [
        {"a": {"artist": "A", "title": "Song"}, "b": {"artist": "A", "title": "Song"}, "expected": "match"},
        {"a": {"artist": "A", "title": "Song"}, "b": {"artist": "A", "title": "Song"}, "expected": "different"},
    ]
    examples.write_text("\n".join(json.dumps(r) for r in rows))
    assert run_eval.main([str(examples), "--min-score", "0.9"]) == 1
    assert run_eval.main([str(examples)]) == 0
