import asyncio
import json
import os
import re
import subprocess
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

import discord
from dotenv import load_dotenv

import bot

load_dotenv()

CONTROLLER_DISCORD_TOKEN = os.getenv("CONTROLLER_DISCORD_TOKEN")
CONTROLLER_ALLOWED_CHANNELS = os.getenv("CONTROLLER_ALLOWED_CHANNELS", "bot-control")
CONTROLLER_HEARTBEAT_INTERVAL_SECONDS = int(os.getenv("CONTROLLER_HEARTBEAT_INTERVAL_SECONDS", "30"))
CONTROLLER_RUNTIME_DIRNAME = ".controller-runtime"
CONTROLLER_STATUS_FILE = "status.json"


def current_timestamp() -> str:
    return time.strftime(bot.TIMESTAMP_FORMAT)


def parse_allowed_channels(value: str) -> list[str]:
    channels = [item.strip() for item in value.split(",") if item.strip()]
    return channels or ["bot-control"]


def is_allowed_channel(channel_name: str, allowed_channels: list[str]) -> bool:
    return channel_name in allowed_channels


@dataclass
class ControllerRuntimeState:
    pid: int = field(default_factory=os.getpid)
    started_at: str = field(default_factory=current_timestamp)
    last_heartbeat_at: str = field(default_factory=current_timestamp)
    discord_ready: bool = False
    discord_latency_ms: Optional[int] = None
    last_disconnect_at: Optional[str] = None

    @classmethod
    def from_dict(cls, data: dict) -> "ControllerRuntimeState":
        latency = data.get("discord_latency_ms")
        normalized_latency = int(latency) if isinstance(latency, (int, float)) else None
        return cls(
            pid=int(data.get("pid", os.getpid())),
            started_at=data.get("started_at") or current_timestamp(),
            last_heartbeat_at=data.get("last_heartbeat_at") or current_timestamp(),
            discord_ready=bool(data.get("discord_ready", False)),
            discord_latency_ms=normalized_latency,
            last_disconnect_at=data.get("last_disconnect_at"),
        )


def get_controller_runtime_workdir() -> Path:
    return Path(__file__).resolve().parent


def ensure_controller_runtime_dir(workdir: Path) -> Path:
    runtime_dir = workdir / CONTROLLER_RUNTIME_DIRNAME
    runtime_dir.mkdir(exist_ok=True)
    return runtime_dir


def get_controller_status_path(workdir: Path) -> Path:
    return ensure_controller_runtime_dir(workdir) / CONTROLLER_STATUS_FILE


def build_controller_runtime_state(client: object) -> ControllerRuntimeState:
    return ControllerRuntimeState(
        pid=os.getpid(),
        started_at=str(getattr(client, "controller_started_at", current_timestamp())),
        last_heartbeat_at=current_timestamp(),
        discord_ready=bool(getattr(client, "is_ready", lambda: False)()),
        discord_latency_ms=bot.get_client_latency_ms(client),
        last_disconnect_at=getattr(client, "controller_last_disconnect_at", None),
    )


def write_controller_runtime_state(workdir: Path, state: ControllerRuntimeState) -> None:
    get_controller_status_path(workdir).write_text(json.dumps(asdict(state), indent=2), encoding="utf-8")


def load_controller_runtime_state(workdir: Path) -> Optional[ControllerRuntimeState]:
    status_path = get_controller_status_path(workdir)
    if not status_path.exists():
        return None
    return ControllerRuntimeState.from_dict(json.loads(status_path.read_text(encoding="utf-8")))


def update_controller_runtime_state(client: object, workdir: Optional[Path] = None) -> ControllerRuntimeState:
    state = build_controller_runtime_state(client)
    write_controller_runtime_state(workdir or get_controller_runtime_workdir(), state)
    return state


def format_boolean(value: bool) -> str:
    return "yes" if value else "no"


def get_likely_main_bot_log_location(workdir: Path) -> Path:
    return workdir / "logs"


