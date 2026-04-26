# Execution Plan Template

Use this for larger work where the plan needs to guide implementation over multiple sessions.

## Purpose

Explain what this change enables and why it matters.

## Progress

- [ ] Initial research complete
- [ ] Plan approved
- [ ] First implementation milestone complete
- [ ] Validation complete

## Surprises And Discoveries

- Observation: ...
- Evidence: ...

## Decision Log

- Decision: ...
- Rationale: ...
- Date/Author: ...

## Outcomes And Retrospective

Summarize what was achieved, what remains, and any lessons learned.

## Context And Orientation

Describe the current state as if the reader knows nothing. Name key files by path and define non-obvious terms.

## Scope

What is in bounds?

## Non-Goals

What is explicitly out of scope?

## Plan Of Work

Describe the sequence of edits and additions. For each edit, name the file and what will change.

## Concrete Steps

1. ...
2. ...
3. ...

## Validation And Acceptance

```powershell
.venv\Scripts\python.exe -m unittest -v
```

## Rollback Or Safety Notes

What should someone know if the change needs to be backed out or introduced carefully?
