import asyncio
import json
import os
import re
import requests
import discord
import shlex
import subprocess
import shutil
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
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
PLAN_RUN_DEFAULT_MINUTES = float(os.getenv("PLAN_RUN_DEFAULT_MINUTES", "5"))
PLAN_RUN_DEFAULT_INTERVAL_SECONDS = int(os.getenv("PLAN_RUN_DEFAULT_INTERVAL_SECONDS", "60"))
PLAN_RUN_MAX_ITERATIONS = int(os.getenv("PLAN_RUN_MAX_ITERATIONS", "8"))
PLAN_RUN_DEFAULT_TIMEOUT_SECONDS = int(os.getenv("PLAN_RUN_DEFAULT_TIMEOUT_SECONDS", "300"))
PLAN_RUN_DEFAULT_RETRY_LIMIT = int(os.getenv("PLAN_RUN_DEFAULT_RETRY_LIMIT", "2"))
PLAN_RUN_DEFAULT_UNTIL_COMPLETE = os.getenv("PLAN_RUN_DEFAULT_UNTIL_COMPLETE", "true").lower() == "true"
PLAN_RUN_DEFAULT_CONTINUE_ON_TIMEOUT = os.getenv("PLAN_RUN_DEFAULT_CONTINUE_ON_TIMEOUT", "true").lower() == "true"
PLAN_RUN_DEFAULT_PAUSE_SECONDS = int(os.getenv("PLAN_RUN_DEFAULT_PAUSE_SECONDS", "1"))
BOT_HEARTBEAT_INTERVAL_SECONDS = int(os.getenv("BOT_HEARTBEAT_INTERVAL_SECONDS", "30"))
BOT_HEARTBEAT_STALE_SECONDS = int(os.getenv("BOT_HEARTBEAT_STALE_SECONDS", "90"))
SERVICE_HEALTH_TIMEOUT_SECONDS = int(os.getenv("SERVICE_HEALTH_TIMEOUT_SECONDS", "5"))
BOT_START_COMMAND = os.getenv("BOT_START_COMMAND", "").strip()
BOT_CONTROL_USER_IDS = os.getenv("BOT_CONTROL_USER_IDS", "")

INSTRUCTIONS_FILE = "project_instructions.md"
AGENTS_FILE = "AGENTS.md"
CODE_REVIEW_FILE = "docs/codex/code_review.md"
PLAN_TEMPLATE_FILE = "docs/codex/plan-template.md"
DISCORD_MESSAGE_LIMIT = 1900
TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M:%S"
TOP_LEVEL_ENTRIES_LIMIT = 12
LOOP_STATE_DIRNAME = ".codex-loop"
PLAN_STATE_DIRNAME = ".codex-plans"
USAGE_STATE_DIRNAME = ".codex-usage"
TEST_WORKSPACE_DIRNAME = ".test-workspaces"
BOT_RUNTIME_DIRNAME = ".bot-runtime"
BOT_RUNTIME_STATUS_FILE = "status.json"
LOOP_CONTEXT_ITERATION_LIMIT = 3
MIN_LOOP_ITERATION_TIMEOUT_SECONDS = 20
MIN_FINALIZATION_SECONDS = 10
LOOP_RUN_RETENTION = 8
USAGE_SNAPSHOT_RETENTION = 50
PROGRESS_BAR_WIDTH = 20
WORKSPACE_CLEANUP_GLOB_PATTERNS = (
    "test-workdir*",
)
WORKSPACE_CLEANUP_CHILD_DIRS = (
    TEST_WORKSPACE_DIRNAME,
)
DEFAULT_PLAN_STEP_TITLES = [
    "Inspect current implementation",
    "Implement scoped changes",
    "Add or update tests",
    "Run verification",
    "Review diff and summarize",
]
PLAN_ID_PREFIX = "P"
PLAN_ID_WIDTH = 3
PLAN_DIR_SLUG_LENGTH = 24
CODEX_PROGRESS_PREFIX = "PROGRESS:"
DEFAULT_CODEX_RUN_STEPS = [
    "Parsing task",
    "Planning approach",
    "Executing commands",
    "Applying code changes",
    "Running tests",
]


def current_timestamp() -> str:
    return time.strftime(TIMESTAMP_FORMAT)


def refresh_codex_run_elapsed_time(state: "CodexExecutionState") -> None:
    if state._started_at_epoch is None:
        state.elapsed_time = 0.0
        return
    state.elapsed_time = max(0.0, time.time() - state._started_at_epoch)


def get_current_codex_run_snapshot() -> "CodexExecutionState":
    with current_codex_run_lock:
        refresh_codex_run_elapsed_time(current_codex_run)
        return current_codex_run.snapshot()


def reset_current_codex_run() -> None:
    with current_codex_run_lock:
        current_codex_run.task_description = ""
        current_codex_run.status = "idle"
        current_codex_run.start_time = None
        current_codex_run.elapsed_time = 0.0
        current_codex_run.current_step_number = 0
        current_codex_run.total_steps = 0
        current_codex_run.current_step_description = ""
        current_codex_run.completed_steps = []
        current_codex_run._started_at_epoch = None


def start_current_codex_run(task_description: str, total_steps: int) -> "CodexExecutionState":
    with current_codex_run_lock:
        current_codex_run.task_description = task_description.strip()
        current_codex_run.status = "running"
        current_codex_run.start_time = current_timestamp()
        current_codex_run.elapsed_time = 0.0
        current_codex_run.current_step_number = 0
        current_codex_run.total_steps = total_steps
        current_codex_run.current_step_description = ""
        current_codex_run.completed_steps = []
        current_codex_run._started_at_epoch = time.time()
        return current_codex_run.snapshot()


def format_codex_step_update(step_number: int, description: str) -> str:
    return f"⚙️ Step {step_number}: {description}"


def resolve_codex_step_number(description: str, current_step_number: int = 0) -> int:
    normalized = description.strip().lower()
    if not normalized:
        return max(1, current_step_number or 1)
    if "parsing" in normalized:
        return 1
    if "planning" in normalized or normalized.startswith("plan"):
        return 2
    if "execut" in normalized or "inspect" in normalized:
        return 3
    if "apply" in normalized or "change" in normalized or "patch" in normalized or "edit" in normalized:
        return 4
    if "test" in normalized or "verif" in normalized or "validation" in normalized:
        return 5
    if current_step_number >= len(DEFAULT_CODEX_RUN_STEPS):
        return len(DEFAULT_CODEX_RUN_STEPS)
    return current_step_number + 1 if current_step_number > 0 else 1


def update_current_codex_run_step(
    description: str,
    progress_callback: Optional[Callable[[str], None]] = None,
    step_number: Optional[int] = None,
    total_steps: Optional[int] = None,
) -> "CodexExecutionState":
    description = description.strip()
    should_notify = False
    message = ""

    with current_codex_run_lock:
        refresh_codex_run_elapsed_time(current_codex_run)
        target_total = total_steps or current_codex_run.total_steps or len(DEFAULT_CODEX_RUN_STEPS)
        target_step = step_number or resolve_codex_step_number(description, current_codex_run.current_step_number)
        target_step = max(1, min(target_total, target_step))

        if (
            current_codex_run.current_step_number == target_step
            and current_codex_run.current_step_description == description
        ):
            return current_codex_run.snapshot()

        previous_description = current_codex_run.current_step_description.strip()
        previous_step_number = current_codex_run.current_step_number
        if previous_step_number and previous_description and target_step > previous_step_number:
            if not current_codex_run.completed_steps or current_codex_run.completed_steps[-1] != previous_description:
                current_codex_run.completed_steps.append(previous_description)

        current_codex_run.status = "running"
        current_codex_run.current_step_number = target_step
        current_codex_run.total_steps = target_total
        current_codex_run.current_step_description = description
        should_notify = True
        message = format_codex_step_update(target_step, description)
        snapshot = current_codex_run.snapshot()

    if should_notify and progress_callback:
        progress_callback(message)
    return snapshot


def finish_current_codex_run(status: str) -> "CodexExecutionState":
    final_status = "success" if status == "success" else "failed"
    with current_codex_run_lock:
        refresh_codex_run_elapsed_time(current_codex_run)
        current_description = current_codex_run.current_step_description.strip()
        if current_description and (
            not current_codex_run.completed_steps or current_codex_run.completed_steps[-1] != current_description
        ):
            current_codex_run.completed_steps.append(current_description)
        current_codex_run.status = final_status
        return current_codex_run.snapshot()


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
class CodexExecutionState:
    task_description: str = ""
    status: str = "idle"
    start_time: Optional[str] = None
    elapsed_time: float = 0.0
    current_step_number: int = 0
    total_steps: int = 0
    current_step_description: str = ""
    completed_steps: list[str] = field(default_factory=list)
    _started_at_epoch: Optional[float] = field(default=None, repr=False, compare=False)

    def snapshot(self) -> "CodexExecutionState":
        return CodexExecutionState(
            task_description=self.task_description,
            status=self.status,
            start_time=self.start_time,
            elapsed_time=self.elapsed_time,
            current_step_number=self.current_step_number,
            total_steps=self.total_steps,
            current_step_description=self.current_step_description,
            completed_steps=list(self.completed_steps),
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
    retry_count: int = 0
    timeout_count: int = 0
    last_result: str = ""
    last_error: str = ""
    run_artifact_dir: str = ""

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
            retry_count=int(data.get("retry_count", 0)),
            timeout_count=int(data.get("timeout_count", 0)),
            last_result=data.get("last_result", ""),
            last_error=data.get("last_error", ""),
            run_artifact_dir=data.get("run_artifact_dir", ""),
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
    legacy_ids: list[str] = field(default_factory=list)
    current_step_id: str = ""
    progress_percent: int = 0
    last_codex_result: str = ""
    last_error: str = ""
    last_run_artifact_dir: str = ""
    last_run_id: str = ""
    last_iteration_count: int = 0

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
            legacy_ids=[str(item) for item in data.get("legacy_ids", [])],
            current_step_id=data.get("current_step_id", ""),
            progress_percent=int(data.get("progress_percent", 0)),
            last_codex_result=data.get("last_codex_result", ""),
            last_error=data.get("last_error", ""),
            last_run_artifact_dir=data.get("last_run_artifact_dir", ""),
            last_run_id=data.get("last_run_id", ""),
            last_iteration_count=int(data.get("last_iteration_count", 0)),
        )


@dataclass
class PlanRunOptions:
    plan_id: str
    timeout_seconds: int = PLAN_RUN_DEFAULT_TIMEOUT_SECONDS
    max_iterations: int = PLAN_RUN_MAX_ITERATIONS
    until_complete: bool = PLAN_RUN_DEFAULT_UNTIL_COMPLETE
    continue_on_timeout: bool = PLAN_RUN_DEFAULT_CONTINUE_ON_TIMEOUT
    retry_limit: int = PLAN_RUN_DEFAULT_RETRY_LIMIT
    pause_seconds: int = PLAN_RUN_DEFAULT_PAUSE_SECONDS
    max_minutes: Optional[float] = None

    def mode_label(self) -> str:
        return "until-complete" if self.until_complete else "single-step"


@dataclass(frozen=True)
class CommandHelpEntry:
    name: str
    description: str
    required_args: list[str] = field(default_factory=list)
    optional_flags: list[str] = field(default_factory=list)
    examples: list[str] = field(default_factory=list)
    common_failures: list[str] = field(default_factory=list)
    related_commands: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)
    group: str = "general"


@dataclass(frozen=True)
class CommandHelpGroup:
    key: str
    title: str
    description: str
    commands: list[str] = field(default_factory=list)


