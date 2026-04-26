# Discord Tracking Feature Implementation Plan

## Purpose

Build a trackable Discord workflow around Codex work so a user can create a plan, watch progress through that plan, monitor Codex usage/limits, and optionally let Codex keep running until the plan is complete. Also improve the bot's Discord presentation with concise status messages and a lightweight project/channel flow inspired by Linear, without integrating Linear yet.

## Current State

The bot already has these foundations:

- `!plan <task>` creates a Codex-generated implementation plan.
- `!codex <task>` runs a single Codex CLI task.
- `!codex-loop <minutes> [interval-seconds] <task>` runs repeated Codex iterations and stores artifacts in `.codex-loop/`.
- `LoopRunState` and `LoopIterationState` persist structured loop state to `state.json`.
- Discord responses are chunked through `split_for_discord`.
- Loop progress is sent back to Discord through `progress_callback`, but messages are currently raw and not tied to a visible plan checklist.

## Product Goals

- Make every Codex run easy to identify, follow, resume, and audit.
- Make Discord output concise enough to scan in-channel without opening artifacts.
- Show a visible progress bar for the active plan and current loop progress.
- Track Codex CLI configuration, runtime, output size, and best-effort usage/limit signals.
- Add a command that runs Codex until a stored plan is complete, bounded by explicit safety limits.
- Add a simple Discord workspace flow: plans can get their own channel or thread, status can be checked from a central channel, and work can be delegated through commands.

## Implementation Progress

- [x] Milestone 1: Added plan state, plan step state, usage snapshots, `.codex-plans/` persistence, and progress formatting.
- [x] Milestone 2: Reworked `!codex-loop` progress updates into concise structured panels.
- [x] Milestone 3: Added stored plan commands: `!plan-create`, `!plan-list`, `!plan-show`, `!plan-status`, `!plan-complete`, `!plan-reopen`, and `!plan-cancel`.
- [x] Milestone 4: Added bounded `!plan-run` execution with per-run artifacts, blocker handling, usage-limit stopping, and progress updates.
- [x] Milestone 5: Added optional plan threads, status-channel rollups, `!delegate`, and `!plan-board`/`!inbox`.
- [x] Milestone 6: Added local `!usage` reporting with estimated token counts, duration, output size, and cleanup retention.
- [x] Verification: `just test` passes.

## Non-Goals

- Do not add external ticket-system or Linear integration yet.
- Do not claim exact Codex token usage unless the CLI exposes parseable usage data.
- Do not create unbounded autonomous loops.
- Do not expose `.env`, Discord tokens, Codex auth data, or full raw prompts in Discord.
- Do not require new paid services or databases for the first version.

## OpenAI Codex Usage Notes

Official OpenAI help states that Codex usage limits depend on plan, task size, execution location, and how much context the task needs. OpenAI's current Codex rate-card guidance says newer pricing can be token-based, with credits depending on input, cached input, and output tokens. OpenAI also notes that users can monitor token usage in Codex settings > Usage.

Implementation implication:

- Store exact usage only when Codex CLI output or a future command exposes it.
- Store best-effort estimates otherwise: prompt character count, approximate prompt tokens, output character count, command duration, model/config used, timeout, and whether usage-limit text appeared.
- Surface usage as `estimated` unless it is parsed from an authoritative Codex CLI response.
- Include a link/reference in docs to the OpenAI Codex usage and rate-card pages so users know where true account limits live.

## Data Model Actions

1. Add a `PlanState` dataclass.
2. Store plan files under `.codex-plans/plan-YYYYMMDD-HHMMSS-slug/`.
3. Persist each plan to `plan.json` and a readable `plan.md`.
4. Track fields: `id`, `title`, `task`, `status`, `created_at`, `updated_at`, `steps`, `active_step_index`, `discord_channel_id`, `discord_thread_id`, `run_ids`, and `summary`.
5. Add a `PlanStep` dataclass with `id`, `title`, `status`, `acceptance_criteria`, `notes`, `last_run_id`, and `completed_at`.
6. Extend `LoopRunState` with optional `plan_id`, `active_step_id`, `usage_snapshot`, and `discord_message_id`.
7. Add `CodexUsageSnapshot` with `model`, `sandbox_mode`, `approval_policy`, `timeout_seconds`, `started_at`, `completed_at`, `duration_seconds`, `prompt_chars`, `estimated_prompt_tokens`, `output_chars`, `estimated_output_tokens`, `usage_limit_detected`, `raw_usage_summary`, and `is_estimated`.
8. Keep raw Codex artifacts in `.codex-loop/`, but keep Discord-visible summaries compact.

## Command Design Actions

