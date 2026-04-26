import asyncio
import json
import os
import re
import requests
import discord
import subprocess
import shutil
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from dotenv import load_dotenv
from typing import Callable, Optional

load_dotenv()

ALLOWED_CHANNELS = ["ai-chat"]

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "llama3.2:3b")
OLLAMA_URL = "http://localhost:11434/api/chat"
CODEX_ENABLED = os.getenv("CODEX_ENABLED", "false").lower() == "true"
CODEX_WORKDIR = os.getenv("CODEX_WORKDIR")
CODEX_SKIP_GIT_REPO_CHECK = os.getenv("CODEX_SKIP_GIT_REPO_CHECK", "true").lower() == "true"
CODEX_SANDBOX_MODE = os.getenv("CODEX_SANDBOX_MODE", "workspace-write")
CODEX_APPROVAL_POLICY = os.getenv("CODEX_APPROVAL_POLICY", "never")
CODEX_TIMEOUT_SECONDS = int(os.getenv("CODEX_TIMEOUT_SECONDS", "600"))
FINAL_REPORT_TIMEOUT_SECONDS = int(os.getenv("FINAL_REPORT_TIMEOUT_SECONDS", "30"))
PLAN_CREATE_CHANNELS = os.getenv("PLAN_CREATE_CHANNELS", "false").lower() == "true"
PLAN_CHANNEL_CATEGORY = os.getenv("PLAN_CHANNEL_CATEGORY", "")
PLAN_STATUS_CHANNEL = os.getenv("PLAN_STATUS_CHANNEL", "")
PLAN_RUN_DEFAULT_MINUTES = float(os.getenv("PLAN_RUN_DEFAULT_MINUTES", "15"))
PLAN_RUN_DEFAULT_INTERVAL_SECONDS = int(os.getenv("PLAN_RUN_DEFAULT_INTERVAL_SECONDS", "300"))
PLAN_RUN_MAX_ITERATIONS = int(os.getenv("PLAN_RUN_MAX_ITERATIONS", "8"))

INSTRUCTIONS_FILE = "project_instructions.md"
COMMAND_REFERENCE_FILE = "docs/bot-command-reference.md"
AGENTS_FILE = "AGENTS.md"
CODE_REVIEW_FILE = "docs/codex/code_review.md"
PLAN_TEMPLATE_FILE = "docs/codex/plan-template.md"
DISCORD_MESSAGE_LIMIT = 1900
TOP_LEVEL_ENTRIES_LIMIT = 12
LOOP_STATE_DIRNAME = ".codex-loop"
PLAN_STATE_DIRNAME = ".codex-plans"
USAGE_STATE_DIRNAME = ".codex-usage"
TEST_WORKSPACE_DIRNAME = ".test-workspaces"
LOOP_CONTEXT_ITERATION_LIMIT = 3
MIN_LOOP_ITERATION_TIMEOUT_SECONDS = 20
MIN_FINALIZATION_SECONDS = 10
LOOP_RUN_RETENTION = 8
USAGE_SNAPSHOT_RETENTION = 50
PROGRESS_BAR_WIDTH = 20
PLAN_TITLE_MAX_LENGTH = 80
PLAN_SLUG_MAX_LENGTH = 40
DISCORD_THREAD_NAME_MAX_LENGTH = 100
DEFAULT_PLAN_STEP_TITLES = [
    "Inspect current implementation",
    "Implement scoped changes",
    "Add or update tests",
    "Run verification",
    "Review diff and summarize",
]


@dataclass
class LoopIterationState:
    number: int
    seconds_remaining: int
    timeout_seconds: int
    repo_snapshot: str
    prompt: str
    status: str = "pending"
    result: str = ""
    work_completed: str = ""
    blockers: list[str] = field(default_factory=list)
    next_action: str = ""
    validation_status: str = "not_run"
    validation_command: str = ""
    started_at: str = field(default_factory=lambda: time.strftime("%Y-%m-%d %H:%M:%S"))
    completed_at: Optional[str] = None

    def summary_payload(self) -> dict:
        return {
            "iteration": self.number,
            "status": self.status,
            "work_completed": self.work_completed,
            "blockers": self.blockers,
            "next_action": self.next_action,
            "validation_status": self.validation_status,
            "validation_command": self.validation_command,
        }

    def to_progress_entry(self) -> str:
        if self.work_completed or self.blockers or self.next_action:
            lines = [f"Iteration {self.number} [{self.status}]"]
            lines.append(f"Work completed: {self.work_completed or 'None recorded.'}")
            lines.append(f"Blockers: {'; '.join(self.blockers) if self.blockers else 'None'}")
            lines.append(f"Next action: {self.next_action or 'None recorded.'}")
            validation = self.validation_status or "not_run"
            if self.validation_command:
                validation += f" ({self.validation_command})"
            lines.append(f"Validation: {validation}")
            return "\n".join(lines)
        return f"Iteration {self.number}\n{self.result}"

    @classmethod
    def from_dict(cls, data: dict) -> "LoopIterationState":
        return cls(
            number=int(data["number"]),
            seconds_remaining=int(data.get("seconds_remaining", 0)),
            timeout_seconds=int(data.get("timeout_seconds", 0)),
            repo_snapshot=data.get("repo_snapshot", ""),
            prompt=data.get("prompt", ""),
            status=data.get("status", "pending"),
            result=data.get("result", ""),
            work_completed=data.get("work_completed", ""),
            blockers=list(data.get("blockers", [])),
            next_action=data.get("next_action", ""),
            validation_status=data.get("validation_status", "not_run"),
            validation_command=data.get("validation_command", ""),
            started_at=data.get("started_at") or time.strftime("%Y-%m-%d %H:%M:%S"),
            completed_at=data.get("completed_at"),
        )


@dataclass
class CodexUsageSnapshot:
    model: str = ""
    sandbox_mode: str = CODEX_SANDBOX_MODE
    approval_policy: str = CODEX_APPROVAL_POLICY
    timeout_seconds: int = CODEX_TIMEOUT_SECONDS
    started_at: str = field(default_factory=lambda: time.strftime("%Y-%m-%d %H:%M:%S"))
    completed_at: Optional[str] = None
    duration_seconds: float = 0.0
    prompt_chars: int = 0
    estimated_prompt_tokens: int = 0
    output_chars: int = 0
    estimated_output_tokens: int = 0
    usage_limit_detected: bool = False
    raw_usage_summary: str = ""
    is_estimated: bool = True

    @classmethod
    def from_dict(cls, data: dict) -> "CodexUsageSnapshot":
        return cls(
            model=data.get("model", ""),
            sandbox_mode=data.get("sandbox_mode", CODEX_SANDBOX_MODE),
            approval_policy=data.get("approval_policy", CODEX_APPROVAL_POLICY),
            timeout_seconds=int(data.get("timeout_seconds", CODEX_TIMEOUT_SECONDS)),
            started_at=data.get("started_at") or time.strftime("%Y-%m-%d %H:%M:%S"),
            completed_at=data.get("completed_at"),
            duration_seconds=float(data.get("duration_seconds", 0.0)),
            prompt_chars=int(data.get("prompt_chars", 0)),
            estimated_prompt_tokens=int(data.get("estimated_prompt_tokens", 0)),
            output_chars=int(data.get("output_chars", 0)),
            estimated_output_tokens=int(data.get("estimated_output_tokens", 0)),
            usage_limit_detected=bool(data.get("usage_limit_detected", False)),
            raw_usage_summary=data.get("raw_usage_summary", ""),
            is_estimated=bool(data.get("is_estimated", True)),
        )


@dataclass
class LoopRunState:
    task: str
    duration_minutes: float
    interval_seconds: int
    started_at: str = field(default_factory=lambda: time.strftime("%Y-%m-%d %H:%M:%S"))
    status: str = "running"
    iterations: list[LoopIterationState] = field(default_factory=list)
    final_snapshot: str = ""
    final_report: str = ""
    completed_at: Optional[str] = None
    plan_id: str = ""
    active_step_id: str = ""
    usage_snapshot: Optional[CodexUsageSnapshot] = None
    discord_message_id: str = ""

    def progress_entries(self) -> list[str]:
        return [iteration.to_progress_entry() for iteration in self.iterations if iteration.result]

    def progress_journal(self) -> str:
        return "\n\n".join(self.progress_entries())

    def context_payload(self, limit: int = LOOP_CONTEXT_ITERATION_LIMIT) -> dict:
        recent_iterations = self.iterations[-limit:]
        blockers: list[str] = []
        for iteration in recent_iterations:
            blockers.extend(iteration.blockers)

        unique_blockers = list(dict.fromkeys(blockers))
        return {
            "recent_iterations": [iteration.summary_payload() for iteration in recent_iterations],
            "active_blockers": unique_blockers[:5],
            "last_completed_action": recent_iterations[-1].work_completed if recent_iterations else "",
            "recommended_next_action": recent_iterations[-1].next_action if recent_iterations else "",
        }

    @classmethod
    def from_dict(cls, data: dict) -> "LoopRunState":
        iterations = [LoopIterationState.from_dict(item) for item in data.get("iterations", [])]
        return cls(
            task=data.get("task", ""),
            duration_minutes=float(data.get("duration_minutes", 0)),
            interval_seconds=int(data.get("interval_seconds", 0)),
            started_at=data.get("started_at") or time.strftime("%Y-%m-%d %H:%M:%S"),
            status=data.get("status", "running"),
            iterations=iterations,
            final_snapshot=data.get("final_snapshot", ""),
            final_report=data.get("final_report", ""),
            completed_at=data.get("completed_at"),
            plan_id=data.get("plan_id", ""),
            active_step_id=data.get("active_step_id", ""),
            usage_snapshot=CodexUsageSnapshot.from_dict(data["usage_snapshot"])
            if isinstance(data.get("usage_snapshot"), dict)
            else None,
            discord_message_id=data.get("discord_message_id", ""),
        )


@dataclass
class PlanStep:
    id: str
    title: str
    status: str = "todo"
    acceptance_criteria: list[str] = field(default_factory=list)
    notes: str = ""
    last_run_id: str = ""
    completed_at: Optional[str] = None

    @classmethod
    def from_dict(cls, data: dict) -> "PlanStep":
        return cls(
            id=data.get("id", ""),
            title=data.get("title", ""),
            status=data.get("status", "todo"),
            acceptance_criteria=[str(item) for item in data.get("acceptance_criteria", [])],
            notes=data.get("notes", ""),
            last_run_id=data.get("last_run_id", ""),
            completed_at=data.get("completed_at"),
        )