def describe_managed_bot_runtime(
    workdir: Path,
    state: Optional[bot.BotRuntimeState] = None,
) -> dict[str, object]:
    runtime_state = state if state is not None else bot.load_bot_runtime_state(workdir)
    recorded_pid = int(runtime_state.pid) if runtime_state and runtime_state.pid > 0 else 0
    process_details = get_process_details(recorded_pid) if recorded_pid else None
    process_exists = process_details is not None
    process_matches = is_expected_main_bot_process(process_details, workdir)
    heartbeat_fresh = bool(
        runtime_state and runtime_state.discord_ready and not bot.is_bot_runtime_state_stale(runtime_state)
    )
    return {
        "state": runtime_state,
        "recorded_pid": recorded_pid,
        "process_details": process_details,
        "process_exists": process_exists,
        "process_matches": process_matches,
        "heartbeat_fresh": heartbeat_fresh,
        "is_active": heartbeat_fresh and process_matches,
    }


def get_process_details(pid: int) -> Optional[dict[str, object]]:
    if pid <= 0:
        return None

    if os.name == "nt":
        command = [
            "powershell.exe",
            "-NoLogo",
            "-Command",
            (
                f'$process = Get-CimInstance Win32_Process -Filter "ProcessId = {pid}"; '
                'if ($null -eq $process) { exit 0 }; '
                '$process | Select-Object ProcessId, Name, CommandLine | ConvertTo-Json -Compress'
            ),
        ]
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        stdout = result.stdout.strip()
        if result.returncode != 0 or not stdout:
            return None
        data = json.loads(stdout)
        return {
            "pid": int(data.get("ProcessId", pid)),
            "name": str(data.get("Name", "")),
            "command_line": str(data.get("CommandLine", "")),
        }

    result = subprocess.run(
        ["ps", "-p", str(pid), "-o", "pid=", "-o", "comm=", "-o", "args="],
        capture_output=True,
        text=True,
        check=False,
    )
    stdout = result.stdout.strip()
    if result.returncode != 0 or not stdout:
        return None

    parts = stdout.split(None, 2)
    if len(parts) < 3:
        return None
    return {"pid": int(parts[0]), "name": parts[1], "command_line": parts[2]}


def is_expected_main_bot_process(process_details: Optional[dict[str, object]], workdir: Path) -> bool:
    if not process_details:
        return False

    process_name = str(process_details.get("name", "")).lower()
    command_line = str(process_details.get("command_line", ""))
    normalized_command_line = command_line.replace("/", "\\").lower()
    expected_script_path = str((workdir / "bot.py").resolve()).replace("/", "\\").lower()

    if "python" not in process_name:
        return False
    if expected_script_path in normalized_command_line:
        return True
    return re.search(r'(^|[\s"\'\\\/])bot\.py($|[\s"\'])', normalized_command_line) is not None


def stop_process_tree(pid: int) -> bool:
    if pid <= 0:
        return False

    if os.name == "nt":
        result = subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            text=True,
            check=False,
        )
        return result.returncode == 0

    try:
        import signal

        os.kill(pid, signal.SIGTERM)
        return True
    except OSError:
        return False


def stop_process(pid: int) -> bool:
    if pid <= 0:
        return False

    if os.name == "nt":
        result = subprocess.run(
            ["taskkill", "/PID", str(pid), "/F"],
            capture_output=True,
            text=True,
            check=False,
        )
        return result.returncode == 0

    try:
        import signal

        os.kill(pid, signal.SIGTERM)
        return True
    except OSError:
        return False


def format_controller_status_report(
    client: object,
    workdir: Optional[Path] = None,
    current_user_id: Optional[object] = None,
) -> str:
    runtime_workdir = workdir or get_controller_runtime_workdir()
    state = update_controller_runtime_state(client, workdir=runtime_workdir)
    uptime = "unknown"
    started_at = bot.parse_timestamp(state.started_at)
    if started_at is not None:
        uptime = bot.format_duration_compact((bot.datetime.now() - started_at).total_seconds())

    allowed_channels = ", ".join(parse_allowed_channels(CONTROLLER_ALLOWED_CHANNELS))
    heartbeat_path = bot.get_bot_runtime_status_path(bot.get_bot_runtime_workdir())
    heartbeat_exists = heartbeat_path.exists()
    is_start_command_configured = bool(bot.BOT_START_COMMAND)
    is_control_user_ids_configured = bool(bot.parse_control_user_ids(bot.BOT_CONTROL_USER_IDS))
    is_current_user_authorized = (
        bot.is_remote_start_authorized(current_user_id) if current_user_id is not None else False
    )
    return "\n".join(
        [
            "Controller bot: running",
            f"Discord: {'ready' if state.discord_ready else 'not ready'}; uptime {uptime}; latency {state.discord_latency_ms if state.discord_latency_ms is not None else 'n/a'} ms; pid {state.pid}",
            f"Allowed channels: {allowed_channels}",
            f"Status file: {get_controller_status_path(runtime_workdir)}",
            f"BOT_START_COMMAND configured: {format_boolean(is_start_command_configured)}",
            f"BOT_CONTROL_USER_IDS configured: {format_boolean(is_control_user_ids_configured)}",
            f"Current user authorized for !bot-start: {format_boolean(is_current_user_authorized)}",
            f"Expected heartbeat file: {heartbeat_path}",
            f"Heartbeat file exists: {format_boolean(heartbeat_exists)}",
        ]
    )


