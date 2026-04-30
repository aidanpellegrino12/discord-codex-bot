# Bot Command Reference

This file is a human-readable summary of the Discord commands supported by the bot.

The source of truth for command help is the local command registry in `bot.py`.
If this file and the registry ever disagree, update both together and treat the registry as authoritative for runtime help responses.

## Help and Q&A

- `!help`
  Shows the available command groups.
- `!help <command>`
  Shows detailed help for one command. Example: `!help plan-run`.
- `!command-help <command>`
  Alias for `!help <command>`.
- `!ask <question>`
  Answers command questions from the local command registry first. Falls back to Ollama only for non-command questions.

## Planning and tracked work

- `!plan <task>`
  Ask Codex to draft an implementation plan without editing files.
- `!plan-create <task>`
  Create a stored tracked plan under `.codex-plans/`.
- `!plan-list`
  List stored tracked plans.
- `!plan-show <plan-id>`
  Show detailed plan state and artifacts.
- `!plan-status <plan-id>`
  Alias for `!plan-show <plan-id>`.
- `!plan-board`
  Show the stored plan board grouped by status.
- `!inbox`
  Alias for `!plan-board`.
- `!delegate <plan-id> <step-id> <instruction>`
  Add delegated guidance to a stored step.
- `!plan-complete <plan-id> <step-id>`
  Mark a step done manually.
- `!plan-reopen <plan-id> <step-id>`
  Reopen a completed step.
- `!plan-cancel <plan-id>`
  Cancel a stored plan.

## Plan execution

- `!plan-run <plan-id> [options]`
  Run one stored step or continue through multiple steps with Codex.

Supported named options:

- `--timeout <seconds>`
- `--max-iterations <number>`
- `--until-complete`
- `--single-step`
- `--continue-on-timeout`
- `--stop-on-timeout`
- `--retry-limit <number>`
- `--pause <seconds>`
- `--minutes <number>`
- `--resume`

Example:

```text
!plan-run P001 --until-complete --timeout 300 --max-iterations 10
```

## Codex execution

- `!codex <task>`
  Run Codex once against the configured workspace.
- `!codex-status`
  Show the live local Codex execution state.
- `!codex-loop <minutes> [interval-seconds] <task>`
  Run repeated Codex iterations for a bounded amount of time and save artifacts in `.codex-loop/`.

## Diagnostics and support

- `!health`
  Show bot, Ollama, and Codex health.
- `!status`
  Alias for the health/status check.
- `!usage`
  Show saved local Codex usage snapshots.
- `!cleanup`
  Remove transient local workspace artifacts tracked by the cleanup registry.

## Controller commands

- `!bot-status`
- `!bot-start`
- `!bot-restart`
- `!bot-stop`
- `!bot-cleanup`

These are guarded controller commands for the managed bot process.