@dataclass
class PlanState:
    id: str
    title: str
    task: str
    status: str = "todo"
    created_at: str = field(default_factory=lambda: time.strftime("%Y-%m-%d %H:%M:%S"))
    updated_at: str = field(default_factory=lambda: time.strftime("%Y-%m-%d %H:%M:%S"))
    steps: list[PlanStep] = field(default_factory=list)
    active_step_index: int = 0
    discord_channel_id: str = ""
    discord_thread_id: str = ""
    run_ids: list[str] = field(default_factory=list)
    summary: str = ""

    def completed_steps(self) -> int:
        return sum(1 for step in self.steps if step.status == "done")

    def total_steps(self) -> int:
        return len(self.steps)

    def progress_fraction(self) -> float:
        total = self.total_steps()
        return self.completed_steps() / total if total else 0.0

    @classmethod
    def from_dict(cls, data: dict) -> "PlanState":
        return cls(
            id=data.get("id", ""),
            title=data.get("title", ""),
            task=data.get("task", ""),
            status=data.get("status", "todo"),
            created_at=data.get("created_at") or time.strftime("%Y-%m-%d %H:%M:%S"),
            updated_at=data.get("updated_at") or time.strftime("%Y-%m-%d %H:%M:%S"),
            steps=[PlanStep.from_dict(item) for item in data.get("steps", [])],
            active_step_index=int(data.get("active_step_index", 0)),
            discord_channel_id=data.get("discord_channel_id", ""),
            discord_thread_id=data.get("discord_thread_id", ""),
            run_ids=[str(item) for item in data.get("run_ids", [])],
            summary=data.get("summary", ""),
        )


def split_for_discord(text: str, limit: int = DISCORD_MESSAGE_LIMIT) -> list[str]:
    if len(text) <= limit:
        return [text]

    chunks: list[str] = []
    remaining = text

    while remaining:
        if len(remaining) <= limit:
            chunks.append(remaining)
            break

        split_at = remaining.rfind("\n", 0, limit)
        if split_at <= 0:
            split_at = limit

        chunks.append(remaining[:split_at].rstrip())
        remaining = remaining[split_at:].lstrip()

    return chunks


def get_codex_workdir() -> Optional[Path]:
    if not CODEX_WORKDIR:
        return None
    return Path(CODEX_WORKDIR)


def ensure_loop_state_dir(workdir: Path) -> Path:
    state_dir = workdir / LOOP_STATE_DIRNAME
    state_dir.mkdir(exist_ok=True)
    return state_dir


def ensure_plan_state_dir(workdir: Path) -> Path:
    state_dir = workdir / PLAN_STATE_DIRNAME
    state_dir.mkdir(exist_ok=True)
    return state_dir


def ensure_usage_state_dir(workdir: Path) -> Path:
    state_dir = workdir / USAGE_STATE_DIRNAME
    state_dir.mkdir(exist_ok=True)
    return state_dir


def ensure_test_workspace_dir(workdir: Path) -> Path:
    test_dir = workdir / TEST_WORKSPACE_DIRNAME
    test_dir.mkdir(exist_ok=True)
    return test_dir


def remove_directory(path: Path) -> bool:
    if not path.exists():
        return False

    for child in sorted(path.rglob("*"), reverse=True):
        if child.is_file() or child.is_symlink():
            child.unlink(missing_ok=True)
        elif child.is_dir():
            child.rmdir()

    path.rmdir()
    return True


def prune_loop_runs(workdir: Path, retain_count: int = LOOP_RUN_RETENTION) -> int:
    state_dir = ensure_loop_state_dir(workdir)
    run_dirs = sorted((path for path in state_dir.iterdir() if path.is_dir()), key=lambda path: path.name)
    removed = 0

    for path in run_dirs[:-retain_count]:
        try:
            if remove_directory(path):
                removed += 1
        except OSError:
            continue

    return removed


def prune_usage_snapshots(workdir: Path, retain_count: int = USAGE_SNAPSHOT_RETENTION) -> int:
    usage_dir = ensure_usage_state_dir(workdir)
    snapshots = sorted(usage_dir.glob("usage-*.json"), key=lambda path: path.name)
    removed = 0

    for path in snapshots[:-retain_count]:
        try:
            path.unlink()
            removed += 1
        except OSError:
            continue

    return removed


def cleanup_workspace_artifacts(workdir: Path) -> dict[str, int]:
    removed_test_workspaces = 0
    removed_loop_runs = prune_loop_runs(workdir)
    removed_usage_snapshots = prune_usage_snapshots(workdir)
    failed_test_workspaces = 0

    legacy_dirs = sorted(
        (path for path in workdir.rglob("test-workdir*") if path.is_dir()),
        key=lambda path: len(path.parts),
        reverse=True,
    )
    for legacy_dir in legacy_dirs:
        if legacy_dir.is_dir():
            try:
                if remove_directory(legacy_dir):
                    removed_test_workspaces += 1
            except OSError:
                failed_test_workspaces += 1

    test_workspace_dir = workdir / TEST_WORKSPACE_DIRNAME
    if test_workspace_dir.exists():
        for child in test_workspace_dir.iterdir():
            if child.is_dir():
                try:
                    if remove_directory(child):
                        removed_test_workspaces += 1
                except OSError:
                    failed_test_workspaces += 1

    return {
        "removed_test_workspaces": removed_test_workspaces,
        "pruned_loop_runs": removed_loop_runs,
        "pruned_usage_snapshots": removed_usage_snapshots,
        "failed_test_workspaces": failed_test_workspaces,
    }


def create_loop_run_dir(workdir: Path) -> Path:
    state_dir = ensure_loop_state_dir(workdir)
    timestamp = time.strftime("%Y%m%d-%H%M%S")
    run_dir = state_dir / f"run-{timestamp}"
    suffix = 1

    while run_dir.exists():
        suffix += 1
        run_dir = state_dir / f"run-{timestamp}-{suffix}"

    run_dir.mkdir()
    prune_loop_runs(workdir)
    return run_dir


def normalize_plan_title(task: str) -> str:
    title = extract_plan_headline(task)
    if not title:
        return "Untitled plan"
    if title[0].islower():
        title = title[0].upper() + title[1:]
    return truncate_plan_text(title, PLAN_TITLE_MAX_LENGTH)


def extract_plan_headline(task: str) -> str:
    first_line = next((line.strip() for line in task.splitlines() if line.strip()), "")
    return re.sub(r"\s+", " ", first_line).strip()


def truncate_plan_text(text: str, max_length: int) -> str:
    if len(text) <= max_length:
        return text

    suffix = "..."
    cutoff = max_length - len(suffix)
    raw_candidate = text[:cutoff]
    candidate = raw_candidate.rstrip(" ,;:-")
    truncated_mid_token = candidate == raw_candidate and cutoff < len(text) and text[cutoff].isalnum()
    if truncated_mid_token:
        boundary = max(candidate.rfind(" "), candidate.rfind("/"), candidate.rfind("-"))
        if boundary >= max(0, cutoff - 20):
            candidate = candidate[:boundary]
    return candidate.rstrip(" ,;:-") + suffix


def slugify_plan_title(title: str, max_length: int = PLAN_SLUG_MAX_LENGTH) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    if len(slug) <= max_length:
        return slug or "plan"

    parts = [part for part in slug.split("-") if part]
    shortened = ""
    for part in parts:
        candidate = f"{shortened}-{part}" if shortened else part
        if len(candidate) > max_length:
            break
        shortened = candidate
    return shortened or slug[:max_length].strip("-") or "plan"


def create_plan_id(title: str) -> str:
    return f"plan-{time.strftime('%Y%m%d-%H%M%S')}-{slugify_plan_title(title)}"


def build_plan_thread_name(plan_state: PlanState) -> str:
    timestamp = plan_state.id.replace("plan-", "", 1).split("-", 2)[:2]
    short_id = "-".join(timestamp) if len(timestamp) == 2 else plan_state.id.replace("plan-", "", 1)[:15]
    task_headline = extract_plan_headline(plan_state.task)
    slug_source = task_headline if plan_state.title.endswith("...") and task_headline else plan_state.title
    slug = slugify_plan_title(slug_source, max_length=48)
    thread_name = f"plan-{short_id}-{slug}"
    return thread_name[:DISCORD_THREAD_NAME_MAX_LENGTH].strip("-") or "plan"


def get_plan_dir(workdir: Path, plan_id: str) -> Path:
    return ensure_plan_state_dir(workdir) / plan_id


def create_plan_dir(workdir: Path, plan_id: str) -> Path:
    plan_dir = get_plan_dir(workdir, plan_id)
    suffix = 1

    while plan_dir.exists():
        suffix += 1
        plan_dir = get_plan_dir(workdir, f"{plan_id}-{suffix}")

    plan_dir.mkdir(parents=True)
    return plan_dir


def estimate_token_count(text: str) -> int:
    if not text:
        return 0
    return (len(text) + 3) // 4


def detect_usage_limit(text: str) -> bool:
    lowered = text.lower()
    return any(
        phrase in lowered
        for phrase in [
            "usage limit",
            "rate limit",
            "token limit",
            "quota exceeded",
            "too many requests",
        ]
    )


def build_usage_snapshot(
    prompt_text: str,
    output_text: str,
    started_at: str,
    completed_at: Optional[str],
    duration_seconds: float,
    timeout_seconds: int,
    raw_usage_summary: str = "",
) -> CodexUsageSnapshot:
    return CodexUsageSnapshot(
        sandbox_mode=CODEX_SANDBOX_MODE,
        approval_policy=CODEX_APPROVAL_POLICY,
        timeout_seconds=timeout_seconds,
        started_at=started_at,
        completed_at=completed_at,
        duration_seconds=duration_seconds,
        prompt_chars=len(prompt_text),
        estimated_prompt_tokens=estimate_token_count(prompt_text),
        output_chars=len(output_text),
        estimated_output_tokens=estimate_token_count(output_text),
        usage_limit_detected=detect_usage_limit(f"{output_text}\n{raw_usage_summary}"),
        raw_usage_summary=raw_usage_summary,
        is_estimated=True,
    )


def write_usage_snapshot(workdir: Path, usage_snapshot: CodexUsageSnapshot, prefix: str = "usage") -> Path:
    usage_dir = ensure_usage_state_dir(workdir)
    timestamp = time.strftime("%Y%m%d-%H%M%S")
    usage_path = usage_dir / f"{prefix}-{timestamp}.json"
    suffix = 1

    while usage_path.exists():
        suffix += 1
        usage_path = usage_dir / f"{prefix}-{timestamp}-{suffix}.json"

    usage_path.write_text(json.dumps(asdict(usage_snapshot), indent=2), encoding="utf-8")
    prune_usage_snapshots(workdir)
    return usage_path