def classify_managed_bot_state(state: Optional[bot.BotRuntimeState]) -> str:
    if not state:
        return "offline"
    if bot.is_bot_runtime_state_stale(state):
        return "stale"
    if state.discord_ready:
        return "running"
    return "degraded"


def format_managed_bot_status_report(
    workdir: Optional[Path] = None,
    current_user_id: Optional[object] = None,
) -> str:
    runtime_workdir = workdir or bot.get_bot_runtime_workdir()
    heartbeat_path = bot.get_bot_runtime_status_path(runtime_workdir)
    runtime_details = describe_managed_bot_runtime(runtime_workdir)
    state = runtime_details["state"]
    managed_state = classify_managed_bot_state(state)
    if not runtime_details["process_exists"]:
        managed_state = "stale" if state else "offline"
    elif not runtime_details["process_matches"]:
        managed_state = "degraded"
    elif runtime_details["is_active"]:
        managed_state = "running"
    ollama_health = bot.check_ollama_health()
    codex_health = bot.check_codex_health()
    missing_requirements = bot.get_remote_start_missing_requirements()

    last_heartbeat = "none"
    heartbeat_age = "unknown"
    started_at = "unknown"
    last_disconnect = "none recorded"
    last_health = "unknown"
    heartbeat_exists = heartbeat_path.exists()
    if state:
        last_heartbeat = state.last_heartbeat_at
        started_at = state.started_at
        last_disconnect = state.last_disconnect_at or "none recorded"
        last_health = state.last_health_status
        heartbeat_at = bot.parse_timestamp(state.last_heartbeat_at)
        if heartbeat_at is not None:
            heartbeat_age = bot.format_duration_compact((bot.datetime.now() - heartbeat_at).total_seconds())

    is_start_command_configured = bool(bot.BOT_START_COMMAND)
    is_control_user_ids_configured = bool(bot.parse_control_user_ids(bot.BOT_CONTROL_USER_IDS))
    is_current_user_authorized = (
        bot.is_remote_start_authorized(current_user_id) if current_user_id is not None else False
    )
    lines = [
        f"Managed bot status: {managed_state}",
        f"Last heartbeat: {last_heartbeat} ({heartbeat_age} ago)",
        f"Heartbeat stale threshold: {bot.BOT_HEARTBEAT_STALE_SECONDS}s",
        f"Last reported startup: {started_at}",
        f"Last reported health: {last_health}",
        f"Last disconnect: {last_disconnect}",
        f"Ollama: {ollama_health['status']}; {ollama_health['summary']}",
        f"Codex: {codex_health['status']}; {codex_health['summary']}",
        f"BOT_START_COMMAND configured: {format_boolean(is_start_command_configured)}",
        f"BOT_CONTROL_USER_IDS configured: {format_boolean(is_control_user_ids_configured)}",
        f"Current user authorized for !bot-start: {format_boolean(is_current_user_authorized)}",
        f"Recorded PID: {runtime_details['recorded_pid'] or 'none'}",
        f"Recorded PID exists: {format_boolean(bool(runtime_details['process_exists']))}",
        f"Recorded PID matches main bot: {format_boolean(bool(runtime_details['process_matches']))}",
        f"Expected heartbeat file: {heartbeat_path}",
        f"Heartbeat file exists: {format_boolean(heartbeat_exists)}",
    ]

    if missing_requirements:
        lines.append("Remote-start setup still needed:")
        lines.extend(f"- {item}" for item in missing_requirements)
    else:
        lines.append("Remote-start setup: configured")

    return "\n".join(lines)


