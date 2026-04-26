# Bot Command Reference

This file is provided context for `!ask` and direct mention responses.

## General Commands

- `!ask <question>` asks the local Ollama model to answer using only the provided project instructions, this command reference, the user's message, and pasted context.
- Directly mentioning the bot works like `!ask`.
- `!cleanup` removes old local test workspaces, prunes old Codex loop runs, and prunes old usage snapshots.

## Codex Commands

- `!codex <task>` runs one local Codex CLI task in the configured `CODEX_WORKDIR`.
- `!codex-loop <minutes> [interval-seconds] <task>` runs repeated bounded Codex iterations for a fixed time budget and posts concise progress updates.
- `!plan <task>` asks Codex to draft an implementation plan without storing it as a tracked plan.

## Tracked Plan Commands

- `!plan-create <task>` creates a stored tracked plan under `.codex-plans/`. It creates default steps for inspecting, implementing, testing, verifying, and reviewing the work.
- `!plan-list` lists stored plans with status and progress bars.
- `!plan-show <plan-id>` shows one stored plan, including its steps, status, progress bar, and artifact path.
- `!plan-status <plan-id>` is an alias-style status command that shows the same details as `!plan-show`.
- `!plan-run <plan-id> [minutes] [interval-seconds] [max-iterations]` runs Codex against the first incomplete plan step until it completes, blocks, hits usage/rate limits, reaches the time limit, or reaches the iteration limit. The default budget is 15 minutes total, 300 seconds per iteration, and 8 iterations max unless overridden by environment variables or command arguments.
- `!plan-complete <plan-id> <step-id>` manually marks a plan step as done.
- `!plan-reopen <plan-id> <step-id>` manually reopens a step by setting it back to `todo`.
- `!plan-cancel <plan-id>` marks a stored plan as cancelled without deleting artifacts.
- `!delegate <plan-id> <step-id> <instruction>` adds a delegation note to a step and marks that step/plan as running if it was still todo.
- `!plan-board` lists stored plans grouped by status such as todo, running, blocked, done, and cancelled.
- `!inbox` is an alias for `!plan-board`.
- `!usage` shows local best-effort Codex usage snapshots, including estimated prompt/output tokens, duration, and usage/rate-limit detections. True account usage is still in Codex settings > Usage.

## Tracking Concepts

- A plan ID looks like `plan-YYYYMMDD-HHMMSS-short-title`.
- A step ID looks like `step-01`, `step-02`, and so on.
- Plan artifacts are stored locally under `.codex-plans/`.
- Codex loop artifacts are stored locally under `.codex-loop/`.
- Usage snapshots are stored locally under `.codex-usage/`.
- Local token counts are estimates unless Codex CLI exposes authoritative usage data.
- If a plan step times out, the bot marks it blocked so it does not appear to hang forever. Rerunning `!plan-run` retries timeout-only blocks automatically; other blockers usually need `!plan-reopen` after the issue is addressed.