1. Keep existing commands working: `!plan`, `!codex`, `!codex-loop`, and `!cleanup`.
2. Add `!plan-create <task>` to generate and store a structured plan.
3. Add `!plan-list` to show active plans with status and progress bars.
4. Add `!plan-show <plan-id>` to show plan steps, progress, latest run, and artifacts path.
5. Add `!plan-run <plan-id> [minutes] [interval-seconds]` to run Codex against the active incomplete step until it completes or limits are reached.
6. Add `!plan-status [plan-id]` to show the active plan or a selected plan.
7. Add `!plan-complete <plan-id> <step-id>` and `!plan-reopen <plan-id> <step-id>` for manual correction.
8. Add `!plan-cancel <plan-id>` to mark a plan cancelled without deleting artifacts.
9. Add `!usage` to show best-effort local Codex usage from recent runs and remind the user that true account limits live in Codex settings.
10. Add `!codex-loop` aliases or cleanup: either keep syntax but output a plan-style progress panel, or migrate users toward `!plan-run`.

## Discord UX Actions

1. Replace long raw code blocks with concise status panels.
2. Use Discord embeds where available; fall back to plaintext if permissions or client behavior make embeds unreliable.
3. Add a text progress bar helper, for example `██████░░░░ 60%`.
4. Add status icons as ASCII-safe labels: `[todo]`, `[running]`, `[done]`, `[blocked]`, `[failed]`.
5. Show only the latest useful details in Discord: active step, progress bar, last action, blocker, validation status, and artifact path.
6. Truncate final reports for Discord and save the full report to artifacts.
7. Prefer editing one progress message during a run instead of posting a new wall of text for every iteration.
8. Rate-limit message edits to avoid Discord API noise, for example no more than once every 5-10 seconds.
9. Add a central status command that can be pinned in the main channel.
10. Make failure messages actionable: include the failed command, short reason, and next command to run.

## Simplified Linear-Like Flow Actions

1. Add optional `PLAN_CHANNEL_CATEGORY` and `PLAN_STATUS_CHANNEL` environment variables.
2. Add `PLAN_CREATE_CHANNELS=false` as the default to avoid surprising server changes.
3. If enabled, `!plan-create` creates a Discord thread or channel named `plan-<short-id>-<slug>`.
4. Prefer threads first because they are lighter and avoid clutter.
5. If the server lacks thread permissions, fall back to the current channel and store the plan-channel mapping as empty.
6. Post the plan summary in the plan thread/channel.
7. Post status updates in the plan thread/channel.
8. Post compact rollups in `PLAN_STATUS_CHANNEL`, if configured.
9. Add `!delegate <plan-id> <step-id> <instruction>` to attach a note to a step and optionally trigger `!plan-run`.
10. Add `!inbox` or `!plan-board` to list active plans grouped by `[todo]`, `[running]`, `[blocked]`, and `[done]`.

## Run-Until-Plan-Complete Actions

1. Implement `run_plan_until_complete(plan_id, max_minutes, interval_seconds, max_iterations)`.
2. Load the plan and select the first incomplete, unblocked step.
3. Build a Codex prompt that includes only the current step, acceptance criteria, recent plan history, and repo snapshot.
4. Require Codex to return JSON with `step_status`, `work_completed`, `files_changed`, `tests_run`, `blockers`, `usage_notes`, and `next_step_recommendation`.
5. Mark a step complete only when Codex reports completion and validation passes or the user manually confirms it.
6. If Codex reports a blocker, mark the step `[blocked]` and stop the run.
7. If usage-limit text appears, mark the run `[blocked]`, store usage snapshot, and stop.
8. Stop when all steps are `[done]`, the max runtime is reached, max iterations is reached, or a blocker appears.
9. Always write a final compact run summary to Discord.
10. Always persist full details to `.codex-plans/<plan-id>/runs/<run-id>/`.

## Concise Codex Loop Output Actions

1. Change `summarize_iteration_for_discord` to consume structured iteration fields instead of raw first lines.
2. Add `format_loop_progress_panel(run_state)` for Discord-visible updates.
3. Add `format_plan_progress_panel(plan_state)` for stored plan runs.
4. Include progress count: `Step 2/6`, `Iteration 3`, `Validation: passed`.
5. Include a compact blocker line only when blockers exist.
6. Include artifact path once, not in every update.
7. Add tests for truncation behavior so Discord messages stay below limits.
8. Update `build_loop_summary` to show a clean summary first and raw/full report path second.

## Usage Tracking Actions

1. Add a helper to estimate tokens locally, using a documented approximation such as `ceil(chars / 4)` and marking it estimated.
2. Capture prompt and output sizes for every Codex subprocess run.
3. Capture command duration and timeout.
4. Capture configured model if added to env/config later.
5. Parse stdout/stderr for common rate-limit and usage-limit phrases.
6. If Codex CLI emits usage summaries in future versions, parse them into `raw_usage_summary`.
7. Add `!usage` summaries by day and by plan/run.
8. Add retention cleanup for old usage snapshots alongside `.codex-loop` cleanup.
9. Document that true account usage should be checked in Codex settings > Usage.
10. Avoid printing full prompts or secrets in usage reports.

