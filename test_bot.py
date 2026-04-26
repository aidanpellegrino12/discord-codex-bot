import json
import shutil
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import bot


class BotCommandTests(unittest.TestCase):
    def make_workspace(self) -> Path:
        root = bot.ensure_test_workspace_dir(Path.cwd())
        workdir = root / f"case-{uuid.uuid4().hex}"
        workdir.mkdir(parents=True, exist_ok=False)
        self.addCleanup(lambda: shutil.rmtree(workdir, ignore_errors=True))
        return workdir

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

    def test_get_loop_iteration_timeout_returns_zero_when_budget_too_small(self):
        with patch.object(bot, "MIN_LOOP_ITERATION_TIMEOUT_SECONDS", 20), patch.object(
            bot, "MIN_FINALIZATION_SECONDS", 10
        ):
            timeout = bot.get_loop_iteration_timeout(seconds_remaining=25, interval_seconds=30)

        self.assertEqual(timeout, 0)

    def test_get_loop_iteration_timeout_uses_interval_cap_when_budget_allows(self):
        with patch.object(bot, "MIN_LOOP_ITERATION_TIMEOUT_SECONDS", 20), patch.object(
            bot, "MIN_FINALIZATION_SECONDS", 10
        ):
            timeout = bot.get_loop_iteration_timeout(seconds_remaining=45, interval_seconds=30)

        self.assertEqual(timeout, 30)

    def test_build_fallback_final_report_uses_progress_and_snapshot(self):
        report = bot.build_fallback_final_report(["Iteration 1\nCompleted setup"], "snapshot text")

        self.assertIn("Completed setup", report)
        self.assertIn("snapshot text", report)
        self.assertIn("fallback report", report)

    def test_parse_structured_iteration_result_reads_json(self):
        raw = json.dumps(
            {
                "work_completed": "updated the loop state",
                "blockers": ["none"],
                "next_action": "run validation",
                "validation_status": "not_run",
                "validation_command": ".venv\\Scripts\\python.exe -m unittest -v",
            }
        )

        parsed = bot.parse_structured_iteration_result(raw)

        self.assertEqual(parsed["work_completed"], "updated the loop state")
        self.assertEqual(parsed["blockers"], ["none"])

    def test_apply_iteration_result_marks_timeout_explicitly(self):
        iteration = bot.LoopIterationState(1, 30, 20, "snapshot", "prompt")

        bot.apply_iteration_result(iteration, "Codex timed out after 20 seconds.")

        self.assertEqual(iteration.status, "timed_out")
        self.assertTrue(iteration.blockers)
        self.assertIn("Increase loop duration", iteration.next_action)

    def test_apply_iteration_result_populates_structured_fields(self):
        iteration = bot.LoopIterationState(1, 30, 20, "snapshot", "prompt")
        raw = json.dumps(
            {
                "work_completed": "built structured loop state",
                "blockers": ["none"],
                "next_action": "run validation",
                "validation_status": "passed",
                "validation_command": ".venv\\Scripts\\python.exe -m unittest -v",
            }
        )

        bot.apply_iteration_result(iteration, raw)

        self.assertEqual(iteration.status, "completed")
        self.assertEqual(iteration.work_completed, "built structured loop state")
        self.assertEqual(iteration.next_action, "run validation")
        self.assertEqual(iteration.validation_status, "passed")

    def test_loop_run_state_context_payload_is_compact_and_structured(self):
        state = bot.LoopRunState(task="improve loop state", duration_minutes=1.0, interval_seconds=30)
        state.iterations.extend(
            [
                bot.LoopIterationState(
                    1,
                    30,
                    20,
                    "snapshot 1",
                    "prompt 1",
                    status="completed",
                    result="raw 1",
                    work_completed="made change one",
                    blockers=["none"],
                    next_action="validate",
                    validation_status="passed",
                ),
                bot.LoopIterationState(
                    2,
                    20,
                    20,
                    "snapshot 2",
                    "prompt 2",
                    status="timed_out",
                    result="raw 2",
                    blockers=["timeout"],
                    next_action="retry with more time",
                ),
            ]
        )

        payload = state.context_payload()

        self.assertEqual(len(payload["recent_iterations"]), 2)
        self.assertIn("timeout", payload["active_blockers"])
        self.assertEqual(payload["recommended_next_action"], "retry with more time")

    def test_build_codex_prompt_mentions_local_venv(self):
        prompt = bot.build_codex_prompt("inspect files")

        self.assertIn(".venv\\Scripts\\python.exe", prompt)
        self.assertIn("inspect files", prompt)

    @patch("bot.get_repo_snapshot")
    def test_build_loop_iteration_prompt_requests_json_only(self, mock_snapshot):
        mock_snapshot.return_value = "snapshot"
        run_state = bot.LoopRunState(task="improve loop state", duration_minutes=1.0, interval_seconds=30)
        iteration = bot.LoopIterationState(1, 40, 20, "snapshot", "")

        prompt = bot.build_loop_iteration_prompt("improve loop state", run_state, iteration)

        self.assertIn("Return JSON only", prompt)
        self.assertIn('"work_completed"', prompt)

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
        summary = bot.summarize_iteration_for_discord(
            2, "1. Done\n\nChanged files\n\nNext action\nMore text"
        )

        self.assertIn("Iteration 2 complete.", summary)
        self.assertIn("Changed files", summary)

    def test_build_loop_summary_uses_structured_run_state(self):
        state = bot.LoopRunState(task="inspect files", duration_minutes=0.5, interval_seconds=15)
        state.iterations.append(
            bot.LoopIterationState(
                1,
                20,
                10,
                "snapshot",
                "prompt",
                status="completed",
                result="raw result",
                work_completed="iteration result",
                next_action="keep going",
            )
        )
        state.final_report = "final report"

        summary = bot.build_loop_summary(state, Path("loop-run"))

        self.assertIn("Codex loop finished after 1 iteration(s)", summary)
        self.assertIn("Work completed: iteration result", summary)
        self.assertIn("Final report\nfinal report", summary)

    @patch("bot.run_codex_prompt")
    @patch("bot.write_loop_state")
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
        mock_write_loop_state,
        mock_run_codex_prompt,
    ):
        mock_time.side_effect = [0, 1, 2, 2, 4, 5, 11]
        mock_create_loop_run_dir.return_value = Path("loop-run")
        mock_get_repo_snapshot.side_effect = ["snapshot one", "snapshot two", "final snapshot"]
        mock_run_codex_prompt.side_effect = [
            json.dumps(
                {
                    "work_completed": "completed step one",
                    "blockers": [],
                    "next_action": "continue",
                    "validation_status": "not_run",
                    "validation_command": "",
                }
            ),
            json.dumps(
                {
                    "work_completed": "completed step two",
                    "blockers": ["needs review"],
                    "next_action": "finalize",
                    "validation_status": "passed",
                    "validation_command": ".venv\\Scripts\\python.exe -m unittest -v",
                }
            ),
            "final report",
        ]
        progress_updates: list[str] = []

        with patch.object(bot, "MIN_LOOP_ITERATION_TIMEOUT_SECONDS", 1), patch.object(
            bot, "MIN_FINALIZATION_SECONDS", 1
        ):
            report = bot.run_codex_loop(
                "inspect files",
                duration_minutes=0.2,
                interval_seconds=3,
                progress_callback=progress_updates.append,
            )

        self.assertIn("Iteration 1", report)
        self.assertIn("Iteration 2", report)
        self.assertIn("completed step one", report)
        self.assertIn("completed step two", report)
        self.assertIn("Final report", report)
        self.assertIn("final report", report)
        self.assertIn("Run artifacts: loop-run", report)
        self.assertEqual(mock_sleep.call_count, 1)
        self.assertEqual(mock_run_codex_prompt.call_args_list[0].kwargs["timeout_seconds"], 3)
        self.assertEqual(mock_run_codex_prompt.call_args_list[1].kwargs["timeout_seconds"], 3)
        self.assertEqual(len(progress_updates), 2)
        self.assertGreaterEqual(mock_write_loop_artifact.call_count, 4)
        self.assertGreaterEqual(mock_write_loop_state.call_count, 6)
        mock_write_loop_metadata.assert_called_once()

    @patch("bot.run_codex_prompt")
    @patch("bot.write_loop_state")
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
        mock_write_loop_state,
        mock_run_codex_prompt,
    ):
        mock_time.side_effect = [0, 1, 2, 2]
        mock_create_loop_run_dir.return_value = Path("loop-run")
        mock_get_repo_snapshot.side_effect = ["snapshot one", "final snapshot"]
        mock_run_codex_prompt.side_effect = [
            json.dumps(
                {
                    "work_completed": "completed setup",
                    "blockers": [],
                    "next_action": "continue",
                    "validation_status": "not_run",
                    "validation_command": "",
                }
            ),
            "Codex timed out after 30 seconds.",
        ]

        with patch.object(bot, "MIN_LOOP_ITERATION_TIMEOUT_SECONDS", 1), patch.object(
            bot, "MIN_FINALIZATION_SECONDS", 1
        ):
            report = bot.run_codex_loop("inspect files", duration_minutes=0.1, interval_seconds=5)

        self.assertIn("fallback report", report)
        self.assertIn("final snapshot", report)

    def test_write_loop_state_persists_structured_json(self):
        workdir = self.make_workspace()
        run_dir = bot.create_loop_run_dir(workdir)
        state = bot.LoopRunState(task="improve loop state", duration_minutes=1.0, interval_seconds=30)
        state.iterations.append(
            bot.LoopIterationState(
                number=1,
                seconds_remaining=45,
                timeout_seconds=15,
                repo_snapshot="snapshot",
                prompt="prompt",
                status="completed",
                result="iteration result",
                work_completed="updated the state model",
                blockers=["none"],
                next_action="run validation",
                validation_status="passed",
                validation_command=".venv\\Scripts\\python.exe -m unittest -v",
            )
        )
        state.final_report = "final report"

        bot.write_loop_state(run_dir, state)

        data = json.loads((run_dir / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(data["task"], "improve loop state")
        self.assertEqual(data["iterations"][0]["work_completed"], "updated the state model")
        self.assertEqual(data["final_report"], "final report")

    def test_load_loop_state_reads_structured_json(self):
        workdir = self.make_workspace()
        run_dir = bot.create_loop_run_dir(workdir)
        state = bot.LoopRunState(task="improve loop state", duration_minutes=1.0, interval_seconds=30)
        state.iterations.append(
            bot.LoopIterationState(
                number=1,
                seconds_remaining=45,
                timeout_seconds=15,
                repo_snapshot="snapshot",
                prompt="prompt",
                status="completed",
                result="iteration result",
                work_completed="updated the state model",
                blockers=["none"],
                next_action="run validation",
                validation_status="passed",
                validation_command=".venv\\Scripts\\python.exe -m unittest -v",
            )
        )
        state.final_report = "final report"
        state.final_snapshot = "final snapshot"
        bot.write_loop_state(run_dir, state)

        loaded = bot.load_loop_state(run_dir)

        self.assertEqual(loaded.task, "improve loop state")
        self.assertEqual(len(loaded.iterations), 1)
        self.assertEqual(loaded.iterations[0].work_completed, "updated the state model")
        self.assertEqual(loaded.final_report, "final report")
        self.assertEqual(loaded.final_snapshot, "final snapshot")

    def test_load_loop_state_falls_back_to_legacy_artifacts(self):
        workdir = self.make_workspace()
        run_dir = bot.create_loop_run_dir(workdir)
        bot.write_loop_metadata(
            run_dir,
            {
                "task": "improve loop state",
                "duration_minutes": 1.0,
                "interval_seconds": 30,
                "started_at": "2026-04-25 20:00:00",
            },
        )
        bot.write_loop_artifact(run_dir, "iteration-01-snapshot.txt", "snapshot")
        bot.write_loop_artifact(run_dir, "iteration-01-result.txt", "iteration result")
        bot.write_loop_artifact(run_dir, "final-snapshot.txt", "final snapshot")

        loaded = bot.load_loop_state(run_dir)

        self.assertEqual(loaded.task, "improve loop state")
        self.assertEqual(loaded.status, "running")
        self.assertEqual(len(loaded.iterations), 1)
        self.assertEqual(loaded.iterations[0].repo_snapshot, "snapshot")
        self.assertEqual(loaded.iterations[0].result, "iteration result")
        self.assertEqual(loaded.final_snapshot, "final snapshot")
        self.assertEqual(loaded.final_report, "")

    def test_create_loop_run_dir_creates_unique_folder(self):
        workdir = self.make_workspace()

        first = bot.create_loop_run_dir(workdir)
        second = bot.create_loop_run_dir(workdir)

        self.assertTrue(first.exists())
        self.assertTrue(second.exists())
        self.assertNotEqual(first, second)

    @patch("bot.remove_directory")
    def test_cleanup_workspace_artifacts_tracks_cleanup_attempts(self, mock_remove_directory):
        workdir = self.make_workspace()
        legacy_dir = workdir / "test-workdir-legacy"
        legacy_dir.mkdir()
        test_workspace_dir = bot.ensure_test_workspace_dir(workdir)
        stale_case = test_workspace_dir / "stale-case"
        stale_case.mkdir()
        mock_remove_directory.side_effect = [True, True]

        result = bot.cleanup_workspace_artifacts(workdir)

        self.assertEqual(result["removed_test_workspaces"], 2)
        self.assertEqual(result["failed_test_workspaces"], 0)
        self.assertEqual(mock_remove_directory.call_count, 2)


if __name__ == "__main__":
    unittest.main()