@dataclass
class BotRuntimeState:
    pid: int = field(default_factory=os.getpid)
    started_at: str = field(default_factory=current_timestamp)
    last_heartbeat_at: str = field(default_factory=current_timestamp)
    discord_ready: bool = False
    discord_latency_ms: Optional[int] = None
    last_disconnect_at: Optional[str] = None
    last_health_status: str = "unknown"
    last_health_summary: str = ""

    @classmethod
    def from_dict(cls, data: dict) -> "BotRuntimeState":
        latency = data.get("discord_latency_ms")
        normalized_latency = int(latency) if isinstance(latency, (int, float)) else None
        return cls(
            pid=int(data.get("pid", os.getpid())),
            started_at=data.get("started_at") or current_timestamp(),
            last_heartbeat_at=data.get("last_heartbeat_at") or current_timestamp(),
            discord_ready=bool(data.get("discord_ready", False)),
            discord_latency_ms=normalized_latency,
            last_disconnect_at=data.get("last_disconnect_at"),
            last_health_status=data.get("last_health_status", "unknown"),
            last_health_summary=data.get("last_health_summary", ""),
        )


current_codex_run = CodexExecutionState()
current_codex_run_lock = threading.Lock()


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


def get_bot_runtime_workdir() -> Path:
    return Path(__file__).resolve().parent


def ensure_bot_runtime_dir(workdir: Path) -> Path:
    runtime_dir = workdir / BOT_RUNTIME_DIRNAME
    runtime_dir.mkdir(exist_ok=True)
    return runtime_dir


def get_bot_runtime_status_path(workdir: Path) -> Path:
    return ensure_bot_runtime_dir(workdir) / BOT_RUNTIME_STATUS_FILE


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


def describe_workspace_cleanup_targets() -> list[str]:
    descriptions = [f"**/{pattern}" for pattern in WORKSPACE_CLEANUP_GLOB_PATTERNS]
    descriptions.extend(f"{dirname}/*" for dirname in WORKSPACE_CLEANUP_CHILD_DIRS)
    return descriptions


def iter_workspace_cleanup_targets(workdir: Path) -> list[Path]:
    targets: list[Path] = []
    seen: set[Path] = set()

    for pattern in WORKSPACE_CLEANUP_GLOB_PATTERNS:
        for path in workdir.rglob(pattern):
            if not path.is_dir():
                continue
            resolved = path.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            targets.append(path)

    for dirname in WORKSPACE_CLEANUP_CHILD_DIRS:
        root = workdir / dirname
        if not root.exists():
            continue
        for child in root.iterdir():
            if not child.is_dir():
                continue
            resolved = child.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            targets.append(child)

    return sorted(targets, key=lambda path: (len(path.parts), str(path).lower()), reverse=True)


def cleanup_workspace_artifacts(workdir: Path) -> dict[str, int]:
    removed_test_workspaces = 0
    removed_loop_runs = prune_loop_runs(workdir)
    removed_usage_snapshots = prune_usage_snapshots(workdir)
    failed_test_workspaces = 0

    for target_dir in iter_workspace_cleanup_targets(workdir):
        try:
            if remove_directory(target_dir):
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