def load_usage_snapshots(workdir: Path, limit: int = 10) -> list[CodexUsageSnapshot]:
    usage_dir = ensure_usage_state_dir(workdir)
    snapshots: list[CodexUsageSnapshot] = []
    for path in sorted(usage_dir.glob("usage-*.json"), key=lambda item: item.name, reverse=True):
        try:
            snapshots.append(CodexUsageSnapshot.from_dict(json.loads(path.read_text(encoding="utf-8"))))
        except (OSError, json.JSONDecodeError, ValueError):
            continue
        if len(snapshots) >= limit:
            break
    return snapshots


def format_usage_report(snapshots: list[CodexUsageSnapshot], limit: int = DISCORD_MESSAGE_LIMIT) -> str:
    if not snapshots:
        return (
            "No local Codex usage snapshots yet.\n"
            "True account usage and limits live in Codex settings > Usage."
        )

    total_prompt = sum(snapshot.estimated_prompt_tokens for snapshot in snapshots)
    total_output = sum(snapshot.estimated_output_tokens for snapshot in snapshots)
    total_duration = sum(snapshot.duration_seconds for snapshot in snapshots)
    limit_hits = sum(1 for snapshot in snapshots if snapshot.usage_limit_detected)
    lines = [
        "Local Codex usage summary (estimated)",
        f"Snapshots: {len(snapshots)}",
        f"Estimated prompt tokens: {total_prompt}",
        f"Estimated output tokens: {total_output}",
        f"Runtime: {total_duration:.1f}s",
        f"Usage/rate-limit detections: {limit_hits}",
        "",
        "Recent runs:",
    ]

    for snapshot in snapshots[:5]:
        flag = " limit-detected" if snapshot.usage_limit_detected else ""
        lines.append(
            f"- {snapshot.started_at}: ~{snapshot.estimated_prompt_tokens}/"
            f"{snapshot.estimated_output_tokens} tokens, {snapshot.duration_seconds:.1f}s{flag}"
        )

    lines.extend(["", "Account truth source: Codex settings > Usage. Local token counts are estimates."])
    output = "\n".join(lines)
    if len(output) <= limit:
        return output
    return output[: limit - 3].rstrip() + "..."


def render_progress_bar(completed: int, total: int, width: int = PROGRESS_BAR_WIDTH) -> str:
    if total <= 0:
        return f"[{'-' * width}] 0%"

    ratio = max(0.0, min(1.0, completed / total))
    filled = int(round(ratio * width))
    percent = int(round(ratio * 100))
    return f"[{'#' * filled}{'-' * (width - filled)}] {percent}%"


