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

INSTRUCTIONS_FILE = "project_instructions.md"
DISCORD_MESSAGE_LIMIT = 1900
TOP_LEVEL_ENTRIES_LIMIT = 12
LOOP_STATE_DIRNAME = ".codex-loop"
TEST_WORKSPACE_DIRNAME = ".test-workspaces"
LOOP_CONTEXT_ITERATION_LIMIT = 3
MIN_LOOP_ITERATION_TIMEOUT_SECONDS = 20
MIN_FINALIZATION_SECONDS = 10
LOOP_RUN_RETENTION = 8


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


def cleanup_workspace_artifacts(workdir: Path) -> dict[str, int]:
    removed_test_workspaces = 0
    removed_loop_runs = prune_loop_runs(workdir)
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


def build_codex_prompt(user_prompt: str, extra_context: str = "") -> str:
    prompt_sections = [
        "You are working inside the local-discord-agent repository.",
        "",
        "Task from Discord:",
        user_prompt,
        "",
        "Rules:",
        "- Stay inside this repository.",
        "- Do not reveal secrets or tokens.",
        "- Do not print .env contents.",
        "- Use the local virtual environment for Python commands when needed: .venv\\Scripts\\python.exe",
        "- Prefer concise progress notes that describe what changed, blockers, and next steps.",
        "- If the task is unclear, inspect files first and summarize what you need.",
    ]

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
            timeout=timeout_seconds or CODEX_TIMEOUT_SECONDS,
            shell=False,
        )
    except FileNotFoundError as exc:
        return str(exc)
    except subprocess.TimeoutExpired:
        return f"Codex timed out after {timeout_seconds or CODEX_TIMEOUT_SECONDS} seconds."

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
        "",
    ]
    summary_lines.extend(run_state.progress_entries())
    summary_lines.extend(["", "Final report", run_state.final_report])
    return "\n".join(summary_lines)


def build_plan_prompt(user_prompt: str, workdir: Path) -> str:
    snapshot = get_repo_snapshot(workdir)
    return build_codex_prompt(
        f"Create an implementation plan for this task:\n{user_prompt}\n\nReturn:\n1. Goal\n2. Proposed steps\n3. Risks\n4. First concrete action",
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


def summarize_iteration_for_discord(iteration_number: int, iteration_result: str) -> str:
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
            progress_callback(summarize_iteration_for_discord(run_number, iteration_result))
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
        f"Pruned old loop runs: {cleanup_result['pruned_loop_runs']}"
    )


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
