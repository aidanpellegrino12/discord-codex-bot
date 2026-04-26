# Codex Automation Ideas

These are safe recurring checks to consider later. They intentionally avoid external ticket systems for now.

## Weekly Dependency Check

Prompt:

```text
Check this project for stale or risky dependencies. Do not change files. Summarize packages that are meaningfully behind or security-sensitive, and recommend whether each update is worth doing.
```

## Weekly Test Health Check

Prompt:

```text
Run the unit tests, inspect recent failures if any, and summarize the smallest useful follow-up. Do not modify files unless explicitly asked.
```

## Diff Review Before Commit

Prompt:

```text
Review the current git diff using docs/codex/code_review.md. Flag correctness, security, test, and scope issues first. Do not rewrite code unless asked.
```