def slugify_plan_title(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    return slug[:PLAN_DIR_SLUG_LENGTH] or "plan"


def format_short_plan_id(number: int) -> str:
    return f"{PLAN_ID_PREFIX}{number:0{PLAN_ID_WIDTH}d}"


def parse_short_plan_id(value: str) -> Optional[int]:
    match = re.fullmatch(rf"{PLAN_ID_PREFIX}(?P<number>\d{{{PLAN_ID_WIDTH},}})", value.strip(), re.IGNORECASE)
    if not match:
        return None
    return int(match.group("number"))


def build_plan_dir_name(plan_id: str, title: str) -> str:
    slug = slugify_plan_title(title)
    if not slug or slug == "plan":
        return plan_id
    return f"{plan_id}-{slug}"


def dedupe_plan_ids(values: list[str]) -> list[str]:
    seen: set[str] = set()
    deduped: list[str] = []
    for value in values:
        candidate = value.strip()
        if not candidate or candidate in seen:
            continue
        seen.add(candidate)
        deduped.append(candidate)
    return deduped


def get_plan_reference_ids(plan_state: "PlanState", plan_dir: Optional[Path] = None) -> list[str]:
    references = [plan_state.id, *plan_state.legacy_ids]
    if plan_dir is not None:
        references.append(plan_dir.name)
    return dedupe_plan_ids(references)


def update_plan_identity(
    plan_state: "PlanState",
    plan_dir: Path,
    short_id: str,
    existing_aliases: Optional[list[str]] = None,
) -> bool:
    aliases = list(existing_aliases or plan_state.legacy_ids)
    if plan_state.id and plan_state.id != short_id:
        aliases.insert(0, plan_state.id)
    if plan_dir.name != short_id:
        aliases.append(plan_dir.name)
    normalized_aliases = dedupe_plan_ids(aliases)
    changed = plan_state.id != short_id or plan_state.legacy_ids != normalized_aliases
    plan_state.id = short_id
    plan_state.legacy_ids = normalized_aliases
    return changed


def write_plan_state(plan_dir: Path, plan_state: "PlanState", touch_updated_at: bool = True) -> None:
    if touch_updated_at:
        plan_state.updated_at = time.strftime("%Y-%m-%d %H:%M:%S")
    (plan_dir / "plan.json").write_text(json.dumps(asdict(plan_state), indent=2), encoding="utf-8")
    (plan_dir / "plan.md").write_text(render_plan_markdown(plan_state), encoding="utf-8")


def summarize_plan_result(text: str, limit: int = 300) -> str:
    compact = " ".join(line.strip() for line in text.splitlines() if line.strip())
    if len(compact) <= limit:
        return compact
    return compact[: limit - 3].rstrip() + "..."


def summarize_display_list(values: list[str], limit: int = 3) -> str:
    if not values:
        return "None"
    trimmed = values[:limit]
    suffix = f" (+{len(values) - limit} more)" if len(values) > limit else ""
    return ", ".join(trimmed) + suffix


def normalize_command_name(value: str) -> str:
    cleaned = value.strip().strip("`").lower()
    while cleaned.startswith("!"):
        cleaned = cleaned[1:]
    return cleaned


def format_help_list(items: list[str]) -> str:
    return "\n".join(f"- {item}" for item in items) if items else "- None"


def build_command_help_groups() -> dict[str, CommandHelpGroup]:
    return {
        "help": CommandHelpGroup(
            key="help",
            title="Help and Q&A",
            description="Discover commands and answer command questions locally before falling back to Ollama.",
            commands=["help", "command-help", "ask"],
        ),
        "planning": CommandHelpGroup(
            key="planning",
            title="Planning and tracked work",
            description="Create, inspect, run, and manage stored Codex plans.",
            commands=[
                "plan",
                "plan-create",
                "plan-list",
                "plan-show",
                "plan-status",
                "plan-run",
                "plan-board",
                "delegate",
                "plan-complete",
                "plan-reopen",
                "plan-cancel",
            ],
        ),
        "codex": CommandHelpGroup(
            key="codex",
            title="Codex execution",
            description="Run Codex once, run it in a timed loop, or inspect live Codex status.",
            commands=["codex", "codex-status", "codex-loop"],
        ),
        "operations": CommandHelpGroup(
            key="operations",
            title="Operations and diagnostics",
            description="Check health, inspect usage, clean workspaces, and manage bot startup helpers.",
            commands=["health", "status", "usage", "cleanup", "bot-start"],
        ),
    }


def build_command_help_registry() -> dict[str, CommandHelpEntry]:
    return {
        "help": CommandHelpEntry(
            name="help",
            description="Show command groups or detailed help for a specific command.",
            required_args=[],
            optional_flags=["<command-name>: show help for one command, for example `plan-run` or `!plan-run`."],
            examples=["!help", "!help plan-run", "!help !codex"],
            common_failures=["Unknown command topic: use `!help` first to see the available command groups."],
            related_commands=["!command-help", "!ask"],
            aliases=[],
            group="help",
        ),
        "command-help": CommandHelpEntry(
            name="command-help",
            description="Alias for `!help` when you want detailed command usage.",
            required_args=[],
            optional_flags=["<command-name>: show help for one command."],
            examples=["!command-help plan-run", "!command-help codex"],
            common_failures=["Unknown command topic: use `!help` first to see the available command groups."],
            related_commands=["!help", "!ask"],
            aliases=[],
            group="help",
        ),
        "ask": CommandHelpEntry(
            name="ask",
            description="Ask the local Ollama assistant a project question. Command questions are answered from the local registry first.",
            required_args=["<question>"],
            optional_flags=[],
            examples=[
                "!ask where is the plan state stored?",
                "!ask what are the arguments used in !plan-run",
            ],
            common_failures=[
                "Empty question: send text after `!ask`.",
                "Missing context for non-command questions: the project prompt limits answers to provided context.",
            ],
            related_commands=["!help", "!command-help", "!codex"],
            aliases=[],
            group="help",
        ),
        "plan": CommandHelpEntry(
            name="plan",
            description="Ask Codex to draft an implementation plan without editing files.",
            required_args=["<task>"],
            optional_flags=[],
            examples=["!plan add plan aliases for old IDs", "!plan investigate why plan runs time out"],
            common_failures=[
                "Empty task: send a task after `!plan`.",
                "Codex configuration issues: check `!health` if Codex is unavailable.",
            ],
            related_commands=["!plan-create", "!plan-run", "!codex"],
            aliases=[],
            group="planning",
        ),
        "plan-create": CommandHelpEntry(
            name="plan-create",
            description="Create a stored tracked plan under `.codex-plans/` with default steps and metadata.",
            required_args=["<task>"],
            optional_flags=[],
            examples=[
                "!plan-create improve the stored plan naming system",
                "!plan-create add a robust help command registry",
            ],
            common_failures=[
                "Empty task: send a task after `!plan-create`.",
                "Plan workspace issues: verify `CODEX_WORKDIR` and filesystem access with `!health`.",
            ],
            related_commands=["!plan-list", "!plan-show", "!plan-run"],
            aliases=[],
            group="planning",
        ),
        "plan-list": CommandHelpEntry(
            name="plan-list",
            description="List stored tracked plans with short IDs, status, progress, and titles.",
            required_args=[],
            optional_flags=[],
            examples=["!plan-list"],
            common_failures=["No plans yet: create one first with `!plan-create <task>`."],
            related_commands=["!plan-show", "!plan-board", "!plan-create"],
            aliases=[],
            group="planning",
        ),
        "plan-show": CommandHelpEntry(
            name="plan-show",
            description="Show the detailed state for one stored plan, including progress, notes, and artifact path.",
            required_args=["<plan-id>"],
            optional_flags=[],
            examples=["!plan-show P001", "!plan-show plan-20260429-201759-add-a-help-function-feature-that-can-be-"],
            common_failures=[
                "Missing plan ID: send a plan ID after `!plan-show`.",
                "Plan not found or ambiguous: use `!plan-list` to confirm the short ID.",
            ],
            related_commands=["!plan-status", "!plan-list", "!plan-run"],
            aliases=[],
            group="planning",
        ),
        "plan-status": CommandHelpEntry(
            name="plan-status",
            description="Alias for `!plan-show` when you want the current tracked status for one plan.",
            required_args=["<plan-id>"],
            optional_flags=[],
            examples=["!plan-status P001"],
            common_failures=[
                "Missing plan ID: send a plan ID after `!plan-status`.",
                "Plan not found or ambiguous: use `!plan-list` to confirm the short ID.",
            ],
            related_commands=["!plan-show", "!plan-run", "!plan-board"],
            aliases=[],
            group="planning",
        ),
        "plan-run": CommandHelpEntry(
            name="plan-run",
            description="Run one stored plan step or continue through multiple steps with Codex, retries, and saved artifacts.",
            required_args=["<plan-id>"],
            optional_flags=[
                f"--timeout <seconds>: per-step Codex timeout. Default `{PLAN_RUN_DEFAULT_TIMEOUT_SECONDS}`.",
                f"--max-iterations <number>: stop after this many Codex calls. Default `{PLAN_RUN_MAX_ITERATIONS}`.",
                "--until-complete: keep going until the plan finishes, blocks, cancels, or hits limits.",
                "--single-step: stop after the current successful step or checkpoint.",
                "--continue-on-timeout: retry timed out steps until the retry limit is reached.",
                "--stop-on-timeout: stop after the first timeout instead of retrying.",
                f"--retry-limit <number>: allowed timeout retries before blocking. Default `{PLAN_RUN_DEFAULT_RETRY_LIMIT}`.",
                f"--pause <seconds>: pause between Codex calls. Default `{PLAN_RUN_DEFAULT_PAUSE_SECONDS}`.",
                "--minutes <number>: optional total run window in minutes.",
                "--resume: shorthand for resuming a tracked run with until-complete timeout retries.",
            ],
            examples=[
                "!plan-run P001 --until-complete --timeout 300 --max-iterations 10",
                "!plan-run P001 --single-step --timeout 120",
                "!plan-run P001 --resume",
            ],
            common_failures=[
                "Missing plan ID: send a plan ID after `!plan-run`.",
                "Unknown option: check the optional flags listed here.",
                "Plan not found or ambiguous: use `!plan-list` to confirm the short ID.",
                "Codex timeouts or failures: inspect the run artifacts path in the final summary and rerun with `--resume` or a higher `--timeout`.",
            ],
            related_commands=["!plan-show", "!plan-status", "!plan-create", "!delegate", "!codex-status"],
            aliases=[],
            group="planning",
        ),
        "plan-board": CommandHelpEntry(
            name="plan-board",
            description="Show the stored plan board grouped by plan status.",
            required_args=[],
            optional_flags=[],
            examples=["!plan-board", "!inbox"],
            common_failures=["No plans yet: create one first with `!plan-create <task>`."],
            related_commands=["!plan-list", "!plan-show", "!plan-run"],
            aliases=["inbox"],
            group="planning",
        ),
        "delegate": CommandHelpEntry(
            name="delegate",
            description="Add a delegated instruction to one stored plan step and mark the step running if it was still todo.",
            required_args=["<plan-id>", "<step-id>", "<instruction>"],
            optional_flags=[],
            examples=["!delegate P001 step-02 Focus on adding tests first"],
            common_failures=[
                "Wrong argument count: use `!delegate <plan-id> <step-id> <instruction>`.",
                "Step not found: inspect the plan with `!plan-show <plan-id>` first.",
            ],
            related_commands=["!plan-show", "!plan-run", "!plan-complete"],
            aliases=[],
            group="planning",
        ),
        "plan-complete": CommandHelpEntry(
            name="plan-complete",
            description="Mark one stored plan step done without running Codex.",
            required_args=["<plan-id>", "<step-id>"],
            optional_flags=[],
            examples=["!plan-complete P001 step-03"],
            common_failures=[
                "Wrong argument count: use `!plan-complete <plan-id> <step-id>`.",
                "Step not found: inspect the plan with `!plan-show <plan-id>` first.",
            ],
            related_commands=["!plan-reopen", "!plan-show", "!delegate"],
            aliases=[],
            group="planning",
        ),
        "plan-reopen": CommandHelpEntry(
            name="plan-reopen",
            description="Reopen one stored plan step by setting it back to todo.",
            required_args=["<plan-id>", "<step-id>"],
            optional_flags=[],
            examples=["!plan-reopen P001 step-03"],
            common_failures=[
                "Wrong argument count: use `!plan-reopen <plan-id> <step-id>`.",
                "Step not found: inspect the plan with `!plan-show <plan-id>` first.",
            ],
            related_commands=["!plan-complete", "!plan-show", "!plan-run"],
            aliases=[],
            group="planning",
        ),
        "plan-cancel": CommandHelpEntry(
            name="plan-cancel",
            description="Cancel a stored plan so future runs stop cleanly.",
            required_args=["<plan-id>"],
            optional_flags=[],
            examples=["!plan-cancel P001"],
            common_failures=[
                "Missing plan ID: use `!plan-cancel <plan-id>`.",
                "Plan not found or ambiguous: use `!plan-list` to confirm the short ID.",
            ],
            related_commands=["!plan-status", "!plan-run", "!plan-show"],
            aliases=[],
            group="planning",
        ),
        "usage": CommandHelpEntry(
            name="usage",
            description="Show saved local Codex usage snapshots and estimated token counts.",
            required_args=[],
            optional_flags=[],
            examples=["!usage"],
            common_failures=["No local snapshots yet: run `!codex`, `!codex-loop`, or `!plan-run` first."],
            related_commands=["!codex", "!codex-loop", "!plan-run"],
            aliases=[],
            group="operations",
        ),
        "cleanup": CommandHelpEntry(
            name="cleanup",
            description="Remove transient workspace artifacts such as test workspaces and retained Codex artifacts.",
            required_args=[],
            optional_flags=[],
            examples=["!cleanup"],
            common_failures=["Filesystem cleanup errors: inspect the reported target path and permissions."],
            related_commands=["!usage", "!health"],
            aliases=[],
            group="operations",
        ),
        "health": CommandHelpEntry(
            name="health",
            description="Check Discord bot health, Ollama availability, Codex readiness, and runtime status.",
            required_args=[],
            optional_flags=[],
            examples=["!health", "!status"],
            common_failures=["Service configuration problems: inspect the returned health summary for the failing dependency."],
            related_commands=["!status", "!codex-status", "!usage"],
            aliases=["status"],
            group="operations",
        ),
        "bot-start": CommandHelpEntry(
            name="bot-start",
            description="Trigger the guarded remote start helper for the managed bot process.",
            required_args=[],
            optional_flags=[],
            examples=["!bot-start"],
            common_failures=[
                "Remote start not configured: set `BOT_START_COMMAND` and `BOT_CONTROL_USER_IDS`.",
                "Unauthorized user: only configured control user IDs may run this command.",
            ],
            related_commands=["!health", "!status"],
            aliases=[],
            group="operations",
        ),
        "codex": CommandHelpEntry(
            name="codex",
            description="Run Codex once against the configured workspace for an implementation task.",
            required_args=["<task>"],
            optional_flags=[],
            examples=["!codex add tests for plan retry handling"],
            common_failures=[
                "Empty task: send a task after `!codex`.",
                "Codex configuration issues: check `!health` if Codex is unavailable.",
            ],
            related_commands=["!codex-status", "!codex-loop", "!plan"],
            aliases=[],
            group="codex",
        ),
        "codex-status": CommandHelpEntry(
            name="codex-status",
            description="Show the live in-memory Codex execution status for the current single-run task.",
            required_args=[],
            optional_flags=[],
            examples=["!codex-status"],
            common_failures=["Codex is idle: start a Codex task first with `!codex`."],
            related_commands=["!codex", "!codex-loop", "!plan-run"],
            aliases=[],
            group="codex",
        ),
        "codex-loop": CommandHelpEntry(
            name="codex-loop",
            description="Run Codex in a timed loop with repeated iterations and a synthesized final report.",
            required_args=["<minutes>", "[interval-seconds]", "<task>"],
            optional_flags=[],
            examples=[
                "!codex-loop 5 inspect the current bot command flow",
                "!codex-loop 10 60 improve flaky plan-run tests",
            ],
            common_failures=[
                "Bad arguments: use `!codex-loop <minutes> [interval-seconds] <task>`.",
                "Loop budget too small: raise the minutes or interval if Codex times out before useful work is recorded.",
            ],
            related_commands=["!codex", "!codex-status", "!plan-run"],
            aliases=[],
            group="codex",
        ),
    }


def resolve_command_help_entry(topic: str) -> Optional[CommandHelpEntry]:
    registry = build_command_help_registry()
    normalized = normalize_command_name(topic)
    for entry in registry.values():
        names = [entry.name, *entry.aliases]
        if normalized in (normalize_command_name(item) for item in names):
            return entry
    return None


def format_command_help(entry: CommandHelpEntry) -> str:
    lines = [
        f"Command: !{entry.name}",
        f"What it does: {entry.description}",
        "Required arguments:",
        format_help_list(entry.required_args or ["None"]),
        "Optional flags:",
        format_help_list(entry.optional_flags or ["None"]),
        "Examples:",
        format_help_list(entry.examples or ["None"]),
        "Common failure modes:",
        format_help_list(entry.common_failures or ["None"]),
        "Related commands:",
        format_help_list(entry.related_commands or ["None"]),
    ]
    if entry.aliases:
        lines.extend(["Aliases:", format_help_list([f"!{alias}" for alias in entry.aliases])])
    return "\n".join(lines)


def format_command_group_help(group: CommandHelpGroup) -> str:
    registry = build_command_help_registry()
    lines = [
        f"Command group: {group.title}",
        group.description,
        "Commands:",
    ]
    for command_name in group.commands:
        entry = registry[command_name]
        aliases = f" (aliases: {', '.join('!' + alias for alias in entry.aliases)})" if entry.aliases else ""
        lines.append(f"- !{entry.name}: {entry.description}{aliases}")
    lines.extend(
        [
            "Examples:",
            "- !help",
            f"- !help {group.commands[0]}",
        ]
    )
    return "\n".join(lines)


def format_help_overview() -> str:
    groups = build_command_help_groups()
    lines = ["Available command groups"]
    for group in groups.values():
        commands = ", ".join(f"!{command_name}" for command_name in group.commands)
        lines.append(f"- {group.title}: {group.description}")
        lines.append(f"  Commands: {commands}")
    lines.extend(
        [
            "",
            "Try:",
            "- !help plan-run",
            "- !help codex",
            "- !command-help delegate",
        ]
    )
    return "\n".join(lines)


def run_help_command(topic: str = "") -> str:
    normalized = normalize_command_name(topic)
    if not normalized:
        return format_help_overview()

    entry = resolve_command_help_entry(normalized)
    if entry:
        return format_command_help(entry)

    groups = build_command_help_groups()
    if normalized in groups:
        return format_command_group_help(groups[normalized])

    raise ValueError(f"Unknown help topic: {topic}")


def extract_command_mentions(text: str) -> list[str]:
    mentions = re.findall(r"!(?:[a-z0-9]+(?:-[a-z0-9]+)*)", text.lower())
    normalized: list[str] = []
    seen: set[str] = set()
    for mention in mentions:
        name = normalize_command_name(mention)
        if not name or name in seen:
            continue
        seen.add(name)
        normalized.append(name)
    return normalized


def infer_help_topic_from_question(question: str) -> Optional[str]:
    lowered = question.lower()
    keyword_map = [
        ("plan-run", ["plan-run", "timeout", "resume", "max iterations", "until complete", "retry limit"]),
        ("plan-create", ["plan-create", "create plan", "stored plan"]),
        ("plan-list", ["plan-list", "list plans"]),
        ("plan-show", ["plan-show", "show plan"]),
        ("plan-status", ["plan-status", "plan status"]),
        ("plan-board", ["plan-board", "inbox", "plan board"]),
        ("delegate", ["delegate"]),
        ("usage", ["usage", "token counts"]),
        ("codex-loop", ["codex-loop", "loop"]),
        ("codex-status", ["codex-status"]),
        ("codex", ["codex command", "codex commands", "!codex", "codex cli"]),
    ]
    for topic, keywords in keyword_map:
        if any(keyword in lowered for keyword in keywords):
            return topic
    return None


def maybe_answer_command_question(question: str) -> Optional[str]:
    lowered = question.lower()
    registry = build_command_help_registry()
    help_keywords = ("command", "commands", "argument", "arguments", "flag", "flags", "option", "options", "help")
    command_mentions = [name for name in extract_command_mentions(question) if name in registry]

    if "available commands" in lowered or "what commands" in lowered or "command groups" in lowered:
        return format_help_overview()

    if command_mentions:
        entry = registry[command_mentions[0]]
        if "commands" in lowered and len(command_mentions) == 1:
            groups = build_command_help_groups()
            if entry.group in groups:
                return format_command_group_help(groups[entry.group])
        return format_command_help(entry)

    inferred = infer_help_topic_from_question(question)
    if inferred:
        return format_command_help(registry[inferred])

    if any(keyword in lowered for keyword in help_keywords):
        return format_help_overview()

    return None


def refresh_plan_runtime_metadata(plan_state: "PlanState", active_step: Optional["PlanStep"] = None) -> None:
    total_steps = plan_state.total_steps()
    completed_steps = plan_state.completed_steps()
    plan_state.progress_percent = int(round((completed_steps / total_steps) * 100)) if total_steps else 0
    active = active_step or get_active_plan_step(plan_state)
    plan_state.current_step_id = active.id if active else ""


def reconcile_plan_status(plan_state: "PlanState", active_step: Optional["PlanStep"] = None) -> None:
    refresh_plan_runtime_metadata(plan_state, active_step)
    if plan_state.status == "cancelled":
        return
    if plan_state.steps and all(item.status == "done" for item in plan_state.steps):
        plan_state.status = "done"
        return
    if any(item.status in {"blocked", "failed"} for item in plan_state.steps):
        plan_state.status = "blocked"
        return
    if any(item.status == "running" for item in plan_state.steps):
        plan_state.status = "running"
        return
    if any(item.status == "timed_out" for item in plan_state.steps):
        plan_state.status = "timed_out"
        return
    plan_state.status = "todo"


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


def ensure_plan_short_ids(workdir: Path) -> None:
    records: list[tuple[Path, PlanState]] = []
    used_numbers: set[int] = set()

    for plan_dir in list_plan_dirs(workdir):
        try:
            plan_state = load_plan_state(plan_dir)
        except (OSError, json.JSONDecodeError, KeyError, ValueError):
            continue
        records.append((plan_dir, plan_state))
        short_id = next(
            (
                reference_id
                for reference_id in get_plan_reference_ids(plan_state, plan_dir)
                if parse_short_plan_id(reference_id) is not None
            ),
            "",
        )
        if short_id:
            used_numbers.add(parse_short_plan_id(short_id) or 0)

    next_number = 1
    for plan_dir, plan_state in sorted(
        records,
        key=lambda item: (
            parse_timestamp(item[1].created_at) or datetime.min,
            item[0].name,
        ),
    ):
        short_id = next(
            (
                reference_id
                for reference_id in get_plan_reference_ids(plan_state, plan_dir)
                if parse_short_plan_id(reference_id) is not None
            ),
            "",
        )
        if not short_id:
            while next_number in used_numbers:
                next_number += 1
            short_id = format_short_plan_id(next_number)
            used_numbers.add(next_number)
            next_number += 1

        if update_plan_identity(plan_state, plan_dir, short_id):
            write_plan_state(plan_dir, plan_state, touch_updated_at=False)


def get_next_short_plan_id(workdir: Path) -> str:
    ensure_plan_short_ids(workdir)
    highest_number = 0
    for plan_dir in list_plan_dirs(workdir):
        try:
            plan_state = load_plan_state(plan_dir)
        except (OSError, json.JSONDecodeError, KeyError, ValueError):
            continue
        plan_number = parse_short_plan_id(plan_state.id)
        if plan_number is not None:
            highest_number = max(highest_number, plan_number)
    return format_short_plan_id(highest_number + 1)


def parse_timestamp(value: str) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.strptime(value, TIMESTAMP_FORMAT)
    except ValueError:
        return None


def format_duration_compact(total_seconds: float) -> str:
    seconds = max(0, int(total_seconds))
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)

    parts: list[str] = []
    if hours:
        parts.append(f"{hours}h")
    if minutes or hours:
        parts.append(f"{minutes}m")
    parts.append(f"{seconds}s")
    return " ".join(parts)


