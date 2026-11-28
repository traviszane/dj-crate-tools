# agent-project-template

A starter template for small AI projects that run for $0 and work in any coding agent.

- **One function for AI:** `app.ai.ask(prompt_name, inputs, schema_name)` loads a prompt from
  `prompts/`, calls Gemini (free tier) or an offline fake, retries on rate limits, and validates
  JSON output against `schemas/`.
- **Local MCP server** with an example read-only tool.
- **Daily job** run by GitHub Actions that commits its output to `data/`.
- **Evals:** labeled examples plus a scoring script.
- **Agent-neutral:** instructions in `AGENTS.md`, skills in `.agents/skills/`.

## Quick start

```bash
git clone https://github.com/<you>/<new-project>.git && cd <new-project>
make setup
make test
cp .env.example .env   # then paste your GEMINI_API_KEY into .env
APP_PROVIDER=gemini make daily
```

Without a key, `make daily` uses the offline fake provider. Get a free key at
https://aistudio.google.com/apikey.

## Open this in any coding agent

All agent instructions live in [AGENTS.md](AGENTS.md).

- **Claude Code:** open the folder (`claude` in it). `CLAUDE.md` imports `AGENTS.md`, and
  `.claude/skills` points to `.agents/skills`.
- **Google Antigravity:** open the folder as a workspace. It reads `AGENTS.md` and
  `.agents/skills/`.
- **Anything else** (Gemini CLI, Codex, Cursor, ...): open the folder, tell the agent to read
  `AGENTS.md`, then run `make test`.

## Start a new project from this template

See [.agents/skills/start-new-project/SKILL.md](.agents/skills/start-new-project/SKILL.md), or ask
your agent to "start a new project from this template".

## License

MIT. See [LICENSE](LICENSE).