def format_number_for_display(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else str(value)


def format_plan_run_budget(minutes: float, interval_seconds: int, max_iterations: int) -> str:
    return (
        f"{format_number_for_display(minutes)} minute(s) total, "
        f"up to {interval_seconds} second(s) per iteration, "
        f"{max_iterations} iteration(s) max"
    )


def build_plan_run_command(
    plan_id: str,
    minutes: float = PLAN_RUN_DEFAULT_MINUTES,
    interval_seconds: int = PLAN_RUN_DEFAULT_INTERVAL_SECONDS,
    max_iterations: int = PLAN_RUN_MAX_ITERATIONS,
) -> str:
    return (
        f"!plan-run {plan_id} "
        f"{format_number_for_display(minutes)} {interval_seconds} {max_iterations}"
    )


def format_plan_progress_panel(plan_state: PlanState, limit: int = DISCORD_MESSAGE_LIMIT) -> str:
    completed = plan_state.completed_steps()
    total = plan_state.total_steps()
    lines = [
        f"Plan {plan_state.id}: {plan_state.title}",
        f"Status: {plan_state.status}",
        f"Progress: {render_progress_bar(completed, total)} ({completed}/{total})",
    ]

    for index, step in enumerate(plan_state.steps, start=1):
        marker = f"[{step.status}]"
        lines.append(f"{index}. {marker} {step.title}")

    if plan_state.summary:
        lines.extend(["", f"Summary: {plan_state.summary}"])

    panel = "\n".join(lines)
    if len(panel) <= limit:
        return panel
    return panel[: limit - 3].rstrip() + "..."


def is_timeout_step_note(note: str) -> bool:
    return note.startswith("Codex timed out after")


def is_timeout_blocked_step(step: Optional["PlanStep"]) -> bool:
    return bool(step and step.status == "blocked" and is_timeout_step_note(step.notes))


def format_loop_progress_panel(
    run_state: LoopRunState,
    run_dir: Optional[Path] = None,
    limit: int = DISCORD_MESSAGE_LIMIT,
) -> str:
    completed_iterations = len([iteration for iteration in run_state.iterations if iteration.status != "running"])
    latest = run_state.iterations[-1] if run_state.iterations else None
    lines = [
        "Codex loop progress",
        f"Task: {run_state.task}",
        f"Status: {run_state.status}",
        f"Iterations: {completed_iterations}",
    ]

    if latest:
        lines.extend(
            [
                "",
                f"Latest: iteration {latest.number} [{latest.status}]",
                f"Work: {latest.work_completed or 'None recorded.'}",
                f"Validation: {latest.validation_status or 'not_run'}",
            ]
        )
        if latest.blockers:
            lines.append(f"Blocker: {'; '.join(latest.blockers[:2])}")
        if latest.next_action:
            lines.append(f"Next: {latest.next_action}")

    if run_dir:
        lines.extend(["", f"Artifacts: {run_dir}"])

    panel = "\n".join(lines)
    if len(panel) <= limit:
        return panel
    return panel[: limit - 3].rstrip() + "..."


def render_plan_markdown(plan_state: PlanState) -> str:
    lines = [
        f"# {plan_state.title}",
        "",
        f"- ID: `{plan_state.id}`",
        f"- Status: `{plan_state.status}`",
        f"- Created: `{plan_state.created_at}`",
        f"- Updated: `{plan_state.updated_at}`",
        "",
        "## Task",
        "",
        plan_state.task,
        "",
        "## Progress",
        "",
        f"{render_progress_bar(plan_state.completed_steps(), plan_state.total_steps())} "
        f"({plan_state.completed_steps()}/{plan_state.total_steps()})",
        "",
        "## Steps",
    ]

    for step in plan_state.steps:
        lines.append("")
        lines.append(f"- [{step.status}] `{step.id}` {step.title}")
        for criterion in step.acceptance_criteria:
            lines.append(f"  - {criterion}")
        if step.notes:
            lines.append(f"  - Notes: {step.notes}")

    return "\n".join(lines).rstrip() + "\n"


def write_plan_state(plan_dir: Path, plan_state: PlanState) -> None:
    plan_state.updated_at = time.strftime("%Y-%m-%d %H:%M:%S")
    (plan_dir / "plan.json").write_text(json.dumps(asdict(plan_state), indent=2), encoding="utf-8")
    (plan_dir / "plan.md").write_text(render_plan_markdown(plan_state), encoding="utf-8")


def load_plan_state(plan_dir: Path) -> PlanState:
    return PlanState.from_dict(json.loads((plan_dir / "plan.json").read_text(encoding="utf-8")))


def list_plan_dirs(workdir: Path) -> list[Path]:
    state_dir = ensure_plan_state_dir(workdir)
    return sorted(
        (path for path in state_dir.iterdir() if path.is_dir() and (path / "plan.json").exists()),
        key=lambda path: path.name,
    )


def list_plan_states(workdir: Path) -> list[PlanState]:
    plans: list[PlanState] = []
    for plan_dir in list_plan_dirs(workdir):
        try:
            plans.append(load_plan_state(plan_dir))
        except (OSError, json.JSONDecodeError, KeyError, ValueError):
            continue
    return sorted(plans, key=lambda plan: plan.updated_at, reverse=True)


def find_plan_dir(workdir: Path, plan_id: str) -> Optional[Path]:
    exact = get_plan_dir(workdir, plan_id)
    if (exact / "plan.json").exists():
        return exact

    matches = [path for path in list_plan_dirs(workdir) if path.name.startswith(plan_id)]
    if len(matches) == 1:
        return matches[0]
    return None


def load_plan_by_id(workdir: Path, plan_id: str) -> tuple[PlanState, Path]:
    plan_dir = find_plan_dir(workdir, plan_id)
    if not plan_dir:
        raise ValueError(f"Plan not found or ambiguous: {plan_id}")
    return load_plan_state(plan_dir), plan_dir


def create_default_plan(task: str) -> PlanState:
    title = normalize_plan_title(task)
    plan_id = create_plan_id(extract_plan_headline(task) or title)
    steps = [
        PlanStep(
            id=f"step-{index:02d}",
            title=title,
            acceptance_criteria=[f"{title} is complete."],
        )
        for index, title in enumerate(DEFAULT_PLAN_STEP_TITLES, start=1)
    ]
    return PlanState(
        id=plan_id,
        title=title,
        task=task.strip(),
        status="todo",
        steps=steps,
        summary="Stored Discord tracking plan. Steps can be refined as work progresses.",
    )


def create_stored_plan(workdir: Path, task: str) -> tuple[PlanState, Path]:
    if not task.strip():
        raise ValueError("A task is required to create a plan.")

    plan_state = create_default_plan(task)
    plan_dir = create_plan_dir(workdir, plan_state.id)
    plan_state.id = plan_dir.name
    write_plan_state(plan_dir, plan_state)
    return plan_state, plan_dir


def format_plan_delivery_note(created_thread: bool = False) -> str:
    if created_thread:
        channel_note = "Delivery: created a dedicated plan thread."
    elif PLAN_CREATE_CHANNELS:
        channel_note = "Delivery: using the current channel because thread creation was unavailable."
    else:
        channel_note = "Delivery: using the current channel. Enable plan threads with `PLAN_CREATE_CHANNELS=true`."

    if PLAN_STATUS_CHANNEL:
        return f"{channel_note} Status rollups are enabled."
    return channel_note


def format_plan_list(plans: list[PlanState], limit: int = DISCORD_MESSAGE_LIMIT) -> str:
    if not plans:
        return "No stored plans yet. Use `!plan-create <task>` to create one."

    lines = ["Stored plans"]
    for plan in plans:
        completed = plan.completed_steps()
        total = plan.total_steps()
        lines.append(
            f"- {plan.id} [{plan.status}] {render_progress_bar(completed, total, width=10)} "
            f"({completed}/{total}) {plan.title}"
        )

    output = "\n".join(lines)
    if len(output) <= limit:
        return output
    return output[: limit - 3].rstrip() + "..."


def format_plan_detail(plan_state: PlanState, plan_dir: Optional[Path] = None) -> str:
    lines = [format_plan_progress_panel(plan_state)]
    if plan_dir:
        lines.extend(["", f"Artifacts: {plan_dir}"])
    return "\n".join(lines)


def set_plan_step_status(plan_state: PlanState, step_id: str, status: str) -> None:
    step = next((item for item in plan_state.steps if item.id == step_id), None)
    if not step:
        raise ValueError(f"Step not found: {step_id}")

    step.status = status
    if status == "done":
        step.completed_at = time.strftime("%Y-%m-%d %H:%M:%S")
    else:
        step.completed_at = None

    if plan_state.steps and all(item.status == "done" for item in plan_state.steps):
        plan_state.status = "done"
    elif any(item.status == "blocked" for item in plan_state.steps):
        plan_state.status = "blocked"
    elif any(item.status in {"running", "done"} for item in plan_state.steps):
        plan_state.status = "running"
    else:
        plan_state.status = "todo"


def update_stored_plan_step(workdir: Path, plan_id: str, step_id: str, status: str) -> tuple[PlanState, Path]:
    plan_state, plan_dir = load_plan_by_id(workdir, plan_id)
    set_plan_step_status(plan_state, step_id, status)
    write_plan_state(plan_dir, plan_state)
    return plan_state, plan_dir


def get_active_plan_step(plan_state: PlanState) -> Optional[PlanStep]:
    for step in plan_state.steps:
        if step.status not in {"done", "cancelled"}:
            return step
    return None


def create_plan_run_dir(plan_dir: Path) -> Path:
    runs_dir = plan_dir / "runs"
    runs_dir.mkdir(exist_ok=True)
    timestamp = time.strftime("%Y%m%d-%H%M%S")
    run_dir = runs_dir / f"run-{timestamp}"
    suffix = 1

    while run_dir.exists():
        suffix += 1
        run_dir = runs_dir / f"run-{timestamp}-{suffix}"

    run_dir.mkdir()
    return run_dir


def build_plan_step_prompt(plan_state: PlanState, step: PlanStep, repo_snapshot: str) -> str:
    criteria = "\n".join(f"- {item}" for item in step.acceptance_criteria) or "- Complete the step safely."
    history = "\n".join(
        f"- {item.id}: {item.status} - {item.title}"
        for item in plan_state.steps
    )
    return build_codex_prompt(
        f"""Run one bounded plan step.

Plan:
{plan_state.title}

Current step:
{step.id} - {step.title}

Acceptance criteria:
{criteria}

Plan status:
{history}

Instructions:
1. Work only on this step.
2. Stop if blocked or if the scope becomes unclear.
3. Run the narrowest useful verification when possible.
4. Return JSON only. Do not use markdown fences.

Return exactly this JSON shape:
{{
  "step_status": "done|running|blocked|failed",
  "work_completed": "short string",
  "files_changed": ["list of paths"],
  "tests_run": ["list of commands or checks"],
  "blockers": ["list of blockers, may be empty"],
  "usage_notes": "short usage or limit note",
  "next_step_recommendation": "single next action"
}}""",
        extra_context=repo_snapshot,
    )


def parse_plan_step_result(raw_result: str) -> dict:
    parsed = extract_json_object(raw_result) or {}
    status = str(parsed.get("step_status", "running")).strip().lower() or "running"
    if status not in {"done", "running", "blocked", "failed"}:
        status = "running"
    return {
        "step_status": status,
        "work_completed": str(parsed.get("work_completed", raw_result)).strip(),
        "files_changed": normalize_text_list(parsed.get("files_changed", [])),
        "tests_run": normalize_text_list(parsed.get("tests_run", [])),
        "blockers": normalize_text_list(parsed.get("blockers", [])),
        "usage_notes": str(parsed.get("usage_notes", "")).strip(),
        "next_step_recommendation": str(parsed.get("next_step_recommendation", "")).strip(),
    }


def format_plan_step_timeout_note(timeout_seconds: int) -> str:
    return (
        f"Codex timed out after {timeout_seconds} seconds. "
        "Rerun `!plan-run` with a larger interval or more total minutes. "
        "Timeout-only blocks resume automatically on the next run."
    )


def maybe_resume_timeout_blocked_step(plan_state: PlanState) -> Optional[PlanStep]:
    step = get_active_plan_step(plan_state)
    if not is_timeout_blocked_step(step):
        return None

    set_plan_step_status(plan_state, step.id, "todo")
    return step


def build_plan_run_next_action(
    plan_state: PlanState,
    minutes: float,
    interval_seconds: int,
    max_iterations: int,
) -> str:
    active_step = get_active_plan_step(plan_state)
    suggested_run = build_plan_run_command(plan_state.id, minutes, interval_seconds, max_iterations)

    if plan_state.status == "done":
        return "Plan is complete."
    if plan_state.status == "cancelled":
        return "Plan is cancelled."
    if active_step and is_timeout_blocked_step(active_step):
        return f"Rerun `{suggested_run}` to retry the timed-out step with a larger budget if needed."
    if active_step and active_step.status == "blocked":
        return (
            f"Address the blocker on `{active_step.id}`, then use "
            f"`!plan-reopen {plan_state.id} {active_step.id}` before rerunning `{suggested_run}`."
        )
    return f"Run `{suggested_run}` to continue the next step."


def format_plan_run_start(
    plan_state: PlanState,
    active_step: Optional[PlanStep],
    minutes: float,
    interval_seconds: int,
    max_iterations: int,
    run_dir: Optional[Path] = None,
    resumed_timeout_step: bool = False,
) -> str:
    lines = [
        "Starting stored plan run",
        f"Plan: {plan_state.id}",
        f"Budget: {format_plan_run_budget(minutes, interval_seconds, max_iterations)}",
    ]
    if active_step:
        lines.append(f"Target: {active_step.id} [{active_step.status}] {active_step.title}")
        if resumed_timeout_step:
            lines.append("Resume: automatically reopened this step because the previous block was only a timeout.")
        elif active_step.status == "blocked":
            lines.append("Resume: this step is still blocked and may need `!plan-reopen` after the blocker is addressed.")
        if active_step.notes:
            lines.append(f"Notes: {active_step.notes}")
    lines.append(f"Next: {build_plan_run_next_action(plan_state, minutes, interval_seconds, max_iterations)}")
    if run_dir:
        lines.extend(["", f"Artifacts: {run_dir}"])
    return "\n".join(lines)


def format_plan_run_progress(
    plan_state: PlanState,
    active_step: Optional[PlanStep],
    iteration: int,
    minutes: float,
    interval_seconds: int,
    max_iterations: int,
    run_dir: Optional[Path] = None,
) -> str:
    lines = [
        "Plan run progress",
        f"Plan: {plan_state.id}",
        f"Status: {plan_state.status}",
        f"Progress: {render_progress_bar(plan_state.completed_steps(), plan_state.total_steps())} "
        f"({plan_state.completed_steps()}/{plan_state.total_steps()})",
        f"Budget: {format_plan_run_budget(minutes, interval_seconds, max_iterations)}",
        f"Iteration: {iteration}",
    ]
    if active_step:
        lines.append(f"Current: {active_step.id} [{active_step.status}] {active_step.title}")
        if active_step.notes:
            lines.append(f"Notes: {active_step.notes}")
    if run_dir:
        lines.extend(["", f"Artifacts: {run_dir}"])
    return "\n".join(lines)


def build_plan_run_summary(
    plan_state: PlanState,
    run_dir: Path,
    iterations: int,
    reason: str,
    minutes: float,
    interval_seconds: int,
    max_iterations: int,
) -> str:
    return "\n".join(
        [
            "Plan run finished.",
            f"Reason: {reason}",
            f"Iterations: {iterations}",
            f"Budget: {format_plan_run_budget(minutes, interval_seconds, max_iterations)}",
            "",
            format_plan_detail(plan_state, run_dir.parent.parent if run_dir.parent.name == "runs" else None),
            "",
            f"Next: {build_plan_run_next_action(plan_state, minutes, interval_seconds, max_iterations)}",
            "",
            f"Run artifacts: {run_dir}",
        ]
    )


def run_plan_until_complete(
    plan_id: str,
    max_minutes: float = PLAN_RUN_DEFAULT_MINUTES,
    interval_seconds: int = PLAN_RUN_DEFAULT_INTERVAL_SECONDS,
    max_iterations: int = PLAN_RUN_MAX_ITERATIONS,
    progress_callback: Optional[Callable[[str], None]] = None,
) -> str:
    if max_minutes <= 0:
        raise ValueError("Plan run duration must be greater than 0 minutes.")
    if interval_seconds <= 0:
        raise ValueError("Plan run interval must be at least 1 second.")
    if max_iterations <= 0:
        raise ValueError("Plan run max iterations must be at least 1.")

    workdir = get_plan_workdir()
    plan_state, plan_dir = load_plan_by_id(workdir, plan_id)
    run_dir = create_plan_run_dir(plan_dir)
    run_id = run_dir.name
    plan_state.run_ids.append(run_id)
    resumed_timeout_step = maybe_resume_timeout_blocked_step(plan_state) is not None
    write_plan_state(plan_dir, plan_state)
    deadline = time.time() + max_minutes * 60
    iterations = 0
    stop_reason = "completed"

    if progress_callback:
        progress_callback(
            format_plan_run_start(
                plan_state,
                get_active_plan_step(plan_state),
                max_minutes,
                interval_seconds,
                max_iterations,
                run_dir=run_dir,
                resumed_timeout_step=resumed_timeout_step,
            )
        )

    while iterations < max_iterations and time.time() < deadline:
        active_step = get_active_plan_step(plan_state)
        if not active_step:
            plan_state.status = "done"
            stop_reason = "all steps complete"
            break
        if active_step.status == "blocked":
            plan_state.status = "blocked"
            stop_reason = f"blocked on {active_step.id}"
            break

        iterations += 1
        active_step.status = "running"
        plan_state.status = "running"
        plan_state.active_step_index = max(0, plan_state.steps.index(active_step))
        write_plan_state(plan_dir, plan_state)
        if progress_callback:
            progress_callback(
                format_plan_run_progress(
                    plan_state,
                    active_step,
                    iterations,
                    max_minutes,
                    interval_seconds,
                    max_iterations,
                    run_dir,
                )
            )

        repo_snapshot = get_repo_snapshot(workdir)
        prompt = build_plan_step_prompt(plan_state, active_step, repo_snapshot)
        started_at = time.strftime("%Y-%m-%d %H:%M:%S")
        start_time = time.time()
        timeout = get_loop_iteration_timeout(max(0, int(deadline - time.time())), interval_seconds)
        if timeout == 0:
            stop_reason = "not enough time remaining"
            break

        raw_result = run_codex_prompt(prompt, timeout_seconds=timeout)
        completed_at = time.strftime("%Y-%m-%d %H:%M:%S")
        usage_snapshot = build_usage_snapshot(
            prompt_text=prompt,
            output_text=raw_result,
            started_at=started_at,
            completed_at=completed_at,
            duration_seconds=max(0.0, time.time() - start_time),
            timeout_seconds=timeout,
        )
        usage_path = write_usage_snapshot(workdir, usage_snapshot, prefix=f"usage-{plan_state.id}-{run_id}")
        parsed = parse_plan_step_result(raw_result)
        iteration_dir = run_dir / f"iteration-{iterations:02d}"
        iteration_dir.mkdir()
        write_loop_artifact(iteration_dir, "repo-snapshot.txt", repo_snapshot)
        write_loop_artifact(iteration_dir, "prompt.txt", prompt)
        write_loop_artifact(iteration_dir, "result.txt", raw_result)
        write_loop_artifact(iteration_dir, "parsed-result.json", json.dumps(parsed, indent=2))
        write_loop_artifact(iteration_dir, "usage.json", json.dumps(asdict(usage_snapshot), indent=2))

        codex_result_status = classify_codex_result(raw_result)
        active_step.notes = parsed["work_completed"] or parsed["next_step_recommendation"]
        active_step.last_run_id = run_id

        if usage_snapshot.usage_limit_detected:
            active_step.status = "blocked"
            active_step.notes = "Usage or rate limit detected. Check Codex settings > Usage."
            plan_state.status = "blocked"
            stop_reason = f"usage limit detected; see {usage_path}"
        elif codex_result_status == "timed_out":
            active_step.status = "blocked"
            active_step.notes = format_plan_step_timeout_note(timeout)
            plan_state.status = "blocked"
            stop_reason = f"timed out on {active_step.id}"
        elif codex_result_status == "failed":
            active_step.status = "failed"
            active_step.notes = raw_result.strip() or "Codex failed before returning a structured step update."
            plan_state.status = "blocked"
            stop_reason = f"failed on {active_step.id}"
        elif parsed["blockers"] or parsed["step_status"] == "blocked":
            active_step.status = "blocked"
            active_step.notes = "; ".join(parsed["blockers"]) or parsed["work_completed"]
            plan_state.status = "blocked"
            stop_reason = f"blocked on {active_step.id}"
        elif parsed["step_status"] == "failed":
            active_step.status = "failed"
            plan_state.status = "blocked"
            stop_reason = f"failed on {active_step.id}"
        elif parsed["step_status"] == "done":
            active_step.status = "done"
            active_step.completed_at = time.strftime("%Y-%m-%d %H:%M:%S")
            stop_reason = f"completed {active_step.id}"
        else:
            active_step.status = "running"
            stop_reason = f"{active_step.id} still running"

        write_plan_state(plan_dir, plan_state)
        if progress_callback:
            progress_callback(
                format_plan_run_progress(
                    plan_state,
                    active_step,
                    iterations,
                    max_minutes,
                    interval_seconds,
                    max_iterations,
                    run_dir,
                )
            )

        if plan_state.status == "blocked":
            break
        if time.time() + interval_seconds >= deadline:
            stop_reason = "time limit reached"
            break
        if active_step.status == "running":
            time.sleep(interval_seconds)
            continue
        if active_step.status != "done":
            break
        time.sleep(interval_seconds)

    if iterations >= max_iterations and plan_state.status not in {"done", "blocked"}:
        stop_reason = "iteration limit reached"

    if plan_state.steps and all(step.status == "done" for step in plan_state.steps):
        plan_state.status = "done"
        stop_reason = "all steps complete"

    write_plan_state(plan_dir, plan_state)
    summary = build_plan_run_summary(
        plan_state,
        run_dir,
        iterations,
        stop_reason,
        max_minutes,
        interval_seconds,
        max_iterations,
    )
    write_loop_artifact(run_dir, "summary.txt", summary)
    return summary


def write_loop_artifact(run_dir: Path, filename: str, content: str) -> None:
    (run_dir / filename).write_text(content, encoding="utf-8")


def write_loop_metadata(run_dir: Path, metadata: dict) -> None:
    (run_dir / "metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")


def write_loop_state(run_dir: Path, state: LoopRunState) -> None:
    (run_dir / "state.json").write_text(json.dumps(asdict(state), indent=2), encoding="utf-8")


def load_loop_state(run_dir: Path) -> LoopRunState:
    state_path = run_dir / "state.json"
    if state_path.exists():
        return LoopRunState.from_dict(json.loads(state_path.read_text(encoding="utf-8")))

    metadata_path = run_dir / "metadata.json"
    metadata: dict = {}
    if metadata_path.exists():
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))

    iterations: list[LoopIterationState] = []
    for result_path in sorted(run_dir.glob("iteration-*-result.txt")):
        match = re.match(r"iteration-(\d+)-result\.txt$", result_path.name)
        if not match:
            continue
        iteration_number = int(match.group(1))
        snapshot_path = run_dir / f"iteration-{iteration_number:02d}-snapshot.txt"
        iterations.append(
            LoopIterationState(
                number=iteration_number,
                seconds_remaining=0,
                timeout_seconds=0,
                repo_snapshot=snapshot_path.read_text(encoding="utf-8") if snapshot_path.exists() else "",
                prompt="",
                status="completed",
                result=result_path.read_text(encoding="utf-8"),
            )
        )

    final_snapshot_path = run_dir / "final-snapshot.txt"
    final_report_path = run_dir / "final-report.txt"
    status = "completed" if final_report_path.exists() else "running"
    return LoopRunState(
        task=metadata.get("task", ""),
        duration_minutes=float(metadata.get("duration_minutes", 0)),
        interval_seconds=int(metadata.get("interval_seconds", 0)),
        started_at=metadata.get("started_at") or time.strftime("%Y-%m-%d %H:%M:%S"),
        status=status,
        iterations=iterations,
        final_snapshot=final_snapshot_path.read_text(encoding="utf-8") if final_snapshot_path.exists() else "",
        final_report=final_report_path.read_text(encoding="utf-8") if final_report_path.exists() else "",
        completed_at=metadata.get("completed_at"),
    )


