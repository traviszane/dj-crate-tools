# AGENTS.md

The single source of instructions for any coding agent (Claude Code, Google Antigravity,
Gemini CLI, Codex, Cursor, etc.). `CLAUDE.md` only imports this file. Keep this file current.

## What this project is

**dj-crate-tools** (`crate`): local Mac tools that audit file quality (`crate audit`), tag a Rekordbox
library with buckets, hashtags, origin/language and optional Gemini vibes (`crate tag`), write a
playlists-only Rekordbox XML (`crate playlists`), pair HQ purchases with old copies (`crate upgrades`)
and build buy lists from Rekordbox, rules, Spotify or CSV (`crate buy-list`), plus a read-only MCP
server. Open source for other DJs; $0 to run. See README.md for usage.

### Project rules (in addition to the rules below)

- Never write to the Rekordbox database (read it only from a copy). Never move, rename or delete music files.
- Tag writes only with `crate tag --write`, after backing up that file's tags; never overwrite the
  owner's fields unless `--overwrite` names them; never write WAV tags; ratings only for unrated tracks.
  Artist/Title are written only for a scrambled-tag fix the owner accepted in `crate app` (`fix_tags` decision).
- The playlists XML carries no cues, grids, ratings or play counts.
- Gemini daily cap is enforced via `ask(..., on_attempt=usage.take)`; a track is never sent twice.
- MusicBrainz at most 1 request/second with the configured User-Agent; cache every lookup.
- Store links only: no scraping, no unofficial APIs. Juno Download shut down in 2026.
- Matching lives only in `src/crate/matching.py`; add misses to `evals/examples.jsonl` first.
- Lookup order: MusicBrainz, Discogs, Last.fm with the tags as they are; if unsure, `matching.readings()` + Deezer resolve scrambled tags and the three are asked again (scores capped at Deezer's); iTunes Search only when no genre was found. Rekordbox sampler loops are left out of the library.
- Review decisions (`decisions` in the cache) always win over lookups; `results_for(..., config)` applies them, so every command honors them.
- Import batches come only from the folder directly inside a library folder (`library.import_batch`), never from deeper ones.
- In the app everything is found by clicking filters (import date, bin, style, decade); search is only for a song, artist or album. New groupings get a filter there and a playlist group in `playlists.py`.
- Bins: `family` in `buckets.toml` makes two bins compete as one; `[holiday]` overrides genre and year. Bin suggestions (`suggest.py`) send Gemini text and local sound measurements, never audio, and are applied only when the owner clicks.
- Set roles (`roles.py`, `roles.toml`): role = best average of two AI passes; confidence comes from the margin and agreement. "low" is shown but never written or put in a role playlist. After changing the prompt or model run `evals/run_roles_eval.py` (uses real requests); its song lists are in `private/evals/`; never tune on `roles_holdout.jsonl`. The owner's `role` decision always wins and is sent as an example.
- Set roles without Gemini: when the owner asks you to help, run `crate roles-handoff export --batches N`, read each `private/handoff/roles/*.prompt.md`, answer it yourself exactly as the prompt says (it is the same prompt Gemini gets) and write the JSON to the `.answer.json` path it names, then `crate roles-handoff import --by <your name>`. Add `--tested` only if your exact model scored 90%+ on the blind eval (`run_roles_eval.py --write-prompt`, then `--answers`, with and without `--holdout`; answered by sub-agents that never see `private/evals/`): claude-opus-5-6 scored 45/45 and 66/70 on Dec 21 2026. Songs it does not know always go under "Not sure yet": with names hidden it was right on 66/115. Keep batches to 100 songs. Never invent facts about songs you don't know: score those from the measurements. Use one fresh sub-agent per few batches to save context.
- Set builder (`setbuilder.py`, `sets.toml`): a prompt or the form becomes one "brief"; the AI only reads the prompt (`set_brief`) and rates a shortlist of owned songs (`set_fit`); code picks and orders, so a set can never hold a song the owner doesn't have or repeat one. It must work with no AI. It leaves the role job `[sets] keep_requests` short of the daily cap. Export is a playlists-only XML; nothing is written to files.
- BPM and key (`beatkey.py`) are measured locally only for songs Rekordbox hasn't analyzed; Rekordbox's values always win and measured ones are never written to files or the XML.
- Country and language in a set are rules, not taste (`from_there`): genre gaps are filled only with songs from there, else the set gets shorter and says so (`fit_to_origin`). "Japanese" = from Japan or sung in Japanese; `both` asks for the two together. The AI fills them only when a request names a place or language, never from a genre.
- Find new music (`discover.py`, `discover_sources.py`): sources are official APIs only and each is optional; one failing source never stops the others. Never suggest a song the library already has (`owned`), and say why each song was picked. Same-named artists and labels are checked against Deezer ids and album labels (`check_clues`). Votes (`discover_votes` in the cache) always win. Previews are Deezer's own 30-second clips, fetched fresh through `/api/preview-audio` from `*.dzcdn.net` only and never saved. YouTube and SoundCloud keys go in headers, never in addresses. After changing weights run `evals/run_discover_eval.py` with two seeds (real requests; compare with its baseline).
- Language (`language.py`): the owner's choice, then MusicBrainz, lyrics (LRCLIB), listening (`listen.py`), a sure AI answer, name clues, an AI guess. Store only the language and numbers, never lyrics or words heard. Listening runs `native/listen.swift` with Apple's built-in models, on this Mac only: it hears whether anyone sings and whether it reads as English. `tongue.py` (Whisper, optional) then names the language of singing that isn't plain English: it was right on 32 of 32 known songs, but does not know Taiwanese or Amis (it says Mandarin) and says English for music with hardly any voice, so `settled` wants more proof of that. Run the two one after the other: Whisper needs about 1 GB of memory. After changing `verdict` or `settled` run `evals/run_language_eval.py`. LRCLIB returns 429 above about 3 requests/second (`lrclib_interval`), holds prank uploads and wrong "instrumental" flags. A guess (`language_from = "guess"`) shows in the app but is never a hashtag.
- Years: `sources.first_year` takes the earliest release among clearly matching recordings, since MusicBrainz lists reissues and bootlegs separately. A year can only be moved earlier.
- The play buttons stream the owner's file read-only from `GET /api/audio?key=`: it takes a track key, never a path, and needs the same Host and same-origin checks as the rest of `/api/`.
- `crate app` listens on 127.0.0.1 only, checks the Host header and requires its per-session token on every POST. Writes happen only from its confirm dialog. Never render track data inside inline event handlers. `crate service install` writes only `~/Library/LaunchAgents/com.ocdj.crate.plist`; the app never accepts cross-origin calls from the website. Every app response carries a strict CSP (scripts only with the per-response nonce), `X-Frame-Options: DENY` and `no-referrer`; POSTs must be same-origin JSON; links from lookup data are shown only if they are http(s). The site (`docs/`) has a CSP meta with script hashes: after editing an inline script, update its hash (`tests/test_site.py` checks).

## How to run

Python 3.11+ and `make`.

```bash
make setup    # create .venv, install, enable pre-commit test hook
make test     # all tests, offline
make eval     # score the track matcher against evals/examples.jsonl
make mcp      # start the MCP server on stdio
```

Real AI calls: `cp .env.example .env`, add `GEMINI_API_KEY`, then set `provider = "gemini"` in
`config.toml` or prefix a command with `APP_PROVIDER=gemini`. One-off call:

```bash
APP_PROVIDER=gemini .venv/bin/python -m crate.ai hello '{"name": "world"}'
```

## Folder map

| Path | What it holds |
|---|---|
| `config.toml` | Provider, model id, temperature, batch size, retry settings, data paths |
| `src/crate/ai.py` | `ask()`: the only way to call an AI model |
| `src/crate/providers/` | One small adapter per provider (`fake.py`, `gemini.py`) plus the registry |
| `src/crate/config.py` | Loads `config.toml` and `.env` |
| `src/crate/*.py` | library, matching, quality, tagger, tagio, origin, buckets, vibes, suggest, roles, beatkey, setbuilder, discover, discover_sources, playlists, upgrades, buylist, spotify, stores, search, cli |
| `buckets.toml` `roles.toml` `sets.toml` `energy.toml` `quality.toml` `buylist.toml` | Owner-editable settings |
| `src/crate/app.py` + `src/crate/app/index.html` | `crate app`: local review app (stdlib HTTP server on 127.0.0.1, JSON API, one HTML page) |
| `src/crate/service.py` | `crate service`: launchd agent (`com.ocdj.crate`) that keeps `crate app` running from login |
| `src/crate/mcp_server.py` | Local MCP server (stdio) with read-only tools |
| `prompts/` | Prompt templates `<name>.md` with `{placeholders}` |
| `prompts/fake/` | Canned responses for the fake provider: `<prompt_name>.json` or `.txt` |
| `schemas/` | JSON Schemas `<name>.json` that AI output is validated against |
| `evals/` | `examples.jsonl` (labeled examples) and `run_eval.py` |
| `tests/` | pytest suite; no network |
| `.agents/skills/` | Agent Skills (`<skill>/SKILL.md`); `.claude/skills` is a symlink to it |
| `private/` | Gitignored. Personal files only; never referenced by committed code |

## Rules

1. **All AI calls go through `crate.ai.ask()`.** Never import an AI SDK anywhere else except in a
   provider adapter in `src/crate/providers/`.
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

Write `src/crate/providers/<name>.py` with
`complete(prompt, *, config, prompt_name, schema) -> str`, raise `RateLimitError` for retryable
errors, register it in `PROVIDERS` in `src/crate/providers/__init__.py`, and set
`provider`/`model` in `config.toml`. Nothing else changes.

## MCP server

`src/crate/mcp_server.py` uses the official MCP Python SDK v2 (`MCPServer`, formerly `FastMCP`) over stdio, so it only runs
locally. Read-only tools: `search_my_library`, `build_buy_list`, `quality_report`.

**Add a tool:** write a typed function with a clear docstring and decorate it with
`@mcp.tool()`. Pass `annotations=ToolAnnotations(readOnlyHint=True)` when it changes nothing.
Add a test in `tests/test_mcp_server.py`. Tools that write or post anything follow rule 6.

**Connect it.** Use absolute paths; replace `/ABS/PATH` with this folder's path.

- Claude Code:
  `claude mcp add crate -- /ABS/PATH/.venv/bin/python -m crate.mcp_server`
  (or add the JSON below to `.mcp.json` in the project root).
- Gemini CLI: add to `.gemini/settings.json` (project) or `~/.gemini/settings.json`.
- Antigravity: Agent panel → `...` → MCP Servers → Manage MCP Servers → View raw config, and add
  the same entry to `mcp_config.json`.
- Claude Desktop: Settings → Developer → Edit Config (`claude_desktop_config.json`).

```json
{
  "mcpServers": {
    "crate": {
      "command": "/ABS/PATH/.venv/bin/python",
      "args": ["-m", "crate.mcp_server"],
      "cwd": "/ABS/PATH"
    }
  }
}
```

Test it by hand: `npx @modelcontextprotocol/inspector .venv/bin/python -m crate.mcp_server`.

## Skills

Skills live in `.agents/skills/<name>/SKILL.md` (open Agent Skills format: YAML frontmatter with
`name` and `description`, then instructions). `.claude/skills` is a symlink to `../.agents/skills`
so Claude Code and Antigravity read the same files. On Windows, enable symlinks in git
(`git config core.symlinks true`) or copy the folder.

- `start-new-project`: copy this template into a new project, rename the package, fill in this file.

## GitHub Actions

- `test.yml`: `make setup && make test` on every push and pull request.
