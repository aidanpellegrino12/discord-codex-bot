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
TOP_LEVEL_ENTRIES_LIMIT = 20
LOOP_STATE_DIRNAME = ".codex-loop"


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


def create_loop_run_dir(workdir: Path) -> Path:
    state_dir = ensure_loop_state_dir(workdir)
    timestamp = time.strftime("%Y%m%d-%H%M%S")
    run_dir = state_dir / f"run-{timestamp}"
    suffix = 1

    while run_dir.exists():
        suffix += 1
        run_dir = state_dir / f"run-{timestamp}-{suffix}"

    run_dir.mkdir()
    return run_dir


def write_loop_artifact(run_dir: Path, filename: str, content: str) -> None:
    (run_dir / filename).write_text(content, encoding="utf-8")


def write_loop_metadata(run_dir: Path, metadata: dict) -> None:
    (run_dir / "metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")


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
    reserved_for_finalization = 2
    available_budget = max(1, seconds_remaining - reserved_for_finalization)
    return max(1, min(CODEX_TIMEOUT_SECONDS, interval_seconds, available_budget))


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
    run_number: int,
    seconds_remaining: int,
    repo_snapshot: str,
    progress_journal: str,
) -> str:
    return build_codex_prompt(
        f"""Closed-loop work iteration {run_number}.
Time remaining: about {seconds_remaining} seconds.

Primary task:
{user_prompt}

Your job this iteration:
1. Continue the work if changes are needed.
2. Inspect the current repo state before acting.
3. Keep momentum and avoid repeating completed work.
4. End with a compact status update.

Return exactly these sections:
1. Work completed this iteration
2. Current blockers or risks
3. Recommended next action for the next iteration
4. Suggested validation to run next""",
        extra_context=f"{repo_snapshot}\n\nProgress journal so far:\n{progress_journal or '(none yet)'}",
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
    reports: list[str] = []
    progress_entries: list[str] = []
    workdir = get_codex_workdir() or Path.cwd()
    run_dir = create_loop_run_dir(workdir)
    write_loop_metadata(
        run_dir,
        {
            "task": user_prompt,
            "duration_minutes": duration_minutes,
            "interval_seconds": interval_seconds,
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        },
    )

    while time.time() < deadline:
        seconds_remaining = max(0, int(deadline - time.time()))
        repo_snapshot = get_repo_snapshot(workdir)
        write_loop_artifact(run_dir, f"iteration-{run_number:02d}-snapshot.txt", repo_snapshot)
        progress_journal = "\n\n".join(progress_entries)
        iteration_prompt = build_loop_iteration_prompt(
            user_prompt,
            run_number,
            seconds_remaining,
            repo_snapshot,
            progress_journal,
        )
        iteration_timeout = get_loop_iteration_timeout(seconds_remaining, interval_seconds)
        iteration_result = run_codex_prompt(iteration_prompt, timeout_seconds=iteration_timeout)
        reports.append(f"Iteration {run_number}\n{iteration_result}")
        progress_entries.append(f"Iteration {run_number}\n{iteration_result}")
        write_loop_artifact(run_dir, f"iteration-{run_number:02d}-result.txt", iteration_result)
        if progress_callback:
            progress_callback(summarize_iteration_for_discord(run_number, iteration_result))
        run_number += 1

        if time.time() + interval_seconds >= deadline:
            break

        time.sleep(interval_seconds)

    final_snapshot = get_repo_snapshot(workdir)
    write_loop_artifact(run_dir, "final-snapshot.txt", final_snapshot)
    final_report = run_codex_prompt(
        build_loop_final_prompt(user_prompt, final_snapshot, "\n\n".join(progress_entries)),
        timeout_seconds=FINAL_REPORT_TIMEOUT_SECONDS,
    )
    if not final_report or final_report.startswith("Codex timed out after"):
        final_report = build_fallback_final_report(progress_entries, final_snapshot)
    write_loop_artifact(run_dir, "final-report.txt", final_report)

    summary_lines = [
        f"Codex loop finished after {run_number - 1} iteration(s) over {duration_minutes} minute(s).",
        f"Interval: {interval_seconds} second(s).",
        f"Run artifacts: {run_dir}",
        "",
    ]
    summary_lines.extend(reports)
    summary_lines.extend(["", "Final report", final_report])
    return "\n".join(summary_lines)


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