def format_codex_execution_status(snapshot: Optional[CodexExecutionState] = None) -> str:
    snapshot = snapshot or get_current_codex_run_snapshot()
    if snapshot.status == "idle" or not snapshot.task_description.strip():
        return "Codex is idle."

    status_label = snapshot.status.replace("_", " ").title()
    elapsed = format_duration_compact(snapshot.elapsed_time)
    step_description = snapshot.current_step_description or "Waiting to start"
    if snapshot.total_steps > 0:
        step_label = f"{snapshot.current_step_number}/{snapshot.total_steps} - {step_description}"
    else:
        step_label = f"{snapshot.current_step_number} - {step_description}"

    return "\n".join(
        [
            "🧠 Codex Status",
            "",
            f"* Status: {status_label}",
            f"* Task: {snapshot.task_description}",
            f"* Elapsed: {elapsed}",
            f"* Step: {step_label}",
        ]
    )


def parse_control_user_ids(value: str) -> set[str]:
    return {item.strip() for item in value.split(",") if item.strip()}


def get_client_latency_ms(client: object) -> Optional[int]:
    latency = getattr(client, "latency", None)
    if not isinstance(latency, (int, float)):
        return None
    if latency < 0 or latency != latency or latency == float("inf"):
        return None
    return int(latency * 1000)


def build_bot_runtime_state(client: object, health_status: str = "unknown", health_summary: str = "") -> BotRuntimeState:
    return BotRuntimeState(
        pid=os.getpid(),
        started_at=str(getattr(client, "bot_started_at", current_timestamp())),
        last_heartbeat_at=current_timestamp(),
        discord_ready=bool(getattr(client, "is_ready", lambda: False)()),
        discord_latency_ms=get_client_latency_ms(client),
        last_disconnect_at=getattr(client, "bot_last_disconnect_at", None),
        last_health_status=health_status,
        last_health_summary=health_summary,
    )


def write_bot_runtime_state(workdir: Path, state: BotRuntimeState) -> None:
    get_bot_runtime_status_path(workdir).write_text(json.dumps(asdict(state), indent=2), encoding="utf-8")


def load_bot_runtime_state(workdir: Path) -> Optional[BotRuntimeState]:
    status_path = get_bot_runtime_status_path(workdir)
    if not status_path.exists():
        return None
    return BotRuntimeState.from_dict(json.loads(status_path.read_text(encoding="utf-8")))


def is_bot_runtime_state_stale(
    state: Optional[BotRuntimeState],
    stale_after_seconds: int = BOT_HEARTBEAT_STALE_SECONDS,
    now: Optional[datetime] = None,
) -> bool:
    if not state:
        return True

    heartbeat_at = parse_timestamp(state.last_heartbeat_at)
    if heartbeat_at is None:
        return True

    current_time = now or datetime.now()
    return (current_time - heartbeat_at).total_seconds() > stale_after_seconds


def update_bot_runtime_state(
    client: object,
    workdir: Optional[Path] = None,
    health_status: str = "unknown",
    health_summary: str = "",
) -> BotRuntimeState:
    state = build_bot_runtime_state(client, health_status=health_status, health_summary=health_summary)
    write_bot_runtime_state(workdir or get_bot_runtime_workdir(), state)
    return state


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


def format_plan_progress_panel(plan_state: PlanState, limit: int = DISCORD_MESSAGE_LIMIT) -> str:
    refresh_plan_runtime_metadata(plan_state)
    completed = plan_state.completed_steps()
    total = plan_state.total_steps()
    lines = [
        f"Plan ID: {plan_state.id}",
        f"Plan name: {plan_state.title}",
        f"Status: {plan_state.status}",
        f"Progress: {render_progress_bar(completed, total)} ({completed}/{total}, {plan_state.progress_percent}%)",
    ]

    if plan_state.legacy_ids:
        lines.append(f"Also resolves: {', '.join(plan_state.legacy_ids)}")
    if plan_state.current_step_id:
        lines.append(f"Current step: {plan_state.current_step_id}")
    if plan_state.last_codex_result:
        lines.append(f"Last result: {plan_state.last_codex_result}")
    if plan_state.last_error:
        lines.append(f"Last error: {plan_state.last_error}")

    for index, step in enumerate(plan_state.steps, start=1):
        marker = f"[{step.status}]"
        lines.append(f"{index}. {marker} {step.title}")

    if plan_state.summary:
        lines.extend(["", f"Summary: {plan_state.summary}"])

    panel = "\n".join(lines)
    if len(panel) <= limit:
        return panel
    return panel[: limit - 3].rstrip() + "..."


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
    refresh_plan_runtime_metadata(plan_state)
    lines = [
        f"# {plan_state.title}",
        "",
        f"- ID: `{plan_state.id}`",
        f"- Title: `{plan_state.title}`",
        f"- Status: `{plan_state.status}`",
        f"- Progress: `{plan_state.progress_percent}%`",
        f"- Created: `{plan_state.created_at}`",
        f"- Updated: `{plan_state.updated_at}`",
        "",
        "## Progress",
        "",
        f"{render_progress_bar(plan_state.completed_steps(), plan_state.total_steps())} "
        f"({plan_state.completed_steps()}/{plan_state.total_steps()})",
        "",
        "## Request",
        "",
        plan_state.task,
        "",
        "## Steps",
    ]

    if plan_state.legacy_ids:
        lines[4:4] = [f"- Legacy IDs: `{', '.join(plan_state.legacy_ids)}`"]
    if plan_state.current_step_id:
        lines[7:7] = [f"- Current step: `{plan_state.current_step_id}`"]
    if plan_state.last_run_artifact_dir:
        lines[8:8] = [f"- Last run artifacts: `{plan_state.last_run_artifact_dir}`"]
    if plan_state.last_error:
        lines[9:9] = [f"- Last error: `{plan_state.last_error}`"]

    for step in plan_state.steps:
        lines.append("")
        lines.append(f"- [{step.status}] `{step.id}` {step.title}")
        for criterion in step.acceptance_criteria:
            lines.append(f"  - {criterion}")
        if step.notes:
            lines.append(f"  - Notes: {step.notes}")
        if step.last_error:
            lines.append(f"  - Last error: {step.last_error}")
        if step.last_result:
            lines.append(f"  - Last result: {step.last_result}")

    return "\n".join(lines).rstrip() + "\n"


def load_plan_state(plan_dir: Path) -> PlanState:
    return PlanState.from_dict(json.loads((plan_dir / "plan.json").read_text(encoding="utf-8")))


def list_plan_dirs(workdir: Path) -> list[Path]:
    state_dir = ensure_plan_state_dir(workdir)
    return sorted(
        (path for path in state_dir.iterdir() if path.is_dir() and (path / "plan.json").exists()),
        key=lambda path: path.name,
    )


def list_plan_states(workdir: Path) -> list[PlanState]:
    ensure_plan_short_ids(workdir)
    plans: list[PlanState] = []
    for plan_dir in list_plan_dirs(workdir):
        try:
            plans.append(load_plan_state(plan_dir))
        except (OSError, json.JSONDecodeError, KeyError, ValueError):
            continue
    return sorted(plans, key=lambda plan: plan.updated_at, reverse=True)


def find_plan_dir(workdir: Path, plan_id: str) -> Optional[Path]:
    ensure_plan_short_ids(workdir)
    plan_id = plan_id.strip()
    if not plan_id:
        return None

    exact = get_plan_dir(workdir, plan_id)
    if (exact / "plan.json").exists():
        return exact

    exact_matches: list[Path] = []
    prefix_matches: list[Path] = []
    requested = plan_id.lower()
    for path in list_plan_dirs(workdir):
        try:
            plan_state = load_plan_state(path)
        except (OSError, json.JSONDecodeError, KeyError, ValueError):
            continue
        reference_ids = get_plan_reference_ids(plan_state, path)
        normalized = [reference_id.lower() for reference_id in reference_ids]
        if requested in normalized:
            exact_matches.append(path)
            continue
        if any(reference_id.startswith(requested) for reference_id in normalized):
            prefix_matches.append(path)

    if len(exact_matches) == 1:
        return exact_matches[0]
    if len(exact_matches) > 1:
        return None
    matches = prefix_matches
    if len(matches) == 1:
        return matches[0]
    return None


def load_plan_by_id(workdir: Path, plan_id: str) -> tuple[PlanState, Path]:
    plan_dir = find_plan_dir(workdir, plan_id)
    if not plan_dir:
        raise ValueError(f"Plan not found or ambiguous: {plan_id}")
    return load_plan_state(plan_dir), plan_dir