def build_codex_command(output_file: Optional[str] = None) -> list[str]:
    codex_path = shutil.which("codex.cmd") or shutil.which("codex")

    if not codex_path:
        raise FileNotFoundError("Python cannot find Codex CLI. Try running `where.exe codex` in PowerShell.")

    command = [
        codex_path,
        "--sandbox",
        CODEX_SANDBOX_MODE,
        "--ask-for-approval",
        CODEX_APPROVAL_POLICY,
        "exec",
    ]

    if CODEX_SKIP_GIT_REPO_CHECK:
        command.append("--skip-git-repo-check")

    command.extend(["--color", "never"])

    if output_file:
        command.extend(["--output-last-message", output_file])

    command.append("-")
    return command


def decode_process_output(raw: bytes) -> str:
    if not raw:
        return ""

    return raw.decode("utf-8", errors="replace").strip()


def run_local_command(command: list[str], workdir: Path, timeout_seconds: int = 30) -> tuple[int, str, str]:
    result = subprocess.run(
        command,
        cwd=str(workdir),
        capture_output=True,
        text=False,
        timeout=timeout_seconds,
        shell=False,
    )
    return result.returncode, decode_process_output(result.stdout), decode_process_output(result.stderr)


def get_repo_snapshot(workdir: Path) -> str:
    snapshot_lines: list[str] = []

    entries = sorted(path.name for path in workdir.iterdir())[:TOP_LEVEL_ENTRIES_LIMIT]
    snapshot_lines.append("Top-level entries:")
    snapshot_lines.extend(f"- {entry}" for entry in entries)

    git_returncode, git_stdout, git_stderr = run_local_command(["git", "status", "--short"], workdir)
    snapshot_lines.append("")
    snapshot_lines.append("Git status --short:")
    if git_returncode == 0:
        snapshot_lines.append(git_stdout or "(clean)")
    else:
        snapshot_lines.append(git_stderr or "Git status unavailable.")

    return "\n".join(snapshot_lines)


def classify_codex_result(raw_result: str) -> str:
    if raw_result.startswith("Codex timed out after"):
        return "timed_out"
    if raw_result.startswith("Codex error") or raw_result.startswith("Python cannot find Codex CLI"):
        return "failed"
    if raw_result.startswith("Missing ") or raw_result.startswith("Codex work directory does not exist"):
        return "failed"
    if "STDERR:" in raw_result:
        return "failed"
    return "completed"


def normalize_text_list(value: object) -> list[str]:
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return []


def extract_json_object(text: str) -> Optional[dict]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)

    try:
        data = json.loads(cleaned)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError:
        pass

    match = re.search(r"\{.*\}", cleaned, re.DOTALL)
    if not match:
        return None

    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None

    return data if isinstance(data, dict) else None


def parse_structured_iteration_result(raw_result: str) -> Optional[dict]:
    parsed = extract_json_object(raw_result)
    if parsed:
        return parsed

    sections = {
        "work_completed": "",
        "blockers": [],
        "next_action": "",
        "validation_status": "not_run",
        "validation_command": "",
    }

    patterns = {
        "work_completed": r"1\.\s.*?(?:\n|\r\n)(.*?)(?=\n\s*2\.|\Z)",
        "blockers": r"2\.\s.*?(?:\n|\r\n)(.*?)(?=\n\s*3\.|\Z)",
        "next_action": r"3\.\s.*?(?:\n|\r\n)(.*?)(?=\n\s*4\.|\Z)",
        "validation": r"4\.\s.*?(?:\n|\r\n)(.*?)(?=\Z)",
    }

    matches_found = False
    for key, pattern in patterns.items():
        match = re.search(pattern, raw_result, re.DOTALL)
        if not match:
            continue
        matches_found = True
        content = match.group(1).strip()
        if key == "blockers":
            sections["blockers"] = [line.lstrip("- ").strip() for line in content.splitlines() if line.strip()]
        elif key == "validation":
            sections["validation_command"] = content
        else:
            sections[key] = content

    return sections if matches_found else None


