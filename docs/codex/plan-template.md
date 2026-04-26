# Lightweight Plan Template

Use this for small or medium tasks before making code changes.

## Goal

What should be true when this is finished?

## Why

Why are we doing this now?

## Scope

What is in bounds?

## Non-Goals

What should stay out of scope?

## Files Likely To Change

- `...`

## Proposed Steps

1. Inspect the current implementation.
2. Make the smallest safe change.
3. Add or update tests.
4. Run the narrowest useful verification.
5. Review the diff for scope creep.

## Risks

- `...`

## Verification

```powershell
.venv\Scripts\python.exe -m unittest -v
```

## Definition Of Done

- [ ] Behavior works.
- [ ] Tests pass.
- [ ] Diff stays in scope.
