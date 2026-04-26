# Code Review Instructions

When reviewing changes, prioritize correctness, safety, and meaningful verification.

## Correctness

- Does the change do what the task, plan, or spec asked for?
- Does it handle edge cases such as empty input, missing configuration, timeouts, and subprocess failures?
- Does it avoid leaking `.env`, Discord tokens, or other local secrets?
- Are Windows paths and shell behavior handled intentionally?

## Tests

- Does the change add or update tests for new behavior?
- Do tests cover failure paths as well as the happy path?
- Do all existing tests still pass?

## Scope

- Did the change stay inside the requested task?
- Were unrelated formatting, dependency, or behavior changes avoided?
- Are generated artifacts kept out of Git?

## Conventions

- Keep Python changes straightforward and standard-library-first.
- Prefer explicit helpers over hidden side effects.
- Keep Discord responses concise enough for message limits.

## What To Ignore

- Micro-optimizations that do not matter at this scale.
- Pure style preferences that do not affect readability or behavior.
- Adjacent improvements outside the task unless they prevent a real bug.
