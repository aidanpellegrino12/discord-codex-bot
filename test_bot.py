import json
import shutil
import unittest
import uuid
import asyncio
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

        self.assertTrue(plan.id.startswith("plan-"))
        self.assertEqual(plan.title, "Improve Discord tracking")
        self.assertEqual(len(plan.steps), len(bot.DEFAULT_PLAN_STEP_TITLES))
        self.assertTrue((plan_dir / "plan.json").exists())

    def test_normalize_plan_title_collapses_whitespace_and_defaults(self):
        self.assertEqual(
            bot.normalize_plan_title("  Clean   up plan creation\n\nmore details later"),
            "Clean up plan creation",
        )
        self.assertEqual(bot.normalize_plan_title(" \n\t "), "Untitled plan")

    def test_normalize_plan_title_truncates_at_word_boundary(self):
        title = bot.normalize_plan_title(
            "clean up the plan creation system, specifically better naming and deployment strategies"
        )

        self.assertEqual(title, "Clean up the plan creation system, specifically better naming and deployment...")
        self.assertLessEqual(len(title), bot.PLAN_TITLE_MAX_LENGTH)

    def test_build_plan_thread_name_uses_timestamp_and_slug(self):
        plan = bot.PlanState(
            id="plan-20260426-182019-clean-up-the-plan-creation-system-specif",
            title="Clean up the plan creation system, specifically better naming and deployment...",
            task="clean up the plan creation system, specifically better naming and deployment strategies",
        )

        thread_name = bot.build_plan_thread_name(plan)

        self.assertTrue(thread_name.startswith("plan-20260426-182019-clean-up-the-plan-creation-system"))
        self.assertLessEqual(len(thread_name), bot.DISCORD_THREAD_NAME_MAX_LENGTH)

    def test_format_plan_delivery_note_describes_current_mode(self):
        with patch.object(bot, "PLAN_CREATE_CHANNELS", False), patch.object(bot, "PLAN_STATUS_CHANNEL", ""):
            self.assertIn("using the current channel", bot.format_plan_delivery_note())

        with patch.object(bot, "PLAN_CREATE_CHANNELS", True), patch.object(bot, "PLAN_STATUS_CHANNEL", "plan-status"):
            note = bot.format_plan_delivery_note(created_thread=False)

        self.assertIn("thread creation was unavailable", note)
        self.assertIn("Status rollups are enabled.", note)

    def test_format_plan_run_budget_uses_readable_values(self):
        budget = bot.format_plan_run_budget(15.0, 300, 8)

        self.assertEqual(budget, "15 minute(s) total, up to 300 second(s) per iteration, 8 iteration(s) max")

    def test_format_plan_run_launch_note_includes_resolved_command(self):
        note = bot.format_plan_run_launch_note("plan-1 12 180 4")

        self.assertIn("Budget: 12 minute(s) total", note)
        self.assertIn("!plan-run plan-1 12 180 4", note)

    def test_list_plan_states_returns_newest_first(self):
        workdir = self.make_workspace()
        older = bot.PlanState(id="plan-old", title="Old", task="old", updated_at="2026-04-25 10:00:00")
        newer = bot.PlanState(id="plan-new", title="New", task="new", updated_at="2026-04-25 11:00:00")
        older_dir = bot.create_plan_dir(workdir, older.id)
        newer_dir = bot.create_plan_dir(workdir, newer.id)
        bot.write_plan_state(older_dir, older)
        bot.write_plan_state(newer_dir, newer)
        older.updated_at = "2026-04-25 10:00:00"
        newer.updated_at = "2026-04-25 11:00:00"
        bot.write_plan_state(older_dir, older)
        bot.write_plan_state(newer_dir, newer)

        plans = bot.list_plan_states(workdir)

        self.assertEqual([plan.id for plan in plans], ["plan-new", "plan-old"])

    def test_load_plan_by_id_allows_unique_prefix(self):
        workdir = self.make_workspace()
        plan, _ = bot.create_stored_plan(workdir, "Improve Discord tracking")

        loaded, plan_dir = bot.load_plan_by_id(workdir, plan.id[:18])

        self.assertEqual(loaded.id, plan.id)
        self.assertEqual(plan_dir.name, plan.id)

    def test_format_plan_list_includes_progress(self):
        plan = bot.PlanState(
            id="plan-1",
            title="Tracking",
            task="track",
            steps=[
                bot.PlanStep(id="step-1", title="one", status="done"),
                bot.PlanStep(id="step-2", title="two"),
            ],
        )

        output = bot.format_plan_list([plan])

        self.assertIn("Stored plans", output)
        self.assertIn("plan-1", output)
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
        plan_id, minutes, interval_seconds, max_iterations = bot.parse_plan_run_command("plan-1")

        self.assertEqual(plan_id, "plan-1")
        self.assertEqual(minutes, bot.PLAN_RUN_DEFAULT_MINUTES)
        self.assertEqual(interval_seconds, bot.PLAN_RUN_DEFAULT_INTERVAL_SECONDS)
        self.assertEqual(max_iterations, bot.PLAN_RUN_MAX_ITERATIONS)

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
                max_minutes=1,
                interval_seconds=1,
                max_iterations=1,
                progress_callback=progress_updates.append,
            )
            loaded, _ = bot.load_plan_by_id(workdir, plan.id)

        self.assertEqual(loaded.steps[0].status, "done")
        self.assertIn("Plan run finished.", summary)
        self.assertTrue(progress_updates)
        self.assertIn("Starting stored plan run", progress_updates[0])
        self.assertIn("Plan run progress", progress_updates[1])
        self.assertIn("Budget: 1 minute(s) total, up to 1 second(s) per iteration, 1 iteration(s) max", progress_updates[1])

    @patch("bot.time.sleep")
    @patch("bot.get_repo_snapshot")
    @patch("bot.run_codex_prompt")
    def test_run_plan_until_complete_retries_running_step_until_done(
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
                    "step_status": "running",
                    "work_completed": "started implementation",
                    "files_changed": ["bot.py"],
                    "tests_run": [],
                    "blockers": [],
                    "usage_notes": "",
                    "next_step_recommendation": "continue implementation",
                }
            ),
            json.dumps(
                {
                    "step_status": "done",
                    "work_completed": "finished implementation",
                    "files_changed": ["bot.py"],
                    "tests_run": ["just test"],
                    "blockers": [],
                    "usage_notes": "",
                    "next_step_recommendation": "move to tests",
                }
            ),
        ]

        with patch.object(bot, "CODEX_WORKDIR", str(workdir)):
            bot.run_plan_until_complete(
                plan.id,
                max_minutes=1,
                interval_seconds=1,
                max_iterations=2,
            )
            loaded, _ = bot.load_plan_by_id(workdir, plan.id)

        self.assertEqual(mock_run_codex_prompt.call_count, 2)
        self.assertEqual(loaded.steps[0].status, "done")
        self.assertEqual(loaded.steps[0].notes, "finished implementation")

    @patch("bot.get_repo_snapshot")
    @patch("bot.run_codex_prompt")
    def test_run_plan_until_complete_blocks_on_usage_limit(self, mock_run_codex_prompt, mock_get_repo_snapshot):
        workdir = self.make_workspace()
        plan, _ = bot.create_stored_plan(workdir, "Improve Discord tracking")
        mock_get_repo_snapshot.return_value = "snapshot"
        mock_run_codex_prompt.return_value = "Codex stopped because usage limit was reached."

        with patch.object(bot, "CODEX_WORKDIR", str(workdir)):
            summary = bot.run_plan_until_complete(plan.id, max_minutes=1, interval_seconds=1, max_iterations=1)
            loaded, _ = bot.load_plan_by_id(workdir, plan.id)

        self.assertEqual(loaded.status, "blocked")
        self.assertEqual(loaded.steps[0].status, "blocked")
        self.assertIn("usage limit detected", summary)

    @patch("bot.get_repo_snapshot")
    @patch("bot.run_codex_prompt")
    def test_run_plan_until_complete_blocks_on_timeout(self, mock_run_codex_prompt, mock_get_repo_snapshot):
        workdir = self.make_workspace()
        plan, _ = bot.create_stored_plan(workdir, "Improve Discord tracking")
        mock_get_repo_snapshot.return_value = "snapshot"
        mock_run_codex_prompt.return_value = "Codex timed out after 60 seconds."

        with patch.object(bot, "CODEX_WORKDIR", str(workdir)):
            summary = bot.run_plan_until_complete(plan.id, max_minutes=1, interval_seconds=1, max_iterations=1)
            loaded, _ = bot.load_plan_by_id(workdir, plan.id)

        self.assertEqual(loaded.status, "blocked")
        self.assertEqual(loaded.steps[0].status, "blocked")
        self.assertIn("larger interval", loaded.steps[0].notes)
        self.assertIn("timed out on step-01", summary)
        self.assertIn("Timeout-only blocks resume automatically", loaded.steps[0].notes)

    @patch("bot.get_repo_snapshot")
    @patch("bot.run_codex_prompt")
    def test_run_plan_until_complete_auto_resumes_timeout_blocked_step(self, mock_run_codex_prompt, mock_get_repo_snapshot):
        workdir = self.make_workspace()
        plan, plan_dir = bot.create_stored_plan(workdir, "Improve Discord tracking")
        plan.steps[0].status = "blocked"
        plan.steps[0].notes = "Codex timed out after 60 seconds. Rerun `!plan-run` with a larger interval or more total minutes."
        plan.status = "blocked"
        bot.write_plan_state(plan_dir, plan)
        mock_get_repo_snapshot.return_value = "snapshot"
        mock_run_codex_prompt.return_value = json.dumps(
            {
                "step_status": "done",
                "work_completed": "retried after timeout",
                "files_changed": [],
                "tests_run": [],
                "blockers": [],
                "usage_notes": "",
                "next_step_recommendation": "continue",
            }
        )
        progress_updates: list[str] = []

        with patch.object(bot, "CODEX_WORKDIR", str(workdir)):
            bot.run_plan_until_complete(
                plan.id,
                max_minutes=1,
                interval_seconds=1,
                max_iterations=1,
                progress_callback=progress_updates.append,
            )
            loaded, _ = bot.load_plan_by_id(workdir, plan.id)

        self.assertEqual(loaded.steps[0].status, "done")
        self.assertIn("automatically reopened this step", progress_updates[0])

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
        self.assertIn("timeout-only blocked plans", output)

    def test_run_plan_step_update_reopen_suggests_next_plan_run(self):
        workdir = self.make_workspace()
        plan, _ = bot.create_stored_plan(workdir, "Improve Discord tracking")

        with patch.object(bot, "CODEX_WORKDIR", str(workdir)):
            output = bot.run_plan_step_update(plan.id, "step-01", "todo")

        self.assertIn("Step reopened: step-01", output)
        self.assertIn("!plan-run", output)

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
        self.assertIn(plan_id, listed)
        self.assertIn("Improve Discord tracking", shown)
        self.assertIn("Next:", shown)

    def test_format_plan_progress_panel_stays_under_discord_limit(self):
        plan = bot.PlanState(
            id="plan-long",
            title="Long plan",
            task="Track many steps",
            steps=[bot.PlanStep(id=f"step-{index}", title="x" * 100) for index in range(50)],
        )

        panel = bot.format_plan_progress_panel(plan, limit=300)

        self.assertLessEqual(len(panel), 300)
        self.assertIn("Plan plan-long", panel)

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

    def test_build_codex_guidance_context_lists_workflow_files(self):
        context = bot.build_codex_guidance_context()

        self.assertIn("AGENTS.md", context)
        self.assertIn("docs/codex/code_review.md", context)
        self.assertIn("docs/codex/plan-template.md", context)

    def test_load_project_instructions_includes_command_reference(self):
        instructions = bot.load_project_instructions()

        self.assertIn("Bot Command Reference", instructions)
        self.assertIn("!plan-create <task>", instructions)
        self.assertIn("!plan-run <plan-id>", instructions)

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


if __name__ == "__main__":
    unittest.main()
