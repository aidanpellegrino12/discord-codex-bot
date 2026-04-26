import unittest
from pathlib import Path
from unittest.mock import patch
import shutil
import uuid

import bot


class BotCommandTests(unittest.TestCase):
    def test_decode_process_output_handles_non_utf8_bytes(self):
        raw = b"line one\x9dline two"

        decoded = bot.decode_process_output(raw)

        self.assertIn("line one", decoded)
        self.assertIn("line two", decoded)

    @patch("bot.shutil.which")
    def test_build_codex_command_adds_non_git_flag(self, mock_which):
        mock_which.side_effect = [r"C:\codex.cmd"]

        command = bot.build_codex_command(output_file="result.txt")

        self.assertEqual(command[0], r"C:\codex.cmd")
        self.assertIn("--skip-git-repo-check", command)
        self.assertIn("--sandbox", command)
        self.assertIn("--ask-for-approval", command)
        self.assertIn("--output-last-message", command)
        self.assertIn("result.txt", command)
        self.assertEqual(command[-1], "-")

    def test_split_for_discord_breaks_long_text(self):
        text = ("line\n" * 800).strip()

        chunks = bot.split_for_discord(text, limit=100)

        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(chunk) <= 100 for chunk in chunks))

    def test_parse_loop_command_defaults_interval(self):
        minutes, interval, prompt = bot.parse_loop_command("5 inspect the workspace")

        self.assertEqual(minutes, 5.0)
        self.assertEqual(interval, 60)
        self.assertEqual(prompt, "inspect the workspace")

    def test_parse_loop_command_allows_fractional_minutes(self):
        minutes, interval, prompt = bot.parse_loop_command("0.25 10 inspect the workspace")

        self.assertEqual(minutes, 0.25)
        self.assertEqual(interval, 10)
        self.assertEqual(prompt, "inspect the workspace")

    def test_parse_loop_command_rejects_zero_minutes(self):
        with self.assertRaisesRegex(ValueError, "greater than 0 minutes"):
            bot.parse_loop_command("0 inspect the workspace")

    def test_get_loop_iteration_timeout_caps_to_remaining_budget(self):
        with patch.object(bot, "CODEX_TIMEOUT_SECONDS", 600):
            timeout = bot.get_loop_iteration_timeout(seconds_remaining=7, interval_seconds=30)

        self.assertEqual(timeout, 5)

    def test_get_loop_iteration_timeout_has_safe_minimum(self):
        with patch.object(bot, "CODEX_TIMEOUT_SECONDS", 600):
            timeout = bot.get_loop_iteration_timeout(seconds_remaining=3, interval_seconds=1)

        self.assertEqual(timeout, 1)

    def test_build_fallback_final_report_uses_progress_and_snapshot(self):
        report = bot.build_fallback_final_report(["Iteration 1\nCompleted setup"], "snapshot text")

        self.assertIn("Completed setup", report)
        self.assertIn("snapshot text", report)
        self.assertIn("fallback report", report)

    def test_build_codex_prompt_mentions_local_venv(self):
        prompt = bot.build_codex_prompt("inspect files")

        self.assertIn(".venv\\Scripts\\python.exe", prompt)
        self.assertIn("inspect files", prompt)

    @patch("bot.run_codex_prompt")
    @patch("bot.get_repo_snapshot")
    def test_run_codex_plan_uses_repo_snapshot(self, mock_snapshot, mock_run_codex_prompt):
        mock_snapshot.return_value = "snapshot"
        mock_run_codex_prompt.return_value = "plan"

        with patch.object(bot, "CODEX_WORKDIR", str(Path.cwd())):
            output = bot.run_codex_plan("ship the feature")

        self.assertEqual(output, "plan")
        self.assertIn("Create an implementation plan", mock_run_codex_prompt.call_args.args[0])
        self.assertIn("snapshot", mock_run_codex_prompt.call_args.args[0])

    def test_summarize_iteration_for_discord_is_compact(self):
        summary = bot.summarize_iteration_for_discord(2, "1. Done\n\nChanged files\n\nNext action\nMore text")

        self.assertIn("Iteration 2 complete.", summary)
        self.assertIn("Changed files", summary)

    @patch("bot.run_codex_prompt")
    @patch("bot.write_loop_metadata")
    @patch("bot.write_loop_artifact")
    @patch("bot.create_loop_run_dir")
    @patch("bot.get_repo_snapshot")
    @patch("bot.time.sleep")
    @patch("bot.time.time")
    def test_run_codex_loop_collects_iterations(
        self,
        mock_time,
        mock_sleep,
        mock_get_repo_snapshot,
        mock_create_loop_run_dir,
        mock_write_loop_artifact,
        mock_write_loop_metadata,
        mock_run_codex_prompt,
    ):
        mock_time.side_effect = [0, 1, 2, 2, 4, 5, 5]
        mock_create_loop_run_dir.return_value = Path("loop-run")
        mock_get_repo_snapshot.side_effect = ["snapshot one", "snapshot two", "final snapshot"]
        mock_run_codex_prompt.side_effect = ["first result", "second result", "final report"]
        progress_updates: list[str] = []

        report = bot.run_codex_loop(
            "inspect files",
            duration_minutes=0.1,
            interval_seconds=3,
            progress_callback=progress_updates.append,
        )

        self.assertIn("Iteration 1", report)
        self.assertIn("Iteration 2", report)
        self.assertIn("first result", report)
        self.assertIn("second result", report)
        self.assertIn("Final report", report)
        self.assertIn("final report", report)
        self.assertIn("Run artifacts: loop-run", report)
        self.assertEqual(mock_sleep.call_count, 1)
        self.assertEqual(mock_run_codex_prompt.call_args_list[0].kwargs["timeout_seconds"], 2)
        self.assertEqual(mock_run_codex_prompt.call_args_list[1].kwargs["timeout_seconds"], 1)
        self.assertEqual(len(progress_updates), 2)
        self.assertGreaterEqual(mock_write_loop_artifact.call_count, 4)
        mock_write_loop_metadata.assert_called_once()

    @patch("bot.run_codex_prompt")
    @patch("bot.write_loop_metadata")
    @patch("bot.write_loop_artifact")
    @patch("bot.create_loop_run_dir")
    @patch("bot.get_repo_snapshot")
    @patch("bot.time.time")
    def test_run_codex_loop_uses_fallback_final_report_on_timeout(
        self,
        mock_time,
        mock_get_repo_snapshot,
        mock_create_loop_run_dir,
        mock_write_loop_artifact,
        mock_write_loop_metadata,
        mock_run_codex_prompt,
    ):
        mock_time.side_effect = [0, 1, 2, 2]
        mock_create_loop_run_dir.return_value = Path("loop-run")
        mock_get_repo_snapshot.side_effect = ["snapshot one", "final snapshot"]
        mock_run_codex_prompt.side_effect = ["first result", "Codex timed out after 30 seconds."]

        report = bot.run_codex_loop("inspect files", duration_minutes=0.1, interval_seconds=5)

        self.assertIn("fallback report", report)
        self.assertIn("final snapshot", report)

    def test_create_loop_run_dir_creates_unique_folder(self):
        workdir = Path.cwd() / f"test-workdir-{uuid.uuid4().hex}"
        workdir.mkdir()

        first = bot.create_loop_run_dir(workdir)
        second = bot.create_loop_run_dir(workdir)

        self.assertTrue(first.exists())
        self.assertTrue(second.exists())
        self.assertNotEqual(first, second)


if __name__ == "__main__":
    unittest.main()
