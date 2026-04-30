# Controller Bot Setup

This workspace now supports two separate Discord bot processes:

1. `bot.py`
   The main project bot for `!ask`, `!codex`, `!plan-*`, and the live heartbeat file.
2. `controller_bot.py`
   The always-on controller bot for management commands such as `!bot-status` and `!bot-start`.

## Files You Will Use

- `.env.example`
  Safe template showing every variable you need.
- `.env`
  The real secrets and runtime configuration file. Add your tokens here.
- `scripts/start_main_bot.ps1`
  Launcher used by the controller to start the main bot.
- `scripts/start_controller_bot.ps1`
  Launcher for running the controller bot itself.

## Things You Need From Discord

### 1. Main bot token

- Where to get it:
  Discord Developer Portal -> your main bot application -> Bot -> Reset Token / Copy Token
- Where to put it:
  `.env`
- Variable name:
  `DISCORD_TOKEN`

### 2. Controller bot token

- Where to get it:
  Discord Developer Portal -> create a second bot application for the controller -> Bot -> Reset Token / Copy Token
- Where to put it:
  `.env`
- Variable name:
  `CONTROLLER_DISCORD_TOKEN`

### 3. Your Discord user ID

- Why you need it:
  This authorizes who can run `!bot-start`.
- Where to get it:
  In Discord, enable Developer Mode, then right-click your user and choose Copy User ID.
- Where to put it:
  `.env`
- Variable name:
  `BOT_CONTROL_USER_IDS`
- Format:
  One ID or multiple comma-separated IDs.

### 4. Control channel name

- Why you need it:
  The controller bot should listen in a dedicated channel so it does not overlap with the main bot.
- What to create:
  A Discord text channel such as `bot-control`
- Where to put it:
  `.env`
- Variable name:
  `CONTROLLER_ALLOWED_CHANNELS`

## Discord Portal Settings You Must Enable

Do this for both Discord bot applications:

- Enable the Message Content Intent
- Invite each bot to your server
- Give each bot permission to read messages, send messages, and view the control or chat channels you want it to use

## Things You Need From Other Apps

### Ollama

- Token needed:
  None for local Ollama
- What you do need:
  An installed local model name
- Where to put it:
  `.env`
- Variable name:
  `OLLAMA_MODEL`

### Codex CLI

- Token needed in this repo:
  None
- Important note:
  Codex CLI auth is handled outside this workspace by the Codex CLI itself.
- What you do need in `.env`:
  `CODEX_ENABLED=true`
  `CODEX_WORKDIR=C:\Users\aidan\OneDrive\Desktop\local-discord-agent`

## Recommended `.env` Entries

Start from `.env.example`, then set at least:

```dotenv
DISCORD_TOKEN=...
CONTROLLER_DISCORD_TOKEN=...
BOT_CONTROL_USER_IDS=...
CONTROLLER_ALLOWED_CHANNELS=bot-control
OLLAMA_MODEL=qwen3:4b
CODEX_ENABLED=true
CODEX_WORKDIR=C:\Users\aidan\OneDrive\Desktop\local-discord-agent
BOT_START_COMMAND=powershell.exe -NoLogo -ExecutionPolicy Bypass -File scripts\start_main_bot.ps1
```

## How To Run

### Main bot

```powershell
.venv\Scripts\python.exe bot.py
```

Or:

```powershell
powershell.exe -NoLogo -ExecutionPolicy Bypass -File scripts\start_main_bot.ps1
```

### Controller bot

```powershell
.venv\Scripts\python.exe controller_bot.py
```

Or:

```powershell
powershell.exe -NoLogo -ExecutionPolicy Bypass -File scripts\start_controller_bot.ps1
```

## Controller Commands

- `!controller-status`
  Shows whether the controller bot itself is up.
- `!bot-status`
  Shows the main bot heartbeat status plus local Ollama and Codex readiness.
- `!bot-start`
  Starts the main bot if the heartbeat is stale or missing and your user ID is authorized.
- `!bot-help`
  Lists controller commands.

## Important Deployment Note

For real offline recovery, the controller bot must stay online even when the main bot is down. In practice, that means the controller process should be hosted by something persistent such as:

- Windows Task Scheduler
- NSSM / a Windows service wrapper
- a persistent terminal multiplexer session
- another always-on machine or VM

If both bots stop, no Discord command can restart either one.