def apply_iteration_result(iteration_state: LoopIterationState, raw_result: str) -> None:
    iteration_state.result = raw_result
    iteration_state.status = classify_codex_result(raw_result)

    if iteration_state.status != "completed":
        iteration_state.work_completed = ""
        iteration_state.blockers = [raw_result]
        iteration_state.next_action = "Increase loop duration/interval or inspect the saved artifacts before retrying."
        iteration_state.validation_status = "not_run"
        iteration_state.validation_command = ""
        return

    parsed = parse_structured_iteration_result(raw_result)
    if not parsed:
        iteration_state.work_completed = raw_result
        iteration_state.blockers = []
        iteration_state.next_action = ""
        iteration_state.validation_status = "not_run"
        iteration_state.validation_command = ""
        return

    iteration_state.work_completed = str(parsed.get("work_completed", "")).strip()
    iteration_state.blockers = normalize_text_list(parsed.get("blockers", []))
    iteration_state.next_action = str(parsed.get("next_action", "")).strip()
    iteration_state.validation_status = str(parsed.get("validation_status", "not_run")).strip() or "not_run"
    iteration_state.validation_command = str(parsed.get("validation_command", "")).strip()


def build_codex_guidance_context() -> str:
    return "\n".join(
        [
            "Project guidance files:",
            f"- {AGENTS_FILE}: project briefing and workflow rules.",
            f"- {CODE_REVIEW_FILE}: review checklist before completing changes.",
            f"- {PLAN_TEMPLATE_FILE}: preferred plan shape for implementation planning.",
        ]
    )


def build_codex_prompt(user_prompt: str, extra_context: str = "") -> str:
    prompt_sections = [
        "You are working inside the local-discord-agent repository.",
        "Read AGENTS.md before making changes and follow the linked review guidance.",
        "",
        "Task from Discord:",
        user_prompt,
        "",
        "Rules:",
        "- Stay inside this repository.",
        "- Do not reveal secrets or tokens.",
        "- Do not print .env contents.",
        "- Use the local virtual environment for Python commands when needed: .venv\\Scripts\\python.exe",
        "- For code changes, add or update tests when behavior changes.",
        "- Before finishing, review your diff using docs/codex/code_review.md.",
        "- Prefer concise progress notes that describe what changed, blockers, and next steps.",
        "- If the task is unclear, inspect files first and summarize what you need.",
    ]

    prompt_sections.extend(["", build_codex_guidance_context()])

    if extra_context.strip():
        prompt_sections.extend(["", "Additional context:", extra_context.strip()])

    return "\n".join(prompt_sections)


def run_codex_prompt(prompt_text: str, timeout_seconds: Optional[int] = None) -> str:
    if not CODEX_ENABLED:
        return "Codex is disabled. Set CODEX_ENABLED=true in .env."

    workdir = get_codex_workdir()
    if not workdir:
        return "Missing CODEX_WORKDIR in .env."

    if not workdir.exists():
        return f"Codex work directory does not exist: {workdir}"

    output_path = None

    started_at = time.strftime("%Y-%m-%d %H:%M:%S")
    start_time = time.time()
    effective_timeout = timeout_seconds or CODEX_TIMEOUT_SECONDS

    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=".txt") as temp_output:
            output_path = temp_output.name

        command = build_codex_command(output_file=output_path)

        result = subprocess.run(
            command,
            cwd=str(workdir),
            capture_output=True,
            input=prompt_text.encode("utf-8"),
            text=False,
            timeout=effective_timeout,
            shell=False,
        )
    except FileNotFoundError as exc:
        return str(exc)
    except subprocess.TimeoutExpired:
        return f"Codex timed out after {effective_timeout} seconds."

    output = ""
    try:
        if output_path and os.path.exists(output_path):
            with open(output_path, "r", encoding="utf-8") as file:
                output = file.read().strip()
    finally:
        if output_path and os.path.exists(output_path):
            os.remove(output_path)

    if not output:
        output = decode_process_output(result.stdout)

    stderr_output = decode_process_output(result.stderr)

    if result.returncode != 0 and stderr_output:
        output += "\n\nSTDERR:\n" + stderr_output

    if not output:
        output = "Codex finished, but did not return output."

    completed_at = time.strftime("%Y-%m-%d %H:%M:%S")
    usage_snapshot = build_usage_snapshot(
        prompt_text=prompt_text,
        output_text=output,
        started_at=started_at,
        completed_at=completed_at,
        duration_seconds=max(0.0, time.time() - start_time),
        timeout_seconds=effective_timeout,
        raw_usage_summary=stderr_output,
    )
    write_usage_snapshot(workdir, usage_snapshot)

    return output


def run_codex_task(user_prompt: str, timeout_seconds: Optional[int] = None) -> str:
    return run_codex_prompt(build_codex_prompt(user_prompt), timeout_seconds=timeout_seconds)


def parse_loop_command(user_text: str) -> tuple[float, int, str]:
    match = re.match(
        r"^(?P<minutes>\d+(?:\.\d+)?)(?:\s+(?P<interval>\d+))?\s+(?P<prompt>.+)$",
        user_text.strip(),
        re.DOTALL,
    )
    if not match:
        raise ValueError("Use `!codex-loop <minutes> [interval-seconds] <task>`.")

    minutes = float(match.group("minutes"))
    interval_seconds = int(match.group("interval") or "60")
    prompt = match.group("prompt").strip()

    if minutes <= 0:
        raise ValueError("Loop duration must be greater than 0 minutes.")
    if interval_seconds <= 0:
        raise ValueError("Loop interval must be at least 1 second.")
    if not prompt:
        raise ValueError("A task is required after the duration settings.")

    return minutes, interval_seconds, prompt


def get_loop_iteration_timeout(seconds_remaining: int, interval_seconds: int) -> int:
    available_budget = seconds_remaining - MIN_FINALIZATION_SECONDS
    if available_budget < MIN_LOOP_ITERATION_TIMEOUT_SECONDS:
        return 0
    return min(CODEX_TIMEOUT_SECONDS, max(MIN_LOOP_ITERATION_TIMEOUT_SECONDS, min(interval_seconds, available_budget)))


def build_fallback_final_report(progress_entries: list[str], final_snapshot: str) -> str:
    latest_progress = progress_entries[-1] if progress_entries else "No iteration completed."
    return "\n".join(
        [
            "1. Work completed overall",
            latest_progress,
            "",
            "2. Current repo state summary",
            final_snapshot,
            "",
            "3. Remaining blockers or risks",
            "Codex did not return a final synthesized report within the allotted time, so this fallback report was generated from the saved iteration journal.",
            "",
            "4. Recommended next steps",
            "Run a longer loop duration or a larger interval budget for deeper work, then review the saved artifacts in `.codex-loop/` before the next run.",
        ]
    )


def build_progress_entries(iterations: list[LoopIterationState]) -> list[str]:
    return LoopRunState(task="", duration_minutes=0, interval_seconds=0, iterations=iterations).progress_entries()


def build_loop_summary(run_state: LoopRunState, run_dir: Path) -> str:
    summary_lines = [
        f"Codex loop finished after {len(run_state.iterations)} iteration(s) over {run_state.duration_minutes} minute(s).",
        f"Interval: {run_state.interval_seconds} second(s).",
        f"Run artifacts: {run_dir}",
        f"Status: {run_state.status}",
        "",
        "Progress summary",
        format_loop_progress_panel(run_state, run_dir),
        "",
        "Iteration details",
    ]
    summary_lines.extend(run_state.progress_entries())
    summary_lines.extend(["", "Final report", run_state.final_report])
    return "\n".join(summary_lines)


def build_plan_prompt(user_prompt: str, workdir: Path) -> str:
    snapshot = get_repo_snapshot(workdir)
    return build_codex_prompt(
        (
            "Create an implementation plan for this task:\n"
            f"{user_prompt}\n\n"
            "Use docs/codex/plan-template.md as the shape. Do not edit files.\n\n"
            "Return:\n"
            "1. Goal\n"
            "2. Scope and non-goals\n"
            "3. Files likely to change\n"
            "4. Proposed steps\n"
            "5. Risks\n"
            "6. Verification\n"
            "7. First concrete action"
        ),
        extra_context=snapshot,
    )


def run_codex_plan(user_prompt: str) -> str:
    workdir = get_codex_workdir()
    if not workdir:
        return "Missing CODEX_WORKDIR in .env."

    if not workdir.exists():
        return f"Codex work directory does not exist: {workdir}"

    return run_codex_prompt(build_plan_prompt(user_prompt, workdir))


def build_loop_iteration_prompt(
    user_prompt: str,
    run_state: LoopRunState,
    iteration_state: LoopIterationState,
) -> str:
    structured_context = json.dumps(run_state.context_payload(), indent=2)
    return build_codex_prompt(
        f"""Closed-loop work iteration {iteration_state.number}.
Time remaining: about {iteration_state.seconds_remaining} seconds.

Primary task:
{user_prompt}

Your job this iteration:
1. Continue the work if changes are needed.
2. Inspect the current repo state before acting.
3. Keep momentum and avoid repeating completed work.
4. Return JSON only. Do not use markdown fences.

Return exactly this JSON shape:
{{
  "work_completed": "short string",
  "blockers": ["list of blockers, may be empty"],
  "next_action": "single next action",
  "validation_status": "not_run|passed|failed|blocked",
  "validation_command": "optional command string, may be empty"
}}""",
        extra_context=f"{iteration_state.repo_snapshot}\n\nStructured loop state:\n{structured_context}",
    )


def build_loop_final_prompt(user_prompt: str, repo_snapshot: str, progress_journal: str) -> str:
    return build_codex_prompt(
        f"""The timed closed-loop run has finished.

Original task:
{user_prompt}

Create the final report.

Return exactly these sections:
1. Work completed overall
2. Current repo state summary
3. Remaining blockers or risks
4. Recommended next steps""",
        extra_context=f"{repo_snapshot}\n\nFull progress journal:\n{progress_journal}",
    )


def summarize_iteration_for_discord(
    iteration_number: int,
    iteration_result: str,
    iteration_state: Optional[LoopIterationState] = None,
) -> str:
    if iteration_state:
        lines = [
            f"Iteration {iteration_number} complete.",
            f"Status: {iteration_state.status}",
            f"Work: {iteration_state.work_completed or 'None recorded.'}",
            f"Validation: {iteration_state.validation_status or 'not_run'}",
        ]
        if iteration_state.blockers:
            lines.append(f"Blocker: {'; '.join(iteration_state.blockers[:2])}")
        if iteration_state.next_action:
            lines.append(f"Next: {iteration_state.next_action}")
        return "\n".join(lines)

    first_lines = [line.strip() for line in iteration_result.splitlines() if line.strip()]
    preview = " ".join(first_lines[:4])
    if len(preview) > 300:
        preview = preview[:300].rstrip() + "..."
    return f"Iteration {iteration_number} complete.\n{preview or 'No summary returned.'}"


