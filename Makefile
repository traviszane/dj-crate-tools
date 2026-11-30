PYTHON ?= python3
VENV   := .venv
PY     := $(VENV)/bin/python
CRATE  := $(VENV)/bin/crate

.PHONY: setup test mcp eval clean app audit tag playlists upgrades buy-list status

setup: ## Create .venv, install the project and dev tools, enable the pre-commit test hook
	@$(PYTHON) -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else "Python 3.11+ required")'
	$(PYTHON) -m venv $(VENV)
	$(PY) -m pip install --quiet --upgrade pip
	$(PY) -m pip install --quiet -e ".[dev]"
	@if [ -d .git ]; then git config core.hooksPath .githooks && echo "Pre-commit hook enabled (runs make test)."; fi
	@[ -f .env ] || echo "Tip: cp .env.example .env and add your keys (see README)."
	@command -v ffmpeg >/dev/null || echo "Note: ffmpeg not found; crate audit needs it (brew install ffmpeg)."

test: ## Run all tests (offline)
	$(PY) -m pytest

mcp: ## Start the MCP server on stdio
	$(PY) -m crate.mcp_server

eval: ## Score the matcher against evals/examples.jsonl
	$(PY) evals/run_eval.py

app:       ; $(CRATE) app
audit:     ; $(CRATE) audit
tag:       ; $(CRATE) tag
playlists: ; $(CRATE) playlists
upgrades:  ; $(CRATE) upgrades
buy-list:  ; $(CRATE) buy-list
status:    ; $(CRATE) status

clean:
	rm -rf $(VENV) .pytest_cache src/*.egg-info
