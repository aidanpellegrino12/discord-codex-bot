# Local Discord Agent task runner.

set shell := ["powershell.exe", "-NoLogo", "-Command"]

default:
    just --list

test:
    .venv\Scripts\python.exe -m unittest -v

run:
    .venv\Scripts\python.exe bot.py

run-controller:
    .venv\Scripts\python.exe controller_bot.py

codex-plan task:
    codex exec "Create a scoped implementation plan for: {{task}}. Use docs/codex/plan-template.md and do not edit files."

codex-review:
    codex exec "Review the current git diff using docs/codex/code_review.md. Flag correctness, security, test, and scope issues first."

codex-task task:
    codex exec "{{task}}"