def run_codex_loop(
    user_prompt: str,
    duration_minutes: float,
    interval_seconds: int,
    progress_callback: Optional[Callable[[str], None]] = None,
) -> str:
    deadline = time.time() + duration_minutes * 60
    run_number = 1
    workdir = get_codex_workdir() or Path.cwd()
    run_dir = create_loop_run_dir(workdir)
    run_state = LoopRunState(
        task=user_prompt,
        duration_minutes=duration_minutes,
        interval_seconds=interval_seconds,
    )
    write_loop_metadata(
        run_dir,
        {
            "task": user_prompt,
            "duration_minutes": duration_minutes,
            "interval_seconds": interval_seconds,
            "started_at": run_state.started_at,
        },
    )
    write_loop_state(run_dir, run_state)

    while time.time() < deadline:
        seconds_remaining = max(0, int(deadline - time.time()))
        iteration_timeout = get_loop_iteration_timeout(seconds_remaining, interval_seconds)
        if iteration_timeout == 0:
            break
        repo_snapshot = get_repo_snapshot(workdir)
        write_loop_artifact(run_dir, f"iteration-{run_number:02d}-snapshot.txt", repo_snapshot)
        iteration_state = LoopIterationState(
            number=run_number,
            seconds_remaining=seconds_remaining,
            timeout_seconds=iteration_timeout,
            repo_snapshot=repo_snapshot,
            prompt="",
            status="running",
        )
        iteration_state.prompt = build_loop_iteration_prompt(user_prompt, run_state, iteration_state)
        run_state.iterations.append(iteration_state)
        write_loop_state(run_dir, run_state)
        iteration_result = run_codex_prompt(iteration_state.prompt, timeout_seconds=iteration_timeout)
        apply_iteration_result(iteration_state, iteration_result)
        iteration_state.completed_at = time.strftime("%Y-%m-%d %H:%M:%S")
        write_loop_artifact(run_dir, f"iteration-{run_number:02d}-result.txt", iteration_result)
        write_loop_state(run_dir, run_state)
        if progress_callback:
            progress_callback(format_loop_progress_panel(run_state, run_dir))
        run_number += 1

        if time.time() + interval_seconds >= deadline:
            break

        time.sleep(interval_seconds)

    final_snapshot = get_repo_snapshot(workdir)
    run_state.status = "finalizing"
    run_state.final_snapshot = final_snapshot
    write_loop_artifact(run_dir, "final-snapshot.txt", final_snapshot)
    write_loop_state(run_dir, run_state)
    final_report = run_codex_prompt(
        build_loop_final_prompt(user_prompt, final_snapshot, run_state.progress_journal()),
        timeout_seconds=FINAL_REPORT_TIMEOUT_SECONDS,
    )
    if not final_report or final_report.startswith("Codex timed out after"):
        final_report = build_fallback_final_report(run_state.progress_entries(), final_snapshot)
    run_state.final_report = final_report
    run_state.status = "completed"
    run_state.completed_at = time.strftime("%Y-%m-%d %H:%M:%S")
    write_loop_artifact(run_dir, "final-report.txt", final_report)
    write_loop_state(run_dir, run_state)
    return build_loop_summary(run_state, run_dir)


def run_workspace_cleanup() -> str:
    workdir = get_codex_workdir() or Path.cwd()
    cleanup_result = cleanup_workspace_artifacts(workdir)
    return (
        "Workspace cleanup completed.\n"
        f"Removed test workspaces: {cleanup_result['removed_test_workspaces']}\n"
        f"Failed test workspace removals: {cleanup_result['failed_test_workspaces']}\n"
        f"Pruned old loop runs: {cleanup_result['pruned_loop_runs']}\n"
        f"Pruned old usage snapshots: {cleanup_result['pruned_usage_snapshots']}"
    )


def get_plan_workdir() -> Path:
    return get_codex_workdir() or Path.cwd()


def run_plan_create(task: str) -> str:
    plan_state, plan_dir = create_stored_plan(get_plan_workdir(), task)
    return "\n".join(
        [
            "Created stored plan.",
            "",
            format_plan_detail(plan_state, plan_dir),
            "",
            format_plan_delivery_note(),
            "",
            f"Next: `!plan-run {plan_state.id}` when ready.",
        ]
    )


def run_plan_list() -> str:
    return format_plan_list(list_plan_states(get_plan_workdir()))


def run_plan_show(plan_id: str) -> str:
    plan_state, plan_dir = load_plan_by_id(get_plan_workdir(), plan_id)
    return "\n".join(
        [
            format_plan_detail(plan_state, plan_dir),
            "",
            f"Next: {build_plan_run_next_action(plan_state, PLAN_RUN_DEFAULT_MINUTES, PLAN_RUN_DEFAULT_INTERVAL_SECONDS, PLAN_RUN_MAX_ITERATIONS)}",
        ]
    )


def run_plan_step_update(plan_id: str, step_id: str, status: str) -> str:
    plan_state, plan_dir = update_stored_plan_step(get_plan_workdir(), plan_id, step_id, status)
    verb = "updated"
    if status == "done":
        verb = "completed"
    elif status == "todo":
        verb = "reopened"
    elif status == "cancelled":
        verb = "cancelled"
    lines = [f"Step {verb}: {step_id}", "", format_plan_detail(plan_state, plan_dir)]
    if status == "todo":
        lines.extend(["", f"Next: `{build_plan_run_command(plan_state.id)}` to resume work on this plan."])
    return "\n".join(lines)


def parse_plan_run_command(user_text: str) -> tuple[str, float, int, int]:
    parts = user_text.split()
    if not parts:
        raise ValueError("Use `!plan-run <plan-id> [minutes] [interval-seconds] [max-iterations]`.")

    plan_id = parts[0]
    minutes = float(parts[1]) if len(parts) > 1 else PLAN_RUN_DEFAULT_MINUTES
    interval_seconds = int(parts[2]) if len(parts) > 2 else PLAN_RUN_DEFAULT_INTERVAL_SECONDS
    max_iterations = int(parts[3]) if len(parts) > 3 else PLAN_RUN_MAX_ITERATIONS
    return plan_id, minutes, interval_seconds, max_iterations


def format_plan_run_launch_note(user_text: str) -> str:
    plan_id, minutes, interval_seconds, max_iterations = parse_plan_run_command(user_text)
    return "\n".join(
        [
            "Starting stored plan with Codex...",
            f"Budget: {format_plan_run_budget(minutes, interval_seconds, max_iterations)}",
            f"Plan command: `{build_plan_run_command(plan_id, minutes, interval_seconds, max_iterations)}`",
        ]
    )


def run_plan_run(
    user_text: str,
    progress_callback: Optional[Callable[[str], None]] = None,
) -> str:
    plan_id, minutes, interval_seconds, max_iterations = parse_plan_run_command(user_text)
    return run_plan_until_complete(
        plan_id,
        max_minutes=minutes,
        interval_seconds=interval_seconds,
        max_iterations=max_iterations,
        progress_callback=progress_callback,
    )


def run_plan_delegate(plan_id: str, step_id: str, instruction: str) -> str:
    if not instruction.strip():
        raise ValueError("A delegate instruction is required.")

    plan_state, plan_dir = load_plan_by_id(get_plan_workdir(), plan_id)
    step = next((item for item in plan_state.steps if item.id == step_id), None)
    if not step:
        raise ValueError(f"Step not found: {step_id}")

    existing = f"{step.notes}\n" if step.notes else ""
    step.notes = f"{existing}Delegated: {instruction.strip()}"
    if step.status == "todo":
        step.status = "running"
        plan_state.status = "running"
    write_plan_state(plan_dir, plan_state)
    return "\n".join([f"Delegated note added to {step_id}.", "", format_plan_detail(plan_state, plan_dir)])


def format_plan_board(plans: list[PlanState], limit: int = DISCORD_MESSAGE_LIMIT) -> str:
    if not plans:
        return "No stored plans yet."

    groups = ["todo", "running", "blocked", "done", "cancelled"]
    lines = ["Plan board"]
    for group in groups:
        matching = [plan for plan in plans if plan.status == group]
        if not matching:
            continue
        lines.extend(["", f"[{group}]"])
        for plan in matching:
            lines.append(
                f"- {plan.id} {render_progress_bar(plan.completed_steps(), plan.total_steps(), width=10)} "
                f"({plan.completed_steps()}/{plan.total_steps()}) {plan.title}"
            )

    if any(plan.status == "blocked" for plan in plans):
        lines.extend(
            [
                "",
                "Tip: timeout-only blocked plans can be retried with `!plan-run`; other blocked steps usually need `!plan-reopen` after the blocker is addressed.",
            ]
        )

    output = "\n".join(lines)
    if len(output) <= limit:
        return output
    return output[: limit - 3].rstrip() + "..."


def run_plan_board() -> str:
    return format_plan_board(list_plan_states(get_plan_workdir()))


def run_usage_report() -> str:
    return format_usage_report(load_usage_snapshots(get_plan_workdir()))


def load_project_instructions() -> str:
    if not os.path.exists(INSTRUCTIONS_FILE):
        return "No project instructions file found."

    with open(INSTRUCTIONS_FILE, "r", encoding="utf-8") as f:
        instructions = f.read()

    if os.path.exists(COMMAND_REFERENCE_FILE):
        with open(COMMAND_REFERENCE_FILE, "r", encoding="utf-8") as f:
            command_reference = f.read()
        instructions = "\n\n# Provided Bot Command Reference\n\n" + instructions + "\n\n" + command_reference

    return instructions


def ask_ollama(user_message: str) -> str:
    project_instructions = load_project_instructions()

    payload = {
        "model": OLLAMA_MODEL,
        "stream": False,
        "messages": [
            {
                "role": "system",
                "content": project_instructions,
            },
            {
                "role": "user",
                "content": user_message,
            },
        ],
    }

    response = requests.post(OLLAMA_URL, json=payload, timeout=120)
    response.raise_for_status()

    data = response.json()
    return data["message"]["content"]


intents = discord.Intents.default()
intents.message_content = True

async def send_text_response(channel, text: str) -> None:
    for chunk in split_for_discord(text):
        await channel.send(f"```text\n{chunk}\n```")