def wait_for_managed_bot_start_confirmation(
    workdir: Path,
    timeout_seconds: int = 30,
    poll_interval_seconds: int = 5,
) -> tuple[dict[str, object], bool]:
    checks = max(1, timeout_seconds // poll_interval_seconds)
    last_details = describe_managed_bot_runtime(workdir)

    for check_number in range(checks + 1):
        last_details = describe_managed_bot_runtime(workdir)
        if last_details["is_active"]:
            return last_details, True
        if check_number == checks:
            break
        time.sleep(poll_interval_seconds)

    return last_details, False


def run_managed_bot_start(user_id: object, workdir: Optional[Path] = None) -> str:
    runtime_workdir = workdir or bot.get_bot_runtime_workdir()
    heartbeat_path = bot.get_bot_runtime_status_path(runtime_workdir)
    logs_dir = bot.get_main_bot_logs_dir(runtime_workdir)

    if not bot.BOT_START_COMMAND:
        requirement_lines = "\n".join(f"- {item}" for item in bot.summarize_remote_start_requirements())
        return "\n".join(["Remote start is not configured yet.", "", "Requirements:", requirement_lines])

    if not bot.is_remote_start_authorized(user_id):
        return "Remote start is restricted to BOT_CONTROL_USER_IDS."

    current_details = describe_managed_bot_runtime(runtime_workdir)
    if current_details["is_active"]:
        return "The bot heartbeat is already fresh, so no new start command was issued."

    launched_logs: list[Path] = []
    if bot.uses_powershell_main_bot_launcher(bot.BOT_START_COMMAND):
        process_id, stdout_log, stderr_log = bot.start_managed_bot_process(runtime_workdir)
        launched_logs = [stdout_log, stderr_log]
    else:
        process_id = bot.start_detached_process(bot.BOT_START_COMMAND, runtime_workdir)
    updated_details, startup_confirmed = wait_for_managed_bot_start_confirmation(
        runtime_workdir,
        timeout_seconds=30,
        poll_interval_seconds=5,
    )
    updated_state = updated_details["state"]
    heartbeat_age = bot.format_heartbeat_age(updated_state)

    lines = [f"Remote start command dispatched (PID {process_id}).", f"Heartbeat file: {heartbeat_path}"]
    lines.append(f"Current heartbeat age: {heartbeat_age}")
    lines.append(f"Likely log location: {logs_dir}")
    if launched_logs:
        lines.append("Launch log files:")
        lines.extend(f"- {path}" for path in launched_logs)

    if startup_confirmed:
        lines.append("Startup confirmed: the main bot heartbeat is fresh.")
        return "\n".join(lines)

    newest_logs = bot.find_newest_log_files(runtime_workdir)
    if newest_logs:
        lines.append("Newest log files:")
        lines.extend(f"- {path}" for path in newest_logs)
    else:
        lines.append(f"Newest log files: none found in {logs_dir}")
    lines.append(
        "Troubleshooting: the dispatched PID may be only the PowerShell launcher. Confirm the recorded runtime PID exists and matches bot.py, then inspect the newest launcher logs for startup or shutdown details."
    )
    lines.append("Startup not confirmed: the command was dispatched, but the main bot heartbeat is still stale or missing.")
    return "\n".join(lines)


def run_bot_restart(user_id: object, workdir: Optional[Path] = None) -> str:
    runtime_workdir = workdir or bot.get_bot_runtime_workdir()
    heartbeat_path = bot.get_bot_runtime_status_path(runtime_workdir)
    likely_log_location = get_likely_main_bot_log_location(runtime_workdir)

    if not bot.BOT_START_COMMAND:
        requirement_lines = "\n".join(f"- {item}" for item in bot.summarize_remote_start_requirements())
        return "\n".join(["Remote restart is not configured yet.", "", "Requirements:", requirement_lines])

    if not bot.is_remote_start_authorized(user_id):
        return "Remote restart is restricted to BOT_CONTROL_USER_IDS."

    current_state = bot.load_bot_runtime_state(runtime_workdir)
    if not current_state or current_state.pid <= 0:
        return "\n".join(
            [
                "Remote restart aborted: no main bot PID was found in the heartbeat state.",
                f"Heartbeat file: {heartbeat_path}",
                "Use `!bot-start` if the main bot is already down.",
            ]
        )

    current_process = get_process_details(current_state.pid)
    if not is_expected_main_bot_process(current_process, runtime_workdir):
        process_name = str(current_process.get("name", "")) if current_process else "missing"
        command_line = str(current_process.get("command_line", "")) if current_process else "process not found"
        return "\n".join(
            [
                f"Remote restart aborted: PID {current_state.pid} could not be verified as the managed bot process.",
                f"Heartbeat file: {heartbeat_path}",
                f"Observed process name: {process_name or 'unknown'}",
                f"Observed command line: {command_line or 'unknown'}",
                "No process was terminated.",
            ]
        )

    if not stop_process_tree(current_state.pid):
        return "\n".join(
            [
                f"Remote restart failed: unable to stop PID {current_state.pid}.",
                f"Heartbeat file: {heartbeat_path}",
                f"Likely log location: {likely_log_location}",
            ]
        )

    time.sleep(3)
    if get_process_details(current_state.pid):
        return "\n".join(
            [
                f"Remote restart failed: PID {current_state.pid} still appears to be running after the stop request.",
                f"Heartbeat file: {heartbeat_path}",
                f"Likely log location: {likely_log_location}",
            ]
        )

    if bot.uses_powershell_main_bot_launcher(bot.BOT_START_COMMAND):
        dispatched_pid, _, _ = bot.start_managed_bot_process(runtime_workdir)
    else:
        dispatched_pid = bot.start_detached_process(bot.BOT_START_COMMAND, runtime_workdir)
    time.sleep(10)
    updated_state = bot.load_bot_runtime_state(runtime_workdir)
    heartbeat_age = "unknown"
    if updated_state:
        heartbeat_at = bot.parse_timestamp(updated_state.last_heartbeat_at)
        if heartbeat_at is not None:
            heartbeat_age = bot.format_duration_compact((bot.datetime.now() - heartbeat_at).total_seconds())

    lines = [
        f"Remote restart dispatched. Stopped PID: {current_state.pid}. New PID: {dispatched_pid}.",
        f"Heartbeat file: {heartbeat_path}",
        f"Current heartbeat age: {heartbeat_age if updated_state else 'no heartbeat file found'}",
        f"Likely log location: {likely_log_location}",
    ]

    if updated_state and updated_state.discord_ready and not bot.is_bot_runtime_state_stale(updated_state):
        lines.append("Restart confirmed: the main bot heartbeat is fresh.")
        return "\n".join(lines)

    lines.append("Restart not confirmed: the command was dispatched, but the main bot heartbeat is still stale or missing.")
    return "\n".join(lines)


def run_bot_stop(user_id: object, workdir: Optional[Path] = None) -> str:
    runtime_workdir = workdir or bot.get_bot_runtime_workdir()
    heartbeat_path = bot.get_bot_runtime_status_path(runtime_workdir)
    likely_log_location = get_likely_main_bot_log_location(runtime_workdir)

    if not bot.is_remote_start_authorized(user_id):
        return "Remote stop is restricted to BOT_CONTROL_USER_IDS."

    current_state = bot.load_bot_runtime_state(runtime_workdir)
    if not current_state or current_state.pid <= 0:
        return "\n".join(
            [
                "Remote stop aborted: no main bot PID was found in the heartbeat state.",
                f"Heartbeat file: {heartbeat_path}",
            ]
        )

    current_process = get_process_details(current_state.pid)
    if not current_process:
        return "\n".join(
            [
                f"Remote stop aborted: PID {current_state.pid} was recorded, but no running process was found.",
                f"Heartbeat file: {heartbeat_path}",
            ]
        )

    if not is_expected_main_bot_process(current_process, runtime_workdir):
        process_name = str(current_process.get("name", "")) or "unknown"
        command_line = str(current_process.get("command_line", "")) or "unknown"
        return "\n".join(
            [
                f"Remote stop aborted: PID {current_state.pid} could not be verified as the managed bot process.",
                f"Heartbeat file: {heartbeat_path}",
                f"Observed process name: {process_name}",
                f"Observed command line: {command_line}",
                "No process was terminated.",
            ]
        )

    if not stop_process(current_state.pid):
        return "\n".join(
            [
                f"Remote stop failed: unable to stop PID {current_state.pid}.",
                f"Heartbeat file: {heartbeat_path}",
                f"Likely log location: {likely_log_location}",
            ]
        )

    time.sleep(3)
    remaining_process = get_process_details(current_state.pid)
    if remaining_process:
        return "\n".join(
            [
                f"Remote stop failed: PID {current_state.pid} still appears to be running after the stop request.",
                f"Heartbeat file: {heartbeat_path}",
                f"Likely log location: {likely_log_location}",
            ]
        )

    return "\n".join(
        [
            f"Remote stop confirmed: stopped PID {current_state.pid}.",
            f"Heartbeat file: {heartbeat_path}",
            f"Likely log location: {likely_log_location}",
        ]
    )


def run_bot_cleanup(user_id: object, workdir: Optional[Path] = None) -> str:
    runtime_workdir = workdir or bot.get_bot_runtime_workdir()

    if not bot.is_remote_start_authorized(user_id):
        return "Remote cleanup is restricted to BOT_CONTROL_USER_IDS."

    return bot.run_workspace_cleanup(workdir=runtime_workdir)


async def send_text_response(channel, text: str) -> None:
    for chunk in bot.split_for_discord(text):
        await channel.send(f"```text\n{chunk}\n```")


async def run_controller_heartbeat(client: discord.Client) -> None:
    while not client.is_closed():
        await asyncio.to_thread(update_controller_runtime_state, client)
        await asyncio.sleep(CONTROLLER_HEARTBEAT_INTERVAL_SECONDS)


def create_client() -> discord.Client:
    intents = discord.Intents.default()
    intents.message_content = True
    client = discord.Client(intents=intents)
    client.controller_started_at = current_timestamp()
    client.controller_last_disconnect_at = None
    client.controller_heartbeat_task = None

    @client.event
    async def on_ready():
        print(f"Controller logged in as {client.user}")
        existing_task = getattr(client, "controller_heartbeat_task", None)
        if existing_task is None or existing_task.done():
            client.controller_heartbeat_task = asyncio.create_task(run_controller_heartbeat(client))
        await asyncio.to_thread(update_controller_runtime_state, client)

    @client.event
    async def on_disconnect():
        client.controller_last_disconnect_at = current_timestamp()
        await asyncio.to_thread(update_controller_runtime_state, client)

    @client.event
    async def on_message(message):
        if message.author == client.user:
            return

        channel_name = getattr(message.channel, "name", "")
        if not is_allowed_channel(channel_name, parse_allowed_channels(CONTROLLER_ALLOWED_CHANNELS)):
            return

        if message.content.startswith("!controller-status"):
            await message.channel.send("Checking controller status...")
            await send_text_response(message.channel, format_controller_status_report(client, current_user_id=message.author.id))
            return

        if message.content.startswith("!bot-status") or message.content.startswith("!bot-health"):
            await message.channel.send("Checking managed bot status...")
            await send_text_response(message.channel, format_managed_bot_status_report(current_user_id=message.author.id))
            return

        if message.content.startswith("!bot-start"):
            await message.channel.send("Checking managed bot start readiness...")
            start_output = await asyncio.to_thread(run_managed_bot_start, message.author.id)
            await send_text_response(message.channel, start_output)
            return

        if message.content.startswith("!bot-restart"):
            await message.channel.send("Checking managed bot restart readiness...")
            restart_output = await asyncio.to_thread(run_bot_restart, message.author.id)
            await send_text_response(message.channel, restart_output)
            return

        if message.content.startswith("!bot-stop"):
            await message.channel.send("Checking managed bot stop readiness...")
            stop_output = await asyncio.to_thread(run_bot_stop, message.author.id)
            await send_text_response(message.channel, stop_output)
            return

        if message.content.startswith("!bot-cleanup"):
            await message.channel.send("Cleaning the managed bot workspace...")
            cleanup_output = await asyncio.to_thread(run_bot_cleanup, message.author.id)
            await send_text_response(message.channel, cleanup_output)
            return

        if message.content.startswith("!bot-help"):
            await send_text_response(
                message.channel,
                "\n".join(
                    [
                        "Controller commands",
                        "!controller-status - show the controller bot status.",
                        "!bot-status - show the managed bot heartbeat and local service health.",
                        "!bot-start - start the managed bot when the heartbeat is stale or missing.",
                        "!bot-restart - stop the managed bot only when the tracked PID matches bot.py, then start it again.",
                        "!bot-stop - stop the managed bot only when the tracked PID matches bot.py.",
                        "!bot-cleanup - clean transient workspaces and prune retained Codex artifacts for the managed bot workspace.",
                    ]
                ),
            )

    return client


def main() -> None:
    if not CONTROLLER_DISCORD_TOKEN:
        raise ValueError("Missing CONTROLLER_DISCORD_TOKEN in .env file.")

    client = create_client()
    client.run(CONTROLLER_DISCORD_TOKEN)


if __name__ == "__main__":
    main()
