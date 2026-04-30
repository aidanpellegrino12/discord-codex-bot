import shutil
import unittest
import uuid
from pathlib import Path
from unittest.mock import Mock, patch

import bot
import controller_bot


class ControllerBotTests(unittest.TestCase):
    def make_workspace(self) -> Path:
        root = bot.ensure_test_workspace_dir(Path.cwd())
        workdir = root / f"controller-case-{uuid.uuid4().hex}"
        workdir.mkdir(parents=True, exist_ok=False)
        self.addCleanup(lambda: shutil.rmtree(workdir, ignore_errors=True))
        return workdir

    def test_parse_allowed_channels_uses_default_when_empty(self):
        self.assertEqual(controller_bot.parse_allowed_channels(""), ["bot-control"])

    def test_parse_allowed_channels_splits_csv(self):
        self.assertEqual(
            controller_bot.parse_allowed_channels("bot-control, ops-room"),
            ["bot-control", "ops-room"],
        )

    def test_classify_managed_bot_state_reports_offline_without_status_file(self):
        self.assertEqual(controller_bot.classify_managed_bot_state(None), "offline")

    def test_classify_managed_bot_state_reports_running_when_heartbeat_is_fresh(self):
        state = bot.BotRuntimeState(
            pid=123,
            started_at="2026-04-28 16:00:00",
            last_heartbeat_at=bot.current_timestamp(),
            discord_ready=True,
        )

        self.assertEqual(controller_bot.classify_managed_bot_state(state), "running")

    @patch("controller_bot.get_process_details")
    def test_describe_managed_bot_runtime_marks_missing_pid_as_inactive_even_with_fresh_heartbeat(self, mock_get_process_details):
        workdir = self.make_workspace()
        bot.write_bot_runtime_state(
            workdir,
            bot.BotRuntimeState(
                pid=14076,
                started_at="2026-04-28 19:32:10",
                last_heartbeat_at=bot.current_timestamp(),
                discord_ready=True,
            ),
        )
        mock_get_process_details.return_value = None

        details = controller_bot.describe_managed_bot_runtime(workdir)

        self.assertTrue(details["heartbeat_fresh"])
        self.assertFalse(details["process_exists"])
        self.assertFalse(details["is_active"])

    def test_is_expected_main_bot_process_matches_python_bot_command(self):
        workdir = self.make_workspace()
        details = {
            "pid": 123,
            "name": "python.exe",
            "command_line": f'"{workdir}\\.venv\\Scripts\\python.exe" "{workdir}\\bot.py"',
        }

        self.assertTrue(controller_bot.is_expected_main_bot_process(details, workdir))

    @patch("controller_bot.get_process_details")
    @patch("controller_bot.bot.shutil.which")
    @patch("controller_bot.bot.requests.get")
    def test_format_managed_bot_status_report_uses_runtime_file(self, mock_get, mock_which, mock_get_process_details):
        response = Mock()
        response.json.return_value = {"models": [{"name": bot.OLLAMA_MODEL}]}
        response.raise_for_status.return_value = None
        mock_get.return_value = response
        mock_which.side_effect = [r"C:\codex.cmd"]
        workdir = self.make_workspace()
        mock_get_process_details.return_value = {
            "pid": 321,
            "name": "python.exe",
            "command_line": f'"{workdir}\\.venv\\Scripts\\python.exe" "{workdir}\\bot.py"',
        }
        bot.write_bot_runtime_state(
            workdir,
            bot.BotRuntimeState(
                pid=321,
                started_at="2026-04-28 16:00:00",
                last_heartbeat_at=bot.current_timestamp(),
                discord_ready=True,
                last_health_status="healthy",
            ),
        )

        with patch.object(bot, "CODEX_ENABLED", True), patch.object(bot, "CODEX_WORKDIR", str(workdir)), patch.object(
            bot, "BOT_START_COMMAND", ".venv\\Scripts\\python.exe bot.py"
        ), patch.object(bot, "BOT_CONTROL_USER_IDS", "123"):
            report = controller_bot.format_managed_bot_status_report(workdir=workdir, current_user_id="123")

        self.assertIn("Managed bot status: running", report)
        self.assertIn("Ollama: healthy", report)
        self.assertIn("Codex: healthy", report)
        self.assertIn("Remote-start setup: configured", report)
        self.assertIn("BOT_START_COMMAND configured: yes", report)
        self.assertIn("BOT_CONTROL_USER_IDS configured: yes", report)
        self.assertIn("Current user authorized for !bot-start: yes", report)
        self.assertIn("Recorded PID: 321", report)
        self.assertIn("Recorded PID exists: yes", report)
        self.assertIn("Recorded PID matches main bot: yes", report)
        self.assertIn(f"Expected heartbeat file: {bot.get_bot_runtime_status_path(workdir)}", report)
        self.assertIn("Heartbeat file exists: yes", report)
        self.assertIn(f"Heartbeat stale threshold: {bot.BOT_HEARTBEAT_STALE_SECONDS}s", report)

    def test_format_controller_status_report_writes_status_file(self):
        class FakeClient:
            latency = 0.05
            controller_started_at = "2026-04-28 16:00:00"
            controller_last_disconnect_at = None

            def is_ready(self):
                return True

        workdir = self.make_workspace()
        with patch.object(controller_bot, "CONTROLLER_ALLOWED_CHANNELS", "bot-control,ops-room"), patch.object(
            bot, "BOT_START_COMMAND", ".venv\\Scripts\\python.exe bot.py"
        ), patch.object(bot, "BOT_CONTROL_USER_IDS", "123"):
            report = controller_bot.format_controller_status_report(
                FakeClient(),
                workdir=workdir,
                current_user_id="123",
            )

        self.assertIn("Controller bot: running", report)
        self.assertIn("Allowed channels: bot-control, ops-room", report)
        self.assertIn("BOT_START_COMMAND configured: yes", report)
        self.assertIn("BOT_CONTROL_USER_IDS configured: yes", report)
        self.assertIn("Current user authorized for !bot-start: yes", report)
        self.assertIn(f"Expected heartbeat file: {bot.get_bot_runtime_status_path(bot.get_bot_runtime_workdir())}", report)
        self.assertTrue(
            (workdir / controller_bot.CONTROLLER_RUNTIME_DIRNAME / controller_bot.CONTROLLER_STATUS_FILE).exists()
        )

    @patch("controller_bot.time.sleep")
    @patch("controller_bot.bot.start_managed_bot_process")
    @patch("controller_bot.get_process_details")
    @patch("controller_bot.bot.find_newest_log_files")
    def test_run_managed_bot_start_restarts_when_heartbeat_is_fresh_but_pid_is_missing(
        self,
        mock_find_newest_log_files,
        mock_get_process_details,
        mock_start_managed_bot_process,
        mock_sleep,
    ):
        workdir = self.make_workspace()
        bot.write_bot_runtime_state(
            workdir,
            bot.BotRuntimeState(
                pid=14076,
                started_at="2026-04-28 19:32:10",
                last_heartbeat_at=bot.current_timestamp(),
                discord_ready=True,
            ),
        )
        mock_get_process_details.side_effect = [None] * 16
        mock_find_newest_log_files.return_value = [workdir / "logs" / "main-bot-latest.stderr.log"]
        mock_start_managed_bot_process.return_value = (
            12472,
            workdir / "logs" / "main-bot-new.stdout.log",
            workdir / "logs" / "main-bot-new.stderr.log",
        )

        with patch.object(bot, "BOT_START_COMMAND", "powershell.exe -File scripts\\start_main_bot.ps1"), patch.object(
            bot, "BOT_CONTROL_USER_IDS", "123"
        ):
            result = controller_bot.run_managed_bot_start("123", workdir=workdir)

        self.assertIn("Remote start command dispatched (PID 12472).", result)
        self.assertIn("Launch log files:", result)
        self.assertIn("Startup not confirmed", result)
        self.assertIn("Newest log files:", result)
        self.assertNotIn("already fresh", result)
        mock_start_managed_bot_process.assert_called_once_with(workdir)
        self.assertEqual([call.args[0] for call in mock_sleep.call_args_list], [5, 5, 5, 5, 5, 5])

    def test_run_bot_restart_rejects_unauthorized_user(self):
        with patch.object(bot, "BOT_START_COMMAND", ".venv\\Scripts\\python.exe bot.py"), patch.object(
            bot, "BOT_CONTROL_USER_IDS", "42"
        ):
            result = controller_bot.run_bot_restart("123", workdir=self.make_workspace())

        self.assertEqual(result, "Remote restart is restricted to BOT_CONTROL_USER_IDS.")

    def test_run_bot_stop_rejects_unauthorized_user(self):
        with patch.object(bot, "BOT_CONTROL_USER_IDS", "42"):
            result = controller_bot.run_bot_stop("123", workdir=self.make_workspace())

        self.assertEqual(result, "Remote stop is restricted to BOT_CONTROL_USER_IDS.")

    def test_run_bot_cleanup_rejects_unauthorized_user(self):
        with patch.object(bot, "BOT_CONTROL_USER_IDS", "42"):
            result = controller_bot.run_bot_cleanup("123", workdir=self.make_workspace())

        self.assertEqual(result, "Remote cleanup is restricted to BOT_CONTROL_USER_IDS.")

    @patch("controller_bot.bot.run_workspace_cleanup")
    def test_run_bot_cleanup_uses_managed_workdir(self, mock_run_workspace_cleanup):
        workdir = self.make_workspace()
        mock_run_workspace_cleanup.return_value = "Workspace cleanup completed."

        with patch.object(bot, "BOT_CONTROL_USER_IDS", "123"):
            result = controller_bot.run_bot_cleanup("123", workdir=workdir)

        self.assertEqual(result, "Workspace cleanup completed.")
        mock_run_workspace_cleanup.assert_called_once_with(workdir=workdir)

    def test_run_bot_stop_reports_missing_pid_state(self):
        workdir = self.make_workspace()

        with patch.object(bot, "BOT_CONTROL_USER_IDS", "123"):
            result = controller_bot.run_bot_stop("123", workdir=workdir)

        self.assertIn("no main bot PID was found", result)
        self.assertIn(str(bot.get_bot_runtime_status_path(workdir)), result)

    @patch("controller_bot.get_process_details")
    def test_run_bot_stop_refuses_unverified_process(self, mock_get_process_details):
        workdir = self.make_workspace()
        bot.write_bot_runtime_state(
            workdir,
            bot.BotRuntimeState(
                pid=999,
                started_at="2026-04-28 16:00:00",
                last_heartbeat_at=bot.current_timestamp(),
                discord_ready=True,
            ),
        )
        mock_get_process_details.return_value = {
            "pid": 999,
            "name": "python.exe",
            "command_line": '"C:\\other\\python.exe" "C:\\other\\not_bot.py"',
        }

        with patch.object(bot, "BOT_CONTROL_USER_IDS", "123"):
            result = controller_bot.run_bot_stop("123", workdir=workdir)

        self.assertIn("could not be verified as the managed bot process", result)
        self.assertIn("No process was terminated.", result)

    @patch("controller_bot.time.sleep")
    @patch("controller_bot.stop_process")
    @patch("controller_bot.get_process_details")
    def test_run_bot_stop_reports_success_after_verified_stop(self, mock_get_process_details, mock_stop_process, mock_sleep):
        workdir = self.make_workspace()
        bot.write_bot_runtime_state(
            workdir,
            bot.BotRuntimeState(
                pid=999,
                started_at="2026-04-28 16:00:00",
                last_heartbeat_at=bot.current_timestamp(),
                discord_ready=True,
            ),
        )
        mock_get_process_details.side_effect = [
            {
                "pid": 999,
                "name": "python.exe",
                "command_line": f'"{workdir}\\.venv\\Scripts\\python.exe" "{workdir}\\bot.py"',
            },
            None,
        ]
        mock_stop_process.return_value = True

        with patch.object(bot, "BOT_CONTROL_USER_IDS", "123"):
            result = controller_bot.run_bot_stop("123", workdir=workdir)

        self.assertIn("Remote stop confirmed: stopped PID 999.", result)
        self.assertIn(str(bot.get_bot_runtime_status_path(workdir)), result)
        self.assertIn(str(controller_bot.get_likely_main_bot_log_location(workdir)), result)
        mock_stop_process.assert_called_once_with(999)
        mock_sleep.assert_called_once_with(3)

    @patch("controller_bot.get_process_details")
    def test_run_bot_restart_refuses_unverified_process(self, mock_get_process_details):
        workdir = self.make_workspace()
        bot.write_bot_runtime_state(
            workdir,
            bot.BotRuntimeState(
                pid=999,
                started_at="2026-04-28 16:00:00",
                last_heartbeat_at=bot.current_timestamp(),
                discord_ready=True,
            ),
        )
        mock_get_process_details.return_value = {
            "pid": 999,
            "name": "python.exe",
            "command_line": '"C:\\other\\python.exe" "C:\\other\\something_else.py"',
        }

        with patch.object(bot, "BOT_START_COMMAND", ".venv\\Scripts\\python.exe bot.py"), patch.object(
            bot, "BOT_CONTROL_USER_IDS", "123"
        ):
            result = controller_bot.run_bot_restart("123", workdir=workdir)

        self.assertIn("could not be verified as the managed bot process", result)
        self.assertIn("No process was terminated.", result)

    @patch("controller_bot.time.sleep")
    @patch("controller_bot.bot.start_detached_process")
    @patch("controller_bot.stop_process_tree")
    @patch("controller_bot.get_process_details")
    @patch("controller_bot.bot.load_bot_runtime_state")
    def test_run_bot_restart_reports_success_when_heartbeat_becomes_fresh(
        self,
        mock_load_state,
        mock_get_process_details,
        mock_stop_process_tree,
        mock_start_detached_process,
        mock_sleep,
    ):
        workdir = self.make_workspace()
        stale_state = bot.BotRuntimeState(
            pid=999,
            started_at="2026-04-28 16:00:00",
            last_heartbeat_at="2026-04-28 15:00:00",
            discord_ready=True,
        )
        fresh_state = bot.BotRuntimeState(
            pid=4321,
            started_at="2026-04-28 16:10:00",
            last_heartbeat_at=bot.current_timestamp(),
            discord_ready=True,
        )
        mock_load_state.side_effect = [stale_state, fresh_state]
        mock_get_process_details.side_effect = [
            {
                "pid": 999,
                "name": "python.exe",
                "command_line": f'"{workdir}\\.venv\\Scripts\\python.exe" "{workdir}\\bot.py"',
            },
            None,
        ]
        mock_stop_process_tree.return_value = True
        mock_start_detached_process.return_value = 4321

        with patch.object(bot, "BOT_START_COMMAND", ".venv\\Scripts\\python.exe bot.py"), patch.object(
            bot, "BOT_CONTROL_USER_IDS", "123"
        ):
            result = controller_bot.run_bot_restart("123", workdir=workdir)

        self.assertIn("Remote restart dispatched. Stopped PID: 999. New PID: 4321.", result)
        self.assertIn("Restart confirmed", result)
        self.assertIn(f"Heartbeat file: {bot.get_bot_runtime_status_path(workdir)}", result)
        self.assertIn(f"Likely log location: {controller_bot.get_likely_main_bot_log_location(workdir)}", result)
        self.assertEqual([call.args[0] for call in mock_sleep.call_args_list], [3, 10])


if __name__ == "__main__":
    unittest.main()
