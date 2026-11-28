"""Rename the `app` package. Usage: python3 rename_package.py <new_name>  (run from the repo root)."""

from __future__ import annotations

import re
import sys
from pathlib import Path

OLD = "app"
FILES = ["pyproject.toml", "Makefile", "AGENTS.md"]
FOLDERS = ["src", "tests", "evals"]
# Only rewrite references to the package, not the English word "app".
PATTERNS = [
    (r"\bfrom app([. ])", r"from {new}\1"),
    (r"\bimport app\b", r"import {new}"),
    (r"-m app\.", r"-m {new}."),
    (r"\bapp\.(ai|config|daily|mcp_server|providers)\b", r"{new}.\1"),
    (r'^name = "app"', r'name = "{new}"'),
    (r"src/app\b", r"src/{new}"),
    (r'MCPServer\("app"\)', r'MCPServer("{new}")'),
    (r'"app": \{', r'"{new}": {{'),
    (r"claude mcp add app ", r"claude mcp add {new} "),
]


def main() -> None:
    if len(sys.argv) != 2 or not re.fullmatch(r"[a-z_][a-z0-9_]*", sys.argv[1]):
        sys.exit("usage: rename_package.py <new_name>  (lowercase letters, digits, underscores)")
    new = sys.argv[1]
    root = Path.cwd()
    if not (root / "src" / OLD).is_dir():
        sys.exit(f"src/{OLD} not found. Run from the repo root of an un-renamed template.")

    paths = [root / f for f in FILES] + [
        p for d in FOLDERS for p in (root / d).rglob("*") if p.suffix in {".py", ".md", ".toml"}
    ]
    for path in paths:
        if not path.is_file():
            continue
        text = path.read_text()
        updated = text
        for pattern, repl in PATTERNS:
            updated = re.sub(pattern, repl.format(new=new), updated, flags=re.MULTILINE)
        if updated != text:
            path.write_text(updated)
            print(f"updated {path.relative_to(root)}")

    (root / "src" / OLD).rename(root / "src" / new)
    for egg in (root / "src").glob("*.egg-info"):
        print(f"note: delete stale {egg.relative_to(root)} and re-run make setup")
    print(f"Renamed src/{OLD} -> src/{new}. Run: make setup && make test")


if __name__ == "__main__":
    main()
