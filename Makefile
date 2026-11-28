PYTHON ?= python3
VENV   := .venv
PY     := $(VENV)/bin/python

.PHONY: setup test daily mcp eval clean

setup: ## Create .venv, install the project and dev tools, enable the pre-commit test hook
	@$(PYTHON) -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else "Python 3.11+ required")'
	$(PYTHON) -m venv $(VENV)
	$(PY) -m pip install --quiet --upgrade pip
	$(PY) -m pip install --quiet -e ".[dev]"
	@if [ -d .git ]; then git config core.hooksPath .githooks && echo "Pre-commit hook enabled (runs make test)."; fi
	@[ -f .env ] || echo "Tip: cp .env.example .env and add GEMINI_API_KEY for real AI calls."

test: ## Run all tests (offline)
	$(PY) -m pytest

daily: ## Run the daily job (provider from config.toml or APP_PROVIDER)
	$(PY) -m app.daily

mcp: ## Start the MCP server on stdio
	$(PY) -m app.mcp_server

eval: ## Score outputs against evals/examples.jsonl
	$(PY) evals/run_eval.py

clean:
	rm -rf $(VENV) .pytest_cache src/*.egg-info