async def run_codex_loop_with_updates(channel, prompt: str, minutes: float, interval_seconds: int) -> str:
    loop = asyncio.get_running_loop()
    progress_queue: asyncio.Queue[Optional[str]] = asyncio.Queue()

    def progress_callback(message: str) -> None:
        loop.call_soon_threadsafe(progress_queue.put_nowait, message)

    async def relay_progress() -> None:
        while True:
            message = await progress_queue.get()
            if message is None:
                return
            await send_text_response(channel, message)

    relay_task = asyncio.create_task(relay_progress())

    try:
        result = await asyncio.to_thread(run_codex_loop, prompt, minutes, interval_seconds, progress_callback)
        return result
    finally:
        await progress_queue.put(None)
        await relay_task


async def run_plan_with_updates(channel, user_text: str) -> str:
    loop = asyncio.get_running_loop()
    progress_queue: asyncio.Queue[Optional[str]] = asyncio.Queue()

    def progress_callback(message: str) -> None:
        loop.call_soon_threadsafe(progress_queue.put_nowait, message)

    async def relay_progress() -> None:
        while True:
            message = await progress_queue.get()
            if message is None:
                return
            await send_text_response(channel, message)

    relay_task = asyncio.create_task(relay_progress())

    try:
        return await asyncio.to_thread(run_plan_run, user_text, progress_callback)
    finally:
        await progress_queue.put(None)
        await relay_task


def get_discord_object_id(value: object) -> str:
    object_id = getattr(value, "id", "")
    return str(object_id) if object_id else ""


async def maybe_create_plan_thread(channel, plan_state: PlanState) -> object:
    if not PLAN_CREATE_CHANNELS or not hasattr(channel, "create_thread"):
        return channel

    thread_name = build_plan_thread_name(plan_state)
    try:
        return await channel.create_thread(name=thread_name)
    except Exception:
        return channel


def find_status_channel(guild: object) -> Optional[object]:
    if not PLAN_STATUS_CHANNEL or not guild:
        return None

    channels = getattr(guild, "text_channels", []) or []
    for channel in channels:
        if str(getattr(channel, "id", "")) == PLAN_STATUS_CHANNEL or getattr(channel, "name", "") == PLAN_STATUS_CHANNEL:
            return channel
    return None


async def send_status_rollup(message, text: str) -> None:
    channel = find_status_channel(getattr(message, "guild", None))
    if channel:
        await send_text_response(channel, text)


def create_client() -> discord.Client:
    client = discord.Client(intents=intents)

    @client.event
    async def on_ready():
        print(f"Logged in as {client.user}")

    @client.event
    async def on_message(message):
        if message.author == client.user:
            return

        if message.channel.name not in ALLOWED_CHANNELS:
            return

        if message.content.startswith("!cleanup"):
            await message.channel.send("Cleaning workspace artifacts...")

            try:
                cleanup_output = await asyncio.to_thread(run_workspace_cleanup)
                await send_text_response(message.channel, cleanup_output)
            except Exception as e:
                await message.channel.send(f"Cleanup error: `{e}`")

            return

        if message.content.startswith("!usage"):
            try:
                usage_output = await asyncio.to_thread(run_usage_report)
                await send_text_response(message.channel, usage_output)
            except Exception as e:
                await message.channel.send(f"Usage error: `{e}`")

            return

        if message.content.startswith("!plan-create"):
            user_text = message.content.replace("!plan-create", "", 1).strip()

            if not user_text:
                await message.channel.send("Send a task after `!plan-create`.")
                return

            await message.channel.send("Creating a stored plan...")

            try:
                plan_state, plan_dir = await asyncio.to_thread(create_stored_plan, get_plan_workdir(), user_text)
                target_channel = await maybe_create_plan_thread(message.channel, plan_state)
                plan_state.discord_channel_id = get_discord_object_id(target_channel)
                if target_channel is not message.channel:
                    plan_state.discord_thread_id = get_discord_object_id(target_channel)
                write_plan_state(plan_dir, plan_state)
                created_thread = target_channel is not message.channel
                plan_output = "\n".join(
                    [
                        "Created stored plan.",
                        "",
                        format_plan_detail(plan_state, plan_dir),
                        "",
                        format_plan_delivery_note(created_thread=created_thread),
                        "",
                        f"Next: `!plan-run {plan_state.id}` when ready.",
                    ]
                )
                await send_text_response(target_channel, plan_output)
                if created_thread:
                    await message.channel.send(f"Created plan thread for `{plan_state.id}`.")
                await send_status_rollup(message, format_plan_list([plan_state]))
            except Exception as e:
                await message.channel.send(f"Plan create error: `{e}`")

            return

        if message.content.startswith("!plan-board") or message.content.startswith("!inbox"):
            try:
                plan_output = await asyncio.to_thread(run_plan_board)
                await send_text_response(message.channel, plan_output)
            except Exception as e:
                await message.channel.send(f"Plan board error: `{e}`")

            return

        if message.content.startswith("!plan-list"):
            try:
                plan_output = await asyncio.to_thread(run_plan_list)
                await send_text_response(message.channel, plan_output)
            except Exception as e:
                await message.channel.send(f"Plan list error: `{e}`")

            return

        if message.content.startswith("!plan-run"):
            user_text = message.content.replace("!plan-run", "", 1).strip()

            if not user_text:
                await message.channel.send(
                    "Use `!plan-run <plan-id> [minutes] [interval-seconds] [max-iterations]`."
                )
                return

            try:
                await send_text_response(message.channel, format_plan_run_launch_note(user_text))
            except ValueError:
                await message.channel.send(
                    "Use `!plan-run <plan-id> [minutes] [interval-seconds] [max-iterations]`."
                )
                return

            try:
                plan_output = await run_plan_with_updates(message.channel, user_text)
                await send_text_response(message.channel, plan_output)
                await send_status_rollup(message, plan_output)
            except Exception as e:
                await message.channel.send(f"Plan run error: `{e}`")

            return

        if message.content.startswith("!plan-show") or message.content.startswith("!plan-status"):
            command = "!plan-show" if message.content.startswith("!plan-show") else "!plan-status"
            user_text = message.content.replace(command, "", 1).strip()

            if not user_text:
                await message.channel.send(f"Send a plan ID after `{command}`.")
                return

            try:
                plan_output = await asyncio.to_thread(run_plan_show, user_text)
                await send_text_response(message.channel, plan_output)
            except Exception as e:
                await message.channel.send(f"Plan status error: `{e}`")

            return

        if message.content.startswith("!delegate"):
            user_text = message.content.replace("!delegate", "", 1).strip()
            parts = user_text.split(maxsplit=2)

            if len(parts) != 3:
                await message.channel.send("Use `!delegate <plan-id> <step-id> <instruction>`.")
                return

            try:
                plan_output = await asyncio.to_thread(run_plan_delegate, parts[0], parts[1], parts[2])
                await send_text_response(message.channel, plan_output)
            except Exception as e:
                await message.channel.send(f"Delegate error: `{e}`")

            return

        if message.content.startswith("!plan-complete") or message.content.startswith("!plan-reopen"):
            command = "!plan-complete" if message.content.startswith("!plan-complete") else "!plan-reopen"
            user_text = message.content.replace(command, "", 1).strip()
            parts = user_text.split(maxsplit=1)

            if len(parts) != 2:
                await message.channel.send(f"Use `{command} <plan-id> <step-id>`.")
                return

            status = "done" if command == "!plan-complete" else "todo"

            try:
                plan_output = await asyncio.to_thread(run_plan_step_update, parts[0], parts[1], status)
                await send_text_response(message.channel, plan_output)
            except Exception as e:
                await message.channel.send(f"Plan update error: `{e}`")

            return

        if message.content.startswith("!plan-cancel"):
            user_text = message.content.replace("!plan-cancel", "", 1).strip()

            if not user_text:
                await message.channel.send("Use `!plan-cancel <plan-id>`.")
                return

            try:
                plan_state, plan_dir = load_plan_by_id(get_plan_workdir(), user_text)
                plan_state.status = "cancelled"
                write_plan_state(plan_dir, plan_state)
                await send_text_response(message.channel, format_plan_detail(plan_state, plan_dir))
            except Exception as e:
                await message.channel.send(f"Plan cancel error: `{e}`")

            return

        if message.content.startswith("!plan"):
            user_text = message.content.replace("!plan", "", 1).strip()

            if not user_text:
                await message.channel.send("Send a task after `!plan`.")
                return

            await message.channel.send("Building a Codex plan...")

            try:
                plan_output = await asyncio.to_thread(run_codex_plan, user_text)
                await send_text_response(message.channel, plan_output)
            except Exception as e:
                await message.channel.send(f"Plan error: `{e}`")

            return

        if message.content.startswith("!codex-loop"):
            user_text = message.content.replace("!codex-loop", "", 1).strip()

            if not user_text:
                await message.channel.send("Use `!codex-loop <minutes> [interval-seconds] <task>`.")
                return

            try:
                minutes, interval_seconds, prompt = parse_loop_command(user_text)
            except ValueError as exc:
                await message.channel.send(str(exc))
                return

            await message.channel.send(
                f"Running Codex loop for {minutes} minute(s) with a {interval_seconds} second interval..."
            )

            try:
                codex_output = await run_codex_loop_with_updates(message.channel, prompt, minutes, interval_seconds)
                await send_text_response(message.channel, codex_output)
            except Exception as e:
                await message.channel.send(f"Codex loop error: `{e}`")

            return

        if message.content.startswith("!codex"):
            user_text = message.content.replace("!codex", "", 1).strip()

            if not user_text:
                await message.channel.send("Send a task after `!codex`.")
                return

            await message.channel.send("Running Codex CLI locally...")

            try:
                codex_output = await asyncio.to_thread(run_codex_task, user_text)
                await send_text_response(message.channel, codex_output)
            except Exception as e:
                await message.channel.send(f"Codex error: `{e}`")

            return

        is_mentioned = client.user in message.mentions
        starts_with_ask = message.content.startswith("!ask")

        user_text = message.content.replace(f"<@{client.user.id}>", "").replace("!ask", "").strip()

        if not is_mentioned and not starts_with_ask:
            return

        if not user_text:
            await message.channel.send("Send a question after `!ask`.")
            return

        await message.channel.typing()

        try:
            reply = await asyncio.to_thread(ask_ollama, user_text)
            for chunk in split_for_discord(reply):
                await message.channel.send(chunk)
        except Exception as e:
            await message.channel.send(f"Error talking to Ollama: `{e}`")

    return client


def main() -> None:
    if not DISCORD_TOKEN:
        raise ValueError("Missing DISCORD_TOKEN in .env file.")

    client = create_client()
    client.run(DISCORD_TOKEN)


if __name__ == "__main__":
    main()
