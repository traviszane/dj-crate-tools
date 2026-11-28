# AGENTS.md

The single source of instructions for any coding agent (Claude Code, Google Antigravity,
Gemini CLI, Codex, Cursor, etc.). `CLAUDE.md` only imports this file. Keep this file current.

## What this project is

<!-- start-new-project: replace this section with one paragraph about the project. -->
A reusable starter template. It provides one function for AI calls (`app.ai.ask`), prompts and
JSON schemas as files, a local MCP server, an example daily job that GitHub Actions runs, and a
small eval runner. It costs $0 to run: the Gemini free tier, or the offline `fake` provider.

## How to run

Python 3.11+ and `make`.

```bash
make setup    # create .venv, install, enable pre-commit test hook
make test     # all tests, offline
make daily    # run the daily job -> data/output/YYYY-MM-DD.json
make eval     # score outputs against evals/examples.jsonl
make mcp      # start the MCP server on stdio
```

Real AI calls: `cp .env.example .env`, add `GEMINI_API_KEY`, then set `provider = "gemini"` in
`config.toml` or prefix a command with `APP_PROVIDER=gemini`. One-off call:

```bash
APP_PROVIDER=gemini .venv/bin/python -m app.ai hello '{"name": "world"}'
```

## Folder map

| Path | What it holds |
|---|---|
| `config.toml` | Provider, model id, temperature, batch size, retry settings, data paths |
| `src/app/ai.py` | `ask()`: the only way to call an AI model |
| `src/app/providers/` | One small adapter per provider (`fake.py`, `gemini.py`) plus the registry |
| `src/app/config.py` | Loads `config.toml` and `.env` |
| `src/app/daily.py` | Example daily job (run by `.github/workflows/daily.yml`) |
| `src/app/mcp_server.py` | Local MCP server (stdio) with read-only tools |
| `prompts/` | Prompt templates `<name>.md` with `{placeholders}` |
| `prompts/fake/` | Canned responses for the fake provider: `<prompt_name>.json` or `.txt` |
| `schemas/` | JSON Schemas `<name>.json` that AI output is validated against |
| `evals/` | `examples.jsonl` (labeled examples) and `run_eval.py` |
| `data/` | Inputs (`data/input/`) and job outputs (`data/output/`), committed |
| `tests/` | pytest suite; no network |
| `.agents/skills/` | Agent Skills (`<skill>/SKILL.md`); `.claude/skills` is a symlink to it |
| `private/` | Gitignored. Personal files only; never referenced by committed code |

## Rules

1. **All AI calls go through `app.ai.ask()`.** Never import an AI SDK anywhere else except in a
   provider adapter in `src/app/providers/`.
2. **Prompts live in `prompts/`** as `.md` files. No prompt text in Python code.
3. **AI output must be JSON validated against a schema in `schemas/`.** Call
   `ask(prompt, inputs, "<schema_name>")`. Plain-text output (no schema) is only for throwaway
   demos like `hello`.
4. **Tests must pass before every commit.** Run `make test`. The pre-commit hook enforces this
   once `make setup` has run. Tests never touch the network; use the `fake` provider.
5. **No scraping of LinkedIn, X or Reddit**, by any method.
6. **Nothing posts publicly without human approval.** Code may draft posts, emails or messages
   into `data/`; a human publishes them.
7. **Private data never goes in the repo.** Secrets live in `.env` (gitignored) and GitHub Actions
   secrets. Personal files go in `private/`. Never print or log API keys.
8. Models and paths are set in `config.toml`, never hard-coded.
9. $0 to run: free-tier models only unless the owner says otherwise.

## How `ask()` works

`ask(prompt_name, inputs, schema_name=None)`:
1. loads `prompts/<prompt_name>.md` and replaces each `{name}` with `inputs["name"]`
   (non-strings are JSON-encoded; a missing input is an error);
2. calls the provider named in `config.toml` (or `APP_PROVIDER`);
3. retries with exponential backoff on rate limits (`[ai.retry]` in config);
4. if `schema_name` is given, parses the reply as JSON, validates it against
   `schemas/<schema_name>.json` and returns a dict; otherwise returns the text.

To add a prompt: write `prompts/<name>.md`, `schemas/<name>.json`, and a canned
`prompts/fake/<name>.json` so tests and offline runs work.

### Switching providers

Write `src/app/providers/<name>.py` with
`complete(prompt, *, config, prompt_name, schema) -> str`, raise `RateLimitError` for retryable
errors, register it in `PROVIDERS` in `src/app/providers/__init__.py`, and set
`provider`/`model` in `config.toml`. Nothing else changes.

## MCP server

`src/app/mcp_server.py` uses the official MCP Python SDK v2 (`MCPServer`, formerly `FastMCP`) over stdio, so it only runs
locally. Tool `get_status` (read-only) reports the files in `data/`.

**Add a tool:** write a typed function with a clear docstring and decorate it with
`@mcp.tool()`. Pass `annotations=ToolAnnotations(readOnlyHint=True)` when it changes nothing.
Add a test in `tests/test_mcp_server.py`. Tools that write or post anything follow rule 6.

**Connect it.** Use absolute paths; replace `/ABS/PATH` with this folder's path.

- Claude Code:
  `claude mcp add app -- /ABS/PATH/.venv/bin/python -m app.mcp_server`
  (or add the JSON below to `.mcp.json` in the project root).
- Gemini CLI: add to `.gemini/settings.json` (project) or `~/.gemini/settings.json`.
- Antigravity: Agent panel → `...` → MCP Servers → Manage MCP Servers → View raw config, and add
  the same entry to `mcp_config.json`.
- Claude Desktop: Settings → Developer → Edit Config (`claude_desktop_config.json`).

```json
{
  "mcpServers": {
    "app": {
      "command": "/ABS/PATH/.venv/bin/python",
      "args": ["-m", "app.mcp_server"],
      "cwd": "/ABS/PATH"
    }
  }
}
```

Test it by hand: `npx @modelcontextprotocol/inspector .venv/bin/python -m app.mcp_server`.

## Skills

Skills live in `.agents/skills/<name>/SKILL.md` (open Agent Skills format: YAML frontmatter with
`name` and `description`, then instructions). `.claude/skills` is a symlink to `../.agents/skills`
so Claude Code and Antigravity read the same files. On Windows, enable symlinks in git
(`git config core.symlinks true`) or copy the folder.

- `start-new-project`: copy this template into a new project, rename the package, fill in this file.

## GitHub Actions

- `test.yml`: `make setup && make test` on every push and pull request.
- `daily.yml`: daily at 13:00 UTC and on manual trigger. Runs `make daily` with the
  `GEMINI_API_KEY` secret (falls back to the fake provider if the secret is missing), then
  commits new files in `data/`.
