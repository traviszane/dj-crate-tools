---
name: start-new-project
description: Create a new project from this starter template. Use when the user wants to start, copy, clone or bootstrap a new project from agent-project-template, rename the `app` package, or fill in AGENTS.md for a new project.
---

# Start a new project from the template

## 1. Copy the template

Preferred (GitHub template repo):

```bash
gh repo create <owner>/<new-name> --template <owner>/agent-project-template --private --clone
cd <new-name>
```

Or on github.com: open the template repo → **Use this template** → **Create a new repository**,
then `git clone` it.

Without GitHub (local copy, fresh history):

```bash
rsync -a --exclude .git --exclude .venv --exclude .env --exclude 'private/*' \
  agent-project-template/ <new-name>/
cd <new-name> && git init
```

Check that `.claude/skills` is still a symlink (`ls -l .claude`). If it became a folder, run
`rm -rf .claude/skills && ln -s ../.agents/skills .claude/skills`.

## 2. Rename the package

Pick a short lowercase Python name (letters, digits, underscores), e.g. `narrative`.

```bash
python3 .agents/skills/start-new-project/rename_package.py narrative
```

The script moves `src/app` to `src/<name>` and replaces the package name in `pyproject.toml`,
`Makefile`, `src/`, `tests/`, `evals/` and `AGENTS.md`. Then review with `git diff` and grep for
leftovers: `grep -rnw app --include='*.py' --include='*.toml' --include=Makefile .`

## 3. Fill in AGENTS.md

- Replace **What this project is** with one paragraph: purpose, inputs, outputs, who uses it.
- Update the **Folder map** for any folders you add.
- Keep every rule in **Rules**. Add project-specific rules below them.
- Update `README.md` (title, one-line description) to match.

## 4. Make it yours

- Replace the example prompt/schema/fake response (`summarize`) with real ones; keep one
  canned response per prompt in `prompts/fake/`.
- Replace `data/input/items.jsonl` and `evals/examples.jsonl` with real examples.
- Adjust the cron time in `.github/workflows/daily.yml`, or delete the workflow if unused.
- Check `model` in `config.toml` is still a free-tier model (https://ai.google.dev/gemini-api/docs/models).

## 5. Verify and commit

```bash
make setup && make test
git add -A && git commit -m "Start <new-name> from template"
```

Add the `GEMINI_API_KEY` secret to the new GitHub repo (Settings → Secrets and variables →
Actions) if the daily job should call Gemini.
