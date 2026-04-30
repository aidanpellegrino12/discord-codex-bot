# Local Discord Agent

Local Discord Agent is Aidan's Discord bot for concise project Q&A, local Ollama responses, and supervised Codex CLI runs from Discord.

## Commands

Use `just --list` to see the preferred local commands when `just` is installed.

Key commands:

- `just test` runs the Python unit tests.
- `just codex-review` asks Codex to review the current diff.
- `just codex-plan "task"` asks Codex for a scoped implementation plan.
- Discord tracking commands include `!cleanup`, `!plan-create`, `!plan-list`, `!plan-show`, `!plan-run`, `!plan-board`, `!delegate`, and `!usage`.
- Controller commands include `!bot-status`, `!bot-start`, `!bot-restart`, `!bot-stop`, and `!bot-cleanup`.

If `just` is unavailable, run tests directly:

```powershell
.venv\Scripts\python.exe -m unittest -v
```

## Project Context

- [bot.py](bot.py) contains the Discord client, Ollama calls, Codex command construction, loop state model, and workspace cleanup.
- [test_bot.py](test_bot.py) contains the unit tests for command parsing, prompt building, loop state, and workspace helpers.
- [project_instructions.md](project_instructions.md) is the system prompt for normal `!ask`/mention responses.
- [docs/codex/task-brief-template.md](docs/codex/task-brief-template.md) is the preferred shape for new implementation requests.
- [docs/codex/code_review.md](docs/codex/code_review.md) is the checklist for reviewing changes before committing.

## Workflow

- Keep changes scoped to the user's requested task.
- Inspect relevant files before editing; avoid guessing about behavior.
- Prefer small, reviewable changes with tests.
- Do not reveal secrets, tokens, or `.env` contents.
- Preserve existing user changes. Do not reset, checkout, or delete work unless explicitly asked.
- Use the local virtual environment for Python commands: `.venv\Scripts\python.exe`.
- When new features create transient directories or iterative temp workspaces, update the cleanup target registry in `bot.py` so `!cleanup` and `!bot-cleanup` keep removing them.

## Review Instructions

Before considering work complete, check the diff against [docs/codex/code_review.md](docs/codex/code_review.md).

For feature work, either create a short plan in [docs/codex/plan-template.md](docs/codex/plan-template.md) or state the same sections in the final response.