def create_default_plan(task: str) -> PlanState:
    title = task.strip().splitlines()[0].strip() or "Untitled plan"
    steps = [
        PlanStep(
            id=f"step-{index:02d}",
            title=title,
            acceptance_criteria=[f"{title} is complete."],
        )
        for index, title in enumerate(DEFAULT_PLAN_STEP_TITLES, start=1)
    ]
    return PlanState(
        id="",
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
    plan_state.id = get_next_short_plan_id(workdir)
    plan_dir = create_plan_dir(workdir, build_plan_dir_name(plan_state.id, plan_state.title))
    update_plan_identity(plan_state, plan_dir, plan_state.id)
    write_plan_state(plan_dir, plan_state)
    return plan_state, plan_dir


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


def format_plan_create_output(plan_state: PlanState, plan_dir: Path) -> str:
    return "\n".join(
        [
            "Created stored plan.",
            "",
            format_plan_detail(plan_state, plan_dir),
            "",
            f"Next: `!plan-run {plan_state.id}`",
        ]
    )


def set_plan_step_status(plan_state: PlanState, step_id: str, status: str) -> None:
    step = next((item for item in plan_state.steps if item.id == step_id), None)
    if not step:
        raise ValueError(f"Step not found: {step_id}")

    step.status = status
    if status == "done":
        step.completed_at = time.strftime("%Y-%m-%d %H:%M:%S")
    else:
        step.completed_at = None

    reconcile_plan_status(plan_state, step)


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


def create_timeout_plan_step_result(timeout_seconds: int) -> dict:
    message = f"Codex timed out after {timeout_seconds} seconds."
    return {
        "step_status": "timed_out",
        "work_completed": "",
        "files_changed": [],
        "tests_run": [],
        "blockers": [],
        "usage_notes": "",
        "next_step_recommendation": "Retry the same step with a larger timeout or narrower scope.",
        "error": message,
    }


def create_failed_plan_step_result(raw_result: str) -> dict:
    message = summarize_plan_result(raw_result)
    return {
        "step_status": "failed",
        "work_completed": "",
        "files_changed": [],
        "tests_run": [],
        "blockers": [],
        "usage_notes": "",
        "next_step_recommendation": "Review the saved run artifacts before retrying.",
        "error": message or "Codex failed to complete the step.",
    }


def write_plan_run_metadata(run_dir: Path, options: PlanRunOptions) -> None:
    write_loop_metadata(
        run_dir,
        {
            "plan_id": options.plan_id,
            "timeout_seconds": options.timeout_seconds,
            "max_iterations": options.max_iterations,
            "until_complete": options.until_complete,
            "continue_on_timeout": options.continue_on_timeout,
            "retry_limit": options.retry_limit,
            "pause_seconds": options.pause_seconds,
            "max_minutes": options.max_minutes,
        },
    )


def format_plan_run_progress(
    plan_state: PlanState,
    active_step: Optional[PlanStep],
    iteration: int,
    elapsed_seconds: float = 0.0,
    run_dir: Optional[Path] = None,
) -> str:
    refresh_plan_runtime_metadata(plan_state, active_step)
    lines = [
        f"Plan run: {plan_state.id}",
        f"Status: {plan_state.status}",
        f"Progress: {render_progress_bar(plan_state.completed_steps(), plan_state.total_steps(), width=10)} "
        f"({plan_state.completed_steps()}/{plan_state.total_steps()})",
        f"Elapsed: {format_duration_compact(elapsed_seconds)}",
        f"Iteration: {iteration}",
    ]
    if active_step:
        step_number = plan_state.steps.index(active_step) + 1 if active_step in plan_state.steps else 0
        lines.append(f"Step: {step_number}/{plan_state.total_steps()} {active_step.id} [{active_step.status}]")
        lines.append(f"Task: {active_step.title}")
        if active_step.retry_count:
            lines.append(f"Retries: {active_step.retry_count}")
        if active_step.timeout_count:
            lines.append(f"Timeouts: {active_step.timeout_count}")
        if active_step.notes:
            lines.append(f"Notes: {active_step.notes}")
    if run_dir:
        lines.append(f"Artifacts: {run_dir}")
    return "\n".join(lines)


def format_plan_run_start(plan_state: PlanState, run_dir: Path, options: PlanRunOptions) -> str:
    refresh_plan_runtime_metadata(plan_state)
    lines = [
        "Stored plan run started",
        f"Plan ID: {plan_state.id}",
        f"Plan title: {plan_state.title}",
        f"Steps: {plan_state.total_steps()}",
        f"Mode: {options.mode_label()}",
        f"Timeout: {options.timeout_seconds}s",
        f"Max iterations: {options.max_iterations}",
        f"Continue on timeout: {'yes' if options.continue_on_timeout else 'no'}",
        f"Retry limit: {options.retry_limit}",
    ]
    if options.max_minutes is not None:
        lines.append(f"Run window: {options.max_minutes} minute(s)")
    lines.extend(
        [
            f"Command: !plan-run {plan_state.id} "
            f"{'--until-complete ' if options.until_complete else '--single-step '}"
            f"--timeout {options.timeout_seconds} --max-iterations {options.max_iterations}",
            f"Run artifacts: {run_dir}",
        ]
    )
    return "\n".join(lines)


def format_plan_step_result_checkpoint(
    plan_state: PlanState,
    active_step: PlanStep,
    iteration: int,
    elapsed_seconds: float,
    parsed: dict,
    raw_result: str,
) -> str:
    refresh_plan_runtime_metadata(plan_state, active_step)
    step_number = plan_state.steps.index(active_step) + 1 if active_step in plan_state.steps else 0
    lines = [
        f"Step checkpoint: {plan_state.id}",
        f"Step: {step_number}/{plan_state.total_steps()} {active_step.id} [{active_step.status}]",
        f"Task: {active_step.title}",
        f"Progress: {render_progress_bar(plan_state.completed_steps(), plan_state.total_steps(), width=10)} "
        f"({plan_state.completed_steps()}/{plan_state.total_steps()})",
        f"Elapsed: {format_duration_compact(elapsed_seconds)}",
        f"Iteration: {iteration}",
        f"Summary: {summarize_plan_result(parsed.get('work_completed') or raw_result)}",
        f"Files changed: {summarize_display_list(parsed.get('files_changed', []))}",
        f"Tests: {summarize_display_list(parsed.get('tests_run', []))}",
    ]
    next_action = parsed.get("next_step_recommendation", "").strip()
    if next_action:
        lines.append(f"Next: {next_action}")
    error_text = active_step.last_error or plan_state.last_error
    if error_text:
        lines.append(f"Error: {error_text}")
    if active_step.run_artifact_dir:
        lines.append(f"Step artifacts: {active_step.run_artifact_dir}")
    return "\n".join(lines)


def build_plan_run_summary(plan_state: PlanState, run_dir: Path, iterations: int, reason: str) -> str:
    refresh_plan_runtime_metadata(plan_state)
    failed_or_timed_out = [
        f"{step.id}:{step.status}"
        for step in plan_state.steps
        if step.status in {"failed", "timed_out", "blocked"}
    ]
    return "\n".join(
        [
            "Plan run finished.",
            f"Reason: {reason}",
            f"Final status: {plan_state.status}",
            f"Iterations: {iterations}",
            f"Completed steps: {plan_state.completed_steps()}/{plan_state.total_steps()}",
            f"Failed/timed out: {', '.join(failed_or_timed_out) if failed_or_timed_out else 'None'}",
            "",
            format_plan_detail(plan_state, run_dir.parent.parent if run_dir.parent.name == "runs" else None),
            "",
            f"Run artifacts: {run_dir}",
            f"Next: `!plan-show {plan_state.id}`",
            f"Resume: `!plan-run {plan_state.id} --resume`",
            f"Status: `!plan-status {plan_state.id}`",
        ]
    )


def run_plan_until_complete(
    plan_id: str,
    timeout_seconds: int = PLAN_RUN_DEFAULT_TIMEOUT_SECONDS,
    max_iterations: int = PLAN_RUN_MAX_ITERATIONS,
    until_complete: bool = PLAN_RUN_DEFAULT_UNTIL_COMPLETE,
    continue_on_timeout: bool = PLAN_RUN_DEFAULT_CONTINUE_ON_TIMEOUT,
    retry_limit: int = PLAN_RUN_DEFAULT_RETRY_LIMIT,
    pause_seconds: int = PLAN_RUN_DEFAULT_PAUSE_SECONDS,
    max_minutes: Optional[float] = None,
    progress_callback: Optional[Callable[[str], None]] = None,
) -> str:
    if timeout_seconds <= 0:
        raise ValueError("Plan run timeout must be at least 1 second.")
    if max_iterations <= 0:
        raise ValueError("Plan run max iterations must be at least 1.")
    if retry_limit < 0:
        raise ValueError("Plan run retry limit cannot be negative.")
    if pause_seconds < 0:
        raise ValueError("Plan run pause must be zero or greater.")
    if max_minutes is not None and max_minutes <= 0:
        raise ValueError("Plan run duration must be greater than 0 minutes.")

    workdir = get_plan_workdir()
    plan_state, plan_dir = load_plan_by_id(workdir, plan_id)
    run_dir = create_plan_run_dir(plan_dir)
    run_id = run_dir.name
    options = PlanRunOptions(
        plan_id=plan_state.id,
        timeout_seconds=timeout_seconds,
        max_iterations=max_iterations,
        until_complete=until_complete,
        continue_on_timeout=continue_on_timeout,
        retry_limit=retry_limit,
        pause_seconds=pause_seconds,
        max_minutes=max_minutes,
    )
    write_plan_run_metadata(run_dir, options)
    plan_state.run_ids.append(run_id)
    plan_state.last_run_id = run_id
    plan_state.last_run_artifact_dir = str(run_dir)
    plan_state.last_error = ""
    plan_state.last_iteration_count = 0
    refresh_plan_runtime_metadata(plan_state)
    write_plan_state(plan_dir, plan_state)
    run_started_at = time.time()
    if progress_callback:
        progress_callback(format_plan_run_start(plan_state, run_dir, options))
    deadline = time.time() + max_minutes * 60 if max_minutes is not None else None
    iterations = 0
    stop_reason = "all steps complete"

    while iterations < max_iterations:
        plan_state, plan_dir = load_plan_by_id(workdir, plan_id)
        plan_state.last_run_id = run_id
        plan_state.last_run_artifact_dir = str(run_dir)
        plan_state.last_iteration_count = iterations
        if run_id not in plan_state.run_ids:
            plan_state.run_ids.append(run_id)
        if plan_state.status == "cancelled":
            stop_reason = "cancelled by user"
            break
        if deadline is not None and time.time() >= deadline:
            stop_reason = "time limit reached"
            break

        active_step = get_active_plan_step(plan_state)
        if not active_step:
            reconcile_plan_status(plan_state)
            stop_reason = "all steps complete"
            break
        if active_step.status in {"blocked", "failed"}:
            reconcile_plan_status(plan_state, active_step)
            stop_reason = f"blocked on {active_step.id}"
            plan_state.last_error = active_step.last_error or active_step.notes
            write_plan_state(plan_dir, plan_state)
            break

        iterations += 1
        plan_state.last_iteration_count = iterations
        active_step.status = "running"
        plan_state.active_step_index = max(0, plan_state.steps.index(active_step))
        active_step.last_run_id = run_id
        active_step.run_artifact_dir = str(run_dir)
        plan_state.current_step_id = active_step.id
        plan_state.last_run_artifact_dir = str(run_dir)
        reconcile_plan_status(plan_state, active_step)
        write_plan_state(plan_dir, plan_state)
        if progress_callback:
            progress_callback(
                format_plan_run_progress(
                    plan_state,
                    active_step,
                    iterations,
                    elapsed_seconds=max(0.0, time.time() - run_started_at),
                    run_dir=run_dir,
                )
            )

        repo_snapshot = get_repo_snapshot(workdir)
        prompt = build_plan_step_prompt(plan_state, active_step, repo_snapshot)
        started_at = time.strftime("%Y-%m-%d %H:%M:%S")
        start_time = time.time()
        timeout = timeout_seconds
        if deadline is not None:
            time_remaining = max(0, int(deadline - time.time()))
            if time_remaining <= MIN_FINALIZATION_SECONDS:
                active_step.status = "todo"
                reconcile_plan_status(plan_state, active_step)
                stop_reason = "not enough time remaining"
                write_plan_state(plan_dir, plan_state)
                break
            timeout = min(timeout_seconds, max(1, time_remaining - MIN_FINALIZATION_SECONDS))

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
        codex_result = classify_codex_result(raw_result)
        if codex_result == "timed_out":
            parsed = create_timeout_plan_step_result(timeout)
        elif codex_result == "failed":
            parsed = create_failed_plan_step_result(raw_result)
        else:
            parsed = parse_plan_step_result(raw_result)
        iteration_dir = run_dir / f"iteration-{iterations:02d}"
        iteration_dir.mkdir()
        write_loop_artifact(iteration_dir, "repo-snapshot.txt", repo_snapshot)
        write_loop_artifact(iteration_dir, "prompt.txt", prompt)
        write_loop_artifact(iteration_dir, "result.txt", raw_result)
        write_loop_artifact(iteration_dir, "parsed-result.json", json.dumps(parsed, indent=2))
        write_loop_artifact(iteration_dir, "usage.json", json.dumps(asdict(usage_snapshot), indent=2))

        active_step.notes = parsed.get("work_completed") or parsed.get("next_step_recommendation", "")
        active_step.last_result = summarize_plan_result(parsed.get("work_completed") or raw_result)
        active_step.last_error = ""
        active_step.last_run_id = run_id
        active_step.run_artifact_dir = str(iteration_dir)
        plan_state.last_codex_result = active_step.last_result
        plan_state.last_run_artifact_dir = str(run_dir)
        plan_state.last_error = ""

        if usage_snapshot.usage_limit_detected:
            active_step.status = "blocked"
            active_step.notes = "Usage or rate limit detected. Check Codex settings > Usage."
            active_step.last_error = active_step.notes
            plan_state.last_error = active_step.notes
            reconcile_plan_status(plan_state, active_step)
            stop_reason = f"usage limit detected; see {usage_path}"
        elif parsed.get("step_status") == "timed_out":
            active_step.timeout_count += 1
            active_step.retry_count += 1
            active_step.status = "timed_out"
            active_step.last_error = parsed.get("error", f"Codex timed out after {timeout} seconds.")
            active_step.notes = (
                f"Timeout {active_step.timeout_count}/{retry_limit + 1}. "
                "Retrying the same step is allowed."
            )
            plan_state.last_error = active_step.last_error
            reconcile_plan_status(plan_state, active_step)
            if not continue_on_timeout:
                stop_reason = f"{active_step.id} timed out"
                write_plan_state(plan_dir, plan_state)
                break
            if active_step.timeout_count > retry_limit:
                active_step.status = "blocked"
                active_step.notes = (
                    f"Retry limit reached after {active_step.timeout_count} timeout(s). "
                    "Increase `--timeout` or narrow the step scope before retrying."
                )
                active_step.last_error = active_step.notes
                plan_state.last_error = active_step.notes
                reconcile_plan_status(plan_state, active_step)
                stop_reason = f"{active_step.id} hit the timeout retry limit"
                write_plan_state(plan_dir, plan_state)
                break
            stop_reason = f"{active_step.id} timed out; retrying"
        elif parsed["blockers"] or parsed["step_status"] == "blocked":
            active_step.status = "blocked"
            active_step.notes = "; ".join(parsed["blockers"]) or parsed["work_completed"]
            active_step.last_error = active_step.notes or "Step reported blockers."
            plan_state.last_error = active_step.last_error
            reconcile_plan_status(plan_state, active_step)
            stop_reason = f"blocked on {active_step.id}"
        elif parsed["step_status"] == "failed" or codex_result == "failed":
            active_step.status = "failed"
            active_step.last_error = parsed.get("error") or parsed.get("work_completed") or "Step failed."
            active_step.notes = active_step.last_error
            plan_state.last_error = active_step.last_error
            reconcile_plan_status(plan_state, active_step)
            stop_reason = f"failed on {active_step.id}"
        elif parsed["step_status"] == "done":
            active_step.status = "done"
            active_step.completed_at = time.strftime("%Y-%m-%d %H:%M:%S")
            active_step.notes = parsed["work_completed"] or parsed["next_step_recommendation"]
            plan_state.last_error = ""
            reconcile_plan_status(plan_state)
            stop_reason = f"completed {active_step.id}"
        else:
            active_step.status = "todo"
            active_step.retry_count += 1
            active_step.notes = parsed["next_step_recommendation"] or parsed["work_completed"] or "Step needs another pass."
            active_step.last_error = ""
            reconcile_plan_status(plan_state, active_step)
            stop_reason = f"{active_step.id} needs another pass"

        write_plan_state(plan_dir, plan_state)
        if progress_callback:
            progress_callback(
                format_plan_step_result_checkpoint(
                    plan_state,
                    active_step,
                    iterations,
                    elapsed_seconds=max(0.0, time.time() - run_started_at),
                    parsed=parsed,
                    raw_result=raw_result,
                )
            )

        if plan_state.status in {"blocked", "cancelled"}:
            break
        if active_step.status == "timed_out":
            if pause_seconds > 0 and iterations < max_iterations:
                time.sleep(pause_seconds)
            continue
        if active_step.status != "done":
            if until_complete:
                if pause_seconds > 0 and iterations < max_iterations:
                    time.sleep(pause_seconds)
                continue
            break
        if not until_complete:
            break
        if deadline is not None and time.time() >= deadline:
            stop_reason = "time limit reached"
            break
        if pause_seconds > 0 and iterations < max_iterations:
            time.sleep(pause_seconds)

    plan_state, plan_dir = load_plan_by_id(workdir, plan_id)
    plan_state.last_run_id = run_id
    plan_state.last_run_artifact_dir = str(run_dir)
    plan_state.last_iteration_count = iterations
    if plan_state.status == "cancelled":
        stop_reason = "cancelled by user"
    elif (
        iterations >= max_iterations
        and plan_state.status not in {"done", "blocked", "cancelled"}
        and not stop_reason.startswith("completed ")
    ):
        stop_reason = (
            f"max iterations reached ({max_iterations}). "
            "Resume with `!plan-run <plan-id> --until-complete` or raise `--max-iterations`."
        )

    if plan_state.steps and all(step.status == "done" for step in plan_state.steps):
        plan_state.status = "done"
        stop_reason = "all steps complete"
    else:
        reconcile_plan_status(plan_state)

    write_plan_state(plan_dir, plan_state)
    summary = build_plan_run_summary(plan_state, run_dir, iterations, stop_reason)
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


def build_codex_command(output_file: Optional[str] = None, json_output: bool = False) -> list[str]:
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

    if json_output:
        command.append("--json")

    if output_file:
        command.extend(["--output-last-message", output_file])

    command.append("-")
    return command


def decode_process_output(raw: bytes) -> str:
    if not raw:
        return ""

    return raw.decode("utf-8", errors="replace").strip()


def extract_codex_progress_message(text: str) -> Optional[str]:
    match = re.search(rf"{re.escape(CODEX_PROGRESS_PREFIX)}\s*(.+)", text)
    if not match:
        return None
    description = match.group(1).strip()
    return description or None


def find_codex_progress_messages(payload: object) -> list[str]:
    messages: list[str] = []
    if isinstance(payload, str):
        progress = extract_codex_progress_message(payload)
        if progress:
            messages.append(progress)
        return messages
    if isinstance(payload, dict):
        for value in payload.values():
            messages.extend(find_codex_progress_messages(value))
        return messages
    if isinstance(payload, list):
        for item in payload:
            messages.extend(find_codex_progress_messages(item))
    return messages


def extract_codex_progress_messages_from_line(line: str) -> list[str]:
    stripped = line.strip()
    if not stripped:
        return []
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        progress = extract_codex_progress_message(stripped)
        return [progress] if progress else []
    return find_codex_progress_messages(parsed)


def handle_codex_progress_line(line: str, progress_callback: Optional[Callable[[str], None]] = None) -> None:
    for description in extract_codex_progress_messages_from_line(line):
        update_current_codex_run_step(description, progress_callback)


def read_process_stream(
    stream: Optional[object],
    lines: list[str],
    progress_callback: Optional[Callable[[str], None]] = None,
) -> None:
    if stream is None:
        return

    try:
        for line in iter(stream.readline, ""):
            if not line:
                break
            stripped = line.rstrip()
            if stripped:
                lines.append(stripped)
                if progress_callback:
                    handle_codex_progress_line(stripped, progress_callback)
    finally:
        stream.close()


def run_codex_command_with_live_progress(
    command: list[str],
    prompt_text: str,
    workdir: Path,
    timeout_seconds: int,
    progress_callback: Optional[Callable[[str], None]] = None,
) -> tuple[int, str, str]:
    process = subprocess.Popen(
        command,
        cwd=str(workdir),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        shell=False,
        bufsize=1,
    )

    stdout_lines: list[str] = []
    stderr_lines: list[str] = []
    stdout_thread = threading.Thread(
        target=read_process_stream,
        args=(process.stdout, stdout_lines, progress_callback),
        daemon=True,
    )
    stderr_thread = threading.Thread(
        target=read_process_stream,
        args=(process.stderr, stderr_lines, progress_callback),
        daemon=True,
    )
    stdout_thread.start()
    stderr_thread.start()

    try:
        if process.stdin:
            process.stdin.write(prompt_text)
            process.stdin.close()
        process.wait(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        process.kill()
        raise
    finally:
        stdout_thread.join()
        stderr_thread.join()

    return process.returncode, "\n".join(stdout_lines).strip(), "\n".join(stderr_lines).strip()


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


def get_ollama_tags_url() -> str:
    if OLLAMA_URL.endswith("/api/chat"):
        return OLLAMA_URL[: -len("/api/chat")] + "/api/tags"
    return OLLAMA_URL.rstrip("/") + "/api/tags"


def check_ollama_health(timeout_seconds: int = SERVICE_HEALTH_TIMEOUT_SECONDS) -> dict[str, object]:
    try:
        response = requests.get(get_ollama_tags_url(), timeout=timeout_seconds)
        response.raise_for_status()
        data = response.json()
    except requests.RequestException as exc:
        return {
            "status": "unavailable",
            "summary": f"unreachable at {get_ollama_tags_url()} ({exc})",
            "available_models": [],
        }
    except (ValueError, KeyError, TypeError) as exc:
        return {
            "status": "degraded",
            "summary": f"returned an unexpected response ({exc})",
            "available_models": [],
        }

    models = data.get("models", [])
    available_models = [str(item.get("name", "")).strip() for item in models if str(item.get("name", "")).strip()]

    if OLLAMA_MODEL in available_models:
        return {
            "status": "healthy",
            "summary": f"reachable and model `{OLLAMA_MODEL}` is installed",
            "available_models": available_models,
        }

    if available_models:
        return {
            "status": "degraded",
            "summary": f"reachable, but model `{OLLAMA_MODEL}` is not installed",
            "available_models": available_models,
        }

    return {
        "status": "degraded",
        "summary": "reachable, but no models were reported",
        "available_models": [],
    }


def check_codex_health() -> dict[str, str]:
    if not CODEX_ENABLED:
        return {"status": "disabled", "summary": "disabled in .env"}

    workdir = get_codex_workdir()
    if not workdir:
        return {"status": "degraded", "summary": "missing CODEX_WORKDIR"}
    if not workdir.exists():
        return {"status": "degraded", "summary": f"workdir does not exist: {workdir}"}

    codex_path = shutil.which("codex.cmd") or shutil.which("codex")
    if not codex_path:
        return {"status": "degraded", "summary": "Codex CLI is not on PATH"}

    return {"status": "healthy", "summary": f"ready in {workdir}"}


def summarize_remote_start_requirements() -> list[str]:
    return [
        "Run a separate always-on controller or supervisor so a Discord command can still be received while the main bot is offline.",
        "Set BOT_START_COMMAND to a launcher command that starts this bot on the host machine.",
        "Set BOT_CONTROL_USER_IDS to the trusted Discord user IDs allowed to run !bot-start.",
        "Run the controller account with permission to spawn detached processes on the host.",
    ]


def get_remote_start_missing_requirements() -> list[str]:
    missing: list[str] = []
    if not BOT_START_COMMAND:
        missing.append("Set BOT_START_COMMAND to a launcher command for bot.py.")
    if not parse_control_user_ids(BOT_CONTROL_USER_IDS):
        missing.append("Set BOT_CONTROL_USER_IDS to one or more trusted Discord user IDs.")
    return missing


def is_remote_start_authorized(user_id: object) -> bool:
    allowed_user_ids = parse_control_user_ids(BOT_CONTROL_USER_IDS)
    if not allowed_user_ids:
        return False
    return str(user_id) in allowed_user_ids


def start_detached_process(command_text: str, workdir: Path) -> int:
    command = shlex.split(command_text, posix=os.name != "nt")
    if not command:
        raise ValueError("BOT_START_COMMAND is empty.")

    popen_kwargs = {
        "cwd": str(workdir),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "shell": False,
    }

    if os.name == "nt":
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
        process = subprocess.Popen(command, creationflags=creationflags, **popen_kwargs)
    else:
        process = subprocess.Popen(command, start_new_session=True, **popen_kwargs)

    return int(process.pid)


def get_main_bot_logs_dir(workdir: Path) -> Path:
    return workdir / "logs"


def build_main_bot_log_paths(workdir: Path) -> tuple[Path, Path]:
    logs_dir = get_main_bot_logs_dir(workdir)
    logs_dir.mkdir(exist_ok=True)
    timestamp = time.strftime("%Y%m%d-%H%M%S")
    stdout_log = logs_dir / f"main-bot-{timestamp}.stdout.log"
    stderr_log = logs_dir / f"main-bot-{timestamp}.stderr.log"
    return stdout_log, stderr_log


def find_newest_log_files(workdir: Path, limit: int = 4) -> list[Path]:
    logs_dir = get_main_bot_logs_dir(workdir)
    if not logs_dir.exists():
        return []

    def sort_key(path: Path) -> float:
        try:
            return path.stat().st_mtime
        except OSError:
            return 0.0

    log_files = [path for path in logs_dir.glob("*.log") if path.is_file()]
    return sorted(log_files, key=sort_key, reverse=True)[:limit]


def format_heartbeat_age(state: Optional[BotRuntimeState]) -> str:
    if not state:
        return "no heartbeat file found"

    heartbeat_at = parse_timestamp(state.last_heartbeat_at)
    if heartbeat_at is None:
        return "unknown"

    return format_duration_compact((datetime.now() - heartbeat_at).total_seconds())


def uses_powershell_main_bot_launcher(command_text: str) -> bool:
    normalized = command_text.replace("/", "\\").lower()
    return "scripts\\start_main_bot.ps1" in normalized


def get_managed_bot_python_path(workdir: Path) -> Path:
    if os.name == "nt":
        return workdir / ".venv" / "Scripts" / "python.exe"
    return workdir / ".venv" / "bin" / "python"


def start_managed_bot_process(workdir: Path) -> tuple[int, Path, Path]:
    python_path = get_managed_bot_python_path(workdir)
    bot_script = workdir / "bot.py"
    if not python_path.exists():
        raise FileNotFoundError(f"Python launcher not found at {python_path}")
    if not bot_script.exists():
        raise FileNotFoundError(f"Bot script not found at {bot_script}")

    stdout_log, stderr_log = build_main_bot_log_paths(workdir)
    stdout_handle = open(stdout_log, "ab")
    stderr_handle = open(stderr_log, "ab")
    try:
        popen_kwargs = {
            "cwd": str(workdir),
            "stdin": subprocess.DEVNULL,
            "stdout": stdout_handle,
            "stderr": stderr_handle,
            "shell": False,
        }
        if os.name == "nt":
            creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
            process = subprocess.Popen([str(python_path), "bot.py"], creationflags=creationflags, **popen_kwargs)
        else:
            process = subprocess.Popen([str(python_path), "bot.py"], start_new_session=True, **popen_kwargs)
    finally:
        stdout_handle.close()
        stderr_handle.close()

    return int(process.pid), stdout_log, stderr_log


def wait_for_fresh_bot_heartbeat(
    workdir: Path,
    timeout_seconds: int = 30,
    poll_interval_seconds: int = 5,
) -> tuple[Optional[BotRuntimeState], bool]:
    checks = max(1, timeout_seconds // poll_interval_seconds)
    last_state: Optional[BotRuntimeState] = None

    for check_number in range(checks + 1):
        last_state = load_bot_runtime_state(workdir)
        if last_state and last_state.discord_ready and not is_bot_runtime_state_stale(last_state):
            return last_state, True
        if check_number == checks:
            break
        time.sleep(poll_interval_seconds)

    return last_state, False


def format_bot_health_report(client: object, workdir: Optional[Path] = None) -> str:
    runtime_workdir = workdir or get_bot_runtime_workdir()
    ollama_health = check_ollama_health()
    codex_health = check_codex_health()

    discord_ready = bool(getattr(client, "is_ready", lambda: False)())
    overall_status = "healthy"
    if not discord_ready or ollama_health["status"] != "healthy":
        overall_status = "degraded"
    if codex_health["status"] == "degraded":
        overall_status = "degraded"

    runtime_state = update_bot_runtime_state(
        client,
        workdir=runtime_workdir,
        health_status=overall_status,
        health_summary=str(ollama_health["summary"]),
    )
    uptime = "unknown"
    started_at = parse_timestamp(runtime_state.started_at)
    if started_at is not None:
        uptime = format_duration_compact((datetime.now() - started_at).total_seconds())

    remote_start_missing = get_remote_start_missing_requirements()
    remote_start_summary = "configured" if not remote_start_missing else f"needs {len(remote_start_missing)} setup item(s)"
    heartbeat_path = get_bot_runtime_status_path(runtime_workdir)

    lines = [
        f"Bot health: {overall_status}",
        f"Discord: {'ready' if discord_ready else 'not ready'}; uptime {uptime}; latency {runtime_state.discord_latency_ms if runtime_state.discord_latency_ms is not None else 'n/a'} ms; pid {runtime_state.pid}",
        f"Ollama: {ollama_health['status']}; {ollama_health['summary']}",
        f"Codex: {codex_health['status']}; {codex_health['summary']}",
        f"Remote start: {remote_start_summary}",
        f"Heartbeat file: {heartbeat_path}",
    ]

    available_models = ollama_health.get("available_models") or []
    if available_models and ollama_health["status"] != "healthy":
        lines.append("Available Ollama models: " + ", ".join(str(name) for name in available_models[:5]))

    return "\n".join(lines)


def run_bot_start(user_id: object, workdir: Optional[Path] = None) -> str:
    runtime_workdir = workdir or get_bot_runtime_workdir()
    heartbeat_path = get_bot_runtime_status_path(runtime_workdir)
    logs_dir = get_main_bot_logs_dir(runtime_workdir)
    likely_log_location = logs_dir

    if not BOT_START_COMMAND:
        requirement_lines = "\n".join(f"- {item}" for item in summarize_remote_start_requirements())
        return "\n".join(["Remote start is not configured yet.", "", "Requirements:", requirement_lines])

    if not is_remote_start_authorized(user_id):
        return "Remote start is restricted to BOT_CONTROL_USER_IDS."

    current_state = load_bot_runtime_state(runtime_workdir)
    if current_state and current_state.discord_ready and not is_bot_runtime_state_stale(current_state):
        return "The bot heartbeat is already fresh, so no new start command was issued."

    process_id = start_detached_process(BOT_START_COMMAND, runtime_workdir)
    updated_state, startup_confirmed = wait_for_fresh_bot_heartbeat(runtime_workdir, timeout_seconds=30, poll_interval_seconds=5)
    heartbeat_age = format_heartbeat_age(updated_state)

    lines = [f"Remote start command dispatched (PID {process_id}).", f"Heartbeat file: {heartbeat_path}"]
    lines.append(f"Current heartbeat age: {heartbeat_age}")
    lines.append(f"Likely log location: {likely_log_location}")

    if startup_confirmed:
        lines.append("Startup confirmed: the main bot heartbeat is fresh.")
        return "\n".join(lines)

    newest_logs = find_newest_log_files(runtime_workdir)
    if newest_logs:
        lines.append("Newest log files:")
        lines.extend(f"- {path}" for path in newest_logs)
    else:
        lines.append(f"Newest log files: none found in {logs_dir}")
    lines.append(
        "Troubleshooting: the dispatched PID may be the PowerShell launcher rather than the long-running Python bot. Check the newest logs for startup errors and confirm scripts\\start_main_bot.ps1 can start bot.py manually from the project root."
    )
    lines.append("Startup not confirmed: the command was dispatched, but the main bot heartbeat is still stale or missing.")
    return "\n".join(lines)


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


def build_codex_prompt(user_prompt: str, extra_context: str = "", include_progress_logging: bool = False) -> str:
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

    if include_progress_logging:
        prompt_sections.extend(
            [
                "",
                "Progress logging:",
                f"- Before each major phase, print a single line that starts with `{CODEX_PROGRESS_PREFIX}`.",
                "- Prefer these exact phase labels when they fit: Parsing task, Planning approach, Executing commands, Applying code changes, Running tests.",
                "- Keep progress lines short and standalone so Discord can relay them live.",
            ]
        )

    if extra_context.strip():
        prompt_sections.extend(["", "Additional context:", extra_context.strip()])

    return "\n".join(prompt_sections)


def run_codex_prompt(
    prompt_text: str,
    timeout_seconds: Optional[int] = None,
    progress_callback: Optional[Callable[[str], None]] = None,
) -> str:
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

        command = build_codex_command(output_file=output_path, json_output=progress_callback is not None)

        if progress_callback:
            returncode, stdout_output, stderr_output = run_codex_command_with_live_progress(
                command,
                prompt_text,
                workdir,
                effective_timeout,
                progress_callback,
            )
        else:
            result = subprocess.run(
                command,
                cwd=str(workdir),
                capture_output=True,
                input=prompt_text.encode("utf-8"),
                text=False,
                timeout=effective_timeout,
                shell=False,
            )
            returncode = result.returncode
            stdout_output = decode_process_output(result.stdout)
            stderr_output = decode_process_output(result.stderr)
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
        output = stdout_output

    if returncode != 0 and stderr_output:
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


def codex_output_mentions_tests(output: str) -> bool:
    lowered = output.lower()
    return any(token in lowered for token in (" test", "tests", "pytest", "unittest", "verification"))


def run_codex_task(
    user_prompt: str,
    timeout_seconds: Optional[int] = None,
    progress_callback: Optional[Callable[[str], None]] = None,
) -> str:
    start_current_codex_run(user_prompt, total_steps=len(DEFAULT_CODEX_RUN_STEPS))
    update_current_codex_run_step("Parsing task", progress_callback, step_number=1)
    update_current_codex_run_step("Planning approach", progress_callback, step_number=2)
    prompt_text = build_codex_prompt(user_prompt, include_progress_logging=progress_callback is not None)
    update_current_codex_run_step("Executing commands", progress_callback, step_number=3)

    try:
        output = run_codex_prompt(
            prompt_text,
            timeout_seconds=timeout_seconds,
            progress_callback=progress_callback,
        )
    except Exception:
        finish_current_codex_run("failed")
        raise

    result_status = classify_codex_result(output)
    if result_status == "completed":
        snapshot = get_current_codex_run_snapshot()
        if snapshot.current_step_number < 4:
            update_current_codex_run_step("Applying code changes", progress_callback, step_number=4)
        if codex_output_mentions_tests(output):
            update_current_codex_run_step("Running tests", progress_callback, step_number=5)
        finish_current_codex_run("success")
    else:
        finish_current_codex_run("failed")
    return output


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


def run_workspace_cleanup(workdir: Optional[Path] = None) -> str:
    workdir = workdir or get_codex_workdir() or Path.cwd()
    cleanup_result = cleanup_workspace_artifacts(workdir)
    configured_targets = ", ".join(describe_workspace_cleanup_targets())
    return "\n".join(
        [
            "Workspace cleanup completed.",
            f"Workspace: {workdir}",
            f"Configured transient targets: {configured_targets}",
            f"Removed test workspaces: {cleanup_result['removed_test_workspaces']}",
            f"Failed test workspace removals: {cleanup_result['failed_test_workspaces']}",
            f"Pruned old loop runs: {cleanup_result['pruned_loop_runs']}",
            f"Pruned old usage snapshots: {cleanup_result['pruned_usage_snapshots']}",
        ]
    )


def get_plan_workdir() -> Path:
    return get_codex_workdir() or Path.cwd()


def run_plan_create(task: str) -> str:
    plan_state, plan_dir = create_stored_plan(get_plan_workdir(), task)
    return format_plan_create_output(plan_state, plan_dir)


def run_plan_list() -> str:
    return format_plan_list(list_plan_states(get_plan_workdir()))


def run_plan_show(plan_id: str) -> str:
    plan_state, plan_dir = load_plan_by_id(get_plan_workdir(), plan_id)
    return format_plan_detail(plan_state, plan_dir)


def run_plan_step_update(plan_id: str, step_id: str, status: str) -> str:
    plan_state, plan_dir = update_stored_plan_step(get_plan_workdir(), plan_id, step_id, status)
    verb = "updated"
    if status == "done":
        verb = "completed"
    elif status == "todo":
        verb = "reopened"
    elif status == "cancelled":
        verb = "cancelled"
    return "\n".join([f"Step {verb}: {step_id}", "", format_plan_detail(plan_state, plan_dir)])


def parse_plan_run_command(user_text: str) -> PlanRunOptions:
    parts = shlex.split(user_text)
    if not parts:
        raise ValueError(
            "Use `!plan-run <plan-id> [--until-complete] [--timeout <seconds>] "
            "[--max-iterations <number>] [--continue-on-timeout] [--retry-limit <number>]`."
        )

    plan_id = parts[0]
    options = PlanRunOptions(plan_id=plan_id)
    index = 1

    # Backward compatibility for the old positional form:
    # !plan-run <plan-id> [minutes] [interval-seconds] [max-iterations]
    legacy_values: list[str] = []
    while index < len(parts) and not parts[index].startswith("--") and len(legacy_values) < 3:
        legacy_values.append(parts[index])
        index += 1
    if legacy_values:
        options.max_minutes = float(legacy_values[0])
    if len(legacy_values) > 1:
        options.pause_seconds = int(legacy_values[1])
    if len(legacy_values) > 2:
        options.max_iterations = int(legacy_values[2])

    while index < len(parts):
        token = parts[index]
        if token == "--timeout":
            index += 1
            if index >= len(parts):
                raise ValueError("`--timeout` requires a number of seconds.")
            options.timeout_seconds = int(parts[index])
        elif token == "--max-iterations":
            index += 1
            if index >= len(parts):
                raise ValueError("`--max-iterations` requires a number.")
            options.max_iterations = int(parts[index])
        elif token == "--retry-limit":
            index += 1
            if index >= len(parts):
                raise ValueError("`--retry-limit` requires a number.")
            options.retry_limit = int(parts[index])
        elif token == "--pause":
            index += 1
            if index >= len(parts):
                raise ValueError("`--pause` requires a number of seconds.")
            options.pause_seconds = int(parts[index])
        elif token == "--minutes":
            index += 1
            if index >= len(parts):
                raise ValueError("`--minutes` requires a number.")
            options.max_minutes = float(parts[index])
        elif token == "--until-complete":
            options.until_complete = True
        elif token == "--continue-on-timeout":
            options.continue_on_timeout = True
        elif token == "--stop-on-timeout":
            options.continue_on_timeout = False
        elif token == "--single-step":
            options.until_complete = False
        elif token == "--resume":
            options.until_complete = True
            options.continue_on_timeout = True
        else:
            raise ValueError(f"Unknown `!plan-run` option: {token}")
        index += 1

    if options.timeout_seconds <= 0:
        raise ValueError("Plan run timeout must be at least 1 second.")
    if options.max_iterations <= 0:
        raise ValueError("Plan run max iterations must be at least 1.")
    if options.retry_limit < 0:
        raise ValueError("Plan run retry limit cannot be negative.")
    if options.pause_seconds < 0:
        raise ValueError("Plan run pause must be zero or greater.")
    if options.max_minutes is not None and options.max_minutes <= 0:
        raise ValueError("Plan run duration must be greater than 0 minutes.")

    return options


def run_plan_run(
    user_text: str,
    progress_callback: Optional[Callable[[str], None]] = None,
) -> str:
    options = parse_plan_run_command(user_text)
    return run_plan_until_complete(
        options.plan_id,
        timeout_seconds=options.timeout_seconds,
        max_iterations=options.max_iterations,
        until_complete=options.until_complete,
        continue_on_timeout=options.continue_on_timeout,
        retry_limit=options.retry_limit,
        pause_seconds=options.pause_seconds,
        max_minutes=options.max_minutes,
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
        return f.read()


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


def render_discord_code_block(text: str) -> Optional[str]:
    wrapped = f"```text\n{text}\n```"
    if len(wrapped) > DISCORD_MESSAGE_LIMIT:
        return None
    return wrapped


async def send_or_update_status_message(channel, status_message: Optional[object], text: str) -> Optional[object]:
    rendered = render_discord_code_block(text)
    if rendered is None:
        await send_text_response(channel, text)
        return status_message

    if status_message is not None and hasattr(status_message, "edit"):
        try:
            await status_message.edit(content=rendered)
            return status_message
        except Exception:
            pass

    try:
        return await channel.send(rendered)
    except Exception:
        await send_text_response(channel, text)
        return status_message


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
        status_message: Optional[object] = None
        while True:
            message = await progress_queue.get()
            if message is None:
                return
            status_message = await send_or_update_status_message(channel, status_message, message)

    relay_task = asyncio.create_task(relay_progress())

    try:
        return await asyncio.to_thread(run_plan_run, user_text, progress_callback)
    finally:
        await progress_queue.put(None)
        await relay_task


async def run_codex_task_with_updates(channel, prompt: str) -> str:
    loop = asyncio.get_running_loop()
    progress_queue: asyncio.Queue[Optional[str]] = asyncio.Queue()

    def progress_callback(message: str) -> None:
        loop.call_soon_threadsafe(progress_queue.put_nowait, message)

    async def relay_progress() -> None:
        while True:
            message = await progress_queue.get()
            if message is None:
                return
            await channel.send(message)

    relay_task = asyncio.create_task(relay_progress())

    try:
        return await asyncio.to_thread(run_codex_task, prompt, None, progress_callback)
    finally:
        reset_current_codex_run()
        await progress_queue.put(None)
        await relay_task


def get_discord_object_id(value: object) -> str:
    object_id = getattr(value, "id", "")
    return str(object_id) if object_id else ""


async def maybe_create_plan_thread(channel, plan_state: PlanState) -> object:
    if not PLAN_CREATE_CHANNELS or not hasattr(channel, "create_thread"):
        return channel

    thread_name = f"plan-{plan_state.id.replace('plan-', '')[:24]}"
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


async def run_bot_runtime_heartbeat(client: discord.Client) -> None:
    while not client.is_closed():
        await asyncio.to_thread(update_bot_runtime_state, client)
        await asyncio.sleep(BOT_HEARTBEAT_INTERVAL_SECONDS)


def create_client() -> discord.Client:
    client = discord.Client(intents=intents)
    client.bot_started_at = current_timestamp()
    client.bot_last_disconnect_at = None
    client.bot_runtime_heartbeat_task = None

    @client.event
    async def on_ready():
        print(f"Logged in as {client.user}")
        existing_task = getattr(client, "bot_runtime_heartbeat_task", None)
        if existing_task is None or existing_task.done():
            client.bot_runtime_heartbeat_task = asyncio.create_task(run_bot_runtime_heartbeat(client))
        await asyncio.to_thread(update_bot_runtime_state, client)

    @client.event
    async def on_disconnect():
        client.bot_last_disconnect_at = current_timestamp()
        await asyncio.to_thread(update_bot_runtime_state, client, health_status="degraded", health_summary="Discord disconnected.")

    @client.event
    async def on_message(message):
        if message.author == client.user:
            return

        if message.channel.name not in ALLOWED_CHANNELS:
            return

        if message.content.startswith("!command-help") or message.content.startswith("!help"):
            command = "!command-help" if message.content.startswith("!command-help") else "!help"
            user_text = message.content.replace(command, "", 1).strip()

            try:
                help_output = await asyncio.to_thread(run_help_command, user_text)
                await send_text_response(message.channel, help_output)
            except Exception as e:
                await message.channel.send(f"Help error: `{e}`")

            return

        if message.content.startswith("!health") or message.content.startswith("!status"):
            await message.channel.send("Checking bot health...")

            try:
                health_output = await asyncio.to_thread(format_bot_health_report, client)
                await send_text_response(message.channel, health_output)
            except Exception as e:
                await message.channel.send(f"Health check error: `{e}`")

            return

        if message.content.startswith("!bot-start"):
            await message.channel.send("Checking remote start readiness...")

            try:
                start_output = await asyncio.to_thread(run_bot_start, message.author.id)
                await send_text_response(message.channel, start_output)
            except Exception as e:
                await message.channel.send(f"Remote start error: `{e}`")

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
                plan_output = format_plan_create_output(plan_state, plan_dir)
                await send_text_response(target_channel, plan_output)
                if target_channel is not message.channel:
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
                    "Use `!plan-run <plan-id> [--until-complete] [--timeout <seconds>] "
                    "[--max-iterations <number>] [--continue-on-timeout] [--retry-limit <number>]`."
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

        if message.content.startswith("!codex-status"):
            await message.channel.send(format_codex_execution_status())
            return

        if message.content.startswith("!codex"):
            user_text = message.content.replace("!codex", "", 1).strip()

            if not user_text:
                await message.channel.send("Send a task after `!codex`.")
                return

            await message.channel.send("Running Codex CLI locally...")

            try:
                codex_output = await run_codex_task_with_updates(message.channel, user_text)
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
            local_help = await asyncio.to_thread(maybe_answer_command_question, user_text)
            if local_help:
                for chunk in split_for_discord(local_help):
                    await message.channel.send(chunk)
                return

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
    run_client_with_startup_retries(client, DISCORD_TOKEN)


def is_temporary_startup_error(exc: BaseException) -> bool:
    if isinstance(
        exc,
        (
            discord.errors.DiscordServerError,
            TimeoutError,
            asyncio.TimeoutError,
            ConnectionResetError,
            ConnectionError,
        ),
    ):
        return True

    if isinstance(exc, OSError):
        return True

    if isinstance(exc, discord.errors.HTTPException) and getattr(exc, "status", 0) >= 500:
        return True

    return False


def run_client_with_startup_retries(client: discord.Client, token: str) -> None:
    retry_delays = [5, 10, 20, 30, 60]
    total_attempts = len(retry_delays) + 1

    for attempt in range(1, total_attempts + 1):
        try:
            client.run(token)
            return
        except Exception as exc:
            if not is_temporary_startup_error(exc):
                print(f"Discord startup failed with a non-retryable error on attempt {attempt}/{total_attempts}: {exc}")
                raise

            if attempt == total_attempts:
                message = (
                    f"Discord startup failed after {total_attempts} attempts due to temporary errors: {exc}"
                )
                print(message)
                raise RuntimeError(message) from exc

            delay = retry_delays[attempt - 1]
            print(
                f"Discord startup attempt {attempt}/{total_attempts} failed with a temporary error: {exc}. "
                f"Retrying in {delay} seconds."
            )
            time.sleep(delay)


if __name__ == "__main__":
    main()
