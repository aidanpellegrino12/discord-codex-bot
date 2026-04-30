import json
import shutil
import unittest
import uuid
import asyncio
import discord
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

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

    def test_codex_execution_state_tracks_steps_and_completion(self):
        try:
            bot.start_current_codex_run("Track progress", total_steps=5)
            bot.update_current_codex_run_step("Parsing task", step_number=1)
            bot.update_current_codex_run_step("Planning approach", step_number=2)
            bot.update_current_codex_run_step("Executing commands", step_number=3)
            snapshot = bot.finish_current_codex_run("success")
        finally:
            bot.reset_current_codex_run()

        self.assertEqual(snapshot.status, "success")
        self.assertEqual(snapshot.task_description, "Track progress")
        self.assertEqual(snapshot.total_steps, 5)
        self.assertEqual(snapshot.current_step_number, 3)
        self.assertEqual(snapshot.current_step_description, "Executing commands")
        self.assertEqual(snapshot.completed_steps, ["Parsing task", "Planning approach", "Executing commands"])

    def test_extract_codex_progress_messages_from_json_event(self):
        line = json.dumps(
            {
                "type": "response.output_text.delta",
                "delta": {
                    "content": [
                        {"type": "output_text", "text": "PROGRESS: Applying code changes"},
                    ]
                },
            }
        )

        messages = bot.extract_codex_progress_messages_from_line(line)

        self.assertEqual(messages, ["Applying code changes"])

    def test_format_codex_execution_status_reports_idle(self):
        bot.reset_current_codex_run()

        status = bot.format_codex_execution_status()

        self.assertEqual(status, "Codex is idle.")

    def test_format_codex_execution_status_reports_running_details(self):
        snapshot = bot.CodexExecutionState(
            task_description="Add retry logic",
            status="running",
            elapsed_time=12.8,
            current_step_number=2,
            total_steps=5,
            current_step_description="Applying changes",
        )

        status = bot.format_codex_execution_status(snapshot)

        self.assertIn("🧠 Codex Status", status)
        self.assertIn("* Status: Running", status)
        self.assertIn("* Task: Add retry logic", status)
        self.assertIn("* Elapsed: 12s", status)
        self.assertIn("* Step: 2/5 - Applying changes", status)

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

    def test_usage_snapshot_estimates_tokens_and_detects_limits(self):
        snapshot = bot.build_usage_snapshot(
            prompt_text="abcd" * 10,
            output_text="Codex stopped because a usage limit was reached.",
            started_at="2026-04-25 20:00:00",
            completed_at="2026-04-25 20:00:05",
            duration_seconds=5.0,
            timeout_seconds=30,
        )

        self.assertEqual(snapshot.prompt_chars, 40)
        self.assertEqual(snapshot.estimated_prompt_tokens, 10)
        self.assertTrue(snapshot.usage_limit_detected)
        self.assertTrue(snapshot.is_estimated)

    def test_render_progress_bar_handles_empty_partial_and_complete(self):
        self.assertEqual(bot.render_progress_bar(0, 0, width=10), "[----------] 0%")
        self.assertEqual(bot.render_progress_bar(1, 2, width=10), "[#####-----] 50%")
        self.assertEqual(bot.render_progress_bar(3, 3, width=10), "[##########] 100%")

    def test_plan_state_progress_counts_completed_steps(self):
        plan = bot.PlanState(
            id="plan-1",
            title="Improve tracking",
            task="Track plans",
            steps=[
                bot.PlanStep(id="step-1", title="Create state", status="done"),
                bot.PlanStep(id="step-2", title="Render status", status="running"),
            ],
        )

        self.assertEqual(plan.completed_steps(), 1)
        self.assertEqual(plan.total_steps(), 2)
        self.assertEqual(plan.progress_fraction(), 0.5)

    def test_write_and_load_plan_state_persists_json_and_markdown(self):
        workdir = self.make_workspace()
        plan = bot.PlanState(
            id="plan-20260425-tracking",
            title="Tracking feature",
            task="Implement tracking",
            status="running",
            summary="Track Codex work in Discord.",
            steps=[
                bot.PlanStep(
                    id="step-1",
                    title="Create state",
                    status="done",
                    acceptance_criteria=["Plans can be saved and loaded."],
                ),
                bot.PlanStep(id="step-2", title="Render progress"),
            ],
        )
        plan_dir = bot.create_plan_dir(workdir, plan.id)

        bot.write_plan_state(plan_dir, plan)
        loaded = bot.load_plan_state(plan_dir)

        self.assertEqual(loaded.id, plan.id)
        self.assertEqual(loaded.steps[0].status, "done")
        self.assertTrue((plan_dir / "plan.md").exists())
        self.assertIn("Tracking feature", (plan_dir / "plan.md").read_text(encoding="utf-8"))

    def test_create_stored_plan_adds_default_steps(self):
        workdir = self.make_workspace()

        plan, plan_dir = bot.create_stored_plan(workdir, "Improve Discord tracking")

        self.assertEqual(plan.id, "P001")
        self.assertEqual(plan.title, "Improve Discord tracking")
        self.assertEqual(plan.task, "Improve Discord tracking")
        self.assertEqual(len(plan.steps), len(bot.DEFAULT_PLAN_STEP_TITLES))
        self.assertTrue(plan_dir.name.startswith("P001-"))
        self.assertIn(plan_dir.name, plan.legacy_ids)
        self.assertTrue((plan_dir / "plan.json").exists())

    def test_list_plan_states_returns_newest_first(self):
        workdir = self.make_workspace()
        older = bot.PlanState(
            id="plan-old",
            title="Old",
            task="old",
            created_at="2026-04-25 10:00:00",
            updated_at="2026-04-25 10:00:00",
        )
        newer = bot.PlanState(
            id="plan-new",
            title="New",
            task="new",
            created_at="2026-04-25 11:00:00",
            updated_at="2026-04-25 11:00:00",
        )
        older_dir = bot.create_plan_dir(workdir, older.id)
        newer_dir = bot.create_plan_dir(workdir, newer.id)
        bot.write_plan_state(older_dir, older)
        bot.write_plan_state(newer_dir, newer)
        older.created_at = "2026-04-25 10:00:00"
        newer.created_at = "2026-04-25 11:00:00"
        older.updated_at = "2026-04-25 10:00:00"
        newer.updated_at = "2026-04-25 11:00:00"
        bot.write_plan_state(older_dir, older)
        bot.write_plan_state(newer_dir, newer)

        plans = bot.list_plan_states(workdir)

        self.assertEqual([plan.id for plan in plans], ["P002", "P001"])

    def test_load_plan_by_id_resolves_short_and_legacy_ids(self):
        workdir = self.make_workspace()
        legacy_id = "plan-20260425-120000-improve-discord-tracking"
        legacy_plan = bot.PlanState(id=legacy_id, title="Improve Discord tracking", task="Improve Discord tracking")
        legacy_dir = bot.create_plan_dir(workdir, legacy_id)
        bot.write_plan_state(legacy_dir, legacy_plan)

        loaded_short, short_dir = bot.load_plan_by_id(workdir, "P001")
        loaded_legacy, legacy_match_dir = bot.load_plan_by_id(workdir, legacy_id)
        reloaded = bot.load_plan_state(legacy_dir)

        self.assertEqual(loaded_short.id, "P001")
        self.assertEqual(short_dir.name, legacy_id)
        self.assertEqual(loaded_legacy.id, "P001")
        self.assertEqual(legacy_match_dir.name, legacy_id)
        self.assertIn(legacy_id, reloaded.legacy_ids)

    def test_load_plan_by_id_allows_unique_legacy_prefix(self):
        workdir = self.make_workspace()
        legacy_id = "plan-20260425-120000-improve-discord-tracking"
        legacy_plan = bot.PlanState(id=legacy_id, title="Improve Discord tracking", task="Improve Discord tracking")
        legacy_dir = bot.create_plan_dir(workdir, legacy_id)
        bot.write_plan_state(legacy_dir, legacy_plan)

        loaded, plan_dir = bot.load_plan_by_id(workdir, "plan-20260425-120000")

        self.assertEqual(loaded.id, "P001")
        self.assertEqual(plan_dir.name, legacy_id)

    def test_format_plan_list_includes_short_id_and_title(self):
        plan = bot.PlanState(
            id="P001",
            title="Tracking",
            task="track",
            steps=[
                bot.PlanStep(id="step-1", title="one", status="done"),
                bot.PlanStep(id="step-2", title="two"),
            ],
        )

        output = bot.format_plan_list([plan])

        self.assertIn("Stored plans", output)
        self.assertIn("P001", output)
        self.assertIn("Tracking", output)
        self.assertIn("(1/2)", output)

    def test_update_stored_plan_step_marks_complete_and_reopen(self):
        workdir = self.make_workspace()
        plan, _ = bot.create_stored_plan(workdir, "Improve Discord tracking")

        completed, _ = bot.update_stored_plan_step(workdir, plan.id, "step-01", "done")
        reopened, _ = bot.update_stored_plan_step(workdir, plan.id, "step-01", "todo")

        self.assertEqual(completed.steps[0].status, "done")
        self.assertIsNotNone(completed.steps[0].completed_at)
        self.assertEqual(reopened.steps[0].status, "todo")
        self.assertIsNone(reopened.steps[0].completed_at)

    def test_parse_plan_run_command_uses_defaults(self):
        options = bot.parse_plan_run_command("P001")

        self.assertEqual(options.plan_id, "P001")
        self.assertEqual(options.timeout_seconds, bot.PLAN_RUN_DEFAULT_TIMEOUT_SECONDS)
        self.assertEqual(options.max_iterations, bot.PLAN_RUN_MAX_ITERATIONS)
        self.assertEqual(options.retry_limit, bot.PLAN_RUN_DEFAULT_RETRY_LIMIT)
        self.assertTrue(options.until_complete)
        self.assertTrue(options.continue_on_timeout)

    def test_parse_plan_run_command_reads_named_options(self):
        options = bot.parse_plan_run_command(
            "P001 --until-complete --timeout 300 --max-iterations 10 --continue-on-timeout --retry-limit 4"
        )

        self.assertEqual(options.plan_id, "P001")
        self.assertEqual(options.timeout_seconds, 300)
        self.assertEqual(options.max_iterations, 10)
        self.assertEqual(options.retry_limit, 4)
        self.assertTrue(options.until_complete)
        self.assertTrue(options.continue_on_timeout)

    def test_parse_plan_run_command_supports_resume_alias(self):
        options = bot.parse_plan_run_command("P001 --resume")

        self.assertEqual(options.plan_id, "P001")
        self.assertTrue(options.until_complete)
        self.assertTrue(options.continue_on_timeout)

    def test_run_help_command_lists_command_groups(self):
        output = bot.run_help_command()

        self.assertIn("Available command groups", output)
        self.assertIn("Planning and tracked work", output)
        self.assertIn("Codex execution", output)

    def test_run_help_command_for_plan_run_includes_flags_and_examples(self):
        output = bot.run_help_command("plan-run")

        self.assertIn("Command: !plan-run", output)
        self.assertIn("--timeout <seconds>", output)
        self.assertIn("--resume", output)
        self.assertIn("!plan-run P001 --until-complete --timeout 300 --max-iterations 10", output)

    def test_run_help_command_for_codex_describes_command(self):
        output = bot.run_help_command("codex")

        self.assertIn("Command: !codex", output)
        self.assertIn("Run Codex once", output)
        self.assertIn("!codex-status", output)

    def test_format_plan_run_start_includes_core_run_settings(self):
        plan = bot.PlanState(
            id="P001",
            title="Improve Discord tracking",
            task="Improve Discord tracking",
            steps=[bot.PlanStep(id="step-01", title="Inspect current implementation")],
        )
        options = bot.PlanRunOptions(
            plan_id="P001",
            timeout_seconds=300,
            max_iterations=10,
            until_complete=True,
            continue_on_timeout=True,
            retry_limit=2,
        )

        output = bot.format_plan_run_start(plan, Path(r"C:\tmp\plan-run"), options)

        self.assertIn("Stored plan run started", output)
        self.assertIn("Plan ID: P001", output)
        self.assertIn("Plan title: Improve Discord tracking", output)
        self.assertIn("Mode: until-complete", output)
        self.assertIn("Timeout: 300s", output)
        self.assertIn("Max iterations: 10", output)
        self.assertIn("Run artifacts: C:\\tmp\\plan-run", output)

    def test_format_plan_step_result_checkpoint_includes_summary_files_and_tests(self):
        step = bot.PlanStep(
            id="step-01",
            title="Inspect current implementation",
            status="done",
            run_artifact_dir=r"C:\tmp\plan-run\iteration-01",
        )
        plan = bot.PlanState(
            id="P001",
            title="Improve Discord tracking",
            task="Improve Discord tracking",
            status="todo",
            steps=[step],
            last_error="",
        )
        parsed = {
            "work_completed": "Inspected command flow and updated handlers.",
            "files_changed": ["bot.py", "test_bot.py"],
            "tests_run": [".venv\\Scripts\\python.exe -m unittest test_bot.py -v"],
            "next_step_recommendation": "Move to implementation.",
        }

        output = bot.format_plan_step_result_checkpoint(
            plan,
            step,
            iteration=1,
            elapsed_seconds=42,
            parsed=parsed,
            raw_result=parsed["work_completed"],
        )

        self.assertIn("Step checkpoint: P001", output)
        self.assertIn("Step: 1/1 step-01 [done]", output)
        self.assertIn("Summary: Inspected command flow and updated handlers.", output)
        self.assertIn("Files changed: bot.py, test_bot.py", output)
        self.assertIn("Tests: .venv\\Scripts\\python.exe -m unittest test_bot.py -v", output)
        self.assertIn("Next: Move to implementation.", output)

    def test_send_or_update_status_message_edits_existing_message_when_possible(self):
        class Message:
            def __init__(self):
                self.edits = []

            async def edit(self, content):
                self.edits.append(content)

        class Channel:
            def __init__(self):
                self.sent = []

            async def send(self, content):
                self.sent.append(content)
                return Message()

        channel = Channel()

        status_message = asyncio.run(bot.send_or_update_status_message(channel, None, "first"))
        updated_message = asyncio.run(bot.send_or_update_status_message(channel, status_message, "second"))

        self.assertIs(updated_message, status_message)
        self.assertEqual(len(channel.sent), 1)
        self.assertEqual(len(status_message.edits), 1)

    def test_maybe_answer_command_question_uses_group_help_for_codex_commands(self):
        output = bot.maybe_answer_command_question("what are the !codex commands and what do they do")

        self.assertIsNotNone(output)
        self.assertIn("Command group: Codex execution", output)
        self.assertIn("!codex-loop", output)

    def test_parse_plan_step_result_reads_json(self):
        result = bot.parse_plan_step_result(
            json.dumps(
                {
                    "step_status": "done",
                    "work_completed": "implemented it",
                    "files_changed": ["bot.py"],
                    "tests_run": ["just test"],
                    "blockers": [],
                    "usage_notes": "estimated",
                    "next_step_recommendation": "continue",
                }
            )
        )

        self.assertEqual(result["step_status"], "done")
        self.assertEqual(result["files_changed"], ["bot.py"])
        self.assertEqual(result["tests_run"], ["just test"])

    @patch("bot.time.sleep")
    @patch("bot.get_repo_snapshot")
    @patch("bot.run_codex_prompt")
    def test_run_plan_until_complete_advances_first_step(self, mock_run_codex_prompt, mock_get_repo_snapshot, _):
        workdir = self.make_workspace()
        plan, _ = bot.create_stored_plan(workdir, "Improve Discord tracking")
        mock_get_repo_snapshot.return_value = "snapshot"
        mock_run_codex_prompt.return_value = json.dumps(
            {
                "step_status": "done",
                "work_completed": "inspected implementation",
                "files_changed": [],
                "tests_run": ["just test"],
                "blockers": [],
                "usage_notes": "estimated",
                "next_step_recommendation": "next step",
            }
        )
        progress_updates: list[str] = []

        with patch.object(bot, "CODEX_WORKDIR", str(workdir)):
            summary = bot.run_plan_until_complete(
                plan.id,
                timeout_seconds=30,
                max_iterations=1,
                until_complete=False,
                pause_seconds=0,
                progress_callback=progress_updates.append,
            )
            loaded, _ = bot.load_plan_by_id(workdir, plan.id)

        self.assertEqual(loaded.steps[0].status, "done")
        self.assertEqual(loaded.status, "todo")
        self.assertIn("Plan run finished.", summary)
        self.assertTrue(progress_updates)
        self.assertIn("Stored plan run started", progress_updates[0])

    @patch("bot.get_repo_snapshot")
    @patch("bot.run_codex_prompt")
    def test_run_plan_until_complete_blocks_on_usage_limit(self, mock_run_codex_prompt, mock_get_repo_snapshot):
        workdir = self.make_workspace()
        plan, _ = bot.create_stored_plan(workdir, "Improve Discord tracking")
        mock_get_repo_snapshot.return_value = "snapshot"
        mock_run_codex_prompt.return_value = "Codex stopped because usage limit was reached."

        with patch.object(bot, "CODEX_WORKDIR", str(workdir)):
            summary = bot.run_plan_until_complete(plan.id, timeout_seconds=30, max_iterations=1, pause_seconds=0)
            loaded, _ = bot.load_plan_by_id(workdir, plan.id)

        self.assertEqual(loaded.status, "blocked")
        self.assertEqual(loaded.steps[0].status, "blocked")
        self.assertIn("usage limit detected", summary)

    @patch("bot.time.sleep")
    @patch("bot.get_repo_snapshot")
    @patch("bot.run_codex_prompt")
    def test_run_plan_until_complete_retries_timeout_without_stuck_running(
        self,
        mock_run_codex_prompt,
        mock_get_repo_snapshot,
        _,
    ):
        workdir = self.make_workspace()
        plan, _ = bot.create_stored_plan(workdir, "Improve Discord tracking")
        mock_get_repo_snapshot.return_value = "snapshot"
        mock_run_codex_prompt.side_effect = [
            "Codex timed out after 30 seconds.",
            json.dumps(
                {
                    "step_status": "done",
                    "work_completed": "finished after retry",
                    "files_changed": [],
                    "tests_run": [],
                    "blockers": [],
                    "usage_notes": "",
                    "next_step_recommendation": "",
                }
            ),
        ]

        with patch.object(bot, "CODEX_WORKDIR", str(workdir)):
            summary = bot.run_plan_until_complete(
                plan.id,
                timeout_seconds=30,
                max_iterations=2,
                until_complete=False,
                continue_on_timeout=True,
                retry_limit=2,
                pause_seconds=0,
            )
            loaded, _ = bot.load_plan_by_id(workdir, plan.id)

        self.assertEqual(loaded.steps[0].status, "done")
        self.assertNotEqual(loaded.status, "running")
        self.assertEqual(loaded.steps[0].timeout_count, 1)
        self.assertIn("finished after retry", loaded.last_codex_result)
        self.assertIn("completed step-01", summary)

    @patch("bot.time.sleep")
    @patch("bot.get_repo_snapshot")
    @patch("bot.run_codex_prompt")
    def test_run_plan_until_complete_until_complete_advances_multiple_steps(
        self,
        mock_run_codex_prompt,
        mock_get_repo_snapshot,
        _,
    ):
        workdir = self.make_workspace()
        plan, _ = bot.create_stored_plan(workdir, "Improve Discord tracking")
        mock_get_repo_snapshot.return_value = "snapshot"
        mock_run_codex_prompt.side_effect = [
            json.dumps(
                {
                    "step_status": "done",
                    "work_completed": "step 1 complete",
                    "files_changed": [],
                    "tests_run": [],
                    "blockers": [],
                    "usage_notes": "",
                    "next_step_recommendation": "",
                }
            ),
            json.dumps(
                {
                    "step_status": "done",
                    "work_completed": "step 2 complete",
                    "files_changed": [],
                    "tests_run": [],
                    "blockers": [],
                    "usage_notes": "",
                    "next_step_recommendation": "",
                }
            ),
        ]

        with patch.object(bot, "CODEX_WORKDIR", str(workdir)):
            summary = bot.run_plan_until_complete(
                plan.id,
                timeout_seconds=30,
                max_iterations=2,
                until_complete=True,
                pause_seconds=0,
            )
            loaded, _ = bot.load_plan_by_id(workdir, plan.id)

        self.assertEqual(loaded.steps[0].status, "done")
        self.assertEqual(loaded.steps[1].status, "done")
        self.assertEqual(loaded.last_iteration_count, 2)
        self.assertIn("completed step-02", summary)

    @patch("bot.get_repo_snapshot")
    @patch("bot.run_codex_prompt")
    def test_run_plan_until_complete_failed_step_marks_blocked(self, mock_run_codex_prompt, mock_get_repo_snapshot):
        workdir = self.make_workspace()
        plan, _ = bot.create_stored_plan(workdir, "Improve Discord tracking")
        mock_get_repo_snapshot.return_value = "snapshot"
        mock_run_codex_prompt.return_value = json.dumps(
            {
                "step_status": "failed",
                "work_completed": "tests failed",
                "files_changed": [],
                "tests_run": ["just test"],
                "blockers": [],
                "usage_notes": "",
                "next_step_recommendation": "",
            }
        )

        with patch.object(bot, "CODEX_WORKDIR", str(workdir)):
            summary = bot.run_plan_until_complete(plan.id, timeout_seconds=30, max_iterations=1, pause_seconds=0)
            loaded, _ = bot.load_plan_by_id(workdir, plan.id)

        self.assertEqual(loaded.status, "blocked")
        self.assertEqual(loaded.steps[0].status, "failed")
        self.assertIn("failed on step-01", summary)

    @patch("bot.time.sleep")
    @patch("bot.get_repo_snapshot")
    @patch("bot.run_codex_prompt")
    def test_run_plan_until_complete_max_iterations_stops_cleanly(
        self,
        mock_run_codex_prompt,
        mock_get_repo_snapshot,
        _,
    ):
        workdir = self.make_workspace()
        plan, _ = bot.create_stored_plan(workdir, "Improve Discord tracking")
        mock_get_repo_snapshot.return_value = "snapshot"
        mock_run_codex_prompt.return_value = json.dumps(
            {
                "step_status": "running",
                "work_completed": "need another pass",
                "files_changed": [],
                "tests_run": [],
                "blockers": [],
                "usage_notes": "",
                "next_step_recommendation": "try again",
            }
        )

        with patch.object(bot, "CODEX_WORKDIR", str(workdir)):
            summary = bot.run_plan_until_complete(
                plan.id,
                timeout_seconds=30,
                max_iterations=2,
                until_complete=True,
                pause_seconds=0,
            )
            loaded, _ = bot.load_plan_by_id(workdir, plan.id)

        self.assertEqual(loaded.status, "todo")
        self.assertEqual(loaded.steps[0].status, "todo")
        self.assertNotEqual(loaded.status, "running")
        self.assertIn("max iterations reached (2)", summary)

    def test_run_plan_delegate_adds_note_and_marks_running(self):
        workdir = self.make_workspace()
        plan, _ = bot.create_stored_plan(workdir, "Improve Discord tracking")

        with patch.object(bot, "CODEX_WORKDIR", str(workdir)):
            output = bot.run_plan_delegate(plan.id, "step-01", "Focus on tests")
            loaded, _ = bot.load_plan_by_id(workdir, plan.id)

        self.assertIn("Delegated note added", output)
        self.assertIn("Focus on tests", loaded.steps[0].notes)
        self.assertEqual(loaded.steps[0].status, "running")

    def test_format_plan_board_groups_by_status(self):
        output = bot.format_plan_board(
            [
                bot.PlanState(id="plan-a", title="A", task="a", status="todo"),
                bot.PlanState(id="plan-b", title="B", task="b", status="blocked"),
            ]
        )

        self.assertIn("[todo]", output)
        self.assertIn("[blocked]", output)
        self.assertIn("plan-a", output)
        self.assertIn("plan-b", output)

    def test_usage_snapshot_persistence_and_report(self):
        workdir = self.make_workspace()
        snapshot = bot.CodexUsageSnapshot(
            started_at="2026-04-25 20:00:00",
            duration_seconds=2.5,
            estimated_prompt_tokens=10,
            estimated_output_tokens=4,
        )

        bot.write_usage_snapshot(workdir, snapshot)
        loaded = bot.load_usage_snapshots(workdir)
        report = bot.format_usage_report(loaded)

        self.assertEqual(len(loaded), 1)
        self.assertIn("Local Codex usage summary", report)
        self.assertIn("Estimated prompt tokens: 10", report)

    def test_find_status_channel_matches_name_or_id(self):
        class Channel:
            def __init__(self, name, channel_id):
                self.name = name
                self.id = channel_id

        class Guild:
            text_channels = [Channel("plan-status", 123)]

        with patch.object(bot, "PLAN_STATUS_CHANNEL", "plan-status"):
            self.assertEqual(bot.find_status_channel(Guild()).name, "plan-status")
        with patch.object(bot, "PLAN_STATUS_CHANNEL", "123"):
            self.assertEqual(bot.find_status_channel(Guild()).id, 123)

    def test_maybe_create_plan_thread_uses_channel_when_disabled(self):
        class Channel:
            id = 111

            async def create_thread(self, name):
                raise AssertionError("should not create thread when disabled")

        channel = Channel()
        plan = bot.PlanState(id="plan-1", title="Plan", task="task")

        with patch.object(bot, "PLAN_CREATE_CHANNELS", False):
            result = asyncio.run(bot.maybe_create_plan_thread(channel, plan))

        self.assertIs(result, channel)

    def test_run_plan_create_list_and_show_use_plan_workdir(self):
        workdir = self.make_workspace()

        with patch.object(bot, "CODEX_WORKDIR", str(workdir)):
            created = bot.run_plan_create("Improve Discord tracking")
            listed = bot.run_plan_list()
            plan_id = bot.list_plan_states(workdir)[0].id
            shown = bot.run_plan_show(plan_id)

        self.assertIn("Created stored plan.", created)
        self.assertIn("Plan ID: P001", created)
        self.assertIn("Next: `!plan-run P001`", created)
        self.assertIn(plan_id, listed)
        self.assertIn("Improve Discord tracking", shown)

    def test_format_plan_progress_panel_stays_under_discord_limit(self):
        plan = bot.PlanState(
            id="P001",
            title="Long plan",
            task="Track many steps",
            steps=[bot.PlanStep(id=f"step-{index}", title="x" * 100) for index in range(50)],
        )

        panel = bot.format_plan_progress_panel(plan, limit=300)

        self.assertLessEqual(len(panel), 300)
        self.assertIn("Plan ID: P001", panel)

    def test_format_loop_progress_panel_uses_structured_latest_iteration(self):
        state = bot.LoopRunState(task="inspect files", duration_minutes=1.0, interval_seconds=30)
        state.iterations.append(
            bot.LoopIterationState(
                1,
                30,
                20,
                "snapshot",
                "prompt",
                status="completed",
                work_completed="updated state",
                blockers=[],
                next_action="run tests",
                validation_status="passed",
            )
        )

        panel = bot.format_loop_progress_panel(state, Path("loop-run"))

        self.assertIn("Codex loop progress", panel)
        self.assertIn("updated state", panel)
        self.assertIn("Validation: passed", panel)
        self.assertIn("Artifacts: loop-run", panel)
        self.assertLessEqual(len(panel), bot.DISCORD_MESSAGE_LIMIT)

    def test_loop_run_state_serializes_usage_snapshot(self):
        state = bot.LoopRunState(
            task="inspect",
            duration_minutes=1.0,
            interval_seconds=30,
            usage_snapshot=bot.CodexUsageSnapshot(prompt_chars=8, estimated_prompt_tokens=2),
        )
        data = json.loads(json.dumps(bot.asdict(state)))

        loaded = bot.LoopRunState.from_dict(data)

        self.assertIsNotNone(loaded.usage_snapshot)
        self.assertEqual(loaded.usage_snapshot.estimated_prompt_tokens, 2)

    def test_build_codex_prompt_mentions_local_venv(self):
        prompt = bot.build_codex_prompt("inspect files")

        self.assertIn(".venv\\Scripts\\python.exe", prompt)
        self.assertIn("AGENTS.md", prompt)
        self.assertIn("docs/codex/code_review.md", prompt)
        self.assertIn("inspect files", prompt)

    def test_build_codex_prompt_can_request_progress_logging(self):
        prompt = bot.build_codex_prompt("inspect files", include_progress_logging=True)

        self.assertIn("Progress logging:", prompt)
        self.assertIn("PROGRESS:", prompt)
        self.assertIn("Applying code changes", prompt)

    def test_build_codex_guidance_context_lists_workflow_files(self):
        context = bot.build_codex_guidance_context()

        self.assertIn("AGENTS.md", context)
        self.assertIn("docs/codex/code_review.md", context)
        self.assertIn("docs/codex/plan-template.md", context)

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
        self.assertIn("docs/codex/plan-template.md", mock_run_codex_prompt.call_args.args[0])
        self.assertIn("snapshot", mock_run_codex_prompt.call_args.args[0])

    @patch("bot.run_codex_prompt")
    def test_run_codex_task_updates_progress_and_marks_success(self, mock_run_codex_prompt):
        mock_run_codex_prompt.return_value = "Updated bot.py and ran .venv\\Scripts\\python.exe -m unittest -v"
        progress_updates: list[str] = []

        try:
            output = bot.run_codex_task("Improve Discord tracking", progress_callback=progress_updates.append)
            snapshot = bot.get_current_codex_run_snapshot()
        finally:
            bot.reset_current_codex_run()

        self.assertEqual(output, mock_run_codex_prompt.return_value)
        self.assertEqual(snapshot.status, "success")
        self.assertEqual(snapshot.current_step_number, 5)
        self.assertIn("Parsing task", snapshot.completed_steps)
        self.assertIn("Planning approach", snapshot.completed_steps)
        self.assertIn("Executing commands", snapshot.completed_steps)
        self.assertIn("Applying code changes", snapshot.completed_steps)
        self.assertIn("Running tests", snapshot.completed_steps)
        self.assertEqual(progress_updates[0], "⚙️ Step 1: Parsing task")
        self.assertIn("⚙️ Step 5: Running tests", progress_updates)

    def test_run_codex_task_with_updates_relays_messages_and_resets_state(self):
        class Channel:
            def __init__(self):
                self.messages = []

            async def send(self, message):
                self.messages.append(message)

        def fake_run_codex_task(user_prompt, timeout_seconds=None, progress_callback=None):
            bot.start_current_codex_run(user_prompt, total_steps=5)
            if progress_callback:
                progress_callback("⚙️ Step 1: Parsing task")
                progress_callback("⚙️ Step 2: Planning approach")
            bot.finish_current_codex_run("success")
            return "done"

        channel = Channel()

        with patch("bot.run_codex_task", side_effect=fake_run_codex_task):
            output = asyncio.run(bot.run_codex_task_with_updates(channel, "Improve Discord tracking"))

        snapshot = bot.get_current_codex_run_snapshot()
        self.assertEqual(output, "done")
        self.assertEqual(channel.messages, ["⚙️ Step 1: Parsing task", "⚙️ Step 2: Planning approach"])
        self.assertEqual(snapshot.status, "idle")

    def test_codex_status_command_reports_live_execution_state(self):
        class Channel:
            def __init__(self):
                self.name = "ai-chat"
                self.messages = []

            async def send(self, message):
                self.messages.append(message)

        class Message:
            def __init__(self, channel):
                self.author = object()
                self.channel = channel
                self.content = "!codex-status"
                self.mentions = []

        channel = Channel()
        message = Message(channel)
        client = bot.create_client()
        client._connection.user = type("User", (), {"id": 123})()

        snapshot = bot.CodexExecutionState(
            task_description="Add retry logic",
            status="running",
            elapsed_time=12.0,
            current_step_number=2,
            total_steps=5,
            current_step_description="Applying changes",
        )

        with patch("bot.get_current_codex_run_snapshot", return_value=snapshot):
            asyncio.run(client.on_message(message))

        self.assertEqual(len(channel.messages), 1)
        self.assertIn("🧠 Codex Status", channel.messages[0])
        self.assertIn("* Step: 2/5 - Applying changes", channel.messages[0])

    def test_help_command_routes_to_registry_output(self):
        class Channel:
            def __init__(self):
                self.name = "ai-chat"
                self.messages = []

            async def send(self, message):
                self.messages.append(message)

        class Message:
            def __init__(self, channel):
                self.author = object()
                self.channel = channel
                self.content = "!help"
                self.mentions = []

        channel = Channel()
        message = Message(channel)
        client = bot.create_client()
        client._connection.user = type("User", (), {"id": 123})()

        asyncio.run(client.on_message(message))

        self.assertEqual(len(channel.messages), 1)
        self.assertIn("Available command groups", channel.messages[0])

    def test_help_command_for_plan_run_routes_to_registry_output(self):
        class Channel:
            def __init__(self):
                self.name = "ai-chat"
                self.messages = []

            async def send(self, message):
                self.messages.append(message)

        class Message:
            def __init__(self, channel):
                self.author = object()
                self.channel = channel
                self.content = "!help plan-run"
                self.mentions = []

        channel = Channel()
        message = Message(channel)
        client = bot.create_client()
        client._connection.user = type("User", (), {"id": 123})()

        asyncio.run(client.on_message(message))

        self.assertEqual(len(channel.messages), 1)
        self.assertIn("Command: !plan-run", channel.messages[0])
        self.assertIn("--timeout <seconds>", channel.messages[0])

    def test_ask_about_plan_run_uses_local_registry_before_ollama(self):
        class Channel:
            def __init__(self):
                self.name = "ai-chat"
                self.messages = []

            async def send(self, message):
                self.messages.append(message)

            async def typing(self):
                return None

        class Message:
            def __init__(self, channel):
                self.author = object()
                self.channel = channel
                self.content = "!ask can you tell me the arguments that are used in !plan-run"
                self.mentions = []

        channel = Channel()
        message = Message(channel)
        client = bot.create_client()
        client._connection.user = type("User", (), {"id": 123})()

        with patch("bot.ask_ollama") as mock_ask_ollama:
            asyncio.run(client.on_message(message))

        mock_ask_ollama.assert_not_called()
        self.assertTrue(channel.messages)
        self.assertIn("Command: !plan-run", channel.messages[0])

    def test_ask_about_codex_commands_uses_local_registry_before_ollama(self):
        class Channel:
            def __init__(self):
                self.name = "ai-chat"
                self.messages = []

            async def send(self, message):
                self.messages.append(message)

            async def typing(self):
                return None

        class Message:
            def __init__(self, channel):
                self.author = object()
                self.channel = channel
                self.content = "!ask what are the !codex commands and what do they do"
                self.mentions = []

        channel = Channel()
        message = Message(channel)
        client = bot.create_client()
        client._connection.user = type("User", (), {"id": 123})()

        with patch("bot.ask_ollama") as mock_ask_ollama:
            asyncio.run(client.on_message(message))

        mock_ask_ollama.assert_not_called()
        self.assertTrue(channel.messages)
        self.assertIn("Command group: Codex execution", channel.messages[0])

    def test_summarize_iteration_for_discord_is_compact(self):
        summary = bot.summarize_iteration_for_discord(
            2, "1. Done\n\nChanged files\n\nNext action\nMore text"
        )

        self.assertIn("Iteration 2 complete.", summary)
        self.assertIn("Changed files", summary)

    def test_summarize_iteration_for_discord_prefers_structured_state(self):
        iteration = bot.LoopIterationState(
            2,
            30,
            20,
            "snapshot",
            "prompt",
            status="completed",
            result='{"work_completed": "raw json"}',
            work_completed="made concise progress",
            next_action="continue",
            validation_status="passed",
        )

        summary = bot.summarize_iteration_for_discord(2, iteration.result, iteration)

        self.assertIn("made concise progress", summary)
        self.assertNotIn("raw json", summary)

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
        self.assertIn("Progress summary", summary)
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
        self.assertIn("Codex loop progress", progress_updates[0])
        self.assertNotIn('"work_completed"', progress_updates[0])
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

    def test_iter_workspace_cleanup_targets_uses_registered_roots_and_dedupes_matches(self):
        workdir = self.make_workspace()
        legacy_dir = workdir / "test-workdir-legacy"
        legacy_dir.mkdir()
        managed_root = bot.ensure_test_workspace_dir(workdir)
        managed_case = managed_root / "test-workdir-case"
        managed_case.mkdir()

        targets = bot.iter_workspace_cleanup_targets(workdir)

        self.assertEqual(targets.count(managed_case), 1)
        self.assertIn(legacy_dir, targets)
        self.assertIn(managed_case, targets)

    def test_run_workspace_cleanup_reports_configured_targets(self):
        workdir = self.make_workspace()

        result = bot.run_workspace_cleanup(workdir=workdir)

        self.assertIn("Workspace cleanup completed.", result)
        self.assertIn(f"Workspace: {workdir}", result)
        self.assertIn("Configured transient targets: **/test-workdir*, .test-workspaces/*", result)

    def test_get_ollama_tags_url_reuses_chat_base(self):
        with patch.object(bot, "OLLAMA_URL", "http://localhost:11434/api/chat"):
            self.assertEqual(bot.get_ollama_tags_url(), "http://localhost:11434/api/tags")

    @patch("bot.requests.get")
    def test_check_ollama_health_reports_healthy_when_model_exists(self, mock_get):
        response = Mock()
        response.json.return_value = {"models": [{"name": bot.OLLAMA_MODEL}]}
        response.raise_for_status.return_value = None
        mock_get.return_value = response

        result = bot.check_ollama_health()

        self.assertEqual(result["status"], "healthy")
        self.assertIn(bot.OLLAMA_MODEL, result["summary"])

    @patch("bot.requests.get")
    def test_check_ollama_health_reports_degraded_when_model_missing(self, mock_get):
        response = Mock()
        response.json.return_value = {"models": [{"name": "other-model"}]}
        response.raise_for_status.return_value = None
        mock_get.return_value = response

        result = bot.check_ollama_health()

        self.assertEqual(result["status"], "degraded")
        self.assertIn("not installed", result["summary"])

    @patch("bot.requests.get")
    def test_check_ollama_health_reports_unavailable_on_request_error(self, mock_get):
        mock_get.side_effect = bot.requests.RequestException("connection refused")

        result = bot.check_ollama_health()

        self.assertEqual(result["status"], "unavailable")
        self.assertIn("connection refused", result["summary"])

    def test_bot_runtime_state_round_trips_and_staleness_is_detected(self):
        workdir = self.make_workspace()
        state = bot.BotRuntimeState(
            pid=123,
            started_at="2026-04-28 16:00:00",
            last_heartbeat_at="2026-04-28 16:00:10",
            discord_ready=True,
            discord_latency_ms=55,
        )

        bot.write_bot_runtime_state(workdir, state)
        loaded = bot.load_bot_runtime_state(workdir)

        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.pid, 123)
        self.assertFalse(
            bot.is_bot_runtime_state_stale(
                loaded,
                stale_after_seconds=30,
                now=datetime(2026, 4, 28, 16, 0, 20),
            )
        )
        self.assertTrue(
            bot.is_bot_runtime_state_stale(
                loaded,
                stale_after_seconds=5,
                now=datetime(2026, 4, 28, 16, 0, 20),
            )
        )

    @patch("bot.shutil.which")
    @patch("bot.requests.get")
    def test_format_bot_health_report_includes_service_summaries(self, mock_get, mock_which):
        response = Mock()
        response.json.return_value = {"models": [{"name": bot.OLLAMA_MODEL}]}
        response.raise_for_status.return_value = None
        mock_get.return_value = response
        mock_which.side_effect = [r"C:\codex.cmd"]

        class FakeClient:
            latency = 0.05
            bot_started_at = "2026-04-28 16:00:00"
            bot_last_disconnect_at = None

            def is_ready(self):
                return True

        workdir = self.make_workspace()
        with patch.object(bot, "CODEX_ENABLED", True), patch.object(bot, "CODEX_WORKDIR", str(workdir)):
            report = bot.format_bot_health_report(FakeClient(), workdir=workdir)

        self.assertIn("Bot health: healthy", report)
        self.assertIn("Ollama: healthy", report)
        self.assertIn("Codex: healthy", report)
        self.assertTrue((workdir / bot.BOT_RUNTIME_DIRNAME / bot.BOT_RUNTIME_STATUS_FILE).exists())

    def test_run_bot_start_reports_requirements_when_unconfigured(self):
        with patch.object(bot, "BOT_START_COMMAND", ""), patch.object(bot, "BOT_CONTROL_USER_IDS", ""):
            result = bot.run_bot_start("123", workdir=self.make_workspace())

        self.assertIn("Remote start is not configured yet.", result)
        self.assertIn("BOT_START_COMMAND", result)

    def test_run_bot_start_rejects_unauthorized_user(self):
        with patch.object(bot, "BOT_START_COMMAND", ".venv\\Scripts\\python.exe bot.py"), patch.object(
            bot, "BOT_CONTROL_USER_IDS", "42"
        ):
            result = bot.run_bot_start("123", workdir=self.make_workspace())

        self.assertEqual(result, "Remote start is restricted to BOT_CONTROL_USER_IDS.")

    @patch("bot.start_detached_process")
    def test_run_bot_start_skips_duplicate_when_heartbeat_is_fresh(self, mock_start):
        workdir = self.make_workspace()
        state = bot.BotRuntimeState(
            pid=999,
            started_at="2026-04-28 16:00:00",
            last_heartbeat_at=bot.current_timestamp(),
            discord_ready=True,
        )
        bot.write_bot_runtime_state(workdir, state)

        with patch.object(bot, "BOT_START_COMMAND", ".venv\\Scripts\\python.exe bot.py"), patch.object(
            bot, "BOT_CONTROL_USER_IDS", "123"
        ):
            result = bot.run_bot_start("123", workdir=workdir)

        self.assertIn("heartbeat is already fresh", result)
        mock_start.assert_not_called()

    @patch("bot.find_newest_log_files")
    @patch("bot.time.sleep")
    @patch("bot.start_detached_process")
    def test_run_bot_start_dispatches_when_heartbeat_is_stale_but_unconfirmed(
        self,
        mock_start,
        mock_sleep,
        mock_find_newest_log_files,
    ):
        mock_start.return_value = 4321
        mock_find_newest_log_files.return_value = [Path("logs/main-bot-latest.stderr.log")]
        workdir = self.make_workspace()
        state = bot.BotRuntimeState(
            pid=999,
            started_at="2026-04-28 16:00:00",
            last_heartbeat_at="2026-04-28 15:00:00",
            discord_ready=True,
        )
        bot.write_bot_runtime_state(workdir, state)

        with patch.object(bot, "BOT_START_COMMAND", ".venv\\Scripts\\python.exe bot.py"), patch.object(
            bot, "BOT_CONTROL_USER_IDS", "123"
        ):
            result = bot.run_bot_start("123", workdir=workdir)

        self.assertIn("Remote start command dispatched", result)
        self.assertIn("PID 4321", result)
        self.assertIn("Startup not confirmed", result)
        self.assertIn(str(bot.get_bot_runtime_status_path(workdir)), result)
        self.assertIn("Newest log files:", result)
        self.assertIn("logs\\main-bot-latest.stderr.log".replace("\\", "/"), result.replace("\\", "/"))
        self.assertIn("Troubleshooting:", result)
        mock_start.assert_called_once()
        self.assertEqual([call.args[0] for call in mock_sleep.call_args_list], [5, 5, 5, 5, 5, 5])

    @patch("bot.time.sleep")
    @patch("bot.start_detached_process")
    @patch("bot.load_bot_runtime_state")
    def test_run_bot_start_reports_success_when_heartbeat_becomes_fresh(self, mock_load_state, mock_start, mock_sleep):
        mock_start.return_value = 4321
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

        with patch.object(bot, "BOT_START_COMMAND", ".venv\\Scripts\\python.exe bot.py"), patch.object(
            bot, "BOT_CONTROL_USER_IDS", "123"
        ):
            result = bot.run_bot_start("123", workdir=self.make_workspace())

        self.assertIn("Remote start command dispatched", result)
        self.assertIn("Startup confirmed", result)
        self.assertIn("Current heartbeat age:", result)
        self.assertIn("Likely log location:", result)
        mock_start.assert_called_once()
        mock_sleep.assert_not_called()

    @patch("bot.time.sleep")
    @patch("bot.load_bot_runtime_state")
    def test_wait_for_fresh_bot_heartbeat_polls_until_timeout(self, mock_load_bot_runtime_state, mock_sleep):
        stale_state = bot.BotRuntimeState(
            pid=999,
            started_at="2026-04-28 16:00:00",
            last_heartbeat_at="2026-04-28 15:00:00",
            discord_ready=True,
        )
        mock_load_bot_runtime_state.return_value = stale_state

        state, is_fresh = bot.wait_for_fresh_bot_heartbeat(self.make_workspace(), timeout_seconds=30, poll_interval_seconds=5)

        self.assertFalse(is_fresh)
        self.assertEqual(state, stale_state)
        self.assertEqual(mock_load_bot_runtime_state.call_count, 7)
        self.assertEqual([call.args[0] for call in mock_sleep.call_args_list], [5, 5, 5, 5, 5, 5])

    def test_is_temporary_startup_error_recognizes_common_transient_failures(self):
        self.assertTrue(bot.is_temporary_startup_error(TimeoutError("timed out")))
        self.assertTrue(bot.is_temporary_startup_error(ConnectionResetError("reset")))
        self.assertTrue(bot.is_temporary_startup_error(OSError("network unreachable")))
        self.assertFalse(bot.is_temporary_startup_error(ValueError("bad config")))

    @patch("bot.time.sleep")
    def test_run_client_with_startup_retries_retries_then_succeeds(self, mock_sleep):
        client = Mock()
        client.run.side_effect = [
            TimeoutError("timed out"),
            discord.errors.DiscordServerError(Mock(), "503 Service Unavailable"),
            None,
        ]

        bot.run_client_with_startup_retries(client, "token")

        self.assertEqual(client.run.call_count, 3)
        self.assertEqual(mock_sleep.call_count, 2)
        self.assertEqual([call.args[0] for call in mock_sleep.call_args_list], [5, 10])

    @patch("bot.time.sleep")
    def test_run_client_with_startup_retries_raises_clear_error_after_max_attempts(self, mock_sleep):
        client = Mock()
        client.run.side_effect = TimeoutError("timed out")

        with self.assertRaisesRegex(RuntimeError, "failed after 6 attempts"):
            bot.run_client_with_startup_retries(client, "token")

        self.assertEqual(client.run.call_count, 6)
        self.assertEqual([call.args[0] for call in mock_sleep.call_args_list], [5, 10, 20, 30, 60])

    @patch("bot.time.sleep")
    def test_run_client_with_startup_retries_does_not_retry_non_temporary_errors(self, mock_sleep):
        client = Mock()
        client.run.side_effect = ValueError("bad token")

        with self.assertRaisesRegex(ValueError, "bad token"):
            bot.run_client_with_startup_retries(client, "token")

        client.run.assert_called_once_with("token")
        mock_sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()
