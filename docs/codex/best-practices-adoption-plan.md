# Codex Best Practices Adoption Plan

Source reviewed: https://github.com/owainlewis/youtube-tutorials/tree/main/tutorials/codex-for-developers

## Goal

Adopt the useful Codex workflow practices from the tutorial repo for this project without adding external ticket-system workflow steps yet.

## Adopted Practices

- Add a short root `AGENTS.md` so Codex has a stable project briefing.
- Keep instructions compact and point to source files instead of duplicating details.
- Add task and plan templates so implementation requests are easier to review.
- Add a code review checklist focused on correctness, tests, scope, and secrets.
- Add a safe Codex config example for workspace-write usage.
- Add a simple command runner for tests, planning, review, and Codex tasks.
- Add automation ideas as prompts only, not active scheduled automations.
- Wire Discord-triggered Codex prompts to the same guidance files.

## Deferred Practices

- External ticket-system workflow is intentionally deferred.
- Plugin-specific operating rules are deferred until the project needs them.
- Active recurring automations are deferred until prompts are tested manually.

## Implementation Steps

1. Create root-level agent guidance in `AGENTS.md`.
2. Add reusable Codex workflow documents under `docs/codex/`.
3. Add `.codex/config.toml.example` with conservative local defaults.
4. Add `justfile` recipes for common local and Codex tasks.
5. Update `project_instructions.md` so normal bot answers know the guidance exists.
6. Update Codex prompt construction in `bot.py` to reference the guidance files.
7. Add unit tests confirming prompts include the new workflow guidance.
8. Run the unit test suite and inspect the diff for scope.

## Verification

```powershell
.venv\Scripts\python.exe -m unittest -v
```

Expected result: all tests pass.