## Implementation Milestones

### Milestone 1: Tracking State And Formatting

- Add `PlanState`, `PlanStep`, and `CodexUsageSnapshot`.
- Add JSON persistence helpers under `.codex-plans/`.
- Add progress bar/status formatting helpers.
- Add tests for state serialization and formatting.

Acceptance criteria:

- Plans can be saved and loaded.
- Progress bars render correctly for 0%, partial, and 100%.
- No Discord-formatted status exceeds the message limit.

### Milestone 2: Concise Loop Output

- Refactor loop progress callbacks to send structured status panels.
- Update loop final summaries to lead with concise progress.
- Keep full artifacts on disk.
- Add tests around `summarize_iteration_for_discord` and `build_loop_summary`.

Acceptance criteria:

- `!codex-loop` no longer posts raw multi-section output for every iteration.
- The user can see iteration count, progress, blocker, validation, and artifact path.

### Milestone 3: Stored Plans

- Implement `!plan-create`, `!plan-list`, `!plan-show`, `!plan-status`, and manual step completion/reopen commands.
- Store generated plans as structured JSON and readable Markdown.
- Add tests for command parsing and plan state transitions.

Acceptance criteria:

- A Discord-created plan is visible in `!plan-list`.
- A specific plan can be shown by ID.
- Step status can be updated manually.

### Milestone 4: Run Until Plan Complete

- Implement `!plan-run`.
- Run Codex step-by-step with runtime, iteration, and blocker safeguards.
- Update plan state after each iteration.
- Persist per-run usage snapshots and artifacts.

Acceptance criteria:

- `!plan-run <plan-id>` advances the first incomplete step.
- The run stops safely on blocker, limit, timeout, or completion.
- Discord shows a progress bar and current step while running.

### Milestone 5: Discord Workspace Flow

- Add optional thread/channel creation for plans.
- Add status rollups to a configured status channel.
- Add `!delegate` and `!plan-board`.
- Keep channel creation disabled by default.

Acceptance criteria:

- With channel creation disabled, all features work in the current channel.
- With thread creation enabled and permissions available, a plan gets its own thread.
- Status can be checked from a central channel.

### Milestone 6: Usage Reporting

- Implement `!usage`.
- Show recent run durations, estimated tokens, output sizes, limit detections, and links/notes for official Codex usage settings.
- Add cleanup/retention for old usage data.

Acceptance criteria:

- `!usage` shows recent Codex activity without exposing prompts or secrets.
- Usage estimates are clearly labeled as estimates unless parsed from Codex CLI output.

## Files Likely To Change

- `bot.py`
- `test_bot.py`
- `project_instructions.md`
- `AGENTS.md`
- `docs/codex/code_review.md`
- `docs/codex/task-brief-template.md`
- `docs/codex/automation-ideas.md`
- New plan/usage artifacts under `.codex-plans/`, ignored by Git if needed

## Test Plan

```powershell
.venv\Scripts\python.exe -m unittest -v
```

Add focused tests for:

- Plan command parsing.
- Plan state serialization and loading.
- Step status transitions.
- Progress bar formatting.
- Concise Discord panel formatting.
- Usage snapshot estimation and redaction.
- `!plan-run` stopping conditions.
- Optional channel/thread fallback behavior with mocked Discord objects.

## Risks And Mitigations

- Risk: Discord channel creation can clutter the server.
- Mitigation: Default to threads or current-channel mode; require explicit env opt-in.

- Risk: Autonomous `run until complete` can burn usage quickly.
- Mitigation: Require max runtime, max iterations, progress checkpoints, and stop on blocker/usage-limit text.

- Risk: Token accounting may be inaccurate.
- Mitigation: Label local token counts as estimates unless parsed from official CLI output.

- Risk: Long Codex outputs make Discord unreadable.
- Mitigation: Persist full artifacts to disk and show compact summaries in Discord.

- Risk: Plan state and loop state drift apart.
- Mitigation: Store run IDs on plan steps and write state after every iteration.

## Definition Of Done

- Users can create a plan from Discord.
- Users can see a progress bar for plan and loop execution.
- Users can run Codex until the plan is complete within explicit safety limits.
- Users can inspect status from a dedicated status command or channel/thread.
- Codex usage reporting is available as best-effort local telemetry with clear caveats.
- Existing `!codex`, `!plan`, and `!codex-loop` workflows still work.
- Tests pass.

## Source Notes

- OpenAI Codex usage overview: https://help.openai.com/en/articles/11369540-codex-in-chatgpt
- OpenAI Codex rate card: https://help.openai.com/en/articles/20001106
